"""Authenticated routes and the official tools against the investigation contract."""
import asyncio
from contextlib import aclosing
import json
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import uuid4

from fastmcp import Client
import httpx
import pytest

from extraction_server import SCHEMA, URL, synthetic_service
from local_crawler import migration, server
from local_crawler.agent_runs import EFFORTS
from local_crawler.config import Settings
from local_crawler.crawl_manager import create_manager
from local_crawler.desktop.logs import Redactor
from local_crawler.desktop.proxy import OperationProxy
from local_crawler.model_provider import ModelProblem

TOKEN = "temporary-test-bearer-" * 3
ROUTE = "/api/deep-research"
AGENT = "/v2/agent"
EXTRACT = "/v2/extract"
AUTH = {"Authorization": "Bearer " + TOKEN}
QUESTION = "도시 이름은?"
NEVER = "private-string"


def site(tmp_path, enabled=True):
    fake = SimpleNamespace(token=TOKEN, url="http://127.0.0.1:1/v1", calls=[], pages={}, visits=[],
                           started=asyncio.Event(), release=asyncio.Event(), cancelled=asyncio.Event())
    fake.service = synthetic_service(tmp_path, fake, enabled=enabled)

    async def investigate(*, query, progress, **options):
        if options.get("domains") == ["elsewhere.example"]:
            raise ValueError("허용한 도메인의 주소를 입력하세요.")
        fake.calls.append(options)
        progress({"step": "read", "pages": 2, "claims": 1, "seconds": 3})
        if query == "대기":
            fake.started.set()
            try:
                await fake.release.wait()
            except asyncio.CancelledError:
                fake.cancelled.set()
                raise
        if query == "오류":
            raise ValueError("도메인 이름을 확인하세요.")
        if query == "한도":
            raise ModelProblem("하루 한도를 넘었습니다.", code="model_budget")
        model = options["use_model"]
        claim = model and query != "없음"
        schema = options.get("schema")
        source = {"id": "S1", "url": URL, "title": "도시", "fetched_at": "2026-11-01", "published_at": None}
        passage = {"source_id": "S1", "quote": "서울", "char_range": [0, 2]}
        if hasattr(fake, "hint"):
            passage["read_archive_hint"] = fake.hint
            source["content_sha256"] = fake.hint["expected_content_sha256"]
        return {"status": "evidence" if not model else "insufficient" if not claim else "partial",
                "stop_reason": "page_limit", "answer": "서울 [S1]" if claim else "",
                "claims": [{"id": "C1", "text": "서울", "question": 1, "evidence": [passage]}] if claim else [],
                "sources": [source], "passages": [] if model else [passage], "questions": [], "conflicts": [],
                "gaps": ["시간 미확인"], "data": {"name": "서울" if claim else None} if schema else None,
                "data_sources": {"/name": [URL]} if schema else None, "warnings": ["공개 자료를 확인하세요."],
                "usage": {"searches": 1, "pages": 2, "model_requests": int(model), "usd": 0, "seconds": 3,
                          "input_tokens": 17, "output_tokens": 4, "model": "real-local" if model else None},
                "semantic_truth_verified": False}

    fake.service.deep_research = investigate
    return fake


@pytest.fixture
async def http(tmp_path):
    fake = site(tmp_path)
    service = fake.service
    async with aclosing(service), aclosing(create_manager(service.settings, service)) as manager:
        app = server.create_http_app(service.settings, service, manager=manager)
        transport = httpx.ASGITransport(app)
        async with aclosing(app.state.v2.webhook_dispatcher), aclosing(app.state.v2.webhook_hub):
            async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8765") as client:
                yield client, fake, transport


