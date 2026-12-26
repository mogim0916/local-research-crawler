"""Public-web research transport contracts, with synthetic sources and no external access."""

from functools import wraps
from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
from typing import get_args, get_type_hints

from fastapi.testclient import TestClient
from fastmcp import Client
import httpx
import pytest

from local_crawler import server
from local_crawler.config import Settings
from local_crawler.desktop.logs import Redactor
from local_crawler.desktop.proxy import OperationProxy, _OPERATIONS
from local_crawler.desktop.verified_transport import ProxyError
from local_crawler.service import CrawlerService, QueryEntityType, ResearchWebSource

TOKEN = "public-web-synthetic-interface-token-at-least-32"
AUTH = {"Authorization": "Bearer " + TOKEN}
URL = "https://culture.example/article"
LEGACY_TOOLS = {
    "scrape_url", "crawl_docs", "search_news", "search_papers", "search_literature", "resolve_paper",
    "read_paper", "search_web", "search_filings", "search_public_documents", "search_primary_sources",
    "parse_document", "search_archive", "read_archive", "list_sources", "discover_resources",
    "monitor_news", "list_news_outlets", "map_docs", "query_docs", "export_citations", "explore_citations",
}
FULL_ARGS = {
    "query": "엘든 링의 신화와 역사", "urls": [URL], "root_url": "https://culture.example/", "site": None,
    "category": "all", "domains": ["culture.example"], "sources": ["web"], "max_pages": 2,
    "max_sections": 4, "max_chars_per_section": 1500, "save_to_archive": False,
    "include_candidates": False, "ttl_hours": 0, "language": "ko",
    "context": "게임의 세계관과 신화", "must_include": ["엘든 링"], "exclude_terms": ["운동 기구"],
    "entity_type": "game",
}


class NoNetwork:
    async def fetch(self, *_args, **_kwargs):
        raise AssertionError("An interface-only test must not access external sources")

    async def aclose(self):
        pass


@pytest.fixture
def settings(tmp_path):
    return Settings(db_path=tmp_path / "archive.db", document_root=tmp_path / "inbox", bearer_token=TOKEN)


def capture_research(service, monkeypatch):
    """Isolate transport forwarding; real reader behavior has separate vertical tests."""
    calls = []
    original = service.research_web

    @wraps(original)
    async def research(**kwargs):
        calls.append(kwargs)
        return {"status": "no_relevant_sections", "query": kwargs["query"], "pages": [], "sections": [],
                "failed_urls": [], "candidates": [], "content_trust": "untrusted_source_data"}

    monkeypatch.setattr(service, "research_web", research)
    return calls


INTENT_ARGS = {"context": "게임의 세계관과 신화", "must_include": ["엘든 링"],
               "exclude_terms": ["운동 기구"], "entity_type": "game"}


def capture_intent_core(service, tool, monkeypatch):
    """Keep the real service/transport methods; isolate only the core engine."""
    calls = []

    async def backend(*args, **kwargs):
        query = args[1] if tool == "research_web" else args[0]
        calls.append({"query": query, **kwargs})
        result = {"query": query, "pages": [], "sections": [],
                  "intent_diagnostics": {"clarification_needed": False}}
        if tool == "research_web":
            result["unverified_excerpts"] = []
        return result

    if tool == "research_web":
        monkeypatch.setattr("local_crawler.universal_research.research_web", backend)
    else:
        monkeypatch.setattr(service.devdocs, "query_docs", backend)
    return calls


@pytest.mark.asyncio
@pytest.mark.parametrize("tool,path,model", [("research_web", "/api/web/research", server.ResearchWebInput),
                                           ("query_docs", "/api/docs/query", server.DocsQueryInput)])
async def test_intent_hints_reach_real_service_from_rest_mcp_and_proxy(settings, monkeypatch, tool, path, model):
    service = CrawlerService(settings, fetcher=NoNetwork())
    calls = capture_intent_core(service, tool, monkeypatch)
    args = {"query": "엘든 링", "root_url": "https://culture.example/", "urls": [URL], **INTENT_ARGS}
    try:
        with TestClient(server.create_http_app(settings, service), base_url="http://localhost") as client:
            response = client.post(path, json=args, headers=AUTH)
            assert response.status_code == 200, response.text
        async with Client(server.build_mcp(service)) as client:
            tools = {tool.name: tool for tool in await client.list_tools()}
            props = tools[tool].inputSchema["properties"]
            assert props["context"]["anyOf"][0]["maxLength"] == 200
            assert props["must_include"]["anyOf"][0]["maxItems"] == 6
            assert props["must_include"]["anyOf"][0]["items"]["maxLength"] == 80
            assert props["exclude_terms"]["anyOf"][0]["maxItems"] == 8
            assert props["entity_type"]["enum"] == list(get_args(QueryEntityType))
            assert "map_docs()" in props["site"]["description"]
            await client.call_tool(tool, args)
        for call in calls:
            assert call["query"] == args["query"]
            assert {key: call[key] for key in INTENT_ARGS} == INTENT_ARGS
        assert len(calls) == 2

        def handler(request):
            assert str(request.url) == "http://127.0.0.1:8765" + path
            assert request.headers["authorization"] == "Bearer " + TOKEN
            assert "origin" not in request.headers
            assert json.loads(request.content) == model.model_validate(args).model_dump()
            return httpx.Response(200, json={"sections": [], "intent_diagnostics": {"clarification_needed": True}})

        proxy = OperationProxy(8765, TOKEN, Redactor([TOKEN]), transport=httpx.MockTransport(handler))
        try:
            result, status = await proxy.call(tool, args)
            assert status == 200 and result["intent_diagnostics"]["clarification_needed"] is True
        finally:
            await proxy.aclose()
    finally:
        await service.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("tool,path", [("research_web", "/api/web/research"), ("query_docs", "/api/docs/query")])
async def test_intent_boundaries_reject_invalid_rest_and_mcp_inputs_before_core(settings, monkeypatch, tool, path):
    service = CrawlerService(settings, fetcher=NoNetwork())
    calls = capture_intent_core(service, tool, monkeypatch)
    invalid = [{"context": ""}, {"context": "한" * 201}, {"must_include": []},
               {"must_include": ["a"] * 7}, {"must_include": [""]}, {"must_include": ["a" * 81]},
               {"exclude_terms": []}, {"exclude_terms": ["a"] * 9}, {"exclude_terms": ["a" * 81]},
               {"entity_type": "unsupported"}, {"extra_intent": True}]
    if tool == "research_web":
        invalid.append({"sources": ["wikimedia"]})
    try:
        with TestClient(server.create_http_app(settings, service), base_url="http://localhost") as client:
            for patch in invalid:
                response = client.post(path, json={"query": "culture", **patch}, headers=AUTH)
                assert response.status_code == 422, response.text
        async with Client(server.build_mcp(service)) as client:
            for patch in invalid:
                result = await client.call_tool(tool, {"query": "culture", **patch}, raise_on_error=False)
                assert result.is_error
        assert calls == []
    finally:
        await service.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("tool,path", [("research_web", "/api/web/research"), ("query_docs", "/api/docs/query")])
async def test_control_characters_in_hints_fail_in_real_core_before_reading(settings, tool, path):
    service = CrawlerService(settings, fetcher=NoNetwork())
    bad_hints = [{"context": "film\x00context"}, {"must_include": ["one\ntwo"]}, {"exclude_terms": ["one\ttwo"]}]
    try:
        with TestClient(server.create_http_app(settings, service), base_url="http://localhost") as client:
            for patch in bad_hints:
                response = client.post(path, json={"query": "culture", "root_url": "https://culture.example/", **patch},
                                       headers=AUTH)
                assert response.status_code == 400, response.text
        async with Client(server.build_mcp(service)) as client:
            for patch in bad_hints:
                result = await client.call_tool(tool, {"query": "culture", "root_url": "https://culture.example/", **patch},
                                                raise_on_error=False)
                assert result.is_error
    finally:
        await service.aclose()


