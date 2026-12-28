"""Asking a language model for JSON, at OpenAI or a local server, within a daily limit in dollars.

One protocol for both: POST {base}/chat/completions with a JSON schema for the answer. Before a call its highest
possible cost is reserved in a small ledger that all processes share; afterwards the real cost takes its place.
Protocol and prices read on 2026-12-25: https://developers.openai.com/api/docs/pricing
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import sqlite3
import time
from collections.abc import Callable, Mapping
from contextlib import closing, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from .config import LOOPBACK_HOSTS, OPENAI_HOST, Settings
from .errors import CrawlerError
from .urls import retry_after_seconds

# US dollars per million tokens: input, cached input, output
MODEL_PRICES = {
    "gpt-6-luna": (0.10, 0.01, 0.50),
    "gpt-6.2-sol": (2.00, 0.10, 10.00),
    "gpt-6.2-astra": (8.00, 0.40, 40.00),
}
LONG_INPUT_TOKENS = 272_000         # above this OpenAI takes twice the price for input and 1.5 times for output
QUOTA_CODES = frozenset({
    "insufficient_quota", "credit_balance_exhausted", "organization_spend_limit_exceeded",
    "project_spend_limit_exceeded", "api_key_spend_limit_exceeded",
    "organization_usage_limit_exceeded",
})
MAX_REQUEST_BYTES = 4 * 1024 * 1024
MAX_ANSWER_BYTES = 4 * 1024 * 1024
MAX_ERROR_BYTES = 64 * 1024
MAX_PARALLEL = 8
_RETRY_WAITS = (1.0, 3.0)           # seconds, where the server names none
_MAX_TOKENS = 1_000_000_000
_FRAME_TOKENS = 1000                # what the server adds around our two messages and the schema
_FENCED = re.compile(r"```[A-Za-z]*\s(.*)```", re.S)
_VISIBLE_ASCII = re.compile(r"[!-~]+")
_PURPOSE = re.compile(r"[a-zA-Z][a-zA-Z0-9_-]{0,63}")
_log = logging.getLogger("local_crawler")


@dataclass(frozen=True)
class ModelAnswer:
    data: Any = field(repr=False)
    model: str
    input_tokens: int
    cached_tokens: int
    output_tokens: int
    usd: float


class ModelProblem(CrawlerError):
    """No answer that can be used. The message never repeats what the server wrote: that can quote the key."""

    code = "model_unavailable"


class _Disconnected(ModelProblem):
    pass


@dataclass
class ModelBudget:
    """Calls on one event loop share a ceiling. Reserve before yielding to another caller."""

    maximum: float
    reserved: float = 0.
    spent: float = 0.
    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0

    def hold(self, most, priced):
        if (type(self.maximum) not in (int, float) or not math.isfinite(self.maximum)
                or (self.maximum == 0 and priced) or not 0 <= self.spent + self.reserved + most <= self.maximum):
            raise ModelProblem("이번 조사에 남은 비용 한도로는 모델을 부를 수 없습니다.", code="budget_exhausted")
        self.reserved += most

    def record(self, usd, usage):
        self.requests += 1
        self.spent += usd
        if usage:
            self.input_tokens += usage.input
            self.output_tokens += usage.output


class InvalidBody(ValueError):
    """The message is a fixed token."""


async def read_json_object(response: httpx.Response, limit: int) -> dict:
    # Reject unexpected encodings before HTTPX decodes them, including compressed bombs.
    if response.headers.get("content-encoding", "identity").strip().lower() != "identity":
        raise InvalidBody("unexpected_encoding")
    size = response.headers.get("content-length", "").strip()
    if size.isascii() and size.isdecimal():
        digits = size.lstrip("0")
        if len(digits) > len(str(limit)) or (digits and int(digits) > limit):
            raise InvalidBody("response_too_large")
    body = bytearray()
    async for chunk in response.aiter_bytes():
        if len(body) + len(chunk) > limit:
            raise InvalidBody("response_too_large")
        body.extend(chunk)
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        raise InvalidBody("invalid_json") from None
    if not isinstance(payload, dict):
        raise InvalidBody("invalid_json_object")
    return payload


# ---- What it costs ----

@dataclass(frozen=True)
class _Usage:
    input: int
    cached: int
    output: int


def _usage(payload: dict) -> _Usage | None:
    """The tokens the server counted, or None if it does not say."""
    def count(value) -> int | None:
        return value if type(value) is int and 0 <= value <= _MAX_TOKENS else None

    usage = payload.get("usage")
    usage = usage if isinstance(usage, dict) else {}
    details = usage.get("prompt_tokens_details")
    read, written = count(usage.get("prompt_tokens")), count(usage.get("completion_tokens"))
    if read is None or written is None:
        return None
    cached = count(details.get("cached_tokens", 0)) if isinstance(details, dict) else 0
    if cached is None or cached > read:
        return None
    return _Usage(read, cached, written)


class ModelLedger:
    """Which calls were made and what they cost, never what was in them. Each step is one short transaction."""

    def __init__(self, path: Path):
        self.path = path

    def _today(self) -> str:
        return datetime.now(UTC).date().isoformat()

    def reserve(self, *, purpose: str, model: str, host: str, usd: float, daily_limit: float,
                expires: float = math.inf) -> int | None:
        """The number of the new entry, or None if the day's sum would pass the limit."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        deadline = min(expires, time.monotonic() + 10)
        timeout = max(0.0, deadline - time.monotonic())
        with closing(sqlite3.connect(self.path, timeout=timeout, isolation_level=None)) as db:
            # SQLite may return BUSY without running its busy handler. Retry only lock acquisition.
            while True:
                try:
                    db.execute("BEGIN IMMEDIATE")
                    break
                except sqlite3.OperationalError as exc:
                    left = deadline - time.monotonic()
                    if exc.sqlite_errorcode & 255 != sqlite3.SQLITE_BUSY or left <= 0:
                        raise
                    time.sleep(min(.02, left))
                    db.execute(f"PRAGMA busy_timeout={max(0, int((deadline - time.monotonic()) * 1000))}")
            db.execute("CREATE TABLE IF NOT EXISTS calls (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL,"
                       " day TEXT NOT NULL, purpose TEXT NOT NULL, model TEXT NOT NULL, host TEXT NOT NULL,"
                       " input_tokens INTEGER, cached_tokens INTEGER, output_tokens INTEGER,"
                       " usd REAL NOT NULL, outcome TEXT NOT NULL)")
            db.execute("CREATE INDEX IF NOT EXISTS calls_day ON calls (day)")
            today = self._today()
            spent = db.execute("SELECT COALESCE(SUM(usd), 0) FROM calls WHERE day = ?", (today,)).fetchone()[0]
            if usd > 0 and (spent >= daily_limit or spent + usd > daily_limit):
                db.commit()  # the first call can be refused, too: leave an empty, readable ledger
                return None
            if time.monotonic() >= expires:
                db.commit()
                raise TimeoutError
            entry = db.execute("INSERT INTO calls (at, day, purpose, model, host, usd, outcome)"
                               " VALUES (?, ?, ?, ?, ?, ?, 'reserved')",
                               (time.time(), today, purpose, model, host, usd)).lastrowid
            db.execute("COMMIT")
            return entry

    def settle(self, entry: int, *, usd: float, usage: _Usage | None, outcome: str) -> None:
        counts = (usage.input, usage.cached, usage.output) if usage else (None, None, None)
        with closing(sqlite3.connect(self.path, timeout=10.0, isolation_level=None)) as db:
            db.execute("UPDATE calls SET usd = ?, input_tokens = ?, cached_tokens = ?, output_tokens = ?, outcome = ?"
                       " WHERE id = ?", (usd, *counts, outcome, entry))

    def _read(self, query: str, *values) -> list[tuple]:
        try:
            if not self.path.exists():
                return []
            with closing(sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1.0)) as db:
                return db.execute(query, values).fetchall()
        except (sqlite3.Error, OSError):
            raise _ledger_problem() from None

    def spent_today(self) -> float:
        rows = self._read("SELECT COALESCE(SUM(usd), 0) FROM calls WHERE day = ?", self._today())
        return rows[0][0] if rows else 0.0

    def days(self, limit: int) -> list[dict]:
        """The latest days first, by model and host. `unfinished` calls count with the most they can have cost."""
        names = ("day", "model", "host", "calls", "ok", "unfinished", "input_tokens", "cached_tokens", "output_tokens",
                 "usd")
        return [dict(zip(names, row)) for row in self._read(
            "SELECT day, model, host, COUNT(*), SUM(outcome = 'ok'), SUM(outcome = 'reserved'),"
            " COALESCE(SUM(input_tokens), 0), COALESCE(SUM(cached_tokens), 0), COALESCE(SUM(output_tokens), 0),"
            " SUM(usd) FROM calls WHERE day IN (SELECT DISTINCT day FROM calls ORDER BY day DESC LIMIT ?)"
            " GROUP BY day, model, host ORDER BY day DESC, model, host", limit)]


