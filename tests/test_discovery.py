"""Web discovery stays metadata-only, scoped honestly, and bounded under cancellation."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import types
from urllib.parse import urlsplit

import httpx
import pytest

from local_crawler.discovery import CATEGORY_SOURCES, WebDiscovery, _Busy


class NoBodyFetcher:
    async def fetch(self, *args, **kwargs):
        raise AssertionError("Discovery must not fetch result-page bodies")


def result(url="https://example.edu/article", title="A research article", **fields):
    return {"href": url, "title": title, "body": "A useful search result.", **fields}


def mocked_engine(monkeypatch, discovery, rows):
    calls = []

    async def search(query, limit):
        calls.append((query, limit))
        return rows

    monkeypatch.setattr(discovery, "_search_ddgs", search)
    return calls


@pytest.mark.asyncio
async def test_metadata_only_results_normalize_urls_and_deduplicate(monkeypatch):
    discovery = WebDiscovery(NoBodyFetcher())
    mocked_engine(
        monkeypatch,
        discovery,
        [
            result("https://EXAMPLE.edu/article?utm_source=tracking#part"),
            result("https://example.edu/article", "Same URL duplicate"),
            result("https://example.edu/article?ref=meaningful", "A distinct referenced page"),
            result("file:///private.txt", "Local file is not a web result"),
            result("javascript:alert(1)", "Script URL"),
            result("https://user:password@example.edu/private", "Credentials URL"),
            {"href": "https://example.edu/untitled", "body": "No title"},
        ],
    )
    found = await discovery.search("research", limit=10)
    assert found["status"] == "ok"
    assert found["metadata_only"] is True
    assert found["query"] == "research"
    assert found["category"] == "all"
    assert found["source_engine"] == "ddgs"
    urls = [item["url"] for item in found["results"]]
    assert urls.count("https://example.edu/article") == 1
    assert "https://example.edu/article?ref=meaningful" in urls
    assert all(urlsplit(url).scheme in {"http", "https"} for url in urls)
    assert all(urlsplit(url).username is None for url in urls)
    for item in found["results"]:
        assert item["metadata_only"] is True
        assert item["content_read"] is False
        assert "markdown" not in item
        assert item["source_engine"] == "ddgs"


@pytest.mark.asyncio
async def test_explicit_domains_enforce_hostname_boundaries(monkeypatch):
    discovery = WebDiscovery(NoBodyFetcher())
    calls = mocked_engine(
        monkeypatch,
        discovery,
        [
            result("https://example.edu/article", "Exact host"),
            result("https://dept.example.edu/notes", "Subdomain"),
            result("https://example.edu.evil.test/deceptive", "Suffix bait"),
            result("https://notexample.edu/deceptive", "Prefix bait"),
            result("https://elsewhere.test/?target=example.edu", "Query bait"),
        ],
    )
    found = await discovery.search("research", domains=["EXAMPLE.edu", "example.edu."])
    assert found["requested_domains"] == ["example.edu"]
    assert {item["url"] for item in found["results"]} == {
        "https://example.edu/article",
        "https://dept.example.edu/notes",
    }
    assert "site:example.edu" in found["effective_query"]
    assert calls[0][0] == found["effective_query"]


@pytest.mark.asyncio
async def test_domains_use_idna_normalization(monkeypatch):
    discovery = WebDiscovery(NoBodyFetcher())
    mocked_engine(monkeypatch, discovery, [result("https://xn--bcher-kva.de/article")])
    found = await discovery.search("research", domains=["BÜCHER.DE"])
    assert found["requested_domains"] == ["xn--bcher-kva.de"]
    assert len(found["results"]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "domain",
    [
        "https://example.edu",
        "example.edu/path",
        "*.edu",
        "example.edu:443",
        "example.edu?x=1",
        "example.edu#part",
        "site:example.edu",
        "example.edu OR evil.test",
        "127.0.0.1",
        "::1",
        "2130706433",
        "localhost",
        "example..edu",
        "-example.edu",
        "example-.edu",
        "exa_mple.edu",
        "example.edu\nevil.test",
        "example.edu\\evil",
        "",
    ],
)
async def test_unsafe_domain_inputs_are_rejected_without_search(monkeypatch, domain):
    discovery = WebDiscovery(NoBodyFetcher())
    calls = mocked_engine(monkeypatch, discovery, [])
    with pytest.raises(ValueError):
        await discovery.search("research", domains=[domain])
    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kwargs",
    [
        {"query": ""},
        {"query": "x" * 501},
        {"query": "line\nbreak"},
        {"query": "x", "limit": 0},
        {"query": "x", "limit": 21},
        {"query": "x", "limit": True},
        {"query": "x", "domains": "example.edu"},
        {"query": "x", "domains": [1]},
        {"query": "x", "domains": [f"domain{i}.edu" for i in range(11)]},
        {"query": "x", "category": "unknown"},
    ],
)
async def test_invalid_search_options_are_rejected_without_network(monkeypatch, kwargs):
    discovery = WebDiscovery(NoBodyFetcher())
    calls = mocked_engine(monkeypatch, discovery, [])
    with pytest.raises(ValueError):
        await discovery.search(**kwargs)
    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("category", ["university", "government", "news", "technology", "policy", "admissions"])
async def test_category_narrows_engine_query_without_imposing_a_local_domain_filter(
    monkeypatch, category
):
    discovery = WebDiscovery(NoBodyFetcher())
    calls = mocked_engine(monkeypatch, discovery, [result("https://outside-seed.example/resource")])
    found = await discovery.search("research", category=category)
    assert found["category"] == category
    assert found["requested_domains"] == []
    assert found["category_sources"]
    assert isinstance(found["scope_note"], str) and found["scope_note"].strip()
    assert found["effective_query"] != found["query"]
    assert calls[0][0] == found["effective_query"]
    assert "site: operators that narrow the engine query" in found["scope_note"]
    assert "not an access allowlist" in found["scope_note"]
    assert "no local domain filter" in found["scope_note"]
    assert found["results"][0]["url"] == "https://outside-seed.example/resource"
    assert found["results"][0]["category"] == category


@pytest.mark.asyncio
@pytest.mark.parametrize("category", list(CATEGORY_SOURCES))
async def test_all_categories_keep_korean_query_and_send_the_declared_query_scope(monkeypatch, category):
    discovery = WebDiscovery(NoBodyFetcher())
    calls = mocked_engine(monkeypatch, discovery, [result()])
    query = "2027학년도 모집요강·개인정보 정책과 인공지능 기술"
    found = await discovery.search(query, category=category, limit=3)
    domains = [domain for _, domain in CATEGORY_SOURCES[category]]
    if category in {"government", "university"}:
        domains.insert(0, "go.kr" if category == "government" else "ac.kr")
    assert [site["domain"] for site in found["category_sources"]] == domains
    suffix = " (" + " OR ".join(f"site:{domain}" for domain in domains) + ")" if domains else ""
    assert calls == [(query + suffix, 3)]
    assert found["query"] == query
    assert found["category_seed_query_applied"] is bool(domains)
    assert found["metadata_only"] is True
    assert found["results"][0]["content_read"] is False
    if domains:
        assert "non-exhaustive" in found["scope_note"]
    assert "no target page was read or verified" in found["scope_note"]


@pytest.mark.asyncio
@pytest.mark.parametrize("category", list(CATEGORY_SOURCES))
async def test_explicit_domain_overrides_new_category_query_and_filters_spoofed_hosts(monkeypatch, category):
    discovery = WebDiscovery(NoBodyFetcher())
    calls = mocked_engine(monkeypatch, discovery, [
        result("https://openai.com/resource"),
        result("https://admissions.snu.ac.kr/resource"),
        result("https://snu.ac.kr.evil.example/resource"),
    ])
    found = await discovery.search("수시 일정", category=category, domains=["snu.ac.kr"])
    assert calls == [("수시 일정 site:snu.ac.kr", 10)]
    assert found["category_seed_query_applied"] is False
    assert "local post-filter" in found["scope_note"]
    assert [row["url"] for row in found["results"]] == ["https://admissions.snu.ac.kr/resource"]
    assert "Omitted 2 results" in found["warnings"][0]


@pytest.mark.asyncio
async def test_admissions_metadata_does_not_certify_requirements_or_dates(monkeypatch):
    discovery = WebDiscovery(NoBodyFetcher())
    mocked_engine(monkeypatch, discovery, [result("https://adiga.kr/guide", "2027 모집요강")])
    found = await discovery.search("입학 일정", category="admissions")
    assert {row["domain"] for row in found["category_sources"]} == {
        "ac.kr", "adiga.kr", "kcue.or.kr"
    }
    assert "does not verify admissions requirements" in found["scope_note"]
    assert "current-year validity" in found["scope_note"]
    assert found["results"][0]["published_at"] is None
    assert found["results"][0]["metadata_only"] is True


@pytest.mark.asyncio
async def test_admissions_search_includes_unregistered_korean_university_domains(monkeypatch):
    discovery = WebDiscovery(NoBodyFetcher())
    query = "부산대학교 모집요강"

    async def search(effective_query, limit):
        assert effective_query == query + " (site:ac.kr OR site:adiga.kr OR site:kcue.or.kr)"
        return [result("https://go.pusan.ac.kr/guide", "부산대학교 입학 안내")]

    monkeypatch.setattr(discovery, "_search_ddgs", search)
    found = await discovery.search(query, category="admissions")
    assert found["results"][0]["url"] == "https://go.pusan.ac.kr/guide"
    assert found["results"][0]["content_read"] is False


@pytest.mark.asyncio
async def test_admissions_explicit_commercial_domain_replaces_the_official_starting_points(monkeypatch):
    discovery = WebDiscovery(NoBodyFetcher())
    calls = mocked_engine(monkeypatch, discovery, [
        result("https://www.jinhak.com/guide"), result("https://go.pusan.ac.kr/guide")
    ])
    found = await discovery.search("원서접수", category="admissions", domains=["jinhak.com"])
    assert calls == [("원서접수 site:jinhak.com", 10)]
    assert found["category_seed_query_applied"] is False
    assert [row["url"] for row in found["results"]] == ["https://www.jinhak.com/guide"]


@pytest.mark.asyncio
async def test_all_category_can_search_commercial_admissions_without_a_site_operator(monkeypatch):
    discovery = WebDiscovery(NoBodyFetcher())
    calls = mocked_engine(monkeypatch, discovery, [result("https://www.jinhak.com/guide")])
    found = await discovery.search("원서접수 진학사", category="all")
    assert calls == [("원서접수 진학사", 10)]
    assert found["results"][0]["url"] == "https://www.jinhak.com/guide"


@pytest.mark.asyncio
@pytest.mark.parametrize("host", ["platform.claude.com", "ai.google.dev", "aistudio.google.com"])
async def test_technology_query_covers_current_official_documentation_hosts(monkeypatch, host):
    discovery = WebDiscovery(NoBodyFetcher())

    async def search(query, limit):
        site_scopes = [term.strip("()").removeprefix("site:") for term in query.split() if "site:" in term]
        assert any(host == domain or host.endswith("." + domain) for domain in site_scopes)
        return [result(f"https://{host}/guide")]

    monkeypatch.setattr(discovery, "_search_ddgs", search)
    found = await discovery.search("API", category="technology")
    assert found["results"][0]["url"] == f"https://{host}/guide"
    assert len(found["category_sources"]) <= 10


@pytest.mark.asyncio
async def test_policy_metadata_distinguishes_service_terms_and_website_crawling_permission(monkeypatch):
    discovery = WebDiscovery(NoBodyFetcher())
    mocked_engine(monkeypatch, discovery, [result("https://policies.google.com/terms", "Terms")])
    found = await discovery.search("이용약관", category="policy")
    assert "Service/product terms and website access or crawling terms can differ" in found["scope_note"]
    assert "does not establish permission to crawl" in found["scope_note"]


@pytest.mark.asyncio
async def test_category_hints_do_not_shorten_the_500_character_query_or_bypass_engine_setup(monkeypatch):
    discovery = WebDiscovery(NoBodyFetcher(), profile="full")
    calls = mocked_engine(monkeypatch, discovery, [])
    found = await discovery.search("한" * 500, category="technology")
    assert found["effective_query"].startswith("한" * 500 + " (")
    assert found["effective_query"].endswith("site:webkit.org)")
    assert found["status"] == "unconfigured"
    assert calls == []


@pytest.mark.asyncio
async def test_publication_date_uses_explicit_provider_metadata_not_snippet_or_footer(monkeypatch):
    discovery = WebDiscovery(NoBodyFetcher())
    mocked_engine(
        monkeypatch,
        discovery,
        [
            result("https://example.edu/known", "Known date", date="2024-03-17"),
            result(
                "https://example.edu/unknown",
                "Unknown date",
                body="Published 2026-11-30. Copyright 2025.",
            ),
            result("https://example.edu/relative", "Relative provider value", date="3 days ago"),
            result("https://example.edu/invalid", "Impossible provider value", date="2024-99-99"),
        ],
    )
    found = await discovery.search("research")
    rows = {urlsplit(row["url"]).path: row for row in found["results"]}
    assert rows["/known"]["published_at"].startswith("2024-03-17")
    assert rows["/known"]["publication_date_source"]
    for name in ("/unknown", "/relative", "/invalid"):
        assert rows[name]["published_at"] is None
    assert rows["/unknown"]["publication_date_source"] is None
    # An unusable explicit field may remain as provenance; it must not turn
    # into an inferred publication date or be mistaken for snippet evidence.
    for name in ("/relative", "/invalid"):
        assert rows[name]["publication_date_source"] == "date"
    assert rows["/relative"]["publication_date_raw"] == "3 days ago"
    assert rows["/invalid"]["publication_date_raw"] == "2024-99-99"


@pytest.mark.asyncio
async def test_engine_failure_is_not_reported_as_successful_empty_search(monkeypatch):
    discovery = WebDiscovery(NoBodyFetcher())

    async def fail(*args):
        raise RuntimeError("provider unavailable")

    monkeypatch.setattr(discovery, "_search_ddgs", fail)
    found = await discovery.search("research")
    assert found["status"] == "error"
    assert found["results"] == []
    assert found["warnings"]


SEARX_URL = "http://searx.internal.example:8080"
SECRET = "https://www.bing.com/search?q=x&key=SECRET-TOKEN Proxy-Authorization: Basic abc"


def failing_engine(exc):
    async def fail(query, limit):
        raise exc

    return fail


def counting_engine(rows):
    calls = []

    async def search(query, limit):
        calls.append((query, limit))
        return rows

    return search, calls


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exc,reason",
    [
        (RuntimeError(SECRET), "RuntimeError"),
        (TimeoutError(), "timeout"),
        (_Busy(SECRET), "busy"),
    ],
)
async def test_lite_falls_back_to_configured_searxng_and_labels_it(monkeypatch, exc, reason):
    discovery = WebDiscovery(NoBodyFetcher(), searxng_url=SEARX_URL)
    searx, calls = counting_engine([result("https://example.edu/from-searx")])
    monkeypatch.setattr(discovery, "_search_ddgs", failing_engine(exc))
    monkeypatch.setattr(discovery, "_search_searxng", searx)
    found = await discovery.search("research")
    assert found["status"] == "ok"
    assert found["source_engine"] == "searxng"
    assert [item["source_engine"] for item in found["results"]] == ["searxng"]
    assert len(calls) == 1
    assert any(f"ddgs failed ({reason})" in w and "SearXNG fallback" in w for w in found["warnings"])
    rendered = json.dumps(found)
    assert "SECRET-TOKEN" not in rendered and "searx.internal" not in rendered


@pytest.mark.asyncio
async def test_lite_fallback_failure_reports_both_failure_types_without_leaks(monkeypatch):
    discovery = WebDiscovery(NoBodyFetcher(), searxng_url=SEARX_URL)
    monkeypatch.setattr(discovery, "_search_ddgs", failing_engine(RuntimeError(SECRET)))
    monkeypatch.setattr(
        discovery, "_search_searxng", failing_engine(httpx.ConnectError(f"{SEARX_URL} refused"))
    )
    found = await discovery.search("research")
    assert found["status"] == "error"
    assert found["results"] == []
    text = " ".join(found["warnings"])
    assert "RuntimeError" in text and "ConnectError" in text
    rendered = json.dumps(found)
    assert "SECRET-TOKEN" not in rendered and "searx.internal" not in rendered


@pytest.mark.asyncio
async def test_lite_without_searxng_gives_actionable_hint_and_no_fallback(monkeypatch):
    discovery = WebDiscovery(NoBodyFetcher())
    searx, calls = counting_engine([result()])
    monkeypatch.setattr(discovery, "_search_ddgs", failing_engine(RuntimeError(SECRET)))
    monkeypatch.setattr(discovery, "_search_searxng", searx)
    found = await discovery.search("research")
    assert found["status"] == "error"
    assert found["source_engine"] == "ddgs"
    assert calls == []
    warning = found["warnings"][0]
    assert "RuntimeError" in warning
    assert "SEARXNG_URL" in warning and "search_literature" in warning
    assert "search_public_documents" in warning
    assert "SECRET-TOKEN" not in json.dumps(found)


@pytest.mark.asyncio
async def test_full_profile_failure_is_unchanged_no_fallback_or_hint(monkeypatch):
    discovery = WebDiscovery(NoBodyFetcher(), profile="full", searxng_url=SEARX_URL)
    ddgs, ddgs_calls = counting_engine([result()])
    monkeypatch.setattr(discovery, "_search_ddgs", ddgs)
    monkeypatch.setattr(discovery, "_search_searxng", failing_engine(RuntimeError(SECRET)))
    found = await discovery.search("research")
    assert found["status"] == "error" and found["source_engine"] == "searxng"
    assert ddgs_calls == []
    assert len(found["warnings"]) == 1 and "SEARXNG_URL" not in found["warnings"][0]
    assert "fallback_error_code" not in found


@pytest.mark.asyncio
async def test_full_mode_without_search_endpoint_is_unconfigured():
    found = await WebDiscovery(NoBodyFetcher(), profile="full").search("research")
    assert found["status"] == "unconfigured"
    assert found["results"] == []
    assert found["warnings"]


@pytest.mark.asyncio
async def test_ddgs_text_parameters_match_documented_api(monkeypatch):
    seen = {}

    class FakeDDGS:
        def __init__(self, **kwargs):
            seen["constructor"] = kwargs

        def text(self, query, **kwargs):
            seen["query"] = query
            seen["kwargs"] = kwargs
            return [result()]

    module = types.ModuleType("ddgs")
    module.DDGS = FakeDDGS
    monkeypatch.setitem(sys.modules, "ddgs", module)
    found = await WebDiscovery(NoBodyFetcher()).search("science research", limit=20)
    assert seen["constructor"]["timeout"] == 10
    assert seen["query"] == found["effective_query"]
    assert seen["kwargs"]["max_results"] == 60
    assert found["status"] == "ok"


@pytest.mark.asyncio
async def test_searxng_general_search_is_bounded_and_does_not_follow_redirects(monkeypatch):
    observed = []

    def handler(request):
        observed.append(request)
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "url": "https://example.edu/article",
                        "title": "A source",
                        "content": "A useful snippet",
                        "publishedDate": "2024-04-15",
                    }
                ]
            },
        )

    original = httpx.AsyncClient

    def mocked_client(**kwargs):
        assert kwargs["trust_env"] is False
        assert kwargs["follow_redirects"] is False
        return original(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr("local_crawler.discovery.httpx.AsyncClient", mocked_client)
    found = await WebDiscovery(
        NoBodyFetcher(), profile="full", searxng_url="http://127.0.0.1:8080"
    ).search("science")
    assert found["status"] == "ok"
    assert found["source_engine"] == "searxng"
    assert observed[0].url.path == "/search"
    assert observed[0].url.params["q"] == found["effective_query"]
    assert observed[0].url.params["format"] == "json"
    assert observed[0].url.params.get("categories") in {None, "general"}
    assert found["results"][0]["published_at"].startswith("2024-04-15")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,body", [(302, b""), (200, b"x" * (2 * 1024 * 1024 + 1))], ids=["redirect", "oversized"]
)
async def test_searxng_redirect_and_oversized_response_are_explicit_errors(
    monkeypatch, status, body
):
    original = httpx.AsyncClient
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            status, content=body, headers={"location": "http://outside.example"}
        )
    )
    monkeypatch.setattr(
        "local_crawler.discovery.httpx.AsyncClient",
        lambda **kwargs: original(transport=transport, **kwargs),
    )
    found = await WebDiscovery(
        NoBodyFetcher(), profile="full", searxng_url="http://127.0.0.1:8080"
    ).search("science")
    assert found["status"] == "error"
    assert found["results"] == []
    assert found["warnings"]


async def wait_until(predicate, timeout=2):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.005)


def blocking_ddgs(monkeypatch):
    release = threading.Event()
    lock = threading.Lock()
    state = {"active": 0, "peak": 0, "started": 0}

    class FakeDDGS:
        def __init__(self, **kwargs):
            pass

        def text(self, query, **kwargs):
            with lock:
                state["active"] += 1
                state["started"] += 1
                state["peak"] = max(state["peak"], state["active"])
            try:
                release.wait(3)
                return [result()]
            finally:
                with lock:
                    state["active"] -= 1

    module = types.ModuleType("ddgs")
    module.DDGS = FakeDDGS
    monkeypatch.setitem(sys.modules, "ddgs", module)
    return release, state


@pytest.mark.asyncio
async def test_timeout_does_not_release_global_slots_while_workers_still_run(monkeypatch):
    release, state = blocking_ddgs(monkeypatch)
    monkeypatch.setattr("local_crawler.discovery._SEARCH_TIMEOUT", 0.05)
    first = WebDiscovery(NoBodyFetcher())
    second = WebDiscovery(NoBodyFetcher())
    tasks = [asyncio.create_task(first.search("one")), asyncio.create_task(second.search("two"))]
    try:
        await wait_until(lambda: state["started"] == 2)
        expired = await asyncio.gather(*tasks)
        assert all(answer["status"] == "error" and answer["warnings"] for answer in expired)
        assert state["active"] == 2
        busy = await WebDiscovery(NoBodyFetcher()).search("third")
        assert busy["status"] == "error"
        assert state["started"] == 2
        assert state["peak"] == 2
    finally:
        release.set()
        await asyncio.gather(*tasks, return_exceptions=True)
        await wait_until(lambda: state["active"] == 0)
    # Completion, not the caller's earlier timeout, makes capacity available.
    await asyncio.sleep(0.01)
    recovered = await first.search("after completion")
    assert recovered["status"] == "ok"


@pytest.mark.asyncio
async def test_cancellation_cannot_bypass_global_worker_limit(monkeypatch):
    release, state = blocking_ddgs(monkeypatch)
    monkeypatch.setattr("local_crawler.discovery._SEARCH_TIMEOUT", 2)
    tasks = [
        asyncio.create_task(WebDiscovery(NoBodyFetcher()).search(f"query{i}")) for i in range(2)
    ]
    try:
        await wait_until(lambda: state["started"] == 2)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        assert state["active"] == 2
        busy = await WebDiscovery(NoBodyFetcher()).search("third")
        assert busy["status"] == "error"
        assert state["started"] == 2
        assert state["peak"] == 2
    finally:
        release.set()
        await asyncio.gather(*tasks, return_exceptions=True)
        await wait_until(lambda: state["active"] == 0)
