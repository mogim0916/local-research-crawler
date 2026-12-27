"""Through authenticated HTTP, safe page reads and a real loopback model server."""
import asyncio
import json
from pathlib import Path
import subprocess
import sys
from contextlib import asynccontextmanager

import httpx
import pytest

from extraction_server import JSON, QUESTION, QUOTES, URL, agent_fixture, html, model_server, synthetic_service
from local_crawler.crawl_manager import create_manager
from local_crawler.server import create_http_app


@asynccontextmanager
async def application(folder, model, *, enabled=True):
    service = synthetic_service(folder, model, enabled=enabled)
    settings = service.settings
    manager = create_manager(settings, service)
    model.manager, model.service = manager, service
    app = create_http_app(settings, service, manager=manager)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1",
                                     headers={"Authorization": "Bearer " + settings.bearer_token}) as client:
            yield client
    finally:
        await manager.aclose()
        await service.aclose()


@pytest.fixture
def model():
    with model_server() as server:
        server.visits, server.pages = [], {}
        yield server


@pytest.fixture
async def client(tmp_path, model):
    async with application(tmp_path, model) as http:
        yield http


@pytest.mark.parametrize("route", ["/v2/agent", "/v2/extract"])
async def test_agent_fixture_uses_the_reader_and_loopback_model(client, model, route):
    agent_fixture(model.service, model)
    body = {"prompt": "도시 이름은?", "schema": JSON["schema"]}
    if route == "/v2/agent":
        body.update(urls=[URL], strictConstrainToURLs=True)
    else:
        body["showSources"] = True
    key = (await client.post(route, json=body)).json()["id"]
    row = await model.service.agent_runs.wait(key, 30)
    assert row.answer["claims"] and row.answer["data_sources"] == {"/name": [URL]}
    result = (await client.get(route + "/" + key)).json()
    assert result["status"] == "completed" and result["data"] == {"name": "서울"}
    assert {"research_note", "research_judge", "extract"} <= {kind for kind, *_ in model.requests}


async def scrape(client, *formats, **kwargs):
    return await client.post("/v2/scrape", json={"url": URL, "formats": formats, **kwargs})


async def test_formats_share_one_read_and_only_public_text(client, model, monkeypatch):
    from local_crawler import page_source
    parse, visits = page_source.parse_page, []

    def observe(*args, **kwargs):
        visits.append(1)
        return parse(*args, **kwargs)

    monkeypatch.setattr(page_source, "parse_page", observe)
    response = await scrape(client, "markdown", JSON, QUESTION, QUOTES, "summary")
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["json"] == {"name": "서울"} and data["summary"] == data["answer"] == "서울"
    assert "도시 서울" in data["highlights"] and "메뉴 전용" not in data["markdown"]
    assert data["metadata"]["evidence"][0]["path"] == "/name"
    assert model.visits == ["/start"] and len(model.requests) == 4 and len(visits) == 1
    for kind, sent, _ in model.requests:
        assert "Product.name = 서울" in sent and "도시 안내" in sent
        assert ("메뉴 전용" in sent) == (kind in {"extract", "answer"})
        assert not any(text in sent for text in ("숨긴내용", "보이지않음", "회원전용글"))


async def test_private_structured_data_never_reaches_a_model(client, model):
    private = ('<section data-private="true"><script type="application/ld+json">'
               '{"@type":"Product","sku":"비공개값"}</script>'
               '<meta property="og:description" content="비공개메타"></section>')
    model.pages["/start"] = html().replace("</main>", private + "</main>")
    response = await scrape(client, JSON)
    assert response.json()["data"]["json"] == {"name": "서울"}
    assert len(model.requests) == 1
    assert "비공개" not in response.text
    assert "비공개" not in model.requests[0][1]


async def test_crawl_extraction_distinguishes_pages_with_the_same_main_text(tmp_path, model):
    links = '<a href="/next">더 보기</a><a href="/copy">같은 페이지</a>'
    model.pages["/"] = html("서울", links)
    model.pages["/copy"] = model.pages["/"]
    model.pages["/next"] = html("서울", links).replace('"name":"서울"', '"name":"부산"')
    async with application(tmp_path, model, enabled=False) as client:
        response = await client.post("/v2/crawl", json={"url": "https://books.example/", "sitemap": "skip",
                                                        "scrapeOptions": {"formats": [JSON]}})
        job_id = response.json()["id"]
        assert (await model.manager.wait(job_id, 30)).status == "completed"
        docs = (await client.get("/v2/crawl/" + job_id)).json()["data"]
        assert sorted(d["json"]["name"] for d in docs) == ["부산", "서울"]
        assert sorted(model.visits) == ["/", "/copy", "/next"]
        assert not model.requests


