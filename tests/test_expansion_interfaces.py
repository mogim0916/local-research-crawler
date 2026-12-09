"""Expansion contracts across authenticated REST, MCP schemas and CLI dispatch."""

from __future__ import annotations

import json
import sys
from functools import wraps

from fastapi.testclient import TestClient
from fastmcp import Client
from pydantic import ValidationError
import pytest

from local_crawler import server
from local_crawler.config import Settings
from local_crawler.originals import OriginalStore
from local_crawler.service import CrawlerService

TOKEN = "expansion-interface-test-token-at-least-32-characters"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
SOURCES = ["arxiv", "pubmed", "europepmc", "crossref", "openalex",
           "semanticscholar", "eric", "kci", "hal"]
NEW_TOOLS = {
    "map_docs": "/api/docs/map", "query_docs": "/api/docs/query",
    "export_citations": "/api/citations/export", "explore_citations": "/api/citations/explore",
}


@pytest.fixture
def settings(tmp_path):
    return Settings(db_path=tmp_path / "archive.db", document_root=tmp_path / "inbox",
                    bearer_token=TOKEN)


@pytest.mark.parametrize("model,valid,invalid", [
    (server.DocsMapInput, {"limit": 500, "offset": 10000}, {"limit": 501}),
    (server.DocsQueryInput, {"query": "context", "urls": ["https://docs.example/a"] * 10,
                           "max_pages": 8, "max_sections": 10, "max_chars_per_section": 12000},
     {"query": "context", "urls": ["https://docs.example/a"] * 11}),
    (server.CitationExportInput, {"items": ["a" * 4096] * 50, "format": "csl_json"},
     {"items": ["a" * 4097]}),
    (server.CitationExploreInput, {"identifier": "doi:10.1000/example", "limit": 50,
                                  "cursor": "x" * 8192, "year_from": 2020, "year_to": 2026},
     {"identifier": "doi:10.1000/example", "year_from": 2026, "year_to": 2020}),
    (server.LiteratureInput, {"query": "context", "sources": SOURCES},
     {"query": "context", "sources": SOURCES + ["arxiv"]}),
    (server.ResolveInput, {"identifier": "hal:hal-01234567", "sources": SOURCES},
     {"identifier": "hal:hal-01234567", "sources": ["unknown"]}),
])
def test_input_contracts_accept_documented_bounds_and_reject_overflow(model, valid, invalid):
    assert model.model_validate(valid)
    with pytest.raises(ValidationError):
        model.model_validate(invalid)


def test_rest_source_validation_preserves_existing_case_insensitivity():
    assert server.LiteratureInput(query="context", sources=["HAL", "OpenAlex"]).sources == ["hal", "openalex"]
    assert server.ResolveInput(identifier="hal:hal-01234567", sources=["HAL"]).sources == ["hal"]


@pytest.mark.parametrize("payload", [
    {"pages": "1-2", "chapters": "1-2"},
    {"pages": "1-2", "field": ""},
    {"chapters": "1-2", "field": "/metadata"},
])
def test_archive_window_cannot_silently_override_another_selection(payload):
    with pytest.raises(ValidationError):
        server.ReadInput(url="https://docs.example/book", **payload)


@pytest.mark.parametrize("tool,payload", [
    ("map_docs", {"site": "example", "filter": "context", "offset": 3}),
    ("query_docs", {"query": "context", "root_url": "https://docs.example/",
                    "urls": ["https://docs.example/a"], "max_pages": 2}),
    ("export_citations", {"items": ["doi:10.1000/example"], "format": "ris", "resolve": False}),
    ("explore_citations", {"identifier": "doi:10.1000/example", "direction": "references",
                          "cursor": "opaque", "year_from": 2020, "year_to": 2026}),
    ("scrape_url", {"url": "https://docs.example/paper.pdf", "pages": "401-500"}),
    ("read_paper", {"identifier": "doi:10.1000/example", "pages": "401-500", "sources": ["hal"]}),
    ("parse_document", {"url_or_path": "https://docs.example/book.epub", "chapters": "2-3"}),
    ("read_archive", {"url": "https://docs.example/paper.pdf", "pages": "401-500"}),
])
def test_rest_forwards_new_arguments_and_retains_security(settings, monkeypatch, tool, payload):
    service = CrawlerService(settings)
    seen = []
    original = getattr(service, tool)

    @wraps(original)
    async def call(**kwargs):
        seen.append(kwargs)
        return {"received": kwargs}

    @wraps(original)
    def sync_call(**kwargs):
        seen.append(kwargs)
        return {"received": kwargs}

    monkeypatch.setattr(service, tool, sync_call if tool == "read_archive" else call)
    path = NEW_TOOLS.get(tool, {"scrape_url": "/api/scrape", "read_paper": "/api/literature/read",
                                "parse_document": "/api/document", "read_archive": "/api/archive/read"}.get(tool))
    with TestClient(server.create_http_app(settings, service), base_url="http://localhost") as client:
        assert client.post(path, json=payload).status_code == 401
        assert client.post(path, headers=AUTH | {"Origin": "https://foreign.example"},
                           json=payload).status_code == 403
        assert client.post(path, headers=AUTH, json=payload | {"extra": True}).status_code == 422
        assert seen == []
        response = client.post(path, headers=AUTH, json=payload)
        assert response.status_code == 200, response.text
        assert {key: seen[0][key] for key in payload} == payload
        spec = client.get("/openapi.json", headers=AUTH).json()
        assert spec["paths"][path]["post"]["operationId"] == tool


