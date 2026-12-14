"""Transport boundaries and actual MCP protocol round trips, without web access."""

from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from fastmcp import Client

from local_crawler.config import Settings
from local_crawler.server import TOOL_NAMES, build_mcp, create_http_app
from local_crawler.service import CrawlerService

TOKEN = "test-only-token-with-more-than-32-characters"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
ARTICLE_URL = "https://research.example/article"
ARTICLE = b"""<!doctype html><html><head><title>Science research report</title></head>
<body><article><h1>Science research report</h1>
<p>Researchers measured how particles move through a carefully controlled chamber.
The experiment collected observations over several weeks and recorded each measurement.</p>
<p>The scientific team compared the new observations with earlier results from another laboratory.
They found a repeatable pattern across several independent experiments.</p>
<p>The report explains the equipment, experimental limitations and next steps for future research.
These details help readers understand what the study can and cannot show.</p>
</article></body></html>"""


class ArticleFetcher:
    def __init__(self):
        self.calls = []
        self.closed = False

    async def fetch(self, url, **kwargs):
        self.calls.append(url)
        return SimpleNamespace(url=url, content=ARTICLE, content_type="text/html", status_code=200)

    async def aclose(self):
        self.closed = True


@pytest.fixture
def service(tmp_path):
    settings = Settings(
        db_path=tmp_path / "archive.db",
        document_root=tmp_path / "inbox",
        bearer_token=TOKEN,
    )
    settings.document_root.mkdir()
    return CrawlerService(settings, fetcher=ArticleFetcher())


@pytest.mark.asyncio
async def test_mcp_lists_tools_and_calls_service_and_archive(service):
    async with Client(build_mcp(service)) as client:
        available = await client.list_tools()
        assert {tool.name for tool in available} == set(TOOL_NAMES)
        assert len(available) == 23
        empty = await client.call_tool("search_archive", {"query": "science"})
        assert empty.data == []
        scraped = await client.call_tool("scrape_url", {"url": ARTICLE_URL, "mode": "static"})
        assert scraped.data["url"] == ARTICLE_URL
        assert "Researchers measured" in scraped.data["markdown"]
        assert scraped.data["cached"] is False
        saved = await client.call_tool("search_archive", {"query": "science"})
        assert saved.structured_content["result"][0]["url"] == ARTICLE_URL
        again = await client.call_tool("scrape_url", {"url": ARTICLE_URL, "mode": "static"})
        assert again.data["cached"] is True
        assert service.fetcher.calls == [ARTICLE_URL]
    assert service.fetcher.closed


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/health"),
        ("GET", "/docs"),
        ("GET", "/openapi.json"),
        ("GET", "/mcp/"),
        ("POST", "/mcp/"),
        ("POST", "/api/scrape"),
        ("POST", "/api/crawl"),
        ("POST", "/api/news"),
        ("POST", "/api/news/monitor"),
        ("POST", "/api/news/outlets"),
        ("POST", "/api/papers"),
        ("POST", "/api/literature/search"),
        ("POST", "/api/literature/resolve"),
        ("POST", "/api/literature/read"),
        ("POST", "/api/web/search"),
        ("POST", "/api/web/research"),
        ("POST", "/api/filings/search"),
        ("POST", "/api/public-documents/search"),
        ("POST", "/api/primary-sources/search"),
        ("POST", "/api/document"),
        ("POST", "/api/archive/search"),
        ("POST", "/api/archive/read"),
        ("POST", "/api/docs/map"),
        ("POST", "/api/docs/query"),
        ("POST", "/api/citations/export"),
        ("POST", "/api/citations/explore"),
    ],
)
def test_every_http_surface_requires_correct_bearer(service, method, path):
    with TestClient(
        create_http_app(service.settings, service), base_url="http://localhost"
    ) as client:
        for headers in ({}, {"Authorization": "Bearer incorrect"}):
            response = client.request(method, path, headers=headers)
            assert response.status_code == 401
            assert response.headers["www-authenticate"] == "Bearer"
    assert service.fetcher.calls == []