async def test_explicit_selection_query_and_unsupported_claim(client, model):
    schema = {"type": "object", "properties": {"별명": {"type": "string"}}}
    response = await scrape(client, {"type": "query", "prompt": "도시", "mode": "directQuote"},
                            {"type": "json", "schema": schema}, onlyMainContent=True)
    data = response.json()["data"]
    assert "도시 서울" in data["answer"] and data["json"] == {"별명": None}
    assert data["metadata"]["missing"][0]["said"] == "근거없는말" and "별명" in data["warning"]
    assert all("메뉴 전용" not in sent for _, sent, _ in model.requests)
    response = await scrape(client, {"type": "query", "mode": "freeform", "prompt": "도시"}, includeTags=["article"])
    assert response.json()["data"]["answer"] == "서울" and "메뉴 전용" not in model.requests[-1][1]


async def test_off_and_validation_before_fetch(tmp_path, model):
    async with application(tmp_path, model, enabled=False) as client:
        for fmt in ["summary", QUESTION, QUOTES, {"type": "json", "prompt": "name"}]:
            response = await scrape(client, fmt)
            assert response.status_code == 400 and response.json()["code"] == "MODEL_OFF"
            assert "CRAWLER_LLM=on" in response.text
        bad = {"type": "object", "properties": {"지역": {"type": "bad"}}}
        response = await scrape(client, {"type": "json", "schema": bad})
        assert response.status_code == 400 and "#/properties/지역" in response.text
        for fmt in [{"type": "question", "question": "x" * 12001}, {"type": "query", "mode": []}]:
            assert (await scrape(client, fmt)).status_code == 400
        assert not model.visits
        response = await scrape(client, JSON)
        assert response.json()["data"]["json"] == {"name": "서울"}
        bad["properties"]["지역"]["type"] = "string"
        response = await scrape(client, {"type": "json", "schema": bad})
        assert response.status_code == 400 and response.json()["code"] == "MODEL_OFF"
        assert not model.requests


@pytest.mark.parametrize("mode,code", [("hang", "MODEL_TIMEOUT"), ("refuse", "MODEL_REFUSED"),
                                       ("fail", "MODEL_UNAVAILABLE")])
async def test_failure_keeps_requested_markdown(client, model, mode, code):
    assert (await scrape(client, "markdown")).status_code == 200
    assert not model.requests
    if mode == "hang":
        assert (await scrape(client, JSON)).status_code == 200
    model.mode = mode
    timeout = 1000 if mode == "hang" else 15000
    response = await scrape(client, JSON, timeout=timeout)
    assert response.json()["code"] == code, response.text
    if mode == "hang":
        assert len(model.requests) == 2
    response = await scrape(client, JSON, "markdown", timeout=timeout)
    data = response.json()["data"]
    assert "서울" in data["markdown"] and data["json"] is None and "json" in data["warning"]


async def test_loopback_limit(client, model):
    model.mode = "slow"
    responses = await asyncio.gather(*(scrape(client, QUESTION, url=URL + str(i)) for i in range(9)))
    assert all(r.json()["data"]["answer"] == "서울" for r in responses)
    assert 1 < model.peak <= 4 and len(model.requests) == 9


async def test_upload_and_search_use_the_same_formats(client, model):
    for filename, content, mime in [("page.html", html(), "text/html"), ("cities.txt", "도시 東京", "text/plain")]:
        response = await client.post("/v2/parse", files={"file": (filename, content.encode(), mime)},
                                     data={"options": json.dumps({"formats": [JSON]})})
        assert response.status_code == 200, response.text
        data = response.json()["data"]
        assert "markdown" not in data and data["json"]["name"] == ("서울" if filename.endswith(".html") else "東京")

    async def search(**kwargs):
        return {"status": "ok", "results": [{"url": URL}]}

    model.service.search_web = search
    response = await client.post("/v2/search", json={"query": "도시", "scrapeOptions": {"formats": [JSON]}})
    assert response.json()["data"]["web"][0]["json"]["name"] == "서울"