async def test_mcp_advertises_new_tools_and_window_arguments(settings):
    service = CrawlerService(settings)
    async with Client(server.build_mcp(service)) as client:
        listed = {tool.name: tool for tool in await client.list_tools()}
        assert len(listed) == 23 and set(listed) == set(server.TOOL_NAMES)
        for tool in NEW_TOOLS:
            assert listed[tool].description
        for tool in ("scrape_url", "read_paper", "parse_document", "read_archive"):
            assert "pages" in listed[tool].inputSchema["properties"]
        for tool in ("parse_document", "read_archive"):
            assert "chapters" in listed[tool].inputSchema["properties"]
        registry = await client.call_tool("map_docs", {})
        assert registry.data["sites"]


@pytest.mark.parametrize("arguments,tool,expected", [
    (["docs-map", "--site", "example", "--filter", "context", "--offset", "2"],
     "map_docs", {"site": "example", "filter": "context", "offset": 2}),
    (["docs-query", "context", "--root-url", "https://docs.example/", "--max-pages", "8"],
     "query_docs", {"query": "context", "root_url": "https://docs.example/", "max_pages": 8}),
    (["docs-query", "엘든 링", "--root-url", "https://docs.example/", "--context", "게임의 신화",
      "--must-include", "엘든 링", "세계관", "--exclude-terms", "운동 기구", "--entity-type", "game"],
     "query_docs", {"query": "엘든 링", "context": "게임의 신화", "must_include": ["엘든 링", "세계관"],
                    "exclude_terms": ["운동 기구"], "entity_type": "game"}),
    (["export-citations", "doi:10.1000/example", "--format", "ris", "--no-resolve"],
     "export_citations", {"items": ["doi:10.1000/example"], "format": "ris", "resolve": False}),
    (["explore-citations", "doi:10.1000/example", "--direction", "cited_by", "--year-from", "2020"],
     "explore_citations", {"identifier": "doi:10.1000/example", "direction": "cited_by", "year_from": 2020}),
    (["scrape", "https://docs.example/p.pdf", "--pages", "401-500"],
     "scrape_url", {"pages": "401-500"}),
    (["read-paper", "doi:10.1000/example", "--pages", "401-500"], "read_paper", {"pages": "401-500"}),
    (["parse", "book.epub", "--chapters", "2-3"], "parse_document", {"chapters": "2-3"}),
    (["read", "https://docs.example/book", "--chapters", "2-3"], "read_archive", {"chapters": "2-3"}),
])
def test_cli_dispatches_documented_flags(settings, monkeypatch, capsys, arguments, tool, expected):
    calls, closed = [], []

    class Service:
        def __init__(self, _settings):
            pass

        def __getattr__(self, name):
            async def run(**kwargs):
                calls.append((name, kwargs))
                return {"ok": True}
            return run

        async def aclose(self):
            closed.append(True)

    monkeypatch.setattr(server, "CrawlerService", Service)
    monkeypatch.setattr(server.Settings, "from_env", lambda: settings)
    monkeypatch.setattr(sys, "argv", ["local-crawler", *arguments])
    server.main()
    assert calls[0][0] == tool
    assert {key: calls[0][1][key] for key in expected} == expected
    assert closed == [True]
    assert json.loads(capsys.readouterr().out) == {"ok": True}


@pytest.mark.parametrize("arguments", [
    ["parse", "book.epub", "--pages", "1-2", "--chapters", "1-2"],
    ["read", "https://docs.example/book", "--field", "", "--pages", "1-2"],
])
def test_cli_rejects_conflicting_window_selection(monkeypatch, arguments):
    monkeypatch.setattr(sys, "argv", ["local-crawler", *arguments])
    with pytest.raises(SystemExit) as error:
        server.main()
    assert error.value.code == 2


def test_doctor_reports_original_storage_without_secret_values(settings, monkeypatch, capsys):
    OriginalStore(settings.db_path).save(b"synthetic PDF bytes", "pdf", url="https://docs.example/p.pdf")
    monkeypatch.setattr(server.Settings, "from_env", lambda: settings)
    monkeypatch.setattr(sys, "argv", ["local-crawler", "doctor"])
    server.main()
    output = capsys.readouterr().out
    report = json.loads(output)
    assert report["originals"] == {"count": 1, "size_bytes": 19, "automatic_deletion": False}
    assert report["ui_port"] == settings.ui_port
    assert report["app_mcp"] == settings.app_mcp
    assert report["keep_originals"] == settings.keep_originals
    assert TOKEN not in output
