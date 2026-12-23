"""Path filtering with a real SafeFetcher, synthetic DNS/HTTP and an isolated archive."""

import asyncio
from hashlib import sha256
import json
import sys
from urllib.parse import quote

from fastapi.testclient import TestClient
from fastmcp import Client
import httpx
import pytest
from test_service import FakeFetcher, article_html

from local_crawler import server
from local_crawler.config import Settings
from local_crawler.desktop.logs import Redactor
from local_crawler.desktop.proxy import OperationProxy
from local_crawler.network import SafeFetcher
from local_crawler.service import CrawlerService

HOST = "docs.example"
ORIGIN = "https://" + HOST
ROOT = ORIGIN + "/docs/"
TOKEN = "synthetic-crawl-path-test-token-123456789"


def xml(*paths, index=False):
    group, item = ("sitemapindex", "sitemap") if index else ("urlset", "url")
    rows = "".join(f"<{item}><loc>{ORIGIN}{path}</loc></{item}>" for path in paths)
    return f"<{group}>{rows}</{group}>".encode()


def refresh(path):
    return f'<html><head><meta http-equiv="refresh" content="0;url={path}"></head></html>'.encode()


@pytest.fixture
async def site(tmp_path):
    routes = {"/robots.txt": b"User-agent: *\nAllow: /\n", "/sitemap.xml": xml()}
    calls = []

    async def resolve(host, port):
        if (host, port) != (HOST, 443):
            pytest.fail("Unexpected origin")
        return ["93.184.216.34"]

    def respond(request):
        target = request.url.raw_path.decode()
        calls.append(target)
        if request.headers["host"] != HOST or "authorization" in request.headers:
            pytest.fail("Unexpected request headers")
        value = routes.get(target)
        if isinstance(value, str):
            return httpx.Response(302, headers={"location": value})
        if value is None:
            return httpx.Response(404)
        mime = "application/xml" if target.endswith(".xml") else "text/html; charset=utf-8"
        return httpx.Response(200, headers={"content-type": mime}, content=value)

    async with httpx.MockTransport(respond) as transport:
        fetcher = SafeFetcher(interval=0, resolver=resolve, transport=transport)
        service = CrawlerService(Settings(db_path=tmp_path / "archive.db", bearer_token=TOKEN), fetcher=fetcher)
        try:
            yield service, routes, calls
        finally:
            await service.aclose()


async def test_links_use_case_sensitive_path_boundaries_and_keep_meaningful_queries(site):
    service, routes, calls = site
    routes["/docs/api/start"] = article_html(links=[
        "/docs/api/private", "/docs/api/private/child?lang=en", "/docs/api/%70rivate",
        "/docs/api/private-copy", "/docs/apiary", "/docs/API", "/docs-other/api",
        "/docs/api/one?lang=ko&utm_source=x#heading", "/docs/other",
        "http://docs.example/docs/api/leak", "https://user:pw@docs.example/docs/api/leak",
        "https://docs.example:8080/docs/api/leak", "https://outside.example/docs/api/leak",
    ])
    routes["/docs/api/one?lang=ko"] = routes["/docs/api/private-copy"] = article_html()
    result = await service.crawl_docs(ROOT + "api/start", url_prefix=ROOT, max_depth=1,
                                      include_paths=["/docs/api/", "/docs-other"],
                                      exclude_paths=["/docs/api/%70rivate"])
    assert calls == ["/robots.txt", "/sitemap.xml", "/docs/api/start",
                     "/docs/api/one?lang=ko", "/docs/api/private-copy"]
    assert result["attempted"] == result["saved"] == 3
    assert result["path_filter"]["omitted_candidates"]["excluded"] == 3
    assert service.archive.get(ROOT + "api/private", 3600) is None


@pytest.mark.parametrize("options", [{}, {"include_paths": ["/docs"]}])
async def test_crawl_preview_pins_complete_extraction_for_offline_reading(site, options):
    service, routes, calls = site
    routes["/docs/"] = article_html()
    for cache in (False, True):
        row, = (await service.crawl_docs(ROOT, max_depth=0, **options))["results"]
        assert bool(row["cached"]) is cache
        content = service.archive.get(ROOT, 3600)["markdown"]
        assert len(content) == row["total_chars"]
        assert sha256(content.encode()).hexdigest() == row["content_sha256"]
        assert row["excerpt"] == content[:500]
        expected = {"url": row["url"], "expected_content_sha256": row["content_sha256"]}
        assert service.read_archive(**expected)["markdown"].startswith(row["excerpt"])
    service.archive.save({"url": ROOT, "title": "Other edition", "markdown": "Changed",
                          "engine": "text"})
    with pytest.raises(ValueError):
        service.read_archive(**expected)
    assert calls == ["/robots.txt", "/docs/"]


