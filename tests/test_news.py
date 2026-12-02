from __future__ import annotations

import asyncio
import sys
import types
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from types import SimpleNamespace

import httpx
import pytest

from local_crawler.news import NewsSearch


def recent(hours: int = 1) -> str:
    return (datetime.now(UTC) - timedelta(hours=hours)).isoformat()


async def unused_scrape(*args, **kwargs):
    raise AssertionError("body should not be requested")


class FeedFetcher:
    def __init__(self, content: bytes):
        self.content = content
        self.urls = []

    async def fetch(self, url):
        self.urls.append(url)
        return SimpleNamespace(content=self.content, url=url, content_type="application/rss+xml")


@pytest.mark.asyncio
async def test_deduplicates_sorts_and_preserves_source(monkeypatch):
    search = NewsSearch(None, unused_scrape)

    async def engine(*args):
        return [
            {
                "url": "https://news.example/a?utm_source=x",
                "title": "Korean space launch passes tests",
                "date": recent(2),
            },
            {
                "url": "https://news.example/a",
                "title": "Duplicate URL separate wording",
                "date": recent(3),
            },
            {
                "url": "https://syndicated.example/b",
                "title": "Korean space launch passes tests today",
                "date": recent(3),
            },
            {
                "url": "https://news.example/new",
                "title": "Battery research breakthrough announced",
                "date": recent(1),
            },
            {
                "url": "https://news.example/old",
                "title": "Stale report is ignored",
                "date": recent(100),
            },
            {"url": "file:///secret", "title": "Invalid URL ignored", "date": recent(1)},
            {
                "url": "https://user:password@news.example/a",
                "title": "Credentials ignored",
                "date": recent(1),
            },
            {"url": "", "title": "No link ignored", "date": recent(1)},
        ]

    monkeypatch.setattr(search, "_search_ddgs", engine)
    response = await search.search("research", fetch_body=False)
    assert [r["url"] for r in response["results"]] == [
        "https://news.example/new",
        "https://news.example/a",
    ]
    assert all(r["source_engine"] == "ddgs" for r in response["results"])
    assert all(r["date_known"] for r in response["results"])
    assert response["warnings"] == []