async def test_auth_disconnect_resume_and_cancel(http):
    client, fake, _ = http
    data = {"query": "대기", "only_urls": True, "urls": [URL], "wait_seconds": 0}
    assert (await client.post(ROUTE, json=data)).status_code == 401
    assert (await client.post(ROUTE, headers={**AUTH, "Origin": "https://other.example"}, json=data)).status_code == 403
    assert (await client.get(ROUTE, headers=AUTH)).status_code == 405
    response = await client.post(ROUTE, json=data, headers=AUTH)
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    first = response.json()
    assert first["status"] == "running" and "run_id" in first["next"]
    path = ROUTE + "/" + first["run_id"]
    await asyncio.wait_for(fake.started.wait(), 5)
    assert (await client.get(path, headers=AUTH)).json()["progress"]["pages"] == 2
    disconnected = asyncio.create_task(client.get(path + "?wait_seconds=50", headers=AUTH))
    await asyncio.sleep(0.05)
    disconnected.cancel()
    with pytest.raises(asyncio.CancelledError):
        await disconnected
    assert not fake.cancelled.is_set()
    fake.release.set()
    result = (await client.get(path + "?wait_seconds=5", headers=AUTH)).json()
    assert result["status"] == "evidence" and result["run_id"] == first["run_id"]
    assert not result["answer"] and result["passages"][0]["quote"] == "서울"
    assert not fake.calls[0]["use_model"] and fake.calls[0]["only_urls"]
    assert (await client.get(path + "?wait_seconds=56", headers=AUTH)).status_code == 400
    assert (await client.get(ROUTE + "/unknown", headers=AUTH)).status_code == 404
    again = (await client.post(ROUTE, json=data, headers=AUTH)).json()
    path = ROUTE + "/" + again["run_id"]
    assert (await client.delete(path, headers=AUTH)).json()["status"] == "cancelled"
    for query, message in (("오류", "도메인 이름을 확인하세요."), ("한도", "하루 한도를 넘었습니다.")):
        bad = await client.post(ROUTE, headers=AUTH, json={"query": query})
        assert bad.status_code == 400 and bad.json()["error"] == message


async def test_rest_rejects_untrusted_inputs_without_echo_or_attempt(http):
    client, fake, _ = http
    headers = {**AUTH, "Content-Type": "application/json"}
    for raw in ('{"query":"x","use_model":false,"use_model":true}', '{"query":"x","max_usd":NaN}'):
        assert (await client.post(ROUTE, headers=headers, content=raw)).status_code == 400
    for patch in (
        {"query": " "}, {"query": NEVER * 200}, {"urls": []}, {"urls": [URL] * 21}, {"only_urls": True},
        {"urls": ["https://" + NEVER + "@reports.example/"]}, {"urls": [URL + "?key=" + NEVER]},
        {"urls": ["file:///" + NEVER]}, {"urls": [URL], "domains": ["elsewhere.example"]},
        {"domains": ["test.example"] * 11}, {"language": "ko_kr"}, {"max_searches": 13},
        {"max_claims": 17}, {"max_pages": 0}, {"timeout_seconds": 601}, {"max_usd": True},
        {"max_usd": "1"}, {"use_model": "false"}, {"use_model": 1}, {"max_model_calls": 5},
        {"max_searches": False}, {"timeout_seconds": "90"}, {"login_profile": NEVER}, {"schema": SCHEMA},
        {"wait_seconds": 56}, {"wait_seconds": -1}, {"cancel": True}, {"max_usd": 6},
    ):
        r = await client.post(ROUTE, headers=headers, json={"query": NEVER} | patch)
        assert r.status_code in {400, 422} and NEVER not in r.text, patch
        assert "no-store" in r.headers["cache-control"] and "error" in r.json()
    assert not fake.calls and not fake.visits


async def test_credentials_rejected_before_dispatch_on_all_routes(http):
    client, fake, _ = http
    question = "비밀 키 " + "sk-" + "AbcD1234" * 4
    errors = []
    for route, field in ((ROUTE, "query"), (AGENT, "prompt"), (EXTRACT, "prompt")):
        reply = await client.post(route, headers=AUTH, json={field: question})
        assert reply.status_code == 400 and question not in reply.text
        errors.append(reply.json()["error"])
    assert len(set(errors)) == 1 and "인증값" in errors[0]
    assert not fake.calls and not fake.service.agent_runs.list()