async def test_narrower_include_skips_start_and_uses_only_allowed_sitemap_seeds(site):
    service, routes, calls = site
    page = quote("/docs/안내")
    routes["/sitemap.xml"] = xml("/docs", "/docs/draft", "/docs/old", page, page + "/deeper",
                                 "/docs/live", "/docs-extra", "/docs/live-private")
    routes[page] = article_html()
    result = await service.crawl_docs(ROOT, max_depth=1, include_paths=["/docs/안내", "/docs/live", "/docs/old"],
                                      exclude_paths=["/docs/old/"])
    assert calls == ["/robots.txt", "/sitemap.xml", page, "/docs/live"]
    assert result["attempted"] == 2 and result["saved"] == 1
    assert "404" in result["results"][1]["error"]
    assert result["path_filter"]["start_url_included"] is False
    assert "max_depth" in result["path_filter"]["limits_reached"]
    assert any("start_url" in message for message in result["warnings"])


async def test_empty_intersection_and_depth_zero_read_nothing(site):
    service, _, calls = site
    for kwargs in ({"exclude_paths": ["/docs"]}, {"include_paths": ["/other"]},
                   {"include_paths": ["/docs/guide"], "exclude_paths": ["/docs/guide"]},
                   {"max_depth": 0, "include_paths": ["/docs/sub"]}, {"exclude_paths": ["/"]}):
        result = await service.crawl_docs(ROOT, **kwargs)
        assert result["attempted"] == result["saved"] == 0
        assert result["path_filter"]["start_url_included"] is False and result["warnings"]
    assert not calls


async def test_sitemap_index_guards_child_requests_redirects_and_supplemental_seed(site):
    service, routes, calls = site
    routes["/sitemap.xml"] = xml("/outside.xml", "/docs/private.xml", "/docs/live/draft/map.xml",
                                 "/docs/live/current.xml", "/docs/live/moved.xml", index=True)
    routes["/docs/live/current.xml"] = xml("/docs/live/a", "/docs/live/draft/a", "/docs/private")
    routes["/docs/live/moved.xml"] = "/docs/live/draft/forbidden.xml"
    routes["/docs/live/a"] = article_html()
    result = await service.crawl_docs(ROOT, include_paths=["/docs/live"], exclude_paths=["/docs/live/draft"])
    assert calls == ["/robots.txt", "/sitemap.xml", "/docs/live/current.xml",
                     "/docs/live/moved.xml", "/docs/live/a"]
    assert result["attempted"] == result["saved"] == 1
    assert result["sitemap_discovery"]["requests"] == 3
    assert result["sitemap_discovery"]["errors"][0]["status"] == "redirect_out_of_scope"
    assert result["path_filter"]["omitted_candidates"]["excluded"] == 1
    assert result["path_filter"]["omitted_sitemaps"] == {"excluded": 1, "outside_prefix": 1, "not_included": 1}


async def test_sitemap_meta_exception_is_fixed_and_can_be_excluded(site):
    service, routes, calls = site
    routes["/docs/"] = article_html()
    routes["/sitemap.xml"] = "/docs/denied"
    first = await service.crawl_docs(ROOT, exclude_paths=["/docs/denied"])
    assert calls == ["/robots.txt", "/sitemap.xml", "/docs/"]
    assert first["saved"] == 1 and any("scope" in message for message in first["warnings"])
    calls.clear()
    second = await service.crawl_docs(ROOT, exclude_paths=["/sitemap.xml"])
    assert not calls and second["results"][0]["cached"] is True
    assert any("Sitemap skipped" in message for message in second["warnings"])


@pytest.mark.parametrize("hop", ["redirect", "refresh", "refresh_redirect", "redirect_refresh"])
async def test_forbidden_destination_blocked_before_request_or_archive(site, hop):
    service, routes, calls = site
    denied = "/docs/%73ecret/file"
    target = "/docs/first" if "_" in hop else denied
    routes["/docs/"] = target if hop.startswith("redirect") else refresh(target)
    routes["/docs/first"] = denied if hop.endswith("redirect") else refresh(denied)
    routes[denied] = article_html(marker="Nevervisitedsecret")
    result = await service.crawl_docs(ROOT, max_depth=0, exclude_paths=["/docs/secret"])
    assert calls == ["/robots.txt", "/docs/"] + (["/docs/first"] if "_" in hop else [])
    assert result["saved"] == 0 and "scope" in result["results"][0]["error"]
    assert service.archive.get(ROOT, 3600) is None and not service.search_archive("Nevervisitedsecret")
    # A call-local guard must be released even on failure.
    assert "Nevervisitedsecret" in (await service.scrape_url(ROOT))["title"]