@pytest.mark.asyncio
async def test_rss_survives_engine_failure_and_filters_query_and_dates(monkeypatch):
    current = format_datetime(datetime.now(UTC) - timedelta(hours=2))
    old = format_datetime(datetime.now(UTC) - timedelta(days=7))
    feed = f"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>Science</title><link>https://science.example/</link>
      <description>Research updates</description>
      <item><title>우주 연구 새 소식</title><link>https://science.example/recent</link><pubDate>{current}</pubDate></item>
      <item><title>우주 연구 지난 소식</title><link>https://science.example/old</link><pubDate>{old}</pubDate></item>
      <item><title>우주 연구 날짜 없음</title><link>https://science.example/no-date</link></item>
      <item><title>주식 시장 정보</title><link>https://science.example/unrelated</link><pubDate>{current}</pubDate></item>
    </channel></rss>""".encode()
    fetcher = FeedFetcher(feed)
    search = NewsSearch(fetcher, unused_scrape, rss_urls=("https://science.example/rss",))

    async def engine(*args):
        raise RuntimeError("upstream unavailable")

    monkeypatch.setattr(search, "_search_ddgs", engine)
    response = await search.search("우주 연구", fetch_body=False)
    assert [r["url"] for r in response["results"]] == ["https://science.example/recent"]
    assert response["results"][0]["source_engine"].startswith("rss:")
    assert any("upstream unavailable" in w for w in response["warnings"])
    assert any("publication date" in w for w in response["warnings"])
    assert fetcher.urls == ["https://science.example/rss"]


@pytest.mark.asyncio
async def test_unknown_engine_date_is_explicit(monkeypatch):
    search = NewsSearch(None, unused_scrape)

    async def engine(*args):
        return [
            {
                "url": "https://example.com/news",
                "title": "Undated engine result",
                "date": "uncertain",
            }
        ]

    monkeypatch.setattr(search, "_search_ddgs", engine)
    response = await search.search("news", fetch_body=False)
    assert response["results"][0]["published_at"] is None
    assert response["results"][0]["date_known"] is False
    assert response["warnings"]


@pytest.mark.asyncio
async def test_body_enrichment_is_bounded_and_partial_errors_reported(monkeypatch):
    active = 0
    peak = 0
    calls = []

    async def scrape(url, **kwargs):
        nonlocal active, peak
        calls.append(kwargs)
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0.01)
            if url.endswith("/0"):
                raise ValueError("robots disallows article")
            return {"markdown": "x" * 7000, "cached": True, "engine": "trafilatura"}
        finally:
            active -= 1

    search = NewsSearch(None, scrape)

    async def engine(*args):
        return [
            {"url": f"https://example.com/{i}", "title": f"unique{i}", "date": recent(i + 1)}
            for i in range(8)
        ]

    monkeypatch.setattr(search, "_search_ddgs", engine)
    response = await search.search("research", limit=8)
    assert len(response["results"]) == 8
    assert peak == 3
    assert "robots disallows" in response["results"][0]["fetch_error"]
    enriched = response["results"][1]
    assert len(enriched["markdown"]) == 6000
    assert enriched["body_truncated"] is True
    assert enriched["cached"] is True
    assert enriched["source_engine"] == "ddgs"
    assert enriched["extraction_engine"] == "trafilatura"
    assert all(c == {"mode": "static", "ttl_hours": 1} for c in calls)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kwargs",
    [
        {"query": ""},
        {"query": "x" * 301},
        {"query": "x", "limit": 0},
        {"query": "x", "limit": 21},
        {"query": "x", "limit": True},
        {"query": "x", "time_range": "year"},
    ],
)
async def test_rejects_invalid_input(kwargs):
    with pytest.raises(ValueError):
        await NewsSearch(None, unused_scrape).search(**kwargs)


@pytest.mark.asyncio
async def test_ddgs_arguments_match_api(monkeypatch):
    seen = {}

    class FakeDDGS:
        def __init__(self, **kwargs):
            seen["constructor"] = kwargs

        def news(self, query, **kwargs):
            seen["query"] = query
            seen["kwargs"] = kwargs
            return [
                {
                    "title": "A science discovery",
                    "url": "https://example.com/item",
                    "date": recent(),
                }
            ]

    module = types.ModuleType("ddgs")
    module.DDGS = FakeDDGS
    monkeypatch.setitem(sys.modules, "ddgs", module)
    response = await NewsSearch(None, unused_scrape).search(
        "science", time_range="week", limit=20, fetch_body=False
    )
    assert seen == {
        "constructor": {"timeout": 10},
        "query": "science",
        "kwargs": {"timelimit": "w", "max_results": 50},
    }
    assert len(response["results"]) == 1


@pytest.mark.asyncio
async def test_full_without_searxng_reports_failure():
    response = await NewsSearch(None, unused_scrape, profile="full").search(
        "science", fetch_body=False
    )
    assert response["results"] == []
    assert "SEARXNG_URL" in response["warnings"][0]


def test_searxng_operator_url_rejects_credentials():
    with pytest.raises(ValueError, match="without credentials"):
        NewsSearch(None, unused_scrape, searxng_url="https://user:password@example.com")


@pytest.mark.asyncio
async def test_searxng_uses_configured_endpoint_and_normalizes_result(monkeypatch):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "url": "https://news.example/article",
                        "title": "SearXNG science report",
                        "publishedDate": recent(),
                        "content": "<b>Readable</b> snippet",
                    }
                ]
            },
        )

    client = httpx.AsyncClient

    def mock_client(**kwargs):
        assert kwargs["trust_env"] is False
        assert kwargs["follow_redirects"] is False
        return client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr("local_crawler.news.httpx.AsyncClient", mock_client)
    search = NewsSearch(None, unused_scrape, profile="full", searxng_url="http://127.0.0.1:8080")
    response = await search.search("science", time_range="week", fetch_body=False)
    assert requests[0].url.path == "/search"
    assert dict(requests[0].url.params) == {
        "q": "science",
        "categories": "news",
        "time_range": "week",
        "format": "json",
    }
    assert response["results"][0]["source_engine"] == "searxng"
    assert response["results"][0]["snippet"] == "Readable snippet"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,body", [(302, b""), (200, b"x" * (2 * 1024 * 1024 + 1))], ids=["redirect", "oversized"]
)
async def test_searxng_redirect_and_large_response_reported(monkeypatch, status, body):
    client = httpx.AsyncClient
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            status, content=body, headers={"location": "http://untrusted.example"}
        )
    )
    monkeypatch.setattr(
        "local_crawler.news.httpx.AsyncClient",
        lambda **kwargs: client(transport=transport, **kwargs),
    )
    search = NewsSearch(None, unused_scrape, profile="full", searxng_url="http://127.0.0.1:8080")
    response = await search.search("science", fetch_body=False)
    assert response["results"] == []
    assert response["warnings"]