async def test_mcp_strict_schema_disclosure_wait_and_cancel(tmp_path):
    fake = site(tmp_path)
    async with Client(server.build_mcp(fake.service)) as mcp:
        tools = {t.name: t for t in await mcp.list_tools()}
        assert set(tools) == set(migration.REQUIRED_TOOLS)
        tool = tools["deep_research"]
        fields = tool.inputSchema["properties"]
        assert fields["max_pages"]["maximum"] == 24 and fields["max_pages"]["default"] == 10
        assert fields["use_model"]["default"] is False and fields["max_usd"]["default"] == 0.10
        assert fields["wait_seconds"]["maximum"] == 55 and fields["wait_seconds"]["default"] == 45
        assert fields["urls"]["anyOf"][0]["maxItems"] == 20 and "schema" in fields
        assert fields["domains"]["anyOf"][0]["maxItems"] == 10
        instructions = (await mcp.initialize()).instructions
        for body in (instructions, tool.description, tools["search_web"].description, tools["research_web"].description):
            for detail in ("Naver", "Kakao", "Brave", "미확인"):
                assert detail in body
        for body in (instructions, tool.description):
            assert all(name in body for name in ("deep_research", "use_model", "max_usd", "보관"))
        for patch in [{"use_model": "1"}, {"max_pages": 1.5}, {"max_searches": 20}, {"unknown": 0}]:
            error = await mcp.call_tool(tool.name, {"query": QUESTION, **patch}, raise_on_error=False)
            assert error.is_error and not fake.calls
        result = (await mcp.call_tool(tool.name, {"query": QUESTION})).data
        assert result["status"] == "evidence" and not fake.calls[0]["use_model"]
        start = (await mcp.call_tool(tool.name, {"query": "대기", "wait_seconds": 0})).data
        poll = {"run_id": start["run_id"], "wait_seconds": 0}
        assert (await mcp.call_tool(tool.name, poll)).data["status"] == "running"
        assert (await mcp.call_tool(tool.name, poll | {"cancel": True})).data["status"] == "cancelled"
        schema = (await mcp.call_tool(tool.name, {"query": QUESTION, "schema": SCHEMA, "use_model": True})).data
        assert schema["data"]["name"] == "서울"
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        fake.service.agent_runs.get(start["run_id"])


async def test_desktop_proxy_to_registered_rest_and_replay(http):
    _, fake, transport = http
    service = fake.service
    await service.scrape_url(URL)
    saved = service.read_archive(URL)
    fake.hint = {"url": URL, "offset": 0, "max_chars": 100, "expected_content_sha256": saved["content_sha256"]}
    async with aclosing(OperationProxy(8765, TOKEN, Redactor([TOKEN]), transport=transport)) as proxy:
        start, status = await proxy.call("deep_research", {"query": QUESTION, "urls": [URL], "only_urls": True})
        assert status == 200 and start["status"] == "running"
        await service.agent_runs.wait(start["run_id"], 5)
        result, _ = await proxy.call("deep_research", {"run_id": start["run_id"]})
        saved, status = await proxy.call("read_archive", result["passages"][0]["read_archive_hint"])
        assert status == 200 and "서울" in saved["markdown"]


async def test_v2_agent_constraints_and_status(http):
    client, fake, _ = http
    client.headers.update(AUTH)
    for key, value in (("mode", "chat"), ("threadId", "x"), ("exchange", {}), ("location", {}),
                       ("threatProtection", {}), ("zeroDataRetention", True), ("webhook", URL),
                       ("strictConstrainToURLs", 1), ("effort", "extreme"), ("other", True)):
        response = await client.post(AGENT, json={"prompt": QUESTION, key: value})
        assert response.status_code == 400 and key in response.text
    for bad in ({"strictConstrainToURLs": True}, {"schema": {"type": "bad"}}, {"urls": [URL] * 21}):
        assert (await client.post(AGENT, json={"prompt": QUESTION, **bad})).status_code == 400
    for path in ("/1/trace", "/1/snapshots/1", "/threads/1"):
        assert (await client.get(AGENT + path)).status_code == 501
    assert not fake.calls
    for effort in EFFORTS:
        body = {"prompt": QUESTION, "mode": "extract", "model": "spark-2", "maxCredits": 1, "effort": effort,
                "urls": [URL], "strictConstrainToURLs": True, "auditMetadata": {"username": "local"}}
        start = (await client.post(AGENT, json=body)).json()
        assert start["status"] == "processing" and start["expiresAt"]
        await fake.service.agent_runs.wait(start["id"], 5)
        result = (await client.get(AGENT + "/" + start["id"])).json()
        assert result["status"] == "completed" and result["model"] == "real-local" and result["effort"] == effort
        assert "일부" in result["warning"] and "모델" in result["warning"]
        assert result["sources"] == result["data"]["sources"] and result["data"]["claims"]
        assert result["creditsUsed"] == 0 and result["stopReason"] == "page_limit"
        assert fake.calls[-1] == dict(urls=[URL], use_model=True, only_urls=True, schema=None, **EFFORTS[effort])
    for schema in (None, SCHEMA):
        key = (await client.post(AGENT, json={"prompt": "없음", "schema": schema})).json()["id"]
        await fake.service.agent_runs.wait(key, 5)
        fail = (await client.get(AGENT + "/" + key)).json()
        assert fail["status"] == "failed" and "시간 미확인" in fail["error"] and "data" not in fail
    assert (await client.get(AGENT + "/" + str(uuid4()))).status_code == 404
    assert (await client.get(AGENT + "/bad")).status_code == 400