# ---- What the server answers ----

def _error_name(payload: dict) -> str:
    # Only known, fixed codes may be repeated. Even a well-formed string can quote credentials or page text.
    error = payload.get("error")
    if isinstance(error, dict):
        names = (error.get("code"), error.get("type"))
        for name in names:
            if isinstance(name, str) and name in QUOTA_CODES:
                return name
        if "context_length_exceeded" in names:
            return "context_length_exceeded"
    return ""


def _http_problem(status: int, name: str) -> ModelProblem:
    said = f"HTTP {status}" + (f", {name}" if name else "")
    if name in QUOTA_CODES:
        text = "모델 서비스의 사용 한도나 잔액이 다 찼습니다."
    elif status in {401, 403}:
        text = "모델 서버가 API 키를 받아들이지 않았습니다."
    elif status == 404:
        text = "모델 서버에 그 주소나 모델이 없습니다. CRAWLER_LLM_BASE_URL과 CRAWLER_LLM_MODEL을 확인하세요."
    elif status == 429:
        text = "모델 서버에 요청이 몰려 답을 받지 못했습니다. 잠시 뒤 다시 시도하세요."
    elif status >= 500:
        text = "모델 서버에 문제가 있어 답을 받지 못했습니다. 잠시 뒤 다시 시도하세요."
    else:
        text = "모델 서버가 요청을 받아들이지 않았습니다."
    return ModelProblem(f"{text} ({said})")


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def _parsed_json(text: str) -> Any:
    value = json.loads(text, object_pairs_hook=_unique_object)
    # Reject overflow, NaN, and lone surrogates before the answer goes into a result.
    json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
    return value