async def test_ambiguous_discovered_paths_are_never_fetched(site):
    service, routes, calls = site
    bad = ["%252Fsecret", "%2Fsecret", "%5Csecret", "%3Fsecret", "%2e%2e/secret",
           "secret%3bextra=1", "%FF", "%00", "nested//slash", "%2573ecret", "%ZZ"]
    routes["/sitemap.xml"] = xml(*["/docs/" + raw for raw in bad])
    routes["/docs/"] = article_html()
    result = await service.crawl_docs(ROOT, max_depth=5, exclude_paths=["/docs/secret"])
    assert calls == ["/robots.txt", "/sitemap.xml", "/docs/"]
    assert result["saved"] == 1
    assert sum(result["path_filter"]["omitted_candidates"].values()) == len(bad)


async def test_filtered_redirect_still_checks_robots_and_blocks_policy_escape(site):
    service, routes, calls = site
    routes["/robots.txt"] = "/docs/denied"
    result = await service.crawl_docs(ROOT, max_depth=0, exclude_paths=["/docs/denied"])
    assert result["saved"] == 0 and calls == ["/robots.txt"]
    routes["/robots.txt"] = b"User-agent: *\nDisallow: /docs/restricted\n"
    routes["/docs/"] = "/docs/restricted"
    result = await service.crawl_docs(ROOT, max_depth=0, include_paths=["/docs"])
    assert calls == ["/robots.txt", "/robots.txt", "/docs/"]
    assert result["saved"] == 0 and "robots" in result["results"][0]["error"]


@pytest.mark.parametrize("intermediate", [False, True])
async def test_cache_cannot_replay_excluded_final_or_refresh_intermediate(site, intermediate):
    service, routes, calls = site
    routes["/docs/"] = refresh("/docs/private")
    routes["/docs/private"] = refresh("/docs/final") if intermediate else article_html(marker="Storedsecret")
    routes["/docs/final"] = article_html(marker="Storedsecret")
    await service.scrape_url(ROOT)
    before = service.archive.get_stored(ROOT, 3600)
    calls.clear()
    result = await service.crawl_docs(ROOT, max_depth=0, exclude_paths=["/docs/private"])
    assert not calls and result["saved"] == 0
    assert "scope" in result["results"][0]["error"] and "Storedsecret" not in str(result)
    assert service.archive.get_stored(ROOT, 3600) == before


async def test_injected_fetcher_final_url_checked_before_storage(tmp_path):
    fetcher = FakeFetcher()
    service = CrawlerService(Settings(db_path=tmp_path / "test.db"), fetcher=fetcher)
    try:
        fetcher.add(ROOT, article_html(), final_url=ROOT + "private")
        result = await service.crawl_docs(ROOT, max_depth=0, exclude_paths=["/docs/private"])
        assert "scope" in result["results"][0]["error"] and not result["saved"]
        assert service.archive.get_stored(ROOT, 3600) is None
    finally:
        await service.aclose()


async def test_invalid_paths_fail_closed_before_network(site):
    service, _, calls = site
    bad = ["", "docs", " /docs", "//host/docs", "/a//b", "/a/.", "/a/..", "/%2e%2e",
           "/a?b", "/a#b", "/a;b=1", "/a\\b", "/a%2Fb", "/a%255cb", "/a%zz", "/%ff",
           "/a%00", "/a\tb", "/docs/*", "/docs/.*", "/docs/[0-9]", "/a／b", ROOT, "/" + "x" * 512]
    for value in [[], "/docs", [None], [1], [b"/docs"], ["/docs"] * 17, *([raw] for raw in bad)]:
        for field in ("include_paths", "exclude_paths"):
            with pytest.raises(ValueError):
                await service.crawl_docs(ROOT, **{field: value})
    for root in (ROOT + "../docs/", ROOT + "%2E%2E/dir", "https://user:pw@docs.example/docs/"):
        with pytest.raises(ValueError):
            await service.crawl_docs(root, include_paths=["/"])
    assert not calls


ARGS = {"start_url": ROOT, "include_paths": ["/docs"], "exclude_paths": ["/docs/"], "max_depth": 0}


