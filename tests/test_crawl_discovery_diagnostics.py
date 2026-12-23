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