@pytest.mark.parametrize("token", ["", "short", "x" * 31, "change-me" + "x" * 40])
def test_http_refuses_missing_or_weak_token(service, token):
    with pytest.raises(ValueError, match="MCP_BEARER_TOKEN"):
        create_http_app(replace(service.settings, bearer_token=token), service)


def test_health_reports_the_configured_browser_setting(service):
    for enabled in (False, True):
        with TestClient(create_http_app(replace(service.settings, browser=enabled), service),
                        base_url="http://localhost") as client:
            assert client.get("/health", headers=AUTH).json()["dynamic_browser"] is enabled


def test_mcp_instructions_describe_optional_rendering_news_and_compact_results(service):
    text = build_mcp(service).instructions
    assert "optional and off by default" in text and "CRAWLER_BROWSER" in text
    assert "monitor_news" in text
    assert 'detail="full"' in text and "KCI" in text
    assert "HAL is available only when explicitly selected" in text
    assert "partial coverage never" in text and "source hash" in text
    assert "dynamic JS pages are not supported" not in text


def test_literature_tool_descriptions_state_sources_statuses_and_limits(service):
    assert 'read_paper reports "read" only with body evidence' in build_mcp(service).instructions
    search = type(service).search_literature.__doc__
    for name in ("arxiv", "pubmed", "europepmc", "crossref", "openalex", "semanticscholar", "eric", "kci", "hal"):
        assert name in search
    assert "relevance-ranked" in search and 'detail="full"' in search and "per source" in search
    read = type(service).read_paper.__doc__
    for text in ("needs_review", "unavailable", '"read" only with body evidence', "tiers",
                 "robots.txt", "paywalls", "challenges"):
        assert text in read


async def test_mcp_advertises_korean_literature_search_guidance(service):
    async with Client(build_mcp(service)) as client:
        initialized = await client.initialize()
        tools = await client.list_tools()
        search = next(tool for tool in tools if tool.name == "search_literature")

    for value, lead in ((initialized.instructions, "For Korean scholarly topics, run two separate"),
                        (search.description, "For Korean topics, run two separate")):
        assert value is not None
        text = " ".join(value.split())
        assert lead in text
        assert "one with Korean search terms and one with their English translation." in text
        assert "Synthesize both result sets." in text
        assert "Without a KCI API key, coverage of Korean journals is limited." in text
        assert "Check KCI's status in the top-level sources field." in text


def test_rest_reads_scrapes_and_returns_archive(service):
    with TestClient(
        create_http_app(service.settings, service), base_url="http://localhost"
    ) as client:
        assert client.get("/health", headers=AUTH).json()["status"] == "ok"
        response = client.post("/api/scrape", headers=AUTH, json={"url": ARTICLE_URL})
        assert response.status_code == 200
        assert response.json()["url"] == ARTICLE_URL
        found = client.post("/api/archive/search", headers=AUTH, json={"query": "science"})
        assert found.status_code == 200
        assert found.json()[0]["url"] == ARTICLE_URL
        read = client.post("/api/archive/read", headers=AUTH, json={"url": ARTICLE_URL})
        assert "Researchers measured" in read.json()["markdown"]
        spec = client.get("/openapi.json", headers=AUTH).json()
        assert spec["paths"]["/api/scrape"]["post"]["operationId"] == "scrape_url"
        assert spec["paths"]["/api/scrape"]["post"]["security"]


def test_http_rejects_local_file_paths_even_for_injected_service(service):
    assert service.allow_local_files is True
    with TestClient(
        create_http_app(service.settings, service), base_url="http://localhost"
    ) as client:
        assert service.allow_local_files is False
        for path in [
            "private.pdf",
            str(service.settings.document_root / "private.pdf"),
            "file:///private.pdf",
        ]:
            response = client.post("/api/document", headers=AUTH, json={"url_or_path": path})
            assert response.status_code == 400
            assert "error" in response.json()
    assert service.fetcher.calls == []