async def test_v2_list_before_kinds_and_cancel(http):
    client, fake, _ = http
    client.headers.update(AUTH)
    ids = [(await client.post(AGENT, json={"prompt": "대기"})).json()["id"] for _ in range(21)]
    key = (await client.post(EXTRACT, json={"prompt": QUESTION})).json()["id"]
    assert (await client.delete(AGENT + "/" + key)).status_code == 404
    assert (await client.delete(ROUTE + "/" + ids[0])).status_code == 404
    first = (await client.get(AGENT)).json()
    assert [r["id"] for r in first["agents"]] == ids[:0:-1]
    assert urlsplit(first["next"]).netloc == "127.0.0.1:8765"
    last = (await client.get(first["next"])).json()
    assert [r["id"] for r in last["agents"]] == ids[:1] and "next" not in last
    assert (await client.get(AGENT + "?before=bad")).status_code == 400
    assert (await client.delete(AGENT + "/" + ids[0])).json() == {"success": True}
    result = (await client.get(AGENT + "/" + ids[0])).json()
    assert result["status"] == "failed" and "취소" in result["error"]


async def test_search_extraction_and_agent_schema(http):
    client, fake, _ = http
    client.headers.update(AUTH)
    for extra in [{"systemPrompt": "문장"}, {"scrapeOptions": {"onlyMainContent": False}},
                  {"allowExternalLinks": True}, {"urls": [URL + "/*"]}, {"urls": [URL + "#token=value"]}]:
        response = await client.post(EXTRACT, json={"prompt": QUESTION, "enableWebSearch": True, **extra})
        assert response.status_code == 400 and "value" not in response.text
    for route, body in ((EXTRACT, {}), (EXTRACT, {"urls": [], "showSources": True, "schema": SCHEMA}),
                        (EXTRACT, {"urls": [URL], "enableWebSearch": True, "schema": SCHEMA}),
                        (AGENT, {"schema": SCHEMA})):
        key = (await client.post(route, json={"prompt": QUESTION, **body})).json()["id"]
        await fake.service.agent_runs.wait(key, 5)
        result = (await client.get(route + "/" + key)).json()
        assert result["status"] == "completed" and result["creditsUsed"] == 0
        assert fake.calls[-1]["urls"] == (body.get("urls") or None) and not fake.calls[-1]["only_urls"]
        if "schema" in body:
            assert result["data"] == {"name": "서울"}
        else:
            assert result["data"]["answer"] == "서울 [S1]"
        if route == EXTRACT:
            assert result["tokensUsed"] == 21
            assert result.get("sources") == ({"/name": [URL]} if body.get("showSources") else None)
        else:
            assert result["sources"][0]["url"] == URL and result["warning"]


async def test_model_off_before_work(tmp_path):
    service = site(tmp_path, enabled=False).service
    async with aclosing(service), aclosing(create_manager(service.settings, service)) as manager:
        app = server.create_http_app(service.settings, service, manager=manager)
        async with aclosing(app.state.v2.webhook_dispatcher), aclosing(app.state.v2.webhook_hub):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://localhost") as client:
                for path in (AGENT, EXTRACT):
                    r = await client.post(path, headers=AUTH, json={"prompt": QUESTION, "schema": SCHEMA})
                    assert r.status_code == 400 and r.json()["code"] == "MODEL_OFF"
        assert not service.agent_runs.list()


def cli(monkeypatch, root, *argv):
    monkeypatch.chdir(root)
    monkeypatch.setattr(Settings, "from_env", lambda: Settings(db_path=root / "protected" / "test.db",
                        bearer_token=TOKEN, browser_mode="off", ddgs_search="off", decisions_api="off"))
    monkeypatch.setattr(sys, "argv", ["local-crawler", *argv])
    server.main()


@pytest.mark.parametrize("as_json", [False, True])
def test_cli_deep_checks_scope_and_limits(monkeypatch, tmp_path, capsys, as_json):
    fake = site(tmp_path)
    monkeypatch.setattr(server, "CrawlerService", lambda settings: fake.service)
    cli(monkeypatch, tmp_path, "deep-research", QUESTION, "--urls", URL, "--only-urls", "--domains", "books.example",
        "--language", "ko", "--max-searches", "0", "--max-pages", "2", "--timeout-seconds", "15",
        "--max-usd", "0", *(["--json"] if as_json else []))
    out = capsys.readouterr()
    assert "2쪽" in out.err and fake.calls[0]["only_urls"] and not fake.calls[0]["use_model"]
    if as_json:
        assert json.loads(out.out)["status"] == "evidence"
    else:
        assert "[S1] 서울" in out.out and URL in out.out