async def test_mcp_path_bounds_and_exclusion(site):
    service, _, calls = site
    async with Client(server.build_mcp(service)) as client:
        tool = next(item for item in await client.list_tools() if item.name == "crawl_docs")
        for field in ("include_paths", "exclude_paths"):
            constraint = tool.inputSchema["properties"][field]["anyOf"][0]
            assert constraint["maxItems"] == 16 and constraint["items"]["maxLength"] == 512
            invalid = await client.call_tool("crawl_docs", {**ARGS, field: ["../"]}, raise_on_error=False)
            assert invalid.is_error
        result = await client.call_tool("crawl_docs", ARGS)
        assert result.data["path_filter"]["start_url_included"] is False
    assert not calls


async def test_rest_path_bounds_and_authentication(site):
    service, _, calls = site
    auth = {"Authorization": "Bearer " + TOKEN}
    with TestClient(server.create_http_app(service.settings, service), base_url="http://localhost") as client:
        assert client.post("/api/crawl", json=ARGS).status_code == 401
        assert client.post("/api/crawl", json=ARGS, headers={**auth, "Origin": ORIGIN}).status_code == 403
        for value in ([], ["/docs"] * 17, ["/" + "a" * 512], [123], "/docs"):
            bad = {**ARGS, "include_paths": value}
            assert client.post("/api/crawl", json=bad, headers=auth).status_code == 422
        response = client.post("/api/crawl", json=ARGS, headers=auth)
        assert response.status_code == 200 and response.json()["path_filter"]["start_url_included"] is False
    assert not calls


def test_cli_paths_forward_repeated_flags(monkeypatch, tmp_path, capsys):
    settings = Settings(db_path=tmp_path / "cli.db")
    monkeypatch.setattr(Settings, "from_env", lambda: settings)
    fetcher = FakeFetcher()
    monkeypatch.setattr(server, "CrawlerService", lambda conf: CrawlerService(conf, fetcher=fetcher))
    monkeypatch.setattr(sys, "argv", ["local-crawler", "crawl", ROOT, "--include-paths", "/docs", "/other",
                                     "--exclude-paths", "/docs", "--exclude-paths", "/docs2", "--max-depth", "0"])
    server.main()
    result = json.loads(capsys.readouterr().out)
    assert not fetcher.calls and result["path_filter"]["omitted_candidates"] == {"excluded": 1}


async def test_limit_reporting_and_encoded_prefix_cannot_reduce_depth(site, monkeypatch):
    service, routes, calls = site
    routes["/sitemap.xml"] = xml("/docs/a", "/docs/a/b", "/docs/z", "/docs/zz")
    routes["/docs/"] = routes["/docs/a"] = article_html()
    monkeypatch.setattr("local_crawler.devdocs.MAX_SITEMAP_URLS", 3)
    result = await service.crawl_docs(ROOT, url_prefix=ORIGIN + "/%64%6f%63%73",
                                      include_paths=["/"], max_depth=1, max_pages=2)
    assert calls == ["/robots.txt", "/sitemap.xml", "/docs/", "/docs/a"]
    assert set(result["path_filter"]["limits_reached"]) == {"sitemap_url_limit", "max_depth", "max_pages"}


async def test_redirect_guards_are_task_local_and_only_apply_to_filtered_crawls(site):
    service, routes, calls = site
    routes["/docs/start-a"] = routes["/docs/start-b"] = "/docs/target"
    routes["/docs/target"] = article_html()
    blocked, allowed = await asyncio.gather(
        service.crawl_docs(ROOT + "start-a", url_prefix=ROOT, max_depth=0, exclude_paths=["/docs/target"]),
        service.crawl_docs(ROOT + "start-b", url_prefix=ROOT, max_depth=0, include_paths=["/docs"]),
    )
    assert blocked["saved"] == 0 and allowed["saved"] == 1
    assert allowed["results"][0]["final_url"] == ROOT + "target"
    assert calls.count("/docs/target") == 1
    regular = await service.crawl_docs(ROOT + "start-a", url_prefix=ROOT, max_depth=0)
    assert regular["saved"] == 1 and "path_filter" not in regular
    assert calls.count("/docs/target") == 2


async def test_desktop_proxy_preserves_filtered_paths(site):
    service, _, calls = site
    app = server.create_http_app(service.settings, service)
    proxy = OperationProxy(8765, TOKEN, Redactor([TOKEN]), transport=httpx.ASGITransport(app=app))
    try:
        result, status = await proxy.call("crawl_docs", ARGS)
        assert status == 200 and result["path_filter"]["omitted_candidates"] == {"excluded": 1}
        assert not calls
    finally:
        await proxy.aclose()
