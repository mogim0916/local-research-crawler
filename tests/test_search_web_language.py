"""Search language hints across the metadata-only web interfaces."""

import sys
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
from fastmcp import Client
import pytest

from local_crawler import server
from local_crawler.config import Settings
from local_crawler.service import CrawlerService
from test_site_search_interfaces import NoNetworkFetcher, TOKEN


@pytest.fixture
def service(tmp_path):
    settings = Settings(db_path=tmp_path / "archive.db", document_root=tmp_path / "inbox", bearer_token=TOKEN)
    instance = CrawlerService(settings, fetcher=NoNetworkFetcher())
    instance.discovery.search = AsyncMock(return_value={"metadata_only": True})
    return instance


@pytest.mark.parametrize("language", ["ko", "ko-KR", "ko-kr", "en", "ja", None])
async def test_language_forwarding_preserves_scope_and_legacy_defaults(service, language):
    await service.search_web("가상 학교", 3, ["example.test"], "admissions", language=language)
    options = {"language": language} if language else {}
    service.discovery.search.assert_awaited_once_with(
        "가상 학교", limit=3, domains=["example.test"], category="admissions", **options
    )


@pytest.mark.parametrize("language", ["", " ", "ko_KR", "ko\n", "auto", "a" * 41, True, 5, ["en"]])
async def test_invalid_hint_never_reaches_discovery(service, language):
    with pytest.raises(ValueError, match="language"):
        await service.search_web("example", language=language)
    service.discovery.search.assert_not_awaited()


async def test_rest_and_mcp_optional_hint(service):
    args = {"query": "Orion v2", "language": "ko-KR"}
    invalid = {**args, "language": "ko KR"}
    with TestClient(server.create_http_app(service.settings, service), base_url="http://localhost") as client:
        client.headers["Authorization"] = "Bearer " + TOKEN
        assert client.post("/api/web/search", json=invalid).status_code == 422
        assert client.post("/api/web/search", json=args).json()["metadata_only"]
        assert client.post("/api/web/search", json={"query": "Orion v2"}).json()["metadata_only"]
    async with Client(server.build_mcp(service)) as client:
        schema = next(tool.inputSchema for tool in await client.list_tools() if tool.name == "search_web")
        assert schema["required"] == ["query"] and "language" in schema["properties"]
        assert (await client.call_tool("search_web", invalid, raise_on_error=False)).is_error
        assert (await client.call_tool("search_web", args)).data["metadata_only"]
    assert [c.kwargs.get("language") for c in service.discovery.search.await_args_list] == ["ko-KR", None, "ko-KR"]


def test_cli_language(service, monkeypatch):
    monkeypatch.setattr(Settings, "from_env", lambda: service.settings)
    monkeypatch.setattr(server, "CrawlerService", lambda settings: service)
    monkeypatch.setattr(sys, "argv", ["crawler", "web", "Orion", "--language", "ko"])
    server.main()
    service.discovery.search.assert_awaited_once_with("Orion", limit=10, domains=None, category="all", language="ko")
    monkeypatch.setattr(sys, "argv", ["crawler", "web", "Orion", "--language", "auto"])
    with pytest.raises(SystemExit) as error:
        server.main()
    assert error.value.code == 1
    assert service.discovery.search.await_count == 1
