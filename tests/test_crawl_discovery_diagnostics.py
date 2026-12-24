"""Crawl integration preserves bounded discovery diagnostics; generated sources only."""
import pytest

from local_crawler.config import Settings
from local_crawler.network import CrawlerNetworkError
from local_crawler.service import CrawlerService
from test_service import FakeFetcher, article_html


@pytest.fixture
async def crawler(tmp_path):
    fetcher = FakeFetcher()
    instance = CrawlerService(Settings(db_path=tmp_path / "archive.db"), fetcher=fetcher)
    yield instance, fetcher
    await instance.aclose()


def seed_index(fetcher, count=1):
    origin = "https://example.org/"
    root = origin + "docs/"
    children = [origin + f"child-{n}.xml" for n in range(count)]
    index = "<sitemapindex>" + "".join(f"<sitemap><loc>{url}</loc></sitemap>" for url in children) + "</sitemapindex>"
    fetcher.add(origin + "sitemap.xml", index.encode(), "application/xml")
    fetcher.add(root, article_html())
    for n, child in enumerate(children):
        url = root + f"page-{n}"
        fetcher.add(child, f"<urlset><url><loc>{url}</loc></url></urlset>".encode(), "application/xml")
        fetcher.add(url, article_html())
    return root, children


async def test_crawl_sitemap_index_already_seeds_child_pages(crawler):
    instance, fetcher = crawler
    root, children = seed_index(fetcher)
    result = await instance.crawl_docs(root, max_depth=1)
    assert result["saved"] == 2
    assert [row["url"] for row in result["results"]] == [root, root + "page-0"]
    assert sum(url == children[0] for url, _ in fetcher.calls) == 1


@pytest.mark.parametrize("error,status", [
    ("Disallowed by robots.txt", "robots_disallowed"),
    ("Request exceeded time limit", "timeout"),
])
async def test_crawl_reports_failed_child_discovery(crawler, error, status):
    instance, fetcher = crawler
    root, children = seed_index(fetcher)
    fetcher.responses[children[0]] = CrawlerNetworkError(error, url=children[0], code=status)
    result = await instance.crawl_docs(root, max_depth=1)
    assert result["saved"] == 1
    assert any(status in warning for warning in result["warnings"])
    assert result["sitemap_discovery"]["errors"][0]["status"] == status
    assert result["sitemap_discovery"]["errors"][0]["url"] == children[0]


async def test_crawl_reports_discovery_limit_and_retains_successes(crawler):
    instance, fetcher = crawler
    root, children = seed_index(fetcher, count=7)
    result = await instance.crawl_docs(root, max_pages=15, max_depth=1)
    assert result["saved"] == 6
    assert result["sitemap_discovery"]["truncated"] is True
    assert "sitemap_child_limit" in result["sitemap_discovery"]["limits_reached"]
    assert any("sitemap_child_limit" in warning for warning in result["warnings"])
    assert not any(url in children[5:] for url, _ in fetcher.calls)


async def test_crawl_uses_llms_txt_without_a_sitemap(crawler):
    instance, fetcher = crawler
    origin, root = "https://example.org/", "https://example.org/docs/"
    fetcher.add(root, article_html())
    fetcher.add(root + "guide", article_html())
    fetcher.add(origin + "llms.txt", "- [안내](/docs/guide): 설명\n- [밖](/blog/x)\n- [딴 곳](https://o.example/docs/a)"
                .encode(), "text/plain")
    result = await instance.crawl_docs(root, max_depth=1)
    assert [row["url"] for row in result["results"]] == [root, root + "guide"]
    assert result["sitemap_discovery"]["errors"] == [
        {"url": origin + "sitemap.xml", "status": "http_error", "stage": "sitemap"}]
    fetcher.calls.clear()
    await instance.crawl_docs(root, max_depth=1, exclude_paths=["/docs/x"])
    assert origin + "llms.txt" not in [url for url, _ in fetcher.calls]     # filters allow only the fixed sitemap


async def test_crawl_knows_one_page_and_one_site_by_every_spelling(crawler):
    """www., http and a trailing slash name the same page, as in the crawl engine; other hosts and ports do not."""
    instance, fetcher = crawler
    origin, root = "https://example.org/", "https://example.org/docs/"
    fetcher.add(origin + "sitemap.xml", b"<urlset><url><loc>http://www.example.org/docs/a?x=1&y=2</loc></url></urlset>",
                "application/xml")
    fetcher.add(root, article_html(links=["http://example.org/docs/a?y=2&x=1", "https://www.example.org/docs/b/",
                                          "/docs/b", "https://sub.example.org/docs/c", "https://example.org:8443/docs/d",
                                          "http://www.example.org/other"]))
    fetcher.add(root + "a?x=1&y=2", article_html())
    fetcher.add(root + "b/", article_html())
    result = await instance.crawl_docs(root, max_depth=1)
    assert [row["url"] for row in result["results"]] == [root, root + "a?x=1&y=2", root + "b/"]
    assert all(url.startswith(origin) for url, _ in fetcher.calls)


def test_a_link_is_never_turned_from_https_into_http():
    from local_crawler.crawl_paths import site_link

    assert site_link("https://example.org/a", "http://example.org/", ["http://example.org/"]) is None
    assert site_link("http://www.example.org/a", "https://example.org/", ["https://example.org/"]) == "https://example.org/a"
    assert site_link("http://example.org/ab", "https://example.org/", ["https://example.org/a"]) is None
    assert site_link("javascript:x", "https://example.org/", ["https://example.org/"]) is None
