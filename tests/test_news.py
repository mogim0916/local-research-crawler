from __future__ import annotations

import asyncio
import json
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
    assert response["results"][0]["source_engine"] == "rss:science.example"
    assert any("ddgs: request failed (RuntimeError)" in w for w in response["warnings"])
    assert not any("upstream unavailable" in w for w in response["warnings"])
    assert response["status"] == "partial"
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
    assert enriched["extraction_engine"] == "markdownify:generic"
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


SECRET = "https://www.bing.com/news/search?q=x&key=SECRET-TOKEN Proxy-Authorization: Basic abc"
SEARX_URL = "http://searx.internal.example:8080"


def failing(exc):
    async def engine(*args):
        raise exc

    return engine


def returning(rows):
    calls = []

    async def engine(*args):
        calls.append(args)
        return rows

    return engine, calls


@pytest.mark.asyncio
async def test_engine_failure_is_sanitized_and_never_a_valid_empty_result(monkeypatch):
    search = NewsSearch(None, unused_scrape)
    monkeypatch.setattr(search, "_search_ddgs", failing(RuntimeError(SECRET)))
    response = await search.search("research", fetch_body=False)
    rendered = json.dumps(response)
    assert "SECRET-TOKEN" not in rendered and "bing.com" not in rendered
    assert response["results"] == []
    assert response["status"] == "error"
    assert response["sources"] == [
        {"source": "ddgs", "status": "error", "error_type": "RuntimeError"}
    ]
    assert response["warnings"][0].startswith(
        "ddgs: request failed (RuntimeError); not a valid empty result."
    )


@pytest.mark.asyncio
async def test_feed_failure_hides_configured_feed_url_and_reports_status(monkeypatch):
    class BrokenFetcher:
        async def fetch(self, url):
            raise OSError(f"cannot reach {url}")

    feed_url = "https://private-feed.example/rss?token=SECRET-TOKEN"
    search = NewsSearch(BrokenFetcher(), unused_scrape, rss_urls=(feed_url,))
    engine, _ = returning([{"url": "https://example.com/a", "title": "Engine item", "date": recent()}])
    monkeypatch.setattr(search, "_search_ddgs", engine)
    response = await search.search("engine", fetch_body=False)
    rendered = json.dumps(response)
    assert "SECRET-TOKEN" not in rendered and "/rss" not in rendered
    assert "rss:private-feed.example: request failed (OSError)" in response["warnings"][0]
    assert response["status"] == "partial"
    assert [(s["source"], s["status"]) for s in response["sources"]] == [
        ("ddgs", "ok"),
        ("rss:private-feed.example", "error"),
    ]


@pytest.mark.asyncio
async def test_feed_warnings_and_duplicate_hosts_do_not_expose_full_urls(monkeypatch):
    current = format_datetime(datetime.now(UTC) - timedelta(hours=2))
    feed = f"""<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
      <item><title>space news</title><link>https://a.example/1</link></item>
      <item><title>space news today</title><link>https://a.example/2</link><pubDate>{current}</pubDate></item>
    </channel></rss>""".encode()
    urls = ("https://a.example/feed?key=SECRET-TOKEN", "https://a.example/other")
    search = NewsSearch(FeedFetcher(feed), unused_scrape, rss_urls=urls)
    monkeypatch.setattr(search, "_search_ddgs", returning([])[0])
    response = await search.search("space news", fetch_body=False)
    assert "SECRET-TOKEN" not in json.dumps(response)
    assert [s["source"] for s in response["sources"]] == ["ddgs", "rss:a.example", "rss:a.example#2"]
    assert response["status"] == "ok"
    assert any(w.startswith("rss:a.example: omitted 1 matching") for w in response["warnings"])


@pytest.mark.asyncio
async def test_success_with_no_news_is_status_ok(monkeypatch):
    search = NewsSearch(None, unused_scrape)
    monkeypatch.setattr(search, "_search_ddgs", returning([])[0])
    response = await search.search("nothing", fetch_body=False)
    assert response["results"] == [] and response["status"] == "ok"
    assert response["sources"] == [{"source": "ddgs", "status": "ok", "result_count": 0}]


