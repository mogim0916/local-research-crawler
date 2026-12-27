"""Process-owned investigations. SQLite shares receipts and cancellation, never the right to replay a call."""

from __future__ import annotations

import asyncio
from contextlib import closing, contextmanager
from dataclasses import dataclass
import json
from pathlib import Path
import re
import sqlite3
import time
from uuid import uuid4

from .config import OTHER_CREDENTIALS, SEARCH_CREDENTIALS
from .job_store import SQLiteJobStore
from .model_provider import ModelProblem
from .page_privacy import public_url, redact_urls
from .query_intent import _validated
from .search_providers import _contains
from .signed_state import is_token

EFFORTS = {
    "low": dict(max_pages=5, max_searches=3, timeout_seconds=90, max_usd=0.05),
    "medium": dict(max_pages=10, max_searches=6, timeout_seconds=180, max_usd=0.10),
    "high": dict(max_pages=20, max_searches=10, timeout_seconds=360, max_usd=0.30),
}
_INTERRUPTED = "프로그램이 종료되어 조사가 중단되었습니다. 다시 시작해 주세요."
_CANCELLED = "조사를 취소했습니다."
_PRIVATE = "질문에 인증값이 들어 있습니다. 비밀번호나 키를 빼고 다시 입력해 주세요."
_KEY = re.compile(r"""(?i)(?:\bbearer\s+|(?:key|token|secret|passw(?:or)?d|cookie|authorization)["']?\s*[:=]\s*)"""
                  r"""["']?(?!bearer\s)([a-z0-9.~+/=_-]+)""")


def _secrets(settings):
    keys = (*OTHER_CREDENTIALS, *(key for group in SEARCH_CREDENTIALS.values() for key in group))
    return tuple(value.casefold() for key in keys if (value := getattr(settings, key, "")))


def check_question(query, settings):
    try:
        _validated(query, "query", 2000, query_whitespace=True)
    except ValueError:
        raise ValueError("조사할 질문을 1~2000자로 입력해 주세요.") from None
    secrets = _secrets(settings)
    if (re.search(r"(?i)-----BEGIN [\w -]*PRIVATE KEY-----|(?<![a-z0-9])sk-[a-z0-9_-]{8,}", query)
            or any(is_token(m[1]) for m in _KEY.finditer(query)) or redact_urls(query) != query
            or secrets and _contains(query, secrets)):
        raise ValueError(_PRIVATE)


def research_url(value):
    url = public_url(value)
    if redact_urls(value) != value or re.search(r"(?i)[?&#]key=", value):
        raise ValueError("인증 정보가 없는 공개 주소를 입력해 주세요.")
    return url


@dataclass(frozen=True)
class Run:
    id: str
    kind: str
    created: float
    updated: float
    expires: float
    status: str
    options: dict
    meta: dict
    progress: dict
    answer: dict | None
    error: str | None

    @classmethod
    def read(cls, row):
        fields = dict(row)
        # Cancellation is visible immediately. Only the owner releases its processing slot.
        if fields["status"] == "processing" and fields["error"]:
            fields["status"] = "cancelled"
        for key in ("options", "meta", "progress", "answer"):
            if fields[key] is not None:
                fields[key] = json.loads(fields[key])
        return cls(**fields)


