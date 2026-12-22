"""Official-site discovery routes carry scope and metadata limits across interfaces."""

import json
from pathlib import Path
import sys

from fastapi.testclient import TestClient
from fastmcp import Client
import pytest

from local_crawler import server
from local_crawler.config import Settings
from local_crawler.discovery import CATEGORY_SOURCES
from local_crawler.desktop.proxy import _OPERATIONS
from local_crawler.service import CrawlerService

TOKEN = "site-search-synthetic-token-at-least-32-characters"
NEW_CATEGORIES = ["technology", "policy", "admissions"]


class NoNetworkFetcher:
    async def fetch(self, *args, **kwargs):
        raise AssertionError("Search metadata must not fetch pages")

    async def aclose(self):
        pass


@pytest.mark.asyncio
@pytest.mark.parametrize("category,domains,result_host", [
    ("technology", ["snu.ac.kr"], "snu.ac.kr"),
    ("policy", ["snu.ac.kr"], "snu.ac.kr"),
    ("admissions", ["snu.ac.kr"], "snu.ac.kr"),
    ("admissions", None, "go.pusan.ac.kr"),
    ("admissions", ["jinhak.com"], "www.jinhak.com"),
])
async def test_rest_and_mcp_accept_categories_and_return_only_discovery_metadata(
    tmp_path, monkeypatch, category, domains, result_host
):
    settings = Settings(db_path=tmp_path / "archive.db", document_root=tmp_path / "inbox", bearer_token=TOKEN)
    service = CrawlerService(settings, fetcher=NoNetworkFetcher())
    calls = []

    async def search(query, limit):
        calls.append((query, limit))
        return [{"href": f"https://{result_host}/guide", "title": "입학 안내", "body": "검색 결과 요약"}]

    monkeypatch.setattr(service.discovery, "_search_ddgs", search)
    args = {"query": "부산대학교 모집요강", "category": category, "domains": domains, "limit": 3}
    try:
        with TestClient(server.create_http_app(settings, service), base_url="http://localhost") as client:
            schema = client.get("/openapi.json", headers={"Authorization": "Bearer " + TOKEN}).json()
            assert set(schema["components"]["schemas"]["WebInput"]["properties"]["category"]["enum"]) == set(CATEGORY_SOURCES)
            response = client.post("/api/web/search", json=args, headers={"Authorization": "Bearer " + TOKEN})
            assert response.status_code == 200
            rest_data = response.json()
            invalid = client.post("/api/web/search", json={**args, "category": "unsupported"},
                                  headers={"Authorization": "Bearer " + TOKEN})
            assert invalid.status_code == 422
        async with Client(server.build_mcp(service)) as client:
            available = await client.list_tools()
            assert {tool.name for tool in available} == set(server.TOOL_NAMES)
            assert len(available) == len(server.TOOL_NAMES)
            tool = next(tool for tool in available if tool.name == "search_web")
            assert set(tool.inputSchema["properties"]["category"]["enum"]) == set(CATEGORY_SOURCES)
            result = await client.call_tool("search_web", args)
        for found in (rest_data, result.data):
            assert found["category"] == category
            assert found["query"] == args["query"]
            assert found["metadata_only"] is True
            assert found["results"][0]["content_read"] is False
            assert found["results"][0]["url"] == f"https://{result_host}/guide"
            assert found["category_seed_query_applied"] is (not domains)
        suffix = f" site:{domains[0]}" if domains else " (site:ac.kr OR site:adiga.kr OR site:kcue.or.kr)"
        assert calls == [(args["query"] + suffix, 3)] * 2
        assert _OPERATIONS["search_web"][:2] == ("/api/web/search", "WebInput")
    finally:
        await service.aclose()


@pytest.mark.parametrize("category", NEW_CATEGORIES)
def test_cli_preserves_korean_query_category_and_explicit_domain(monkeypatch, tmp_path, capsys, category):
    calls = []

    class Stub:
        def __init__(self, settings):
            pass

        async def search_web(self, **kwargs):
            calls.append(kwargs)
            return {"metadata_only": True}

        async def aclose(self):
            pass

    monkeypatch.setattr(server, "CrawlerService", Stub)
    monkeypatch.setattr(Settings, "from_env", lambda: Settings(db_path=tmp_path / "unused.db"))
    monkeypatch.setattr(sys, "argv", ["crawler", "web", "한국어 공식 자료", "--category", category,
                                    "--domains", "snu.ac.kr", "--limit", "3"])
    server.main()
    assert calls == [{"query": "한국어 공식 자료", "category": category, "domains": ["snu.ac.kr"], "limit": 3}]
    assert json.loads(capsys.readouterr().out)["metadata_only"] is True


def test_desktop_web_categories_match_public_schema():
    from html.parser import HTMLParser

    class Categories(HTMLParser):
        def __init__(self):
            super().__init__()
            self.in_categories = False
            self.values = []

        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if tag == "select":
                self.in_categories = attrs.get("id") == "web-category"
            if tag == "option" and self.in_categories:
                self.values.append(attrs["value"])

        def handle_endtag(self, tag):
            if tag == "select":
                self.in_categories = False

    parser = Categories()
    html = (Path(server.__file__).parent / "desktop" / "static" / "index.html").read_text(encoding="utf-8")
    parser.feed(html)
    assert set(parser.values) == set(CATEGORY_SOURCES)
    assert '<option value="admissions">한국 대학 공식·입학정보</option>' in html