async def test_batch_and_crawl_keep_answers_and_failed_formats(client, model):
    for path, body in [("/v2/crawl", {"url": URL, "sitemap": "skip", "scrapeOptions": {"formats": [JSON]}}),
                       ("/v2/batch/scrape", {"urls": [URL], "formats": [JSON, "markdown"]})]:
        response = await client.post(path, json=body)
        assert response.status_code == 200, response.text
        job_id = response.json()["id"]
        record = await model.manager.wait(job_id, 30)
        assert record.status == "completed" and record.counts.completed == 1
        for _ in range(2):
            doc = (await client.get(path + "/" + job_id)).json()["data"][0]
            if model.mode == "fail":
                assert doc["json"] is None and "서울" in doc["markdown"] and "json" in doc["warning"]
            else:
                assert doc["json"]["name"] == "서울" and doc["metadata"]["evidence"]
        model.mode = "fail"
    assert len(model.requests) == 2


async def test_renewal_network_slots_and_cancel(client, model):
    model.manager._lease_seconds = 0.9
    model.manager._max_concurrency = 1
    model.pages["/start"] = html("잠시대기")
    model.pages["/other"] = html("北京")
    path = "/v2/batch/scrape"
    response = await client.post(path, json={"urls": [URL, "https://other.example/other"], "formats": [JSON]})
    job_id = response.json()["id"]
    async with asyncio.timeout(20):
        while (await model.manager.status(job_id)).counts.completed == 0:
            await asyncio.sleep(0.05)
    await asyncio.sleep(1)
    docs = (await client.get(path + "/" + job_id)).json()["data"]
    assert [d["json"]["name"] for d in docs] == ["北京"]
    assert (await client.delete(path + "/" + job_id)).status_code == 200
    assert (await model.manager.status(job_id)).status == "cancelled"
    assert len(model.requests) == 2


async def test_exhausted_budget_is_a_single_job_warning(client, model, monkeypatch):
    from local_crawler.model_provider import ModelProblem
    calls = []

    async def over(**kwargs):
        calls.append(kwargs["purpose"])
        raise ModelProblem("한도 초과", code="model_budget")

    monkeypatch.setattr(model.service.extraction_model, "ask", over)
    response = await scrape(client, JSON)
    assert response.json()["code"] == "MODEL_BUDGET"
    path = "/v2/batch/scrape"
    model.pages["/second"] = html("北京")
    response = await client.post(path, json={"urls": [URL, "https://books.example/second"], "formats": [JSON]})
    job_id = response.json()["id"]
    record = await model.manager.wait(job_id, 30)
    assert record.counts.completed == 2 and record.notes["model_budget"] == 1
    result = (await client.get(path + "/" + job_id)).json()
    assert "한도" in result["warning"] and all(d["json"] is None for d in result["data"])
    assert calls == ["extract", "extract"]


@pytest.mark.parametrize("path,options", [
    ("/v2/batch/scrape", {"formats": [JSON]}),
    ("/v2/extract", {"schema": JSON["schema"]}),
])
async def test_budget_stops_another_page_already_preparing_its_answer(client, model, monkeypatch, path, options):
    from local_crawler.extraction_formats import Format
    from local_crawler.model_provider import ModelProblem

    both = asyncio.Barrier(2)
    run = Format.run
    calls = []

    async def concurrent(fmt, provider, source, **kwargs):
        # Both pages passed their initial budget check. Neither has asked the provider yet.
        async with asyncio.timeout(10):
            await both.wait()
        return await run(fmt, provider, source, **kwargs)

    async def over(**kwargs):
        calls.append(kwargs["purpose"])
        raise ModelProblem("한도 초과", code="model_budget")

    monkeypatch.setattr(Format, "run", concurrent)
    monkeypatch.setattr(model.service.extraction_model, "ask", over)
    model.pages["/other"] = html("北京")
    response = await client.post(path, json={"urls": [URL, "https://other.example/other"], **options})
    assert response.status_code == 200
    record = await model.manager.wait(response.json()["id"], 30)
    assert record.counts.completed == 2 and record.notes["model_budget"] == 1
    assert calls == ["extract"]