class AgentRuns:
    """One scheduler per event loop. The three oldest processing rows own the shared slots."""

    def __init__(self, service, path):
        self.service = service
        settings = getattr(service, "settings", None)
        self.ttl = getattr(settings, "job_ttl_hours", 24) * 3600
        self.secrets = _secrets(settings)
        self._owned: dict[str, asyncio.Task | None] = {}
        self._scheduler = None
        self._closed = False
        self._wake = asyncio.Event()
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        db = self._db = sqlite3.connect(path, timeout=1, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA synchronous=FULL")
            with db:
                db.execute("BEGIN IMMEDIATE")
                tables = SQLiteJobStore._table_names(db)
                if tables and tables != {"runs"}:
                    raise ValueError("조사 전용 저장 파일을 확인해 주세요.")
                db.execute("""CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY, kind TEXT NOT NULL, created REAL UNIQUE, updated REAL, expires REAL,
                    status TEXT, options TEXT, meta TEXT, progress TEXT, answer TEXT, error TEXT)""")
                db.execute("CREATE INDEX IF NOT EXISTS active ON runs(status, created)")
                db.execute("CREATE INDEX IF NOT EXISTS expiry ON runs(expires)")
            SQLiteJobStore._ensure_wal_mode(db)
            self._sweep()
        except BaseException:
            db.close()
            raise

    def _safe(self, value):
        """Whether the text is free of this program's own keys. Public pages may say anything else."""
        return not (self.secrets and _contains(value, self.secrets))

    def _encode(self, value):
        text = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        if not self._safe(text):
            raise ValueError(_PRIVATE)
        return text

    def _sweep(self):
        now = time.time()
        # First its own: after the computer has slept, an investigation that is still here goes on.
        self._db.executemany("UPDATE runs SET updated=? WHERE id=? AND status='processing'",
                             [(now, key) for key in self._owned])
        self._db.execute("""UPDATE runs SET status=CASE WHEN error IS NULL THEN 'failed' ELSE 'cancelled' END,
                            error=coalesce(error,?), updated=?, expires=? WHERE status='processing' AND updated<=?""",
                         (_INTERRUPTED, now, now + self.ttl, now - 60))
        self._db.execute("DELETE FROM runs WHERE expires<=? AND status!='processing'", (now,))

    @contextmanager
    def _transaction(self):
        with self._db as db:
            db.execute("BEGIN IMMEDIATE")
            self._sweep()
            yield db

    def start(self, kind, options, *, meta=None) -> Run:
        if self._closed:
            raise ValueError("조사 서비스가 종료되었습니다.")
        if kind not in ("agent", "extract", "research"):
            raise ValueError("조사 종류를 확인해 주세요.")
        check_question(options.get("query"), getattr(self.service, "settings", None))
        urls = options.get("urls")
        if options.get("only_urls") and not urls:
            raise ValueError("이 주소만 읽으려면 공개 주소를 입력해 주세요.")
        if urls is not None:
            if not isinstance(urls, list) or not 1 <= len(urls) <= 20:
                raise ValueError("공개 주소를 1~20개 입력해 주세요.")
            for url in urls:
                research_url(url)
        if options.get("schema") is not None and not options.get("use_model"):
            raise ValueError("스키마로 추출하려면 모델 사용을 허용해 주세요.")
        raw, extra = self._encode(options), self._encode(meta or {})
        loop = asyncio.get_running_loop()
        key = str(uuid4())
        with self._transaction() as db:
            if db.execute("SELECT count(*) FROM runs WHERE status='processing'").fetchone()[0] >= 203:
                raise ValueError("대기 중인 조사가 200개입니다. 잠시 뒤 다시 시도해 주세요.")
            now = time.time()
            # The SDK's exclusive before cursor has millisecond precision, even for simultaneous starts.
            last = db.execute("SELECT max(created) FROM runs").fetchone()[0] or 0
            created = max(int(now * 1000), round(last * 1000) + 1) / 1000
            db.execute("INSERT INTO runs VALUES (?,?,?,?,?,'processing',?,?,'{}',NULL,NULL)",
                       (key, kind, created, now, now + self.ttl, raw, extra))
            run = Run.read(db.execute("SELECT * FROM runs WHERE id=?", (key,)).fetchone())
        self._owned[key] = None
        if self._scheduler is None or self._scheduler.done():
            self._scheduler = loop.create_task(self._watch())
        self._wake.set()
        return run

    def get(self, run_id) -> Run | None:
        row = self._db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if row and (row["expires"] <= time.time() or row["status"] == "processing" and row["updated"] <= time.time() - 60):
            self._sweep()
            row = self._db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        return Run.read(row) if row else None

    def list(self, before=None, limit=20, *, kind=None) -> list[Run]:
        self._sweep()
        rows = self._db.execute("""SELECT * FROM runs WHERE (? IS NULL OR kind=?) AND (? IS NULL OR created<?)
                                   ORDER BY created DESC LIMIT ?""",
                                (kind, kind, before, before, max(0, min(limit, 100))))
        return [Run.read(row) for row in rows]

    async def wait(self, run_id, seconds) -> Run | None:
        deadline = time.monotonic() + min(seconds, 600)
        while True:
            run = self.get(run_id)
            left = deadline - time.monotonic()
            if not run or run.status != "processing" or left <= 0:
                return run
            await asyncio.sleep(min(left, 0.2))

    def _finish(self, key, status, error=None, answer=None):
        now = time.time()
        self._db.execute("""UPDATE runs SET status=CASE WHEN error IS NULL THEN ? ELSE 'cancelled' END,
                            updated=?, expires=?, error=coalesce(error,?), answer=CASE WHEN error IS NULL THEN ? END
                            WHERE id=? AND status='processing'""", (status, now, now + self.ttl, error, answer, key))
        self._wake.set()

    def cancel(self, run_id) -> Run | None:
        self._db.execute("UPDATE runs SET error=? WHERE id=? AND status='processing'", (_CANCELLED, run_id))
        self._wake.set()
        if task := self._owned.get(run_id):
            task.cancel()
        return self.get(run_id)

    async def _watch(self):
        while not self._closed:
            self._wake.clear()
            try:
                with self._transaction() as db:
                    active = dict(db.execute("SELECT id,error FROM runs WHERE status='processing' ORDER BY created"))
                    slots = list(active)[:3]
                for key, task in list(self._owned.items()):
                    if key not in active or active[key]:
                        if task and not task.done():
                            if not task.cancelling():
                                task.cancel()
                        else:
                            if key in active:
                                self._finish(key, "cancelled", _CANCELLED)
                            del self._owned[key]
                    elif task is None and key in slots:
                        self._owned[key] = asyncio.create_task(self._work(key))
                    elif task and task.done():
                        # A failed final write must never cause another paid request.
                        self._finish(key, "failed", _INTERRUPTED)
            except sqlite3.OperationalError:
                pass  # Retry the heartbeat, never the investigation.
            try:
                async with asyncio.timeout(0.8 if self._owned else 60):
                    await self._wake.wait()
            except TimeoutError:
                pass

    async def _work(self, key):
        run = self.get(key)
        if not run or run.status != "processing":
            return

        def progress(state):
            try:
                self._db.execute("UPDATE runs SET progress=? WHERE id=? AND status='processing'",
                                 (self._encode(state), run.id))
            except (ValueError, TypeError, RecursionError, sqlite3.Error):
                pass

        try:
            answer = await self.service.deep_research(**run.options, progress=progress)
            raw = self._encode(answer)
            self._finish(run.id, "completed", answer=raw)
        except asyncio.CancelledError:
            self._finish(run.id, "cancelled", _CANCELLED)
            raise
        except (ValueError, ModelProblem) as exc:
            self._finish(run.id, "failed", str(exc) if self._safe(str(exc)) else _PRIVATE)
        except Exception:
            self._finish(run.id, "failed", "조사를 완료하지 못했습니다. 잠시 뒤 다시 시도해 주세요.")

    async def aclose(self):
        if self._closed:
            return
        self._closed = True
        tasks = [task for task in (*self._owned.values(), self._scheduler) if task]
        for task in tasks:
            task.cancel()
        try:
            with self._transaction():
                for key in self._owned:
                    self._finish(key, "cancelled", _CANCELLED)
        finally:
            with closing(self._db):  # MCP can cancel the shutdown wait itself.
                await asyncio.gather(*tasks, return_exceptions=True)