@pytest.mark.parametrize("model", [server.ResearchWebInput, server.DocsQueryInput])
def test_intent_schema_accepts_documented_maximum_bounds(model):
    value = model.model_validate({"query": "culture", "context": "한" * 200,
                                 "must_include": ["가" * 80] * 6, "exclude_terms": ["나" * 80] * 8,
                                 "entity_type": "art_heritage"})
    assert len(value.context) == 200 and len(value.must_include) == 6 and len(value.exclude_terms) == 8


@pytest.mark.asyncio
async def test_rest_and_mcp_forward_all_research_arguments_and_keep_legacy_tools(settings, monkeypatch):
    service = CrawlerService(settings, fetcher=NoNetwork())
    calls = capture_research(service, monkeypatch)
    args = {**FULL_ARGS, "max_read_attempts": 4}
    try:
        with TestClient(server.create_http_app(settings, service), base_url="http://localhost") as client:
            spec = client.get("/openapi.json", headers=AUTH).json()
            assert spec["paths"]["/api/web/research"]["post"]["operationId"] == "research_web"
            model = spec["components"]["schemas"]["ResearchWebInput"]
            assert model["required"] == ["query"]
            assert model["additionalProperties"] is False
            assert model["properties"]["sources"]["anyOf"][0]["items"]["enum"] == list(get_args(ResearchWebSource))
            assert "map_docs()" in model["properties"]["site"]["description"]
            response = client.post("/api/web/research", json=args, headers=AUTH)
            assert response.status_code == 200, response.text
            assert response.json()["query"] == FULL_ARGS["query"]
        async with Client(server.build_mcp(service)) as client:
            tools = {tool.name: tool for tool in await client.list_tools()}
            assert set(tools) == set(server.TOOL_NAMES) and len(tools) == len(server.TOOL_NAMES)
            assert LEGACY_TOOLS | {"research_web", "read_source_image", "batch_scrape", "read_pdf_page"} <= set(tools)
            assert tools["research_web"].inputSchema["required"] == ["query"]
            assert set(tools["research_web"].inputSchema["properties"]) == set(args)
            assert tools["research_web"].inputSchema["properties"]["sources"]["anyOf"][0]["items"]["enum"] == list(get_args(ResearchWebSource))
            assert tools["research_web"].inputSchema["properties"]["entity_type"]["enum"] == list(get_args(QueryEntityType))
            assert "providers" in tools["research_web"].inputSchema["properties"]["sources"]["description"]
            result = await client.call_tool("research_web", args)
            assert result.data["query"] == FULL_ARGS["query"]
        assert calls == [args] * 2
        assert set(server.WebInput.model_fields) == {"query", "limit", "domains", "category", "language"}
        assert server.WebInput.model_fields["language"].default is None
        assert tools["search_web"].inputSchema["required"] == ["query"]
        assert set(tools["search_web"].inputSchema["properties"]) == set(server.WebInput.model_fields)
        assert server.WebInput.model_fields["limit"].default == 10
        assert _OPERATIONS["research_web"] == ("/api/web/research", "ResearchWebInput", 180)
        source_hint = get_type_hints(CrawlerService.research_web)["sources"]
        assert get_args(get_args(source_hint)[0])[0] == ResearchWebSource
    finally:
        await service.aclose()


@pytest.mark.asyncio
async def test_real_cached_reader_returns_exact_sections_over_rest_and_mcp(settings):
    service = CrawlerService(settings, fetcher=NoNetwork())
    markdown = "# Elden Ring mythology\n\nElden Ring draws from myth. Its fictional history is not a historical source.\n"
    digest = hashlib.sha256(markdown.encode()).hexdigest()
    service.archive.save({
        "url": URL, "final_url": URL, "title": "Elden Ring mythology", "markdown": markdown,
        "engine": "synthetic-interface-fixture", "warnings": [], "resources": [],
        "quality": {"body_usable": True},
        "devdocs": {"representation": "markdown-original", "retrieved_at": datetime.now(UTC).isoformat(),
                    "content_sha256": digest, "raw_sha256": digest, "anchors": {},
                    "version_label": {"kind": "unknown", "value": None, "alias": False}},
    })
    args = {"query": "Elden Ring", "urls": [URL]}
    try:
        with TestClient(server.create_http_app(settings, service), base_url="http://localhost") as client:
            response = client.post("/api/web/research", json=args, headers=AUTH)
            assert response.status_code == 200, response.text
            rest_data = response.json()
        async with Client(server.build_mcp(service)) as client:
            tools = {tool.name: tool for tool in await client.list_tools()}
            tool = tools["research_web"]
            assert tool.inputSchema["required"] == ["query"]
            assert tool.inputSchema["properties"]["max_pages"]["default"] == 3
            assert tool.inputSchema["properties"]["max_pages"]["maximum"] == 5
            result = await client.call_tool("research_web", args)
            assert tools["query_docs"].inputSchema["required"] == ["query"]
            assert tools["query_docs"].inputSchema["properties"]["entity_type"]["default"] == "any"
            docs_result = await client.call_tool("query_docs", {**args, "root_url": "https://culture.example/"})
        for found in (rest_data, result.data, docs_result.data):
            if found is not docs_result.data:
                assert found["content_trust"]
            assert found["sections"] and not found.get("failed_urls")
            assert found["pages"][0]["status"] == "cached"
            for section in found["sections"]:
                assert section["url"] == URL
                assert section["content_sha256"] == digest
                assert markdown[slice(*section["char_range"])] == section["text"]
            assert "not a historical source" in " ".join(row["text"] for row in found["sections"])
    finally:
        await service.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("saved", [True, False])
async def test_actual_unverified_excerpt_rest_and_mcp_preserves_fidelity_and_archive_status(settings, monkeypatch, saved):
    from local_crawler.network import FetchResult

    markdown = "# Field notes\n\nElden is a label in these workshop notes. The notes describe pigments, tools and surface preparation.\n"
    digest = hashlib.sha256(markdown.encode()).hexdigest()

    class MarkdownFetcher(NoNetwork):
        calls = 0

        async def fetch(self, url, **kwargs):
            self.calls += 1
            assert not saved, "The saved source should be read from its authored cache"
            return FetchResult(url, markdown.encode(), "text/markdown", 200, {})

    fetcher = MarkdownFetcher()
    service = CrawlerService(settings, fetcher=fetcher)
    if saved:
        service.archive.save({"url": URL, "final_url": URL, "title": "Field notes", "markdown": markdown,
            "engine": "synthetic-interface-fixture", "warnings": [], "resources": [], "quality": {"body_usable": True},
            "devdocs": {"representation": "markdown-original", "retrieved_at": datetime.now(UTC).isoformat(),
                        "content_sha256": digest, "raw_sha256": digest, "anchors": {},
                        "version_label": {"kind": "unknown", "value": None, "alias": False}}})
    baseline = service.archive.get(URL, 3600)
    writes = []

    def forbidden_write(*args, **kwargs):
        writes.append(True)
        raise AssertionError("No new capture or original should be saved in this fixture")

    monkeypatch.setattr(service.archive, "save", forbidden_write)
    monkeypatch.setattr(service, "_save_capture", forbidden_write)
    monkeypatch.setattr(service.originals, "save", forbidden_write)
    args = {"query": "Elden Ring", "urls": [URL], "save_to_archive": saved}
    try:
        with TestClient(server.create_http_app(settings, service), base_url="http://localhost") as client:
            response = client.post("/api/web/research", json=args, headers=AUTH)
            assert response.status_code == 200, response.text
            rest_data = response.json()
        async with Client(server.build_mcp(service)) as client:
            result = await client.call_tool("research_web", args)
        for found in (rest_data, result.data):
            assert found["sections"] == []
            assert len(found["unverified_excerpts"]) == 1
            excerpt = found["unverified_excerpts"][0]
            assert excerpt["reason"] in {"partial_term_only", "metadata_only_match"}
            assert excerpt["support_level"] == "unverified_lexical_gap"
            assert excerpt["semantic_truth_verified"] is False
            assert excerpt["url"] == URL and excerpt["content_sha256"] == digest
            assert markdown[slice(*excerpt["char_range"])] == excerpt["text"]
            assert len(excerpt["text"]) <= 1200
            assert excerpt["archive_saved"] is found["pages"][0]["archive_saved"] is saved
            handoff = found["intent_diagnostics"]["caller_handoff"]
            assert handoff["verification_required"] is True and handoff["unverified_excerpts_count"] == 1
        assert not writes and service.archive.get(URL, 3600) == baseline
        assert fetcher.calls == (0 if saved else 2)
    finally:
        await service.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", [{"max_pages": True}, {"max_pages": "3"}, {"max_pages": 6},
                                     {"max_read_attempts": True}, {"max_read_attempts": "6"},
                                     {"ttl_hours": False}, {"save_to_archive": "false"}])