@pytest.mark.asyncio
@pytest.mark.parametrize("exc", [RuntimeError(SECRET), TimeoutError(SECRET)])
async def test_lite_falls_back_to_configured_searxng_and_labels_it(monkeypatch, exc):
    search = NewsSearch(None, unused_scrape, searxng_url=SEARX_URL)
    searx, calls = returning(
        [{"url": "https://news.example/s", "title": "Fallback item", "date": recent()}]
    )
    monkeypatch.setattr(search, "_search_ddgs", failing(exc))
    monkeypatch.setattr(search, "_search_searxng", searx)
    response = await search.search("research", fetch_body=False)
    assert len(calls) == 1 and calls[0][0] == "research"
    assert [r["source_engine"] for r in response["results"]] == ["searxng"]
    assert response["status"] == "ok"
    assert any(
        f"ddgs failed ({type(exc).__name__})" in w and "SearXNG fallback" in w
        for w in response["warnings"]
    )
    assert [(s["source"], s["status"]) for s in response["sources"]] == [
        ("ddgs", "error"),
        ("searxng", "ok"),
    ]
    rendered = json.dumps(response)
    assert "SECRET-TOKEN" not in rendered and "searx.internal" not in rendered


@pytest.mark.asyncio
async def test_lite_fallback_also_failing_reports_both_types_and_error_status(monkeypatch):
    search = NewsSearch(None, unused_scrape, searxng_url=SEARX_URL)
    monkeypatch.setattr(search, "_search_ddgs", failing(RuntimeError(SECRET)))
    monkeypatch.setattr(
        search, "_search_searxng", failing(httpx.ConnectError(f"{SEARX_URL} refused"))
    )
    response = await search.search("research", fetch_body=False)
    assert response["status"] == "error" and response["results"] == []
    text = " ".join(response["warnings"])
    assert "RuntimeError" in text and "ConnectError" in text
    assert [(s["source"], s["error_type"]) for s in response["sources"]] == [
        ("ddgs", "RuntimeError"),
        ("searxng", "ConnectError"),
    ]
    rendered = json.dumps(response)
    assert "SECRET-TOKEN" not in rendered and "searx.internal" not in rendered


@pytest.mark.asyncio
async def test_lite_without_searxng_has_no_fallback_and_gives_hint(monkeypatch):
    search = NewsSearch(None, unused_scrape)
    searx, calls = returning([])
    monkeypatch.setattr(search, "_search_ddgs", failing(RuntimeError(SECRET)))
    monkeypatch.setattr(search, "_search_searxng", searx)
    response = await search.search("research", fetch_body=False)
    assert calls == [] and response["status"] == "error"
    warning = response["warnings"][0]
    assert "SEARXNG_URL" in warning and "search_literature" in warning
    assert "search_public_documents" in warning and "SECRET-TOKEN" not in warning


@pytest.mark.asyncio
async def test_full_profile_failure_is_unchanged_without_fallback_or_hint(monkeypatch):
    search = NewsSearch(None, unused_scrape, profile="full", searxng_url=SEARX_URL)
    ddgs, ddgs_calls = returning([])
    monkeypatch.setattr(search, "_search_ddgs", ddgs)
    monkeypatch.setattr(search, "_search_searxng", failing(RuntimeError(SECRET)))
    response = await search.search("research", fetch_body=False)
    assert ddgs_calls == []
    assert response["status"] == "error"
    assert response["warnings"] == [
        "searxng: request failed (RuntimeError); not a valid empty result."
    ]
    assert [s["source"] for s in response["sources"]] == ["searxng"]


@pytest.mark.asyncio
async def test_full_without_searxng_is_unconfigured_status_not_empty_news():
    response = await NewsSearch(None, unused_scrape, profile="full").search(
        "science", fetch_body=False
    )
    assert response["status"] == "error"
    assert response["sources"] == [{"source": "searxng", "status": "unconfigured"}]