def _answer_data(payload: dict) -> Any:
    choices = payload.get("choices")
    choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
    message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
    if message.get("refusal") or choice.get("finish_reason") == "content_filter":
        raise ModelProblem("모델이 이 요청에 답하기를 거절했습니다.", code="model_refused")
    if choice.get("finish_reason") == "length":
        raise ModelProblem("모델의 답이 길이 한도에서 잘렸습니다.", code="model_cut_off")
    text = message.get("content")
    if isinstance(text, str):
        try:
            return _parsed_json(text)
        except (ValueError, RecursionError):
            pass
        if fenced := _FENCED.search(text):
            try:
                return _parsed_json(fenced[1])
            except (ValueError, RecursionError):
                pass
    raise ModelProblem("모델의 답이 약속한 JSON 형식이 아닙니다.", code="model_invalid")


class ModelProvider:
    def __init__(self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None):
        self._on = settings.llm == "on"
        self._endpoint = httpx.URL(settings.llm_base_url + "/chat/completions")
        self._host = self._endpoint.host
        self._local = self._host in LOOPBACK_HOSTS
        self._openai = self._host == OPENAI_HOST
        self._model, self._effort = settings.llm_model, settings.llm_effort
        self._key = settings.openai_api_key if self._openai else settings.llm_api_key
        self._price = MODEL_PRICES.get(self._model)
        if self._local:
            self._price = (0.0, 0.0, 0.0)
        elif self._price is None or (not self._openai and settings.llm_price):
            self._price = settings.llm_price
        self._daily_limit = float(settings.llm_daily_usd)
        self._ledger = ModelLedger(settings.model_usage_path)
        self._transport = transport
        self._client: httpx.AsyncClient | None = None
        self._opening = asyncio.Lock()
        self._slots = asyncio.Semaphore(MAX_PARALLEL)
        self._closed = False

    def __repr__(self) -> str:
        return f"ModelProvider(on={self._on}, model={self._model!r}, host={self._host!r})"

    def _obstacle(self) -> ModelProblem | None:
        """Why no call can be made with these settings."""
        if not self._on:
            return ModelProblem("언어 모델이 꺼져 있습니다. 쓰려면 .env에 CRAWLER_LLM=on을 넣으세요.", code="model_off")
        if self._closed:
            return _closed_problem()
        if self._openai and not self._key:
            return ModelProblem("OPENAI_API_KEY가 없어 모델을 부를 수 없습니다.")
        if self._openai and self._model == "gpt-6.2-sol" and self._effort == "none":
            return ModelProblem("gpt-6.2-sol에는 CRAWLER_LLM_EFFORT를 low, medium, high 중 하나로 설정하세요.")
        if self._key and not _VISIBLE_ASCII.fullmatch(self._key):
            return ModelProblem("모델 서버의 API 키에 쓸 수 없는 글자가 있습니다.")
        if self._price is None:
            return ModelProblem(f"{self._model} 모델의 가격을 몰라 하루 한도를 지킬 수 없습니다. "
                                "CRAWLER_LLM_PRICE에 백만 토큰당 달러를 입력/캐시/출력 순서로 넣으세요(예: 0.10/0.01/0.50).")
        return None

    def state(self) -> dict:
        """For people and for `doctor`. While the model is off the ledger is not opened: spent_today_usd is None."""
        problem, spent = self._obstacle(), None
        if self._on:
            try:
                spent = self._ledger.spent_today()
            except ModelProblem as unreadable:
                problem = problem or unreadable
            else:
                if problem is None and any(self._price) and spent >= self._daily_limit:
                    problem = self._over_budget()
        return {"ready": problem is None, "reason": str(problem) if problem else "", "model": self._model,
                "host": self._host, "local": self._local, "spent_today_usd": spent,
                "daily_limit_usd": self._daily_limit}

    def _over_budget(self) -> ModelProblem:
        return ModelProblem(f"오늘 모델에 쓸 수 있는 금액({self._daily_limit:g}달러)을 넘게 되어 부르지 않았습니다. "
                            "한도는 CRAWLER_LLM_DAILY_USD로 바꿀 수 있습니다.", code="model_budget")

    def _usd(self, usage: _Usage, *, reserve: bool = False) -> float:
        fresh, cached, written = self._price
        if reserve:
            fresh = max(fresh, cached)
        cost = (usage.input - usage.cached) * fresh + usage.cached * cached
        if usage.input > LONG_INPUT_TOKENS:
            cost, written = 2 * cost, 1.5 * written
        return (cost + usage.output * written) / 1_000_000

    def _body(self, purpose: str, instructions: str, data: str, schema: Mapping, max_output_tokens: int) -> bytes:
        body = {
            "model": self._model,
            "messages": [{"role": "system", "content": instructions}, {"role": "user", "content": data}],
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": purpose, "schema": dict(schema), "strict": True}},
        }
        if self._openai:
            body |= {"store": False, "reasoning_effort": self._effort, "max_completion_tokens": max_output_tokens}
        else:
            body |= {"temperature": 0, "max_tokens": max_output_tokens}
        # A page may hold half a surrogate pair, which UTF-8 cannot say.
        return json.dumps(body, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8", "replace")

    async def _open(self) -> httpx.AsyncClient:
        async with self._opening:
            if self._closed:
                raise _closed_problem()
            if self._client is None:
                # Reading the certificates takes long enough to hold up other work.
                verify = True
                if self._transport is None:
                    verify = await asyncio.to_thread(httpx.create_ssl_context, trust_env=False)
                headers = {"Content-Type": "application/json", "Accept-Encoding": "identity"}
                if self._key:
                    headers["Authorization"] = f"Bearer {self._key}"
                self._client = httpx.AsyncClient(
                    transport=self._transport, verify=verify, trust_env=False, follow_redirects=False,
                    timeout=httpx.Timeout(None, connect=10.0), headers=headers)
        return self._client

    async def ask(self, *, purpose: str, instructions: str, data: str, schema: Mapping, max_output_tokens: int,
                  seconds: float, budget: ModelBudget | None = None) -> ModelAnswer:
        """Reserve the worst case against both the caller's and the daily limit."""
        if problem := self._obstacle():
            raise problem
        if type(seconds) not in (float, int) or not 0 < seconds <= 86400:
            raise ModelProblem("모델 호출 시간이 유효하지 않거나 이미 지났습니다.")
        expires = time.monotonic() + seconds
        if type(max_output_tokens) is not int or not 1 <= max_output_tokens <= _MAX_TOKENS:
            raise ModelProblem("모델의 출력 토큰 한도가 올바르지 않습니다.")
        if not _PURPOSE.fullmatch(purpose) or (self._key and self._key in purpose):
            purpose = "call"
        if len(data) + len(instructions) > MAX_REQUEST_BYTES:
            raise ModelProblem("모델에 한 번에 보내기에는 내용이 너무 깁니다.")
        try:
            body = self._body(purpose, instructions, data, schema, max_output_tokens)
        except (ValueError, TypeError, RecursionError):
            raise ModelProblem("모델에 보낼 요청을 JSON으로 만들 수 없습니다.", code="model_invalid") from None
        if len(body) > MAX_REQUEST_BYTES:
            raise ModelProblem("모델에 한 번에 보내기에는 내용이 너무 깁니다.")
        # A token is at least one byte, so the bytes are the most tokens the input can have.
        most = self._usd(_Usage(len(body) + _FRAME_TOKENS, 0, max_output_tokens), reserve=True)
        try:
            async with asyncio.timeout(expires - time.monotonic()), self._slots:
                for wait in (*_RETRY_WAITS, None):
                    if budget:
                        budget.hold(most, any(self._price))
                    try:
                        client = await self._open()
                        if self._closed:
                            raise _closed_problem()
                        call = await self._reserve(purpose, most, expires, budget)
                        return await call.run(client, self._endpoint, body, model=self._model, expires=expires)
                    except _Disconnected:
                        # A lost response might have been billed. A retry needs a fresh reservation.
                        if not budget or wait is None or time.monotonic() + wait >= expires:
                            raise
                    finally:
                        if budget:
                            budget.reserved = max(0., budget.reserved - most)
                    await asyncio.sleep(wait)
        except TimeoutError:
            raise ModelProblem("모델이 정해진 시간 안에 답하지 않았습니다.") from None
        except OSError:
            raise ModelProblem("모델 서버에 연결할 수 없습니다.") from None

    async def _reserve(self, purpose, most, expires, budget):
        worker = asyncio.create_task(asyncio.to_thread(
            self._ledger.reserve, purpose=purpose, model=self._model, host=self._host,
            usd=most, daily_limit=self._daily_limit, expires=expires))
        try:
            try:
                entry = await asyncio.shield(worker)
            except asyncio.CancelledError as cancelled:
                # A thread can still commit after its waiter is cancelled. Nothing was sent.
                try:
                    if (entry := await _finish_ledger(worker)) is not None:
                        await _finish_ledger(asyncio.to_thread(
                            self._ledger.settle, entry, usd=0., usage=None, outcome="cancelled"))
                finally:
                    raise cancelled
        except TimeoutError:
            raise
        except (sqlite3.Error, OSError):
            raise _ledger_problem() from None
        if entry is None:
            raise self._over_budget()
        return _Call(self._ledger, entry, most, self._usd, budget)

    async def aclose(self) -> None:
        self._closed = True
        async with self._opening:
            if self._client is not None:
                await self._client.aclose()


async def _finish_ledger(work):
    # Even a second cancellation cannot stop SQLite once the thread has begun.
    worker = asyncio.ensure_future(work)
    while not worker.done():
        with suppress(asyncio.CancelledError):
            await asyncio.wait({worker})
    return worker.result()


def _ledger_problem() -> ModelProblem:
    return ModelProblem("모델 사용 기록(model-usage.db)을 열 수 없습니다. 하루 한도를 지킬 수 없어 모델을 부르지 않습니다.")


def _closed_problem() -> ModelProblem:
    return ModelProblem("모델 연결이 이미 닫혔습니다.")


class _Call:
    """One reserved call with its retries. However it ends, the ledger learns what it cost at most."""

    def __init__(self, ledger: ModelLedger, entry: int, reserved: float, price: Callable[[_Usage], float], budget):
        self._budget = budget
        self._ledger, self._entry, self._price = ledger, entry, price
        self._reserved = reserved
        self._usd = 0.0             # nothing has been sent yet
        self._usage: _Usage | None = None

    async def run(self, client, endpoint: httpx.URL, body: bytes, *, model: str, expires: float) -> ModelAnswer:
        try:
            payload = await self._send(client, endpoint, body, expires)
            data = _answer_data(payload)
        except ModelProblem as problem:
            await self._settle(problem.error_code)
            raise
        except BaseException:
            if self._budget:
                await self._settle("interrupted")
            raise
        await self._settle("ok")
        usage = self._usage or _Usage(0, 0, 0)
        return ModelAnswer(data, model, usage.input, usage.cached, usage.output, self._usd)

    async def _settle(self, outcome):
        worker = asyncio.create_task(asyncio.to_thread(
            self._ledger.settle, self._entry, usd=self._usd, usage=self._usage, outcome=outcome))
        try:
            await asyncio.shield(worker)
        except asyncio.CancelledError:
            await _finish_ledger(worker)
            raise
        except (sqlite3.Error, OSError) as exc:
            _log.warning("model_ledger_not_settled type=%s", type(exc).__name__)
        finally:
            if self._budget:
                self._budget.record(self._usd, self._usage)

    async def _send(self, client, endpoint: httpx.URL, body: bytes, expires: float) -> dict:
        for default_wait in (*_RETRY_WAITS, None):
            if time.monotonic() >= expires:
                raise TimeoutError
            if client.is_closed:
                raise _closed_problem()
            self._usd = self._reserved      # until the server says otherwise it may be working for us
            try:
                async with client.stream("POST", endpoint, content=body) as response:
                    if response.is_success:
                        payload = await read_json_object(response, MAX_ANSWER_BYTES)
                        self._usage = _usage(payload)
                        if self._usage:
                            self._usd = self._price(self._usage)
                        return payload
                    self._usd = 0.0         # an error is not charged
                    status, retry_after = response.status_code, response.headers.get("retry-after")
                    try:
                        name = _error_name(await read_json_object(response, MAX_ERROR_BYTES))
                    except InvalidBody:
                        name = ""
            except InvalidBody:
                raise ModelProblem("모델 서버의 답을 읽을 수 없습니다.", code="model_invalid") from None
            except (httpx.ConnectError, httpx.ConnectTimeout):
                self._usd = 0.0
                raise ModelProblem("모델 서버에 연결할 수 없습니다. CRAWLER_LLM_BASE_URL을 확인하세요.") from None
            except (httpx.ReadError, httpx.WriteError, httpx.RemoteProtocolError, ConnectionError):
                raise _Disconnected("모델 서버와의 연결이 끊겼습니다.") from None
            except (httpx.HTTPError, httpx.InvalidURL, OSError):
                raise ModelProblem("모델 서버와의 연결이 끊겼습니다.") from None
            problem = _http_problem(status, name)
            if default_wait is None or name in QUOTA_CODES or not (status == 429 or 500 <= status < 600):
                raise problem
            wait = retry_after_seconds(retry_after, cap=86400.0)
            wait = default_wait if wait is None else wait
            if time.monotonic() + wait >= expires:
                raise problem
            await asyncio.sleep(wait)
        raise AssertionError("unreachable")