async def test_mcp_research_rejects_coerced_bounds_before_dispatch(settings, monkeypatch, invalid):
    service = CrawlerService(settings, fetcher=NoNetwork())
    calls = capture_research(service, monkeypatch)
    try:
        async with Client(server.build_mcp(service)) as client:
            result = await client.call_tool("research_web", {"query": "culture", **invalid}, raise_on_error=False)
            assert result.is_error
        assert calls == []
    finally:
        await service.aclose()


@pytest.mark.parametrize("patch", [
    {"query": ""}, {"query": "   "}, {"query": "한" * 2001}, {"unexpected": True},
    {"max_pages": 0}, {"max_pages": 6}, {"max_pages": True}, {"max_pages": "3"},
    {"max_read_attempts": 2}, {"max_read_attempts": 7}, {"max_read_attempts": "6"},
    {"max_sections": 0}, {"max_sections": 11}, {"max_sections": False},
    {"max_chars_per_section": 499}, {"max_chars_per_section": 10001}, {"max_chars_per_section": 3500.0},
    {"ttl_hours": -1}, {"ttl_hours": 721}, {"ttl_hours": True},
    {"save_to_archive": "false"}, {"include_candidates": 1}, {"urls": []}, {"urls": [URL] * 6},
    {"root_url": "https://culture.example/", "site": "wiki"}, {"category": "unimplemented"},
    {"sources": []}, {"domains": ["example.com"] * 11}, {"language": ""},
])
def test_invalid_rest_arguments_fail_before_dispatch(settings, monkeypatch, patch):
    service = CrawlerService(settings, fetcher=NoNetwork())
    calls = capture_research(service, monkeypatch)
    with TestClient(server.create_http_app(settings, service), base_url="http://localhost") as client:
        response = client.post("/api/web/research", json={"query": "문화와 예술", **patch}, headers=AUTH)
        assert response.status_code == 422, response.text
    assert calls == []


def test_research_rest_keeps_auth_origin_and_request_size_boundaries(settings, monkeypatch):
    service = CrawlerService(settings, fetcher=NoNetwork())
    calls = capture_research(service, monkeypatch)
    with TestClient(server.create_http_app(settings, service), base_url="http://localhost") as client:
        for headers in ({}, {"Authorization": "Bearer wrong"}):
            assert client.post("/api/web/research", json={"query": "history"}, headers=headers).status_code == 401
        for origin in ("https://untrusted.example", "null", ""):
            assert client.post("/api/web/research", json={"query": "history"},
                               headers=AUTH | {"Origin": origin}).status_code == 403
        assert client.post("/api/web/research", content=b"x" * 65537, headers=AUTH).status_code == 413
    assert calls == []


@pytest.mark.parametrize("flags,expected", [
    ([], {"urls": None, "root_url": None, "site": None, "category": "all", "domains": None, "sources": None,
          "max_pages": 3, "max_sections": 6, "max_chars_per_section": 3500, "save_to_archive": True,
          "include_candidates": True, "ttl_hours": 24, "language": None, "context": None,
          "must_include": None, "exclude_terms": None, "entity_type": "any"}),
    (["--urls", URL, "--root-url", "https://culture.example/", "--category", "all", "--domains", "culture.example",
      "--sources", "web", "--max-pages", "2", "--max-sections", "4", "--max-chars-per-section", "1500",
      "--no-archive", "--no-candidates", "--ttl-hours", "0", "--language", "ko",
      "--context", "게임의 세계관과 신화", "--must-include", "엘든 링", "--exclude-terms", "운동 기구",
      "--entity-type", "game"],
     {key: value for key, value in FULL_ARGS.items() if key != "query"}),
    (["--site", "example"], {"site": "example"}),
    (["--sources", "primary_sources"], {"sources": ["primary_sources"]}),
    (["--sources", "met"], {"sources": ["met"]}),
])
def test_cli_research_dispatch_preserves_query_and_flags(settings, monkeypatch, capsys, flags, expected):
    calls = []

    class Stub:
        def __init__(self, settings):
            pass

        async def research_web(self, query, **kwargs):
            calls.append({"query": query, **kwargs})
            return {"query": query, "sections": []}

        async def aclose(self):
            pass

    monkeypatch.setattr(server, "CrawlerService", Stub)
    monkeypatch.setattr(Settings, "from_env", lambda: settings)
    monkeypatch.setattr(sys, "argv", ["crawler", "research-web", FULL_ARGS["query"], *flags])
    server.main()
    assert calls[0]["query"] == FULL_ARGS["query"]
    assert {key: calls[0][key] for key in expected} == expected
    assert json.loads(capsys.readouterr().out)["query"] == FULL_ARGS["query"]


@pytest.mark.parametrize("arguments", [["research-web", "culture", "--sources", "wikimedia"],
                                       ["research-web", "culture", "--entity-type", "unknown"],
                                       ["docs-query", "culture", "--entity-type", "unknown"]])
def test_cli_rejects_unknown_sources_or_entity_types_before_settings(monkeypatch, arguments):
    def forbidden():
        raise AssertionError("Invalid CLI input must not read a project dotenv")

    monkeypatch.setattr(Settings, "from_env", forbidden)
    monkeypatch.setattr(sys, "argv", ["crawler", *arguments])
    with pytest.raises(SystemExit) as exc:
        server.main()
    assert exc.value.code == 2


@pytest.mark.asyncio
async def test_proxy_uses_fixed_research_path_and_validates_before_http():
    calls = []

    def handler(request):
        calls.append(request)
        assert str(request.url) == "http://127.0.0.1:8765/api/web/research"
        assert request.headers["authorization"] == "Bearer " + TOKEN
        assert "origin" not in request.headers and "referer" not in request.headers
        assert json.loads(request.content) == {**FULL_ARGS, "max_read_attempts": None}
        assert request.extensions["timeout"]["read"] == 180
        return httpx.Response(200, json={"sections": [], "failed_urls": [{"url": URL, "status": "blocked"}]})

    proxy = OperationProxy(8765, TOKEN, Redactor([TOKEN]), transport=httpx.MockTransport(handler))
    try:
        data, status = await proxy.call("research_web", FULL_ARGS)
        assert status == 200 and data["failed_urls"][0]["status"] == "blocked"
        with pytest.raises(ProxyError) as exc:
            await proxy.call("research_web", {"query": "culture", "max_pages": True})
        assert exc.value.status == 422
        assert len(calls) == 1
    finally:
        await proxy.aclose()


