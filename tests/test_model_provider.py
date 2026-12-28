"""Calling a model: what is sent where, what an answer may be, and that the daily limit holds."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import subprocess
import sys
import time

import httpx
import pytest

from local_crawler import model_provider, server
from local_crawler.config import Settings
from local_crawler.model_provider import ModelLedger, ModelProblem, ModelProvider

KEY, OTHER_KEY = "sk-synthetic-openai", "synthetic-other"
SCHEMA = {"type": "object", "properties": {"제목": {"type": "string"}}}
ENV = ("OPENAI_API_KEY", "CRAWLER_LLM", "CRAWLER_LLM_BASE_URL", "CRAWLER_LLM_MODEL", "CRAWLER_LLM_API_KEY",
       "CRAWLER_LLM_EFFORT", "CRAWLER_LLM_DAILY_USD", "CRAWLER_LLM_PRICE", "CRAWLER_DB_PATH", "CRAWLER_JOBS_PATH")


@pytest.fixture(autouse=True)
def clean_env(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in ENV:
        monkeypatch.delenv(name, raising=False)


def configured(tmp_path, **changes) -> Settings:
    return Settings(**{"db_path": tmp_path / "archive.db", "llm": "on", "openai_api_key": KEY,
                       "llm_api_key": OTHER_KEY, **changes})


def completion(content='{"제목": "값"}', *, finish="stop", usage=(1000, 200, 100), **message) -> dict:
    body = {"choices": [{"finish_reason": finish, "message": {"content": content, **message}}]}
    if usage:
        body["usage"] = {"prompt_tokens": usage[0], "completion_tokens": usage[2],
                         "prompt_tokens_details": {"cached_tokens": usage[1]}}
    return body


class Server:
    """Gives its answers in turn, the last one for ever."""

    def __init__(self, *answers):
        self.answers, self.requests = list(answers) or [completion()], []

    async def __call__(self, request):
        self.requests.append(request)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, httpx.Response) else httpx.Response(200, json=answer)


async def ask(settings, served, *, seconds=20.0, data="본문", max_output_tokens=500, purpose="extract"):
    provider = ModelProvider(settings, transport=httpx.MockTransport(served))
    try:
        return await provider.ask(purpose=purpose, instructions="지시", data=data, schema=SCHEMA,
                                  max_output_tokens=max_output_tokens, seconds=seconds)
    finally:
        await provider.aclose()


async def problem(settings, served, **options) -> ModelProblem:
    with pytest.raises(ModelProblem) as caught:
        await ask(settings, served, **options)
    return caught.value


def days(settings):
    return ModelLedger(settings.model_usage_path).days(10)


@pytest.fixture
def no_wait(monkeypatch):
    waits = []

    async def sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr(model_provider.asyncio, "sleep", sleep)
    return waits


# ---- Settings ----

def test_the_model_is_off_by_default_and_a_key_alone_does_not_turn_it_on(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    settings = Settings.from_env()
    assert (settings.llm, settings.llm_model, settings.llm_effort, settings.llm_daily_usd, settings.llm_price) == (
        "off", "gpt-6-luna", "low", 1.0, None)
    assert settings.llm_base_url == "https://api.openai.com/v1"


def test_settings_are_read_from_the_environment(monkeypatch):
    for name, value in {"CRAWLER_LLM": "ON", "CRAWLER_LLM_BASE_URL": "http://[::1]:11434/v1/",
                        "CRAWLER_LLM_MODEL": "qwen3:8b", "CRAWLER_LLM_API_KEY": OTHER_KEY, "CRAWLER_LLM_EFFORT": "none",
                        "CRAWLER_LLM_DAILY_USD": "0", "CRAWLER_LLM_PRICE": " 0.5 / 0.05/2 "}.items():
        monkeypatch.setenv(name, value)
    settings = Settings.from_env()
    assert (settings.llm, settings.llm_base_url, settings.llm_model) == ("on", "http://[::1]:11434/v1", "qwen3:8b")
    assert (settings.llm_effort, settings.llm_daily_usd, settings.llm_price) == ("none", 0.0, (0.5, 0.05, 2.0))
    assert OTHER_KEY not in repr(settings)


@pytest.mark.parametrize("name, value", [
    ("CRAWLER_LLM", "auto"), ("CRAWLER_LLM_EFFORT", "max"), ("CRAWLER_LLM_MODEL", "두 모델"),
    ("CRAWLER_LLM_MODEL", "m" * 201), ("CRAWLER_LLM_API_KEY", "two words"),
    ("CRAWLER_LLM_BASE_URL", "http://192.168.0.5/v1"), ("CRAWLER_LLM_BASE_URL", "http://localhost.evil.example/v1"),
    ("CRAWLER_LLM_BASE_URL", "https://user:pw@api.example/v1"), ("CRAWLER_LLM_BASE_URL", "https://api.example/v1?k=1"),
    ("CRAWLER_LLM_BASE_URL", "https://api.example:99999/v1"), ("CRAWLER_LLM_BASE_URL", "https://[::1/v1"),
    ("CRAWLER_LLM_DAILY_USD", "-1"), ("CRAWLER_LLM_DAILY_USD", "nan"), ("CRAWLER_LLM_DAILY_USD", "1001"),
    ("CRAWLER_LLM_DAILY_USD", "1_0"), ("CRAWLER_LLM_DAILY_USD", "١"),
    ("CRAWLER_LLM_PRICE", "1/2"), ("CRAWLER_LLM_PRICE", "1/2/inf"), ("CRAWLER_LLM_PRICE", "1/2/3/4"),
    ("CRAWLER_LLM_PRICE", "1//3"), ("CRAWLER_LLM_BASE_URL", "https://api.openai.com/v1?"),
    ("CRAWLER_LLM_BASE_URL", "http://localhost:0/v1"), ("CRAWLER_LLM_BASE_URL", "https://example.com:/"),
    ("CRAWLER_LLM_BASE_URL", "https://api.openai.com\\.example/"),
])
def test_a_setting_that_cannot_be_right_is_refused_by_name(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=name) as caught:
        Settings.from_env()
    assert "two words" not in str(caught.value)


def test_the_ledger_cannot_share_its_file(tmp_path):
    with pytest.raises(ValueError, match="model-usage.db"):
        Settings(db_path=tmp_path / "model-usage.db")
    with pytest.raises(ValueError, match="model-usage.db"):
        Settings(db_path=tmp_path / "a.db", jobs_path=tmp_path / "model-usage.db")


# ---- What is sent, and where ----

async def test_openai_gets_the_schema_the_effort_and_its_own_key(tmp_path):
    served = Server()
    answer = await ask(configured(tmp_path, llm_effort="medium"), served)
    request, = served.requests
    body = json.loads(request.content)
    assert str(request.url) == "https://api.openai.com/v1/chat/completions"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert body == {
        "model": "gpt-6-luna", "store": False, "reasoning_effort": "medium", "max_completion_tokens": 500,
        "messages": [{"role": "system", "content": "지시"}, {"role": "user", "content": "본문"}],
        "response_format": {"type": "json_schema",
                            "json_schema": {"name": "extract", "schema": SCHEMA, "strict": True}}}
    assert answer.data == {"제목": "값"} and answer.model == "gpt-6-luna"
    assert (answer.input_tokens, answer.cached_tokens, answer.output_tokens) == (1000, 200, 100)
    assert answer.usd == pytest.approx((800 * 0.10 + 200 * 0.01 + 100 * 0.50) / 1e6)


async def test_a_local_server_gets_its_own_parameters_costs_nothing_and_never_sees_the_openai_key(tmp_path):
    settings = configured(tmp_path, llm_base_url="http://127.0.0.1:11434/v1", llm_model="qwen3:8b", llm_api_key="",
                          llm_daily_usd=0)
    served = Server()
    answer = await ask(settings, served)
    request, = served.requests
    body = json.loads(request.content)
    assert "authorization" not in request.headers and KEY not in str(request.headers) + request.content.decode()
    assert (body["max_tokens"], body["temperature"]) == (500, 0)
    assert not {"store", "reasoning_effort", "max_completion_tokens"} & set(body)
    assert answer.usd == 0.0 and days(settings)[0]["usd"] == 0.0


@pytest.mark.parametrize("base", ["https://api.openai.com.evil.example/v1", "https://openai.example/api.openai.com",
                                  "https://eu.api.openai.com/v1"])
async def test_every_other_host_gets_only_the_other_key(tmp_path, base):
    served = Server()
    await ask(configured(tmp_path, llm_base_url=base, llm_price=(1.0, 1.0, 1.0)), served)
    assert served.requests[0].headers["authorization"] == f"Bearer {OTHER_KEY}"


async def test_a_redirect_is_not_followed(tmp_path):
    served = Server(httpx.Response(307, headers={"location": "https://evil.example/"}))
    assert (await problem(configured(tmp_path), served)).error_code == "model_unavailable"
    assert len(served.requests) == 1


async def test_proxies_from_the_environment_are_not_used(tmp_path, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    provider = ModelProvider(configured(tmp_path))
    client = await provider._open()
    assert client.trust_env is False and not client._mounts
    await provider.aclose()


async def test_off_sends_opens_and_writes_nothing(tmp_path):
    settings, served = configured(tmp_path, llm="off"), Server()
    assert (await problem(settings, served)).error_code == "model_off"
    state = ModelProvider(settings).state()
    assert not state["ready"] and "CRAWLER_LLM=on" in state["reason"] and state["spent_today_usd"] is None
    assert not served.requests and list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("changes, names", [
    ({"openai_api_key": ""}, "OPENAI_API_KEY"), ({"openai_api_key": "bad\nkey"}, "API 키"),
    ({"llm_model": "gpt-9"}, "CRAWLER_LLM_PRICE"),
    ({"llm_base_url": "https://models.example/v1", "llm_model": "custom"}, "CRAWLER_LLM_PRICE"),
    ({"llm_model": "gpt-6.2-sol", "llm_effort": "none"}, "CRAWLER_LLM_EFFORT"),
])
async def test_what_is_missing_is_said_before_anything_is_sent(tmp_path, changes, names):
    settings, served = configured(tmp_path, **changes), Server()
    refused = await problem(settings, served)
    assert refused.error_code == "model_unavailable" and names in str(refused) and "bad" not in str(refused)
    assert ModelProvider(settings).state()["reason"] == str(refused)
    assert not served.requests and not settings.model_usage_path.exists()


async def test_half_a_surrogate_pair_in_a_page_can_be_sent(tmp_path):
    served = Server()
    await ask(configured(tmp_path), served, data="앞\ud83d뒤")
    assert json.loads(served.requests[0].content)["messages"][1]["content"] == "앞?뒤"


# ---- Answers ----

@pytest.mark.parametrize("content", ['```json\n{"a": "```"}\n```', 'Here it is:\n```\n{"a": "```"}\n```\n', ' {"a": "```"}\n'])
async def test_json_in_fences_is_taken_out(tmp_path, content):
    assert (await ask(configured(tmp_path), Server(completion(content)))).data == {"a": "```"}


@pytest.mark.parametrize("answer, code", [
    (completion('{"a": 1', finish="length"), "model_cut_off"),
    (completion('{"a": 1}', finish="length"), "model_cut_off"),
    (completion(None, refusal="I cannot"), "model_refused"),
    (completion("", finish="content_filter"), "model_refused"),
    (completion("그냥 글"), "model_invalid"), (completion(""), "model_invalid"), (completion(None), "model_invalid"),
    (completion('{"v":1,"v":2}'), "model_invalid"), (completion('{"v":1e9999}'), "model_invalid"),
    (completion('{"a": NaN}'), "model_invalid"), (completion('{"a": "\\ud83d"}'), "model_invalid"),
    (completion("[" * 100_000), "model_invalid"), (completion("```" * 50_000), "model_invalid"),
    ({"choices": []}, "model_invalid"), ({"choices": [None]}, "model_invalid"), ({}, "model_invalid"),
    (httpx.Response(200, content=b"<html>"), "model_invalid"), (httpx.Response(200, json=[1]), "model_invalid"),
    (httpx.Response(200, headers={"content-encoding": "gzip"}, stream=httpx.ByteStream(b"x")), "model_invalid"),
])
async def test_an_answer_that_cannot_be_used_says_why(tmp_path, answer, code):
    assert (await problem(configured(tmp_path), Server(answer))).error_code == code


async def test_the_size_of_an_answer_is_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(model_provider, "MAX_ANSWER_BYTES", 1000)
    read = 0

    async def endless():
        nonlocal read
        while True:
            read += 100
            yield b"x" * 100

    settings = configured(tmp_path)
    assert (await problem(settings, Server(httpx.Response(200, content=endless())))).error_code == "model_invalid"
    assert read <= 1200
    assert days(settings)[0]["usd"] > 0       # it was answered, so it may be charged


async def test_too_long_a_question_is_not_sent(tmp_path, monkeypatch):
    monkeypatch.setattr(model_provider, "MAX_REQUEST_BYTES", 1000)
    served = Server()
    assert (await problem(configured(tmp_path), served, data="가" * 400)).error_code == "model_unavailable"
    assert not served.requests


# ---- Trouble at the server ----

async def test_a_busy_server_is_asked_again_after_the_time_it_names(tmp_path, no_wait):
    served = Server(httpx.Response(429, headers={"retry-after": "7"}), httpx.Response(503), completion())
    settings = configured(tmp_path)
    assert (await ask(settings, served)).data == {"제목": "값"}
    assert no_wait == [7.0, 3.0]
    day, = days(settings)
    assert (day["calls"], day["ok"], day["unfinished"]) == (1, 1, 0)


async def test_it_is_asked_at_most_three_times_and_an_error_costs_nothing(tmp_path, no_wait):
    served, settings = Server(httpx.Response(500, text="oops")), configured(tmp_path)
    assert (await problem(settings, served)).error_code == "model_unavailable"
    assert len(served.requests) == 3 and days(settings)[0]["usd"] == 0.0


async def test_a_wait_that_does_not_fit_is_not_begun(tmp_path):
    served, started = Server(httpx.Response(429, headers={"retry-after": "60"})), time.monotonic()
    await problem(configured(tmp_path), served, seconds=10)
    assert len(served.requests) == 1 and time.monotonic() - started < 5


@pytest.mark.parametrize("status, error, named", [
    (503, {"code": "server_error", "type": "insufficient_quota"}, "잔액"),
    (429, {"code": "insufficient_quota"}, "잔액"), (429, {"code": None, "type": "insufficient_quota"}, "잔액"),
    (400, {"code": "context_length_exceeded"}, "context_length_exceeded"), (401, {"code": "invalid_api_key"}, "API 키"),
    (404, {}, "CRAWLER_LLM_MODEL"),
])
async def test_what_will_not_get_better_is_not_tried_again(tmp_path, no_wait, status, error, named):
    served = Server(httpx.Response(status, json={"error": error}))
    assert named in str(await problem(configured(tmp_path), served))
    assert len(served.requests) == 1 and not no_wait


async def test_the_key_and_the_text_stay_out_of_errors_logs_and_the_ledger(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    key = "secretkeyletters"
    settings = configured(tmp_path, openai_api_key=key)
    for answer in (httpx.Response(401, json={"error": {"code": key, "message": f"Incorrect API key provided: {key}"}}),
                   httpx.ConnectError(f"no way {key}"), completion("비밀본문")):
        refused = await problem(settings, Server(answer), data="비밀본문")
        assert key not in str(refused) + repr(refused.__cause__) and "비밀" not in str(refused)
        assert refused.__cause__ is None
    provider = ModelProvider(settings)
    assert key not in repr(provider) + str(provider.state()) + caplog.text
    written = settings.model_usage_path.read_bytes()
    assert key.encode() not in written and "비밀본문".encode() not in written


async def test_a_slow_server_is_left_in_time_and_the_reservation_stays(tmp_path):
    async def slow(request):
        await asyncio.sleep(30)

    settings, started = configured(tmp_path), time.monotonic()
    assert (await problem(settings, slow, seconds=0.5)).error_code == "model_unavailable"
    assert time.monotonic() - started < 5
    day, = days(settings)
    assert day["unfinished"] == 1 and day["ok"] == 0
    assert day["usd"] > 0


async def test_a_cancelled_call_keeps_its_reservation(tmp_path):
    asked = asyncio.Event()

    async def slow(request):
        asked.set()
        await asyncio.sleep(30)

    settings = configured(tmp_path)
    call = asyncio.create_task(ask(settings, slow))
    await asyncio.wait_for(asked.wait(), 10)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    day, = days(settings)
    assert day["unfinished"] == 1 and day["usd"] > 0


async def test_a_server_that_is_not_there_costs_nothing(tmp_path):
    settings = configured(tmp_path)
    assert "연결할 수 없습니다" in str(await problem(settings, Server(httpx.ConnectError("refused"))))
    assert days(settings)[0]["usd"] == 0.0


async def test_nothing_is_asked_after_closing(tmp_path):
    served = Server()
    provider = ModelProvider(configured(tmp_path), transport=httpx.MockTransport(served))
    await provider.aclose()
    with pytest.raises(ModelProblem):
        await provider.ask(purpose="p", instructions="", data="", schema={}, max_output_tokens=1, seconds=5)
    assert not served.requests


# ---- Money ----

async def test_long_input_costs_more(tmp_path):
    answer = await ask(configured(tmp_path, llm_model="gpt-6.2-sol"), Server(completion(usage=(300_000, 100_000, 1000))))
    assert answer.usd == pytest.approx((2 * (200_000 * 2.0 + 100_000 * 0.10) + 1.5 * 1000 * 10.0) / 1e6)


@pytest.mark.parametrize("usage", [None, (-1, 0, 5), (True, 0, 5), (10**12, 0, 5), ("7", 0, 5)])
async def test_a_server_that_does_not_count_is_charged_the_most_it_can_have_cost(tmp_path, usage):
    settings = configured(tmp_path)
    answer = await ask(settings, Server(completion(usage=usage)), max_output_tokens=10_000)
    assert answer.usd >= 10_000 * 0.50 / 1e6 and answer.input_tokens == 0
    assert days(settings)[0]["usd"] == pytest.approx(answer.usd, abs=1e-6)


async def test_a_call_that_could_pass_the_limit_is_not_made(tmp_path):
    settings, served = configured(tmp_path, llm_daily_usd=0.01), Server()
    refused = await problem(settings, served, max_output_tokens=30_000)      # up to 0.015 dollars
    assert refused.error_code == "model_budget" and "CRAWLER_LLM_DAILY_USD" in str(refused)
    assert not served.requests and days(settings) == []
    assert ModelProvider(settings).state()["ready"]
    await ask(settings, served, max_output_tokens=10_000)                    # up to 0.005, in truth much less
    await ask(settings, served, max_output_tokens=10_000)
    assert ModelProvider(settings).state()["ready"]


async def test_calls_at_the_same_time_cannot_pass_the_limit_together(tmp_path):
    settings = configured(tmp_path, llm_daily_usd=0.02)
    release = asyncio.Event()

    async def slow(request):
        await release.wait()
        return httpx.Response(200, json=completion())

    calls = [asyncio.create_task(ask(settings, slow, max_output_tokens=10_000)) for _ in range(8)]
    pending = set(calls)
    try:
        async with asyncio.timeout(15):
            while len(pending) > 3:
                _, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
    finally:
        release.set()
    results = await asyncio.gather(*calls, return_exceptions=True)
    refused = [result for result in results if isinstance(result, ModelProblem)]
    assert len(refused) == 5 and {item.error_code for item in refused} == {"model_budget"}


def test_processes_share_one_limit(tmp_path):
    code = ("import sys; from pathlib import Path; from local_crawler.model_provider import ModelLedger\n"
            "ledger = ModelLedger(Path(sys.argv[1]))\n"
            "print(sum(ledger.reserve(purpose='p', model='m', host='h', usd=0.01, daily_limit=0.255) is not None"
            " for _ in range(20)))")
    path = tmp_path / "보관함 #1" / "model-usage.db"
    running = [subprocess.Popen([sys.executable, "-c", code, str(path)], stdout=subprocess.PIPE, text=True)
               for _ in range(3)]
    assert sum(int(process.communicate(timeout=60)[0]) for process in running) == 25
    assert ModelLedger(path).spent_today() == pytest.approx(0.25)


def test_first_reservation_retries_early_busy_only_within_deadline(tmp_path, monkeypatch):
    path = tmp_path / "첫 장부 #1.db"
    writer = sqlite3.connect(path)
    writer.execute("BEGIN IMMEDIATE")
    connect = sqlite3.connect
    attempts = []

    class Contender(sqlite3.Connection):
        def execute(self, sql, *args):
            try:
                return super().execute(sql, *args)
            except sqlite3.OperationalError as exc:
                attempts.append(exc.sqlite_errorcode)
                writer.rollback()
                raise

    def contend(*args, **kwargs):
        # Force SQLite to return BUSY before the caller's deadline.
        return connect(*args, **dict(kwargs, timeout=0, factory=Contender))

    monkeypatch.setattr(sqlite3, "connect", contend)
    ledger = ModelLedger(path)
    params = dict(purpose="p", model="m", host="h", usd=.01, daily_limit=.01)
    try:
        assert ledger.reserve(**params) == 1
        writer.execute("BEGIN IMMEDIATE")
        with pytest.raises((sqlite3.OperationalError, TimeoutError)):
            ledger.reserve(**params, expires=time.monotonic())
        assert len(attempts) <= 2 and attempts[0] == sqlite3.SQLITE_BUSY
    finally:
        writer.close()
    assert ledger.spent_today() == pytest.approx(.01)


async def test_yesterdays_calls_do_not_count_today(tmp_path, monkeypatch):
    settings = configured(tmp_path, llm_daily_usd=0.006)
    monkeypatch.setattr(ModelLedger, "_today", lambda self: "2026-12-24")
    await ask(settings, Server(completion(usage=None)), max_output_tokens=10_000)
    assert (await problem(settings, Server(), max_output_tokens=10_000)).error_code == "model_budget"
    monkeypatch.setattr(ModelLedger, "_today", lambda self: "2026-12-25")
    await ask(settings, Server(), max_output_tokens=10_000)
    assert [day["day"] for day in days(settings)] == ["2026-12-25", "2026-12-24"]


async def test_without_a_ledger_nothing_is_asked(tmp_path):
    settings, served = configured(tmp_path), Server()
    settings.model_usage_path.write_bytes(b"not a database" * 100)
    assert (await problem(settings, served)).error_code == "model_unavailable"
    state = ModelProvider(settings).state()
    assert not state["ready"] and "model-usage.db" in state["reason"] and not served.requests


# ---- Command line ----

def run_cli(monkeypatch, capsys, tmp_path, *arguments):
    monkeypatch.setattr("sys.argv", ["local-crawler", "--project-dir", str(tmp_path), *arguments])
    server.main()
    return json.loads(capsys.readouterr().out)


async def test_the_state_names_the_day_so_far(tmp_path):
    settings = configured(tmp_path, llm_daily_usd=0.01)
    before = ModelProvider(settings).state()
    assert before == {"ready": True, "reason": "", "model": "gpt-6-luna", "host": "api.openai.com", "local": False,
                      "spent_today_usd": 0.0, "daily_limit_usd": 0.01}
    assert not settings.model_usage_path.exists()
    ModelLedger(settings.model_usage_path).reserve(purpose="p", model="m", host="h", usd=0.01, daily_limit=1)
    after = ModelProvider(settings).state()
    assert not after["ready"] and after["spent_today_usd"] == 0.01 and "한도" in after["reason"]


def test_model_usage_and_doctor_show_the_ledger(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CRAWLER_DB_PATH", str(tmp_path / "archive.db"))
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    assert run_cli(monkeypatch, capsys, tmp_path, "model-usage")["days"] == []
    assert run_cli(monkeypatch, capsys, tmp_path, "doctor")["language_model"]["ready"] is False
    monkeypatch.setenv("CRAWLER_LLM", "on")
    asyncio.run(ask(Settings.from_env(), Server()))
    report = run_cli(monkeypatch, capsys, tmp_path, "model-usage", "--days", "3")
    day, = report["days"]
    assert (day["calls"], day["ok"], day["input_tokens"], day["output_tokens"], day["usd"]) == (
        1, 1, 1000, 100, pytest.approx(0.000132))
    doctor = run_cli(monkeypatch, capsys, tmp_path, "doctor")
    assert doctor["language_model"]["spent_today_usd"] == day["usd"] and KEY not in json.dumps(doctor)


async def test_reservation_covers_cached_input_even_when_it_costs_more(tmp_path):
    settings = configured(tmp_path, llm_base_url="https://models.example/v1", llm_model="custom",
                          llm_price=(0, 10, 0), llm_daily_usd=0.001)
    served = Server()
    assert (await problem(settings, served)).error_code == "model_budget"
    assert not served.requests


async def test_a_zero_limit_refuses_even_the_smallest_positive_price(tmp_path):
    settings = configured(tmp_path, llm_model="unknown", llm_price=(0, 0, 1e-9), llm_daily_usd=0)
    served = Server()
    assert (await problem(settings, served)).error_code == "model_budget"
    assert not served.requests


async def test_the_ledger_has_no_page_address_and_errors_never_echo_arbitrary_codes(tmp_path):
    settings = configured(tmp_path)
    url = "https://private.example/012"
    served = Server(httpx.Response(400, json={"error": {"code": "page_secret"}}))
    assert "page_secret" not in str(await problem(settings, served, purpose=url))
    assert b"private" not in settings.model_usage_path.read_bytes()


@pytest.mark.parametrize("seconds", [0, -1, float("inf"), float("nan")])
async def test_invalid_deadlines_cannot_send_a_request(tmp_path, seconds):
    served = Server()
    assert (await problem(configured(tmp_path), served, seconds=seconds)).error_code == "model_unavailable"
    assert not served.requests and not list(tmp_path.iterdir())


async def test_an_explicit_custom_price_and_cache_discount_are_applied(tmp_path):
    settings = configured(tmp_path, llm_base_url="https://models.example/v1", llm_model="m",
                          llm_price=(0.5, 0.05, 2))
    answer = await ask(settings, Server())
    assert answer.usd == pytest.approx((800 * 0.5 + 200 * 0.05 + 100 * 2) / 1e6)
    assert answer.usd == days(settings)[0]["usd"]


def test_even_the_cli_does_not_open_the_ledger_when_off(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CRAWLER_DB_PATH", str(tmp_path / "archive.db"))
    (tmp_path / "model-usage.db").write_bytes(b"not a ledger")
    assert run_cli(monkeypatch, capsys, tmp_path, "model-usage")["days"] == []


def test_other_hosts_cannot_receive_the_openai_key_by_accident(tmp_path):
    with pytest.raises(ValueError, match="CRAWLER_LLM_API_KEY") as caught:
        configured(tmp_path, llm_base_url="http://localhost:1234/v1", llm_api_key=KEY)
    assert KEY not in str(caught.value)


async def test_other_hosts_can_serve_a_priced_model_without_the_openai_key(tmp_path):
    settings = configured(tmp_path, llm_base_url="https://models.example/v1", llm_api_key="")
    served = Server()
    answer = await ask(settings, served)
    assert "authorization" not in served.requests[0].headers
    assert answer.usd == pytest.approx(0.000132)


async def test_a_bad_cached_token_count_cannot_reduce_the_debit(tmp_path):
    settings = configured(tmp_path)
    answer = await ask(settings, Server(completion(usage=(50, 100, 10))))
    assert answer.input_tokens == 0 and answer.usd >= 500 * 0.50 / 1e6