async def _batch_child(folder, endpoint):
    from types import SimpleNamespace
    model = SimpleNamespace(url=endpoint, pages={}, visits=[], hold="/second")
    async with application(folder, model) as client:
        response = await client.post("/v2/batch/scrape", json={
            "urls": [URL, "https://books.example/second"], "formats": [JSON]})
        job_id = response.json()["id"]
        while not (await model.manager.status(job_id)).counts.completed:
            await asyncio.sleep(0.05)
        (folder / "ready").write_text(job_id, encoding="ascii")
        await asyncio.sleep(90)


async def test_kill_and_resume_committed_json_once(tmp_path, model):
    args = [sys.executable, "-c", "import sys,asyncio; from pathlib import Path; "
            "sys.path.insert(0, 'tests'); from test_extraction_http import _batch_child; "
            "asyncio.run(_batch_child(Path(sys.argv[1]), sys.argv[2]))", str(tmp_path), model.url]
    child = subprocess.Popen(args, cwd=Path(__file__).resolve().parents[1])
    try:
        async with asyncio.timeout(70):
            while not (tmp_path / "ready").is_file():
                assert child.poll() is None
                await asyncio.sleep(0.1)
    finally:
        child.kill()
        child.wait(timeout=10)
    job_id = (tmp_path / "ready").read_text(encoding="ascii")
    model.pages["/second"] = html("東京")
    async with application(tmp_path, model) as client:
        assert await model.manager.resume_interrupted(job_id) == 1
        assert (await model.manager.wait(job_id, 30)).status == "completed"
        data = (await client.get(f"/v2/batch/scrape/{job_id}")).json()["data"]
        assert [d["json"]["name"] for d in data] == ["서울", "東京"]
        assert model.visits == ["/second"] and len(model.requests) == 2


async def test_extract_validates_before_read_and_plans_once(client, model):
    path = "/v2/extract"
    for invalid in [{"urls": [], "prompt": ""}, {"urls": [URL] * 101}, {"agent": {}}, {"enableWebSearch": 1},
                    {"scrapeOptions": {"formats": []}}, {"schema": {"type": "bad"}}, {"urls": ["file:///a"]}]:
        response = await client.post(path, json={"urls": [URL], "prompt": "도시", **invalid})
        assert response.status_code == 400, response.text
    assert not model.visits and not model.requests
    model.pages["/a/"] = html("서울", '<a href="/a/b">아래</a><a href="/else">바깥</a>')
    model.pages["/a/b"] = html("北京")
    model.pages["/solo"] = html("東京", '<a href="/should-skip">끝</a>')
    response = await client.post(path, json={
        "urls": ["https://books.example/a/*", "file:///a", "https://other.example/solo"],
        "ignoreInvalidURLs": True, "systemPrompt": "한국어로", "prompt": "도시", "showSources": True})
    assert response.status_code == 200, response.text
    job_id = response.json()["id"]
    assert response.json()["invalidURLs"] == ["file:///a"]
    assert (await client.get(f"{path}/{job_id}")).json()["status"] in ("processing", "completed")
    record = await model.manager.wait(job_id, 45)
    data = (await client.get(f"{path}/{job_id}")).json()
    assert record.status == data["status"] == "completed", (data, model.visits, model.requests)
    assert sorted(model.visits) == ["/a/", "/a/b", "/solo"]
    assert data["data"] == {"name": "서울"} and data["sources"] == {"/name": ["https://books.example/a/"]}
    assert data["tokensUsed"] == 100 and data["creditsUsed"] == 0 and data["expiresAt"]
    assert sorted(r[0] for r in model.requests) == ["extract"] * 3 + ["schema"]
    assert all("한국어로" in r[2] for r in model.requests)


async def test_extract_reuses_saved_result_and_honors_selection(tmp_path, model):
    async with application(tmp_path, model) as client:
        response = await client.post("/v2/extract", json={"urls": [URL], "schema": JSON["schema"],
                                                         "scrapeOptions": {"onlyMainContent": True}})
        assert response.status_code == 200, response.text
        job_id = response.json()["id"]
        job = await model.manager.wait(job_id, 30)
        assert job.status == "completed", job
    async with application(tmp_path, model) as client:
        result = (await client.get("/v2/extract/" + job_id)).json()
        assert "sources" not in result and result["data"] == {"name": "서울"}
        assert len(model.requests) == 1 and "메뉴 전용" not in model.requests[0][1]
        assert (await client.get("/v2/batch/scrape/" + job_id)).status_code == 404