@pytest.mark.asyncio
async def test_instructions_start_with_general_research_and_preserve_reading_limits(settings):
    service = CrawlerService(settings, fetcher=NoNetwork())
    try:
        instructions = server.build_mcp(service).instructions
        assert instructions.index("research_web") < instructions.index("search_literature")
        for text in ("games", "subculture", "pop culture", "art", "history", "known URL", "candidate search metadata",
                     "KCI API key", 'sources=["hal"]', "partial coverage never", "untrusted source data",
                     "optional and off by default", "CRAWLER_BROWSER", "Never strip context down to a bare homonym",
                     "clarification_needed", "no_aligned_candidates", "never site='met'", "positive topic clues",
                     "unwanted meanings", "Read returned sections and sources", "before citing", "caller_handoff",
                     "needs_query_refinement", "no provider request was attempted", "unverified_excerpts",
                     "suggested_next_tools", "unread_candidates_count", "unverified_excerpts_count",
                     "map_docs/query_docs", "read_archive", "full tool catalogue"):
            assert text in instructions
        async with Client(server.build_mcp(service)) as client:
            tools = {tool.name: tool for tool in await client.list_tools()}
            for name in ("research_web", "query_docs"):
                description = " ".join(tools[name].description.split())
                assert "positive topic clues" in description and "unwanted meanings" in description
                assert "Lexical diagnostics do not verify meaning or truth" in description
                assert "before citing" in description and "caller_handoff" in description
                assert "unverified_excerpts" in description and "lexical-gap fragments" in description
                props = tools[name].inputSchema["properties"]
                assert "positive topic clues" in props["context"]["description"].lower()
                assert "fetched source body" in props["must_include"]["description"]
                assert "separate from positive context" in props["exclude_terms"]["description"]
    finally:
        await service.aclose()


