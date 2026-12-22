"""Primary-source filters survive each public interface without acquiring a body."""
import json
import sys
from types import SimpleNamespace

from fastapi.testclient import TestClient
from fastmcp import Client
import pytest

from local_crawler import server
from local_crawler.config import Settings
from local_crawler.service import CrawlerService
from local_crawler.desktop.proxy import _OPERATIONS

TOKEN = "primary-interface-synthetic-token-at-least-32"
ARGS = {"query": "Korea", "sources": ["loc"], "language": "ko", "material_type": "map",
        "limit": 3, "year_from": 1800, "year_to": 1950}


@pytest.mark.asyncio
async def test_service_and_authenticated_rest_and_mcp_forward_filters(tmp_path):
    settings = Settings(db_path=tmp_path / "test.db", document_root=tmp_path / "inbox", bearer_token=TOKEN)
    service = CrawlerService(settings)
    calls = []

    async def search(query, **kwargs):
        calls.append({"query": query, **kwargs})
        return {"status": "empty", "results": [], "warnings": [], "errors": [], "total_reported": 0}

    service.primary_sources = {"loc": SimpleNamespace(search=search)}
    try:
        with TestClient(server.create_http_app(settings, service), base_url="http://localhost") as client:
            found = client.post("/api/primary-sources/search", json=ARGS,
                                headers={"Authorization": "Bearer " + TOKEN})
            assert found.status_code == 200
            assert found.json()["metadata_only"] is True
            assert found.json()["full_text_read"] is False
            assert found.json()["sources"][0]["status"] == "empty"
            invalid = client.post("/api/primary-sources/search", json={**ARGS, "sources": ["evil"]},
                                  headers={"Authorization": "Bearer " + TOKEN})
            assert invalid.status_code == 422
        async with Client(server.build_mcp(service)) as client:
            tools = await client.list_tools()
            assert len(tools) == len(server.TOOL_NAMES)
            result = await client.call_tool("search_primary_sources", ARGS)
            assert result.data["full_text_read"] is False
        assert calls == [{**{k: v for k, v in ARGS.items() if k != "sources"}, "language": "korean"}] * 2
        assert _OPERATIONS["search_primary_sources"][:2] == ("/api/primary-sources/search", "PrimarySourcesInput")
    finally:
        await service.aclose()


@pytest.mark.parametrize("kwargs", [{"language": "bad"}, {"material_type": "video"},
    {"limit": 50}, {"year_from": 2020, "year_to": 1900},
    {"sources": ["internetarchive"], "material_type": "map"}])
@pytest.mark.asyncio
async def test_invalid_inputs_fail_before_any_provider_call(tmp_path, kwargs):
    service = CrawlerService(Settings(db_path=tmp_path / "a.db", document_root=tmp_path / "inbox"))
    async def forbidden(*args, **kwargs):
        raise AssertionError("invalid input reached a provider")
    service.primary_sources = {key: SimpleNamespace(search=forbidden) for key in ("loc", "internetarchive")}
    try:
        with pytest.raises(ValueError):
            await service.search_primary_sources("Korea", **kwargs)
    finally:
        await service.aclose()


def test_cli_primary_source_dispatch(monkeypatch, tmp_path, capsys):
    calls = []

    class Stub:
        def __init__(self, settings):
            pass

        async def search_primary_sources(self, **kwargs):
            calls.append(kwargs)
            return {"metadata_only": True}

        async def aclose(self):
            pass

    monkeypatch.setattr(server, "CrawlerService", Stub)
    monkeypatch.setattr(Settings, "from_env", lambda: Settings(db_path=tmp_path / "unused.db"))
    monkeypatch.setattr(sys, "argv", ["crawler", "primary-sources", "Korea", "--language", "ko",
                                    "--material-type", "map", "--limit", "3", "--year-from", "1800"])
    server.main()
    assert calls[0]["language"] == "ko" and calls[0]["material_type"] == "map"
    assert calls[0]["year_from"] == 1800 and calls[0]["limit"] == 3
    assert json.loads(capsys.readouterr().out)["metadata_only"] is True


@pytest.mark.asyncio
async def test_failing_source_keeps_other_source_hits_and_sanitizes_exception(tmp_path):
    service = CrawlerService(Settings(db_path=tmp_path / "archive.db", document_root=tmp_path / "inbox"))
    async def fail(*args, **kwargs):
        raise RuntimeError("upstream content must never be reflected")
    async def found(*args, **kwargs):
        return {"status": "ok", "results": [{"landing_url": "https://archive.org/details/example",
                                             "title": "A synthetic text"}], "errors": [], "warnings": []}
    service.primary_sources = {"loc": SimpleNamespace(search=fail),
                               "internetarchive": SimpleNamespace(search=found)}
    try:
        response = await service.search_primary_sources("example")
        assert response["status"] == "partial" and len(response["results"]) == 1
        assert [row["status"] for row in response["sources"]] == ["error", "ok"]
        assert "upstream content" not in json.dumps(response)
    finally:
        await service.aclose()