async def test_mcp_schema_reaches_the_reader_and_returns_checked_evidence(tmp_path, model):
    from fastmcp import Client

    from local_crawler.crawl_tools import CrawlTools
    from local_crawler.server import build_mcp_with_jobs

    service = synthetic_service(tmp_path, model)
    manager = create_manager(service.settings, service)
    async with Client(build_mcp_with_jobs(service, CrawlTools(manager))) as client:
        result = await client.call_tool("extract_data", {"urls": [URL], "schema": JSON["schema"]})
        assert result.data["status"] == "completed"
        assert result.data["data"] == {"name": "서울"}
        assert result.data["evidence"][0]["url"] == URL
        assert result.data["evidence"][0]["path"] == "/name"
        assert [entry[0] for entry in model.requests] == ["extract"]


async def test_model_shutdown_error_still_closes_the_other_clients(tmp_path, model, monkeypatch):
    from unittest.mock import AsyncMock

    service = synthetic_service(tmp_path, model)
    close = service.scholarly.aclose
    observed = AsyncMock(wraps=close)
    monkeypatch.setattr(service.scholarly, "aclose", observed)
    monkeypatch.setattr(service.extraction_model, "aclose", AsyncMock(side_effect=RuntimeError("close failed")))
    try:
        with pytest.raises(RuntimeError, match="close failed"):
            await service.aclose()
        observed.assert_awaited_once()
    finally:
        if not observed.await_count:
            await close()


async def test_tool_offline_partial_and_wait(tmp_path, model):
    from local_crawler.crawl_tools import CrawlTools

    async with application(tmp_path, model, enabled=False) as client:
        schema = {"type": "object", "properties": {"name": {"type": "string"}, "별명": {"type": "string"}}}
        response = await client.post("/api/extract-data", json={"urls": [URL], "schema": schema})
        result = response.json()
        assert response.status_code == 200 and result["data"] == {"name": "서울", "별명": None}, result
        assert result["usage"]["requests"] == 0 and result["missing"][0]["path"] == "/별명"
        assert result["evidence"][0]["url"] == URL and "CRAWLER_LLM=on" in response.text
        assert not model.requests

        tools = CrawlTools(model.manager)
        assert "error" in await tools.extract_data(urls=[URL] * 11, schema=schema)
        job = await tools.extract_data(urls=[URL], schema=schema, max_seconds=0)
        assert job["status"] == "scraping"
        await model.manager.wait(job["job_id"], 30)
        assert (await tools.crawl_status(job_id=job["job_id"]))["data"] == result["data"]

@pytest.mark.parametrize("stdin", [True, False])
def test_cli_extract_schema_and_prompt(tmp_path, model, monkeypatch, capsys, stdin):
    import io
    from local_crawler import server

    service = synthetic_service(tmp_path, model)
    monkeypatch.setattr(server.Settings, "from_env", lambda: service.settings)
    monkeypatch.setattr(server, "CrawlerService", lambda settings: service)
    contents = json.dumps(JSON["schema"])
    schema_file = tmp_path / "fields.json"
    schema_file.write_text(contents, encoding="utf8")
    monkeypatch.setattr(sys, "stdin", io.StringIO(contents))
    monkeypatch.setattr(sys, "argv", ["local-crawler", "extract", URL, "--schema",
                                      "-" if stdin else str(schema_file), "--prompt", "도시를 찾아 주세요"])
    server.main()
    result = json.loads(capsys.readouterr().out)
    assert result["data"]["name"] == "서울" and result["evidence"][0]["url"] == URL
    assert "도시를 찾아 주세요" in model.requests[0][2]


async def test_job_uses_parsed_selection_on_every_poll(client, model, monkeypatch):
    from local_crawler import page_source
    parse, visits = page_source.parse_page, []

    def observe(*args, **kwargs):
        visits.append(1)
        return parse(*args, **kwargs)

    monkeypatch.setattr(page_source, "parse_page", observe)
    path = "/v2/batch/scrape"
    request = {"urls": [URL], "formats": [JSON, "markdown"], "includeTags": ["article"]}
    job_id = (await client.post(path, json=request)).json()["id"]
    assert (await model.manager.wait(job_id, 30)).status == "completed"
    for _ in range(2):
        doc = (await client.get(path + "/" + job_id)).json()["data"][0]
        assert doc["json"]["name"] == "서울" and "메뉴 전용" not in doc["markdown"] and "서울" in doc["markdown"]
    assert len(visits) == len(model.requests) == 1