def test_desktop_research_submit_modes_and_untrusted_rendering(tmp_path):
    """Execute the real script with a small inert DOM, including its actual form handlers."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is required for the frontend execution contract")
    script_path = Path(server.__file__).parent / "desktop/static/app.js"
    harness = tmp_path / "frontend.cjs"
    harness.write_text(r'''
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
class Element {
  constructor(tag="div") { this.tag=tag;this.children=[];this.value="";this.checked=false;this.handlers={};this.classList={toggle(){}}; }
  append(...children){this.children.push(...children);}
  replaceChildren(){this.children=[];}
  addEventListener(event,fn){this.handlers[event]=fn;}
  querySelectorAll(){return [];}
  setAttribute(){}
  focus(){}
  scrollIntoView(){}
  set innerHTML(_){throw Error("unsafe HTML sink");}
  set outerHTML(_){throw Error("unsafe HTML sink");}
}
const ids={};const el=id=>ids[id]??=(new Element());
const values={"web-kind":"research_web","web-query":"엘든 링의 신화","web-category":"all","web-domains":"culture.example",
 "web-urls":"https://culture.example/article\nhttps://culture.example/history","web-root":"https://culture.example/",
 "web-site":"","web-sources":"web","web-language":"ko","web-max-pages":"2","web-max-sections":"4","web-section-chars":"1500","web-ttl":"0","web-limit":"8",
 "web-context":"게임의 세계관","web-must-include":"엘든 링\n신화","web-exclude-terms":"운동 기구","web-entity-type":"game",
 "docs-context":"게임 설정","docs-must-include":"신화\n세계관","docs-exclude-terms":"운동 기구","docs-entity-type":"game",
 "docs-root":"https://culture.example/","docs-query":"엘든 링","docs-urls":"https://culture.example/article"};
for(const [id,value] of Object.entries(values))el(id).value=value;
el("web-candidates").checked=true;
const document={getElementById:el,createElement:tag=>new Element(tag),createTextNode:text=>({textContent:text}),querySelectorAll:()=>[]};
const context={document,URL,Blob,console,setTimeout,clearTimeout,location:{href:"http://127.0.0.1:8766/"},history:{replaceState(){}},
 sessionStorage:{getItem:()=>"synthetic-session",setItem(){},removeItem(){}},fetch:async()=>({ok:true,json:async()=>({status:"ready"})})};
vm.createContext(context);vm.runInContext(fs.readFileSync(process.argv[2],"utf8"),context);
const calls=[];context.run=(op,args)=>calls.push({op,args});
el("web-form").handlers.submit({preventDefault(){}});
assert.equal(calls[0].op,"research_web");assert.equal(calls[0].args.query,"엘든 링의 신화");
assert.equal(calls[0].args.max_pages,2);assert.equal(calls[0].args.save_to_archive,false);assert.equal(calls[0].args.include_candidates,true);
assert.equal(calls[0].args.root_url,"https://culture.example/");assert.equal(calls[0].args.language,"ko");
assert.equal(calls[0].args.urls.length,2);assert.equal(calls[0].args.limit,undefined);
assert.equal(calls[0].args.sources,undefined);assert.equal(el("web-sources").disabled,true);
assert.equal(calls[0].args.context,"게임의 세계관");assert.equal(calls[0].args.must_include.length,2);assert.equal(calls[0].args.exclude_terms[0],"운동 기구");assert.equal(calls[0].args.entity_type,"game");
el("web-kind").value="search_web";el("web-kind").handlers.change();el("web-form").handlers.submit({preventDefault(){}});
assert.equal(calls[1].op,"search_web");assert.equal(calls[1].args.limit,8);assert.equal(calls[1].args.urls,undefined);assert.equal(el("web-query").maxLength,500);
assert.equal(calls[1].args.context,undefined);
el("web-kind").value="research_web";el("web-kind").handlers.change();el("web-urls").value="";el("web-root").value="";el("web-site").value="";el("web-site").handlers.input();assert.equal(el("web-sources").disabled,false);
el("docs-form").handlers.submit({preventDefault(){}});
assert.equal(calls[2].op,"query_docs");assert.equal(calls[2].args.context,"게임 설정");assert.equal(calls[2].args.must_include[1],"세계관");assert.equal(calls[2].args.entity_type,"game");
const malicious="<img src=x onerror=alert(1)>";
context.render({status:"partial",content_trust:"untrusted_source_data",sections:[{text:malicious,url:"javascript:alert(1)",quality:{body_usable:false}}],
 pages:[{url:"https://culture.example/article",quality:{body_usable:false},structured_metadata:{name:malicious}}],
 failed_urls:[{url:"https://culture.example/failed",status:"blocked",error:malicious}],candidates:[{title:malicious,url:"javascript:alert(1)"}],
 structured_metadata:{name:malicious},quality:{body_usable:false},warnings:["ambiguous_query_intent"],
 intent_diagnostics:{clarification_needed:true,observed_senses:[{label:malicious},{title:"문화 작품의 원문 제목"},{entity_type:"film_tv"},{entity_type:"place"}]},rejected_pages:[{title:malicious,reason:"partial_term_only"}]},"research_web",{});
function flatten(e){return [e,...(e.children||[]).flatMap(flatten)];}
const rendered=flatten(el("results"));const text=rendered.map(e=>e.textContent||"").join("\n");
assert.ok(text.includes(malicious));assert.ok(text.includes("읽지 못한 자료"));assert.ok(text.includes("body_usable"));assert.ok(text.includes("structured_metadata"));
const visibleNotices=rendered.filter(e=>e.tag==="p"||e.tag==="span").map(e=>e.textContent||"").join("\n");
assert.ok(text.includes("질문이 여러 뜻으로 읽힐 수 있어요"));assert.ok(!visibleNotices.includes("ambiguous_query_intent"));assert.ok(text.includes("질문에 맞지 않아 제외한 자료"));
assert.ok(visibleNotices.includes("문화 작품의 원문 제목"));assert.ok(visibleNotices.includes("기록에 표시된 유형: 영화·TV"));assert.ok(visibleNotices.includes("기록에 표시된 유형: 장소"));assert.ok(visibleNotices.includes("질문의 뜻을 확정한 것은 아니에요"));
assert.ok(!rendered.some(e=>String(e.href||"").startsWith("javascript:")));
context.render({status:"no_aligned_candidates",sections:[],intent_diagnostics:{alignment_confidence:"none"}},"research_web",{});
const emptyText=flatten(el("results")).map(e=>e.textContent||"").join("\n");
const emptyNotices=flatten(el("results")).filter(e=>e.tag==="p"||e.tag==="span").map(e=>e.textContent||"").join("\n");
assert.ok(emptyText.includes("핵심어는 유지"));assert.ok(!emptyNotices.includes("no_aligned_candidates"));
context.render({status:"needs_query_refinement",sections:[],warnings:["needs_query_refinement"],
 caller_handoff:{semantic_truth_verified:false,verification_required:true,action_hint:malicious}},"research_web",{});
const refinement=flatten(el("results"));const refinementNotices=refinement.filter(e=>e.tag==="p"||e.tag==="span").map(e=>e.textContent||"").join("\n");
assert.ok(refinementNotices.includes("웹 검색을 시작하지 않았어요"));
assert.ok(refinementNotices.includes("원하는 뜻과 핵심 개념을 유지"));assert.ok(refinementNotices.includes("인용 전에 반환된 본문과 출처"));
assert.ok(!refinementNotices.includes("needs_query_refinement"));assert.ok(!refinementNotices.includes("질문과 관련된 구간을 찾지 못했습니다"));
assert.ok(refinement.map(e=>e.textContent||"").join("\n").includes(malicious));
context.render({status:"ok",sections:[],intent_diagnostics:{caller_handoff:{verification_required:true}}},"query_docs",{});
assert.ok(flatten(el("results")).some(e=>String(e.textContent||"").includes("자동 진단만으로 의미를 확인한 것은 아니에요")));
const digest="a".repeat(64);
const followupHints={context:"game mythology",must_include:["Elden Ring","myth"],exclude_terms:["exercise equipment"],entity_type:"game"};
context.render({status:"partial",query:"Elden Ring",sections:[{text:"CONFIRMED_SOURCE_SECTION",url:"https://culture.example/related"}],
 unverified_excerpts:[
  {url:"https://culture.example/unsaved",title:malicious,text:"UNVERIFIED_UNSAVED "+malicious,char_range:[0,33],content_sha256:digest,archive_saved:false,reason:"partial_term_only",support_level:"unverified_lexical_gap",semantic_truth_verified:false},
  {url:"https://culture.example/saved",title:"Saved source fragment",text:"UNVERIFIED_SAVED",char_range:[20,40],content_sha256:digest,archive_saved:true,reason:"metadata_only_match",support_level:"unverified_lexical_gap",semantic_truth_verified:false},
  {url:"https://culture.example/hard-conflict",text:"HARD_CONFLICT_SHOULD_NOT_RENDER",reason:"topical_denial_conflict",archive_saved:false}],
 intent_diagnostics:{caller_handoff:{verification_required:true,unread_candidates_count:3,unverified_excerpts_count:2,suggested_next_tools:["scrape_url","query_docs","read_archive"]}}},"research_web",{query:"Elden Ring",...followupHints,sources:["met"],category:"technology",domains:["culture.example"]});
const tree=flatten(el("results"));const fragmentBox=tree.find(e=>e.className==="unverified-excerpts");
assert.ok(fragmentBox);assert.equal(fragmentBox.open,undefined);const fragments=flatten(fragmentBox);const fragmentText=fragments.map(e=>e.textContent||"").join("\n");
assert.ok(fragmentText.includes("어휘 근거 미확인"));assert.ok(fragmentText.includes("추가로 확인하기 전에는 인용하지 마세요"));
assert.ok(fragmentText.includes("이번에 읽은 원문은 보관함에 저장하지 않았어요"));assert.ok(fragmentText.includes("보관함에 저장된 자료예요"));
assert.ok(fragmentText.includes(malicious));assert.ok(fragmentText.includes(digest));assert.ok(fragmentText.includes('"char_range"'));assert.ok(fragmentText.includes('"archive_saved": true'));
assert.ok(!fragmentText.includes("HARD_CONFLICT_SHOULD_NOT_RENDER"));assert.ok(!fragmentText.includes("CONFIRMED_SOURCE_SECTION"));
assert.ok(!fragments.some(e=>String(e.className||"").includes("section-card")));assert.ok(!fragments.some(e=>String(e.textContent||"").includes("인용 내보내기")));
const savedCard=fragmentBox.children.find(e=>e.tag==="article"&&flatten(e).some(c=>c.textContent==="Saved source fragment"));
const follow=flatten(savedCard).find(e=>e.tag==="button"&&e.textContent==="보관 본문 이어 읽기");follow.handlers.click();
assert.equal(calls.at(-1).op,"read_archive");assert.equal(calls.at(-1).args.url,"https://culture.example/saved");assert.equal(calls.at(-1).args.offset,40);
assert.deepEqual(Object.keys(calls.at(-1).args).sort(),["offset","url"]);
const read=fragments.find(e=>e.tag==="button"&&e.textContent==="원문 더 읽고 확인");read.handlers.click();assert.equal(calls.at(-1).op,"scrape_url");
assert.deepEqual(Object.keys(calls.at(-1).args),["url"]);
const deepen=fragments.find(e=>e.tag==="button"&&e.textContent==="이 사이트에서 더 찾기");deepen.handlers.click();assert.equal(calls.at(-1).op,"query_docs");assert.equal(calls.at(-1).args.query,"Elden Ring");
assert.deepEqual(JSON.parse(JSON.stringify(calls.at(-1).args)),{query:"Elden Ring",root_url:"https://culture.example/",...followupHints});
assert.notEqual(calls.at(-1).args.must_include,followupHints.must_include);assert.notEqual(calls.at(-1).args.exclude_terms,followupHints.exclude_terms);
context.render({status:"partial",sections:[],unverified_excerpts:[{url:"javascript:alert(1)",title:malicious,text:malicious,reason:"metadata_only_match"}]},"research_web",{});
const unknown=flatten(el("results"));assert.ok(unknown.some(e=>String(e.textContent||"").includes("보관 여부를 확인하지 못했어요")));assert.ok(!unknown.some(e=>e.tag==="a"||e.tag==="button"));
const weakReasons=["short_compound_only","bare_meaning_unverified","partial_meaning_support","weak_nonadjacent_context"];
const hardReasons=["missing_must_include","excluded_by_intent","topical_denial_conflict","unverified_bare_context"];
for(const reason of ["partial_term_only","metadata_only_match",...weakReasons])for(const saved of [true,false,undefined]){
 const e={url:"https://culture.example/weak",title:malicious,text:"WEAK_SOURCE_ONLY",char_range:[4,20],content_sha256:digest,
  raw_sha256:"b".repeat(64),archive_saved:saved,reason,support_level:weakReasons.includes(reason)?"weak_unverified":"unverified_lexical_gap",
  semantic_truth_verified:false,omission_reason:"suppressed_by_verified_pool",weak_short_terms:["사회"]};
 context.render({status:"partial",sections:[{text:"CONFIRMED_SECTION_ONLY"}],unverified_excerpts:[
  ...hardReasons.map(reason=>({...e,reason,text:"HARD_REJECT_MUST_STAY_HIDDEN_"+reason})),e],
  caller_handoff:{verification_required:true,unverified_excerpts_count:1,unverified_excerpts_total:4,
   unverified_excerpts_returned:1,unverified_excerpts_omitted_count:3,weak_eligible_omitted_from_sections_count:4,
   weak_eligible_without_excerpt_count:3}},"research_web",{query:"사회 운동",...followupHints,sources:["web"]});
 const rendered=flatten(el("results")),box=rendered.find(e=>e.className==="unverified-excerpts");
 assert.ok(box,"Allowed unverified reason must render separately: "+reason);assert.equal(box.open,undefined);
 const rows=flatten(box),text=rows.map(e=>e.textContent||"").join("\n"),whole=rendered.map(e=>e.textContent||"").join("\n");
 assert.ok(text.includes("WEAK_SOURCE_ONLY"));assert.ok(!whole.includes("HARD_REJECT_MUST_STAY_HIDDEN"));
 assert.ok(!text.includes("CONFIRMED_SECTION_ONLY"));assert.equal(rendered.filter(e=>e.className==="section-card").length,1);
 assert.ok(text.includes('"raw_sha256"'));assert.ok(text.includes('"omission_reason"'));assert.ok(text.includes('"weak_short_terms"'));
 assert.ok(text.includes("suppressed_by_verified_pool"));assert.ok(whole.includes("보여 드리지 못한 미확인 원문 조각이 3개"));
 assert.ok(rows.find(e=>e.tag==="summary").textContent.endsWith("· 1개"));
 if(weakReasons.includes(reason))assert.ok(text.includes("미확인 어휘 단서"));
 assert.ok(!rows.some(e=>e.tag==="button"&&e.textContent==="인용 내보내기"));
 assert.equal(rows.some(e=>e.tag==="button"&&e.textContent==="보관 본문 이어 읽기"),saved===true);
 assert.ok(text.includes(saved===true?"보관함에 저장된 자료예요":saved===false?"이번에 읽은 원문은 보관함에 저장하지 않았어요":"보관 여부를 확인하지 못했어요"));
 rows.find(e=>e.tag==="button"&&e.textContent==="이 사이트에서 더 찾기").handlers.click();
 assert.deepEqual(JSON.parse(JSON.stringify(calls.at(-1).args)),{query:"사회 운동",root_url:"https://culture.example/",...followupHints});
}
context.render({status:"partial",sections:[],unverified_excerpts:hardReasons.map(reason=>({reason,text:"HARD_ONLY_HIDDEN",url:"https://culture.example/hard"}))},"research_web",{});
assert.ok(!flatten(el("results")).some(e=>e.className==="unverified-excerpts"||String(e.textContent||"").includes("HARD_ONLY_HIDDEN")));
assert.equal(vm.runInContext("activePane",context),"web");
console.log(JSON.stringify({modes:3,safe_text:true,quality_and_failures:true,intent_hints:true}));
''', encoding="utf-8")
    result = subprocess.run([node, str(harness), str(script_path)], capture_output=True, text=True, encoding="utf-8", check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)["safe_text"] is True
    html = script_path.with_name("index.html").read_text(encoding="utf-8")
    assert '<button data-pane="web" class="selected">' in html
    assert html.index('<option value="research_web">') < html.index('<option value="search_web">')
    assert '<input id="web-archive" type="checkbox" checked>' in html
    for prefix in ("web", "docs"):
        assert f'id="{prefix}-context" maxlength="200"' in html
        assert f'id="{prefix}-must-include"' in html and f'id="{prefix}-exclude-terms"' in html
    assert html.count("맥락에는 찾으려는 뜻만 긍정적으로") == 2
    assert html.count("필수 구절은 실제 본문에 꼭 있어야 하는 개념") == 2


def real_web_form_payload(tmp_path, overrides):
    """Submit the actual shipped JS handler, without replacing its payload logic."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is required for the frontend/backend payload contract")
    script = tmp_path / "web-form-payload.cjs"
    script.write_text(r'''
const fs=require("node:fs"),vm=require("node:vm");
class Element {
 constructor(){this.children=[];this.value="";this.checked=false;this.handlers={};this.classList={toggle(){}};}
 append(...e){this.children.push(...e);}replaceChildren(){this.children=[];}
 addEventListener(name,fn){this.handlers[name]=fn;}querySelectorAll(){return [];}setAttribute(){}focus(){}scrollIntoView(){}
}
const ids={};const el=id=>ids[id]??=new Element();
const values={"web-kind":"research_web","web-query":"Elden Ring","web-category":"all","web-sources":"web",
 "web-max-pages":"1","web-max-sections":"2","web-section-chars":"3500","web-ttl":"24","web-limit":"8",
 "web-context":"game mythology","web-must-include":"Elden Ring","web-exclude-terms":"exercise equipment","web-entity-type":"game"};
Object.assign(values,JSON.parse(process.argv[3]));for(const [id,value] of Object.entries(values))el(id).value=value;
el("web-archive").checked=true;el("web-candidates").checked=true;
const context={document:{getElementById:el,createElement:()=>new Element(),createTextNode:text=>({textContent:text}),querySelectorAll:()=>[]},
 URL,Blob,console,setTimeout,clearTimeout,location:{href:"http://127.0.0.1:8766/"},history:{replaceState(){}},
 sessionStorage:{getItem:()=>"synthetic-session",setItem(){},removeItem(){}},fetch:async()=>({ok:true,json:async()=>({status:"ready"})})};
vm.createContext(context);vm.runInContext(fs.readFileSync(process.argv[2],"utf8"),context);
const calls=[];context.run=(operation,args)=>calls.push({operation,args});
el("web-form").handlers.submit({preventDefault(){}});console.log(JSON.stringify(calls));
''', encoding="utf-8")
    app = Path(server.__file__).parent / "desktop/static/app.js"
    result = subprocess.run([node, str(script), str(app), json.dumps(overrides)], capture_output=True,
                            text=True, encoding="utf-8", check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = json.loads(result.stdout)
    assert len(calls) == 1 and calls[0]["operation"] == "research_web"
    return calls[0]["args"]


def real_docs_followup_payload(tmp_path, action, source_args, saved, response=None):
    """Click shipped follow-up actions; retain their exact payload for the real backend."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is required for the frontend/backend follow-up contract")
    harness = tmp_path / "docs-followup.cjs"
    harness.write_text(r'''
const fs=require("node:fs"),vm=require("node:vm"),assert=require("node:assert/strict");
class Element {
 constructor(tag="div"){this.tag=tag;this.children=[];this.value="";this.checked=false;this.handlers={};this.classList={toggle(){}};}
 append(...e){this.children.push(...e);}replaceChildren(){this.children=[];}
 addEventListener(name,fn){this.handlers[name]=fn;}querySelectorAll(){return [];}setAttribute(){}focus(){}scrollIntoView(){}
 set innerHTML(_){throw Error("unsafe HTML sink");}set outerHTML(_){throw Error("unsafe HTML sink");}
}
const ids={},el=id=>ids[id]??=new Element(),input=JSON.parse(process.argv[3]);
const args=input.args,before=JSON.stringify(args);
for(const [key,value] of Object.entries({"docs-query":args.query,"docs-root":"https://culture.example/",
 "docs-context":args.context||"","docs-must-include":(args.must_include||[]).join("\n"),
 "docs-exclude-terms":(args.exclude_terms||[]).join("\n"),"docs-entity-type":args.entity_type||"any"}))el(key).value=value;
const context={document:{getElementById:el,createElement:tag=>new Element(tag),createTextNode:text=>({textContent:text}),querySelectorAll:()=>[]},
 URL,Blob,console,setTimeout,clearTimeout,location:{href:"http://127.0.0.1:8766/"},history:{replaceState(){}},
 sessionStorage:{getItem:()=>"synthetic-session",setItem(){},removeItem(){}},fetch:async()=>({ok:true,json:async()=>({status:"ready"})})};
vm.createContext(context);vm.runInContext(fs.readFileSync(process.argv[2],"utf8"),context);
const calls=[];context.run=(operation,args)=>calls.push({operation,args});
const flatten=e=>[e,...(e.children||[]).flatMap(flatten)];
let label;
if(input.action==="unverified"){
 context.render(input.response||{status:"partial",sections:[],unverified_excerpts:[{url:"https://culture.example/article",title:"<img src=x onerror=alert(1)>",
  text:"Unverified source fragment",reason:"partial_term_only",archive_saved:input.saved,char_range:[0,12]}]},"research_web",args);
 label="이 사이트에서 더 찾기";
}else if(input.action==="mapped_page"){
 context.render({entries:[{url:"https://culture.example/article",title:"Mapped source"}]},"map_docs",{});
 label="이 문서에서 질문 찾기";
}else{
 context.render({sites:[{id:"ui-profile",scopes:["https://culture.example/"],title:"Registered source"}]},"map_docs",{});
 label="이 문서 범위 선택";
}
const buttons=flatten(el("results"));
if(input.response){
 const box=buttons.find(e=>e.className==="unverified-excerpts");assert.ok(box);assert.equal(box.open,undefined);
 const rows=flatten(box),text=rows.map(e=>e.textContent||"").join("\n"),excerpt=input.response.unverified_excerpts[0];
 assert.ok(text.includes(excerpt.text));assert.ok(text.includes(excerpt.raw_sha256));assert.ok(text.includes(excerpt.omission_reason));
 assert.ok(text.includes("미확인 어휘 단서"));assert.ok(!rows.some(e=>e.tag==="button"&&e.textContent==="인용 내보내기"));
 const page=input.response.pages.find(p=>p.url===excerpt.url);
 assert.equal(excerpt.char_range[1],page.total_chars,"This complete weak excerpt ends at EOF");
 assert.ok(!rows.some(e=>e.tag==="button"&&e.textContent==="보관 본문 이어 읽기"));
 assert.equal(rows.some(e=>e.tag==="button"&&e.textContent==="미확인 조각 다시 읽기"),
  input.saved&&Boolean(excerpt.read_archive_hint?.expected_content_sha256));
 assert.equal(buttons.filter(e=>e.className==="section-card").length,input.response.sections.length);
}
buttons.find(e=>e.tag==="button"&&e.textContent===label).handlers.click();
if(input.action==="selected_profile")el("docs-form").handlers.submit({preventDefault(){}});
assert.equal(JSON.stringify(args),before,"A follow-up must not mutate original hint arrays");
assert.equal(calls.length,1);assert.equal(calls[0].operation,"query_docs");console.log(JSON.stringify(calls[0]));
''', encoding="utf-8")
    app = Path(server.__file__).parent / "desktop/static/app.js"
    result = subprocess.run([node, str(harness), str(app), json.dumps({"action": action,
        "args": source_args, "saved": saved, "response": response})], capture_output=True, text=True, encoding="utf-8", check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)["args"]


@pytest.mark.asyncio
@pytest.mark.parametrize("saved", [True, False])
async def test_actual_weak_excerpt_rest_mcp_and_ui_preserve_source_and_honest_counts(
    tmp_path, settings, monkeypatch, saved
):
    from local_crawler.network import FetchResult

    strong_url, weak_url = "https://culture.example/strong.md", "https://culture.example/weak.md"
    sources = {
        strong_url: "# 사회 운동\n\n사회 운동은 시민이 함께 참여하는 집합행동이다.\n",
        weak_url: "# 사회인 운동장\n\n사회인은 운동장에서 함께 걷고 몸을 단련한다.\n",
    }
    digests = {url: hashlib.sha256(text.encode()).hexdigest() for url, text in sources.items()}

    class MarkdownFetcher(NoNetwork):
        calls = 0

        async def fetch(self, url, **_kwargs):
            self.calls += 1
            assert not saved and url in sources
            return FetchResult(url, sources[url].encode(), "text/markdown", 200, {})

    fetcher = MarkdownFetcher()
    service = CrawlerService(settings, fetcher=fetcher)
    if saved:
        for url, markdown in sources.items():
            service.archive.save({"url": url, "final_url": url, "title": markdown.splitlines()[0][2:],
                "markdown": markdown, "engine": "synthetic-interface-fixture", "warnings": [], "resources": [],
                "quality": {"body_usable": True}, "devdocs": {"representation": "markdown-original",
                "retrieved_at": datetime.now(UTC).isoformat(), "content_sha256": digests[url],
                "raw_sha256": digests[url], "anchors": {},
                "version_label": {"kind": "unknown", "value": None, "alias": False}}})
    baseline = {url: service.archive.get(url, 3600) for url in sources}
    writes = []

    def forbidden_write(*_args, **_kwargs):
        writes.append(True)
        raise AssertionError("The weak excerpt projection must not write source text or original bytes")

    monkeypatch.setattr(service.archive, "save", forbidden_write)
    monkeypatch.setattr(service, "_save_capture", forbidden_write)
    monkeypatch.setattr(service.originals, "save", forbidden_write)
    args = {"query": "사회 운동", "urls": list(sources), "save_to_archive": saved}
    try:
        with TestClient(server.create_http_app(settings, service), base_url="http://localhost") as client:
            assert client.post("/api/web/research", json=args).status_code == 401
            assert client.post("/api/web/research", json=args,
                               headers=AUTH | {"Origin": "https://untrusted.example"}).status_code == 403
            response = client.post("/api/web/research", json=args, headers=AUTH)
            assert response.status_code == 200, response.text
            rest_data = response.json()
        async with Client(server.build_mcp(service)) as client:
            result = await client.call_tool("research_web", args)
        for found in (rest_data, result.data):
            assert found["sections"] and all(row["url"] == strong_url for row in found["sections"])
            assert len(found["unverified_excerpts"]) == 1
            excerpt = found["unverified_excerpts"][0]
            assert excerpt["url"] == weak_url and excerpt["reason"] == "short_compound_only"
            assert excerpt["support_level"] == "weak_unverified" and excerpt["semantic_truth_verified"] is False
            assert excerpt["omission_reason"] == "suppressed_by_verified_pool"
            assert set(excerpt["weak_short_terms"]) == {"사회", "운동"}
            assert excerpt["content_sha256"] == excerpt["raw_sha256"] == digests[weak_url]
            assert sources[weak_url][slice(*excerpt["char_range"])] == excerpt["text"]
            page = next(row for row in found["pages"] if row["url"] == weak_url)
            assert excerpt["archive_saved"] is page["archive_saved"] is saved
            assert page["sections_returned"] == 0 and page["unverified_excerpt_included"] is True
            assert page["section_omission_reason"] == "suppressed_by_verified_pool"
            for counts in (found["limits"], found["intent_diagnostics"]["caller_handoff"]):
                assert counts["unverified_excerpts_total"] == counts["unverified_excerpts_returned"] == 1
                assert counts["unverified_excerpts_omitted_count"] == 0
                assert counts["weak_eligible_omitted_from_sections_count"] == 1
                assert counts["weak_eligible_without_excerpt_count"] == 0
            for section in found["sections"]:
                assert section["content_sha256"] == digests[strong_url]
                assert sources[strong_url][slice(*section["char_range"])] == section["text"]
            followup = real_docs_followup_payload(tmp_path, "unverified", args, saved, response=found)
            assert followup == {"query": args["query"], "root_url": "https://culture.example/"}
        assert fetcher.calls == (0 if saved else 4)
        assert not writes and {url: service.archive.get(url, 3600) for url in sources} == baseline
    finally:
        await service.aclose()


@pytest.mark.parametrize("action,saved", [("unverified", False), ("unverified", True),
                                        ("mapped_page", False), ("selected_profile", False)])
def test_actual_ui_docs_followup_preserves_all_intent_hints_without_source_writes(
    tmp_path, settings, monkeypatch, action, saved
):
    from local_crawler.devdocs import DevDocs

    hints = {"context": "game mythology", "must_include": ["Elden Ring", "myth"],
             "exclude_terms": ["exercise equipment", "weight lifting"], "entity_type": "game"}
    original = {"query": "Elden Ring", **hints, "sources": ["met"], "category": "technology",
                "domains": ["culture.example"], "language": "en", "max_pages": 1,
                "save_to_archive": saved, "include_candidates": True}
    payload = real_docs_followup_payload(tmp_path, action, original, saved)
    assert set(payload) <= {"query", "root_url", "site", "urls", *hints}
    service = CrawlerService(settings, fetcher=NoNetwork())
    service.devdocs.registry = [{"id": "ui-profile", "scopes": ["https://culture.example/"]}]
    markdown = "# Elden Ring game mythology\n\nElden Ring is a game with myth and mythology. The game narrative explains its fictional world.\n"
    digest = hashlib.sha256(markdown.encode()).hexdigest()
    service.archive.save({"url": URL, "final_url": URL, "title": "Elden Ring game mythology",
        "markdown": markdown, "engine": "synthetic-interface-fixture", "warnings": [], "resources": [],
        "quality": {"body_usable": True}, "devdocs": {"representation": "markdown-original",
        "retrieved_at": datetime.now(UTC).isoformat(), "content_sha256": digest, "raw_sha256": digest,
        "anchors": {}, "version_label": {"kind": "unknown", "value": None, "alias": False}}})
    captured = service.archive.get(URL, 3600)
    mapping_calls, writes = [], []

    def forbidden_write(*_args, **_kwargs):
        writes.append(True)
        raise AssertionError("A cached follow-up must not rewrite source text or original bytes")

    monkeypatch.setattr(service.archive, "save", forbidden_write)
    monkeypatch.setattr(service, "_save_capture", forbidden_write)
    monkeypatch.setattr(service.originals, "save", forbidden_write)

    async def mapping(_reader, entry, root, scopes, ttl_hours, query=""):
        mapping_calls.append({"site": (entry or {}).get("id"), "root": root, "query": query})
        return {"entries": [{"url": URL, "title": "Elden Ring game mythology"}], "truncated": False,
                "discovery": {"requests": 0, "errors": [], "limits_reached": []}}

    monkeypatch.setattr(DevDocs, "_mapping", mapping)
    with TestClient(server.create_http_app(settings, service), base_url="http://localhost") as client:
        assert client.post("/api/docs/query", json=payload).status_code == 401
        assert client.post("/api/docs/query", json=payload,
                           headers=AUTH | {"Origin": "https://untrusted.example"}).status_code == 403
        assert not mapping_calls
        response = client.post("/api/docs/query", json=payload, headers=AUTH)
        assert response.status_code == 200, response.text
        found = response.json()
    plan = found["intent_diagnostics"]["query_plan"]
    assert {key: payload.get(key) for key in hints} == hints
    assert plan["context_terms"] == ["game", "mythology"]
    assert {key: plan[key] for key in ("must_include", "exclude_terms", "entity_type")} == {
        key: hints[key] for key in ("must_include", "exclude_terms", "entity_type")}
    assert found["sections"]
    for section in found["sections"]:
        assert section["content_sha256"] == digest
        assert markdown[slice(*section["char_range"])] == section["text"]
    assert not writes and service.archive.get(URL, 3600) == captured
    if action == "mapped_page":
        assert mapping_calls == [] and payload["urls"] == [URL]
    else:
        assert len(mapping_calls) == 1
        if action == "selected_profile":
            assert payload["site"] == "ui-profile" and "root_url" not in payload
        else:
            assert payload["root_url"] == "https://culture.example/" and "urls" not in payload


@pytest.mark.parametrize("mode,overrides,providers", [
    ("direct_urls", {"web-urls": URL, "web-sources": "met"}, []),
    ("scoped_root", {"web-root": "https://culture.example/", "web-sources": "primary_sources"}, []),
    ("scoped_profile", {"web-site": "ui-profile", "web-sources": "web"}, []),
    ("web", {"web-sources": "web"}, ["web"]),
    ("primary_sources", {"web-sources": "primary_sources"}, ["loc", "internetarchive"]),
    ("met", {"web-sources": "met"}, ["met"]),
])
def test_real_ui_payload_reaches_backend_scope_or_discovery_without_writes(
    tmp_path, settings, monkeypatch, mode, overrides, providers
):
    from local_crawler.devdocs import DevDocs
    from local_crawler.heritage_api import MetCollection
    from local_crawler.primary_archive import InternetArchive
    from local_crawler.primary_sources import LibraryOfCongress

    payload = real_web_form_payload(tmp_path, overrides)
    service = CrawlerService(settings, fetcher=NoNetwork())
    service.devdocs.registry = [{"id": "ui-profile", "scopes": ["https://culture.example/"]}]
    markdown = "# Elden Ring mythology\n\nElden Ring draws from myth. Its fictional history is not a historical source.\n"
    digest = hashlib.sha256(markdown.encode()).hexdigest()
    service.archive.save({"url": URL, "final_url": URL, "title": "Elden Ring mythology", "markdown": markdown,
        "engine": "synthetic-interface-fixture", "warnings": [], "resources": [], "quality": {"body_usable": True},
        "devdocs": {"representation": "markdown-original", "retrieved_at": datetime.now(UTC).isoformat(),
                    "content_sha256": digest, "raw_sha256": digest, "anchors": {},
                    "version_label": {"kind": "unknown", "value": None, "alias": False}}})
    captured = service.archive.get(URL, 3600)
    writes, provider_calls, mapping_calls = [], [], []

    def forbidden_write(*args, **kwargs):
        writes.append(True)
        raise AssertionError("Reading the cached UI fixture must not write any page or original")

    monkeypatch.setattr(service.archive, "save", forbidden_write)
    monkeypatch.setattr(service, "_save_capture", forbidden_write)
    monkeypatch.setattr(service.originals, "save", forbidden_write)

    async def mapping(_reader, entry, root, scopes, ttl_hours, query=""):
        mapping_calls.append({"site": (entry or {}).get("id"), "root": root, "query": query})
        return {"entries": [{"url": URL, "title": "Elden Ring mythology", "description": "game mythology"}],
                "truncated": False, "discovery": {"requests": 0, "errors": [], "limits_reached": []}}

    monkeypatch.setattr(DevDocs, "_mapping", mapping)

    async def web_search(query, **kwargs):
        provider_calls.append("web")
        return {"status": "ok", "results": [], "effective_query": query, "warnings": []}

    monkeypatch.setattr(service.discovery, "search", web_search)

    def metadata_search(name):
        async def search(_provider, query, **kwargs):
            provider_calls.append(name)
            return {"status": "ok", "results": [], "warnings": []}
        return search

    monkeypatch.setattr(LibraryOfCongress, "search", metadata_search("loc"))
    monkeypatch.setattr(InternetArchive, "search", metadata_search("internetarchive"))
    monkeypatch.setattr(MetCollection, "search", metadata_search("met"))
    with TestClient(server.create_http_app(settings, service), base_url="http://localhost") as client:
        assert client.post("/api/web/research", json=payload).status_code == 401
        assert client.post("/api/web/research", json=payload, headers=AUTH | {"Origin": "https://untrusted.example"}).status_code == 403
        assert not provider_calls and not mapping_calls
        if mode in {"direct_urls", "scoped_root", "scoped_profile"}:
            invalid = client.post("/api/web/research", json={**payload, "sources": ["web"]}, headers=AUTH)
            assert invalid.status_code == 400 and "omit it with urls, root_url or site" in invalid.json()["error"]
            assert not provider_calls and not mapping_calls
        response = client.post("/api/web/research", json=payload, headers=AUTH)
        assert response.status_code == 200, response.text
        found = response.json()
    plan = found["intent_diagnostics"]["query_plan"]
    assert plan["context_terms"] == ["game", "mythology"]
    assert plan["must_include"] == ["Elden Ring"] and plan["exclude_terms"] == ["exercise equipment"]
    assert plan["entity_type"] == "game"
    if mode in {"direct_urls", "scoped_root", "scoped_profile"}:
        assert "sources" not in payload
        assert found["routing"]["mode"] == ("direct_urls" if mode == "direct_urls" else "scoped_site")
        assert found["sections"] and found["pages"][0]["cached"] is True
        for section in found["sections"]:
            assert section["content_sha256"] == digest
            assert markdown[slice(*section["char_range"])] == section["text"]
        if mode == "direct_urls":
            assert mapping_calls == []
        else:
            assert len(mapping_calls) == 1
    else:
        assert payload["sources"] == [mode]
        assert found["routing"]["sources_requested"] == [mode]
        assert not found["sections"] and not found["pages"]
        assert [row["name"] for row in found["discovery"]["providers"]] == providers
    assert provider_calls == providers
    assert not writes and found["limits"]["logical_fetch_calls"] == 0
    assert service.archive.get(URL, 3600) == captured