def test_http_rejects_extra_fields_oversize_body_and_browser_origin(service):
    with TestClient(
        create_http_app(service.settings, service), base_url="http://localhost"
    ) as client:
        extra = client.post(
            "/api/scrape", headers=AUTH, json={"url": ARTICLE_URL, "unexpected": True}
        )
        assert extra.status_code == 422
        oversized = client.post("/api/scrape", headers=AUTH, content=b"x" * 65537)
        assert oversized.status_code == 413
        origin = client.post(
            "/api/scrape",
            headers=AUTH | {"Origin": "https://untrusted.example"},
            json={"url": ARTICLE_URL},
        )
        assert origin.status_code == 403
        invalid_limit = client.post(
            "/api/news", headers=AUTH, json={"query": "science", "limit": 100}
        )
        assert invalid_limit.status_code == 422
    assert service.fetcher.calls == []


def _rpc(client: TestClient, request: dict) -> dict:
    response = client.post(
        "/mcp/",
        headers=AUTH | {"Accept": "application/json, text/event-stream"},
        json=request,
    )
    assert response.status_code == 200, response.text
    if "application/json" in response.headers.get("content-type", ""):
        return response.json()
    return json.loads(
        next(line[6:] for line in response.text.splitlines() if line.startswith("data: "))
    )


def test_http_mcp_initializes_lists_calls_and_enforces_file_boundary(service):
    with TestClient(
        create_http_app(service.settings, service), base_url="http://localhost"
    ) as client:
        initialized = _rpc(
            client,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "transport-test", "version": "1.0"},
                },
            },
        )
        assert initialized["result"]["serverInfo"]["name"] == "local-research-crawler"
        listed = _rpc(client, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        assert {t["name"] for t in listed["result"]["tools"]} == set(TOOL_NAMES)
        scraped = _rpc(
            client,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "scrape_url", "arguments": {"url": ARTICLE_URL}},
            },
        )
        assert scraped["result"].get("isError") is not True
        assert scraped["result"]["structuredContent"]["url"] == ARTICLE_URL
        denied = _rpc(
            client,
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "parse_document", "arguments": {"url_or_path": "private.pdf"}},
            },
        )
        assert denied["result"]["isError"] is True
    assert service.fetcher.closed


@pytest.mark.asyncio
async def test_mcp_tool_metadata_says_what_each_tool_changes_and_when_to_use_it(service):
    archive_writers = {"research_web", "scrape_url", "query_docs", "crawl_docs", "parse_document",
                       "discover_resources", "search_news", "monitor_news", "read_paper"}
    local_only = {"search_archive", "read_archive", "list_sources", "list_news_outlets"}
    async with Client(build_mcp(service)) as client:
        tools = await client.list_tools()
    by_name = {tool.name: tool for tool in tools}
    assert [tool.name for tool in tools[:3]] == ["research_web", "scrape_url", "search_web"]
    for tool in tools:
        hints = tool.annotations
        assert tool.title and hints.title == tool.title
        if tool.name in archive_writers:
            # Additive local archive writes: never declared read-only, never destructive.
            assert (hints.readOnlyHint, hints.destructiveHint) == (False, False), tool.name
        else:
            assert hints.readOnlyHint is True, tool.name
        assert hints.openWorldHint is (tool.name not in local_only), tool.name
        always = (tool.meta or {}).get("anthropic/alwaysLoad")
        assert always is (True if tool.name in {"research_web", "scrape_url", "search_web"} else None), tool.name
    for name in ("research_web", "scrape_url", "search_web", "map_docs", "query_docs", "crawl_docs",
                 "parse_document", "search_news"):
        assert by_name[name].description.startswith("Use this"), name
    for name, params in {"scrape_url": ["url", "mode", "ttl_hours", "pages"],
                         "search_web": ["query", "limit", "domains", "category"],
                         "map_docs": ["site", "root_url", "filter", "limit", "offset", "ttl_hours"],
                         "crawl_docs": ["start_url", "url_prefix", "max_pages", "max_depth"],
                         "research_web": ["query", "urls", "root_url", "domains", "max_pages", "language"],
                         "query_docs": ["query", "root_url", "urls", "max_pages"]}.items():
        properties = by_name[name].inputSchema["properties"]
        assert all(properties[param].get("description") for param in params), name