def test_cli_interrupt_closes_service_and_stops_work(monkeypatch, tmp_path, capsys):
    fake = site(tmp_path)
    monkeypatch.setattr(server, "CrawlerService", lambda settings: fake.service)

    async def interrupt(*args):
        await asyncio.wait_for(fake.started.wait(), 5)
        raise KeyboardInterrupt

    monkeypatch.setattr(fake.service.agent_runs, "wait", interrupt)
    with pytest.raises(SystemExit) as exc:
        cli(monkeypatch, tmp_path, "deep-research", "대기")
    assert exc.value.code == 130 and fake.cancelled.is_set()
    assert "취소" in capsys.readouterr().err



@pytest.mark.parametrize("flags", [("--use-m",), ("--max-pages", NEVER), ("--private", NEVER)])
def test_cli_rejects_abbreviations_and_redacts_errors(monkeypatch, tmp_path, capsys, flags):
    monkeypatch.setattr(server, "CrawlerService", lambda *_: pytest.fail("must not start"))
    with pytest.raises(SystemExit) as exc:
        cli(monkeypatch, tmp_path, "deep-research", QUESTION, *flags)
    assert exc.value.code == 2
    output = capsys.readouterr()
    assert NEVER not in output.err and "입력" in output.err


def test_migration_probes_real_registration_without_user_storage(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(migration, "_found", lambda name: True)
    for lost in (False, True):
        if lost:
            monkeypatch.setattr(server, "TOOL_NAMES", tuple(n for n in server.TOOL_NAMES if n != "deep_research"))
        with pytest.raises(SystemExit) as exc:
            cli(monkeypatch, tmp_path, "migration-check")
        assert exc.value.code == int(lost)
        out = capsys.readouterr()
        report = json.loads(out.out)
        assert TOKEN not in out.out and str(tmp_path) not in out.out
        assert report["ok"] is (not lost)
        assert report["mcp"] == {"required": 35, "registered": 35 - int(lost),
                                 "missing": ["deep_research"] if lost else []}
        assert report["v2"] == {"required": 41, "registered": 41, "missing": []}
        assert list(Path.cwd().iterdir()) == []


def test_ledger_never_constructs_a_service(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(server, "CrawlerService", lambda *_: pytest.fail("must not start"))
    for args in (("record", "--category", "research", "--tool", "deep_research", "--outcome", "other",
                  "--reason", "quality"), ("summary", "--days", "30")):
        with pytest.raises(SystemExit) as exc:
            cli(monkeypatch, tmp_path, "usage-ledger", *args)
        assert exc.value.code == 0
        result = json.loads(capsys.readouterr().out)
        assert result["ok"]
    assert result["fallback_reasons"] == {"quality": 1}


async def test_robots_warning_is_visible_in_desktop_diagnostics(tmp_path):
    from test_deep_research import A, BOTH, Web, html

    fake = Web(tmp_path)
    fake.pages[A] = html(BOTH)
    fake.robots = "User-agent: *\nDisallow: /first"
    try:
        result = await fake.run(urls=[A])
        assert any("가" <= w[0] <= "힣" and "robots" in w for w in result["warnings"])
    finally:
        await fake.service.aclose()


async def test_only_static_keyed_notice_crosses_the_discovery_boundary(tmp_path):
    from local_crawler.search_providers import SEARCH_NOTICE
    from test_deep_research import A, BOTH, NEVER, QUESTION, Web, html

    fake = Web(tmp_path, brave_search_api_key="test-only-value")
    fake.pages[A] = html(BOTH)

    async def discover(*args, **options):
        return {"provider_chain": ["brave"], "warnings": [NEVER], "results": [{"url": A, "snippet": NEVER}]}

    fake.service.discovery.search = discover
    try:
        result = await fake.service.deep_research(QUESTION)
        assert result["warnings"].count(SEARCH_NOTICE) == 1 and NEVER not in str(result)
        assert result["usage"]["usd"] == 0
        direct = await fake.service.deep_research(QUESTION, urls=[A], max_searches=0)
        assert SEARCH_NOTICE not in direct["warnings"]
    finally:
        await fake.service.aclose()
