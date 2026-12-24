"""Recovery runs against stock SafeFetcher and isolated archives."""
import asyncio
from datetime import UTC, datetime
import hashlib
import json
import sqlite3

import httpx
import pytest

from local_crawler import universal_research as research
from local_crawler.config import Settings
from local_crawler.network import SafeFetcher
from local_crawler.server import ResearchWebInput
from local_crawler.service import CrawlerService
from pdf_factory import make_text_pdf


QUERY = "archive recovery sample"
HOST = "source.example.test"
URLS = [f"https://{HOST}/{index}.md" for index in range(15)]
BODY = b"# Archive recovery sample\n\nThe archive recovery sample preserves a source passage.\n"


@pytest.fixture
def stock_service(tmp_path):
    def setup(routes, candidates=URLS, robots=None):
        wires, searches = [], []

        async def resolver(_host, _port):
            return ["93.184.216.34"]

        async def mock(request):
            assert request.url.host == "93.184.216.34"
            url = str(request.url.copy_with(host=request.headers["host"]))
            wires.append(url)
            if request.url.path == "/robots.txt":
                return httpx.Response(
                    200, text=(robots or {}).get(request.headers["host"], "User-agent: *\nAllow: /"))
            if url not in routes:
                pytest.fail(f"Unexpected target dispatch: {url}")
            result = routes[url]
            if callable(result):
                return await result()
            status, headers, content = result
            return httpx.Response(status, headers=headers, content=content)

        fetcher = SafeFetcher(transport=httpx.MockTransport(mock), resolver=resolver)
        service = CrawlerService(
            Settings(db_path=tmp_path / "archive.db", document_root=tmp_path / "documents", app_mcp="off"),
            fetcher=fetcher, allow_local_files=False,
        )

        async def search(query, **kwargs):
            searches.append((query, kwargs))
            return {"status": "ok", "results": [{"url": url, "title": QUERY} for url in candidates]}

        service.discovery.search = search
        return service, wires, searches

    return setup


def body(text=BODY):
    return 200, {"content-type": "text/markdown"}, text


def fail(status=404):
    return status, {}, b""


def targets(wires):
    return [url for url in wires if not url.endswith("/robots.txt")]


def assert_counts(result, *, reads, captures, restored, unread):
    limits = result["limits"]
    assert limits["candidate_reads"] == reads and limits["pages_read"] == captures
    assert limits["failed_candidate_reads"] == reads - captures
    assert limits["recovered_page_count"] == restored and limits["unread_candidates_count"] == unread
    assert len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode()) <= 48 * 1024


async def test_default_preserves_legacy_candidate_attempt_limit(stock_service):
    service, wires, searches = stock_service({**dict.fromkeys(URLS[:3], fail()), URLS[3]: body()})
    async with service.fetcher:
        result = await service.research_web(QUERY, save_to_archive=False)
    assert result["status"] == "fetch_failed"
    assert result["limits"]["candidate_reads"] == 3 and result["limits"]["pages_read"] == 0
    assert targets(wires) == URLS[:3] and len(searches) == 1


async def test_three_failures_recover_with_stock_fetcher_archive_and_cache(stock_service):
    routes = {**dict.fromkeys(URLS[:3], fail()), **dict.fromkeys(URLS[3:6], body())}
    service, wires, searches = stock_service(routes, ["https://unrelated.example.test/outside.md", *URLS])
    async with service.fetcher:
        result = await service.research_web(QUERY, domains=[HOST], max_read_attempts=6)
        assert targets(wires) == URLS[:6] and len(searches) == 1
        assert searches[0][0] == QUERY and searches[0][1]["domains"] == [HOST]
        assert result["status"] == "partial"
        assert_counts(result, reads=6, captures=3, restored=3, unread=9)
        assert result["limits"]["read_attempt_limit"] == 6
        assert result["limits"]["logical_fetch_calls"] == 6
        assert {row["url"] for row in result["failed_urls"]} == set(URLS[:3])
        assert {p["url"] for p in result["pages"]} == set(URLS[3:6])
        assert result["sections"]
        for row in result["sections"]:
            page = service.archive.get(row["url"], 3600)
            left, right = row["char_range"]
            assert row["text"] == page["markdown"][left:right]
            assert row["content_sha256"] == hashlib.sha256(page["markdown"].encode()).hexdigest()
            assert service.originals.read(page["original"]) == BODY

        replay = await service.research_web(QUERY, urls=URLS[3:5], max_pages=1, max_read_attempts=2)
        assert_counts(replay, reads=1, captures=1, restored=0, unread=1)
        assert replay["pages"][0]["cached"] and not replay["limits"]["logical_fetch_calls"]
        assert targets(wires) == URLS[:6]


async def test_direct_order_skip_observed_redirect_and_preserve_no_save(stock_service):
    other, alias, final, next_url, unused = URLS[:5]
    routes = {other: fail(), alias: (302, {"location": final}, b""), final: body(), next_url: body()}
    service, wires, searches = stock_service(routes)
    async with service.fetcher:
        result = await service.research_web(
            QUERY, urls=[other, alias, final, next_url, unused], max_pages=2, max_read_attempts=4,
            save_to_archive=False,
        )
    assert targets(wires) == [other, alias, final, next_url] and not searches
    assert_counts(result, reads=3, captures=2, restored=1, unread=2)
    assert not service.originals.root.exists()
    assert all(not row["archive_saved"] for row in result["pages"])
    assert any(row["url"] == final and row["status"] == "duplicate_response_url"
               for row in result["read_recovery"]["receipts"])


@pytest.mark.parametrize(("pages", "attempts"), [(1, 2), (5, 10)])
async def test_all_failed_caps_candidate_reads(stock_service, pages, attempts):
    service, wires, searches = stock_service(dict.fromkeys(URLS, fail(500)))
    async with service.fetcher:
        result = await service.research_web(QUERY, max_pages=pages, max_read_attempts=attempts)
    assert targets(wires) == URLS[:attempts] and len(searches) == 1
    assert_counts(result, reads=attempts, captures=0, restored=0, unread=15 - attempts)
    assert "read_attempt_limit" in result["limits"]["limits_reached"]
    assert result["status"] == "fetch_failed"


async def test_metadata_pdf_and_unrelated_capture_each_fill_page_slot(stock_service):
    failed, meta, _, unrelated, unread = URLS[:5]
    pdf = f"https://{HOST}/sample.pdf"
    metadata = b'<html><head><meta property="og:title" content="Archive recovery sample"></head><body></body></html>'
    routes = {
        failed: fail(), meta: (200, {"content-type": "text/html"}, metadata),
        pdf: (200, {"content-type": "application/pdf"}, make_text_pdf(1, lambda _: QUERY)),
        unrelated: body(b"# Different subject\n\nThis passage describes ceramic tiles.\n"),
    }
    service, wires, searches = stock_service(routes)
    async with service.fetcher:
        result = await service.research_web(
            QUERY, urls=[failed, meta, pdf, unrelated, unread], max_read_attempts=6, save_to_archive=False,
        )
    assert targets(wires) == [failed, meta, pdf, unrelated] and not searches
    assert_counts(result, reads=4, captures=3, restored=1, unread=1)
    assert result["limits"]["pdf_extractions_withheld"] == 1
    assert any(row["evidence_kind"] == "metadata_observation" for row in result["pages"])
    assert all(section["url"] != pdf for section in result["sections"])


@pytest.mark.parametrize("denial", ["403", "429", "robots", "challenge"])
async def test_host_stop_keeps_www_variants_unread_and_recovers_on_other_host(stock_service, denial):
    first = URLS[0]
    variant = f"https://www.{HOST}/other.md"
    next_url = "https://other.example.test/recovery.md"
    robot_rules = {HOST: "User-agent: *\nDisallow: /"} if denial == "robots" else {}
    routes = {next_url: body()}
    if denial == "challenge":
        challenge = (b'<html><head><title>Just a moment...</title></head><body>Checking your browser. '
                     b'<script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js"></script></body></html>')
        routes[first] = (200, {"content-type": "text/html"}, challenge)
    elif denial != "robots":
        routes[first] = fail(int(denial))
    service, wires, searches = stock_service(routes, robots=robot_rules)
    async with service.fetcher:
        result = await service.research_web(
            QUERY, urls=[first, variant, next_url], max_pages=1, max_read_attempts=2, save_to_archive=False,
        )
    assert targets(wires) == ([next_url] if denial == "robots" else [first, next_url]) and not searches
    assert_counts(result, reads=2, captures=1, restored=1, unread=1)
    assert any(row["status"] == "source_host_stopped" and row["url"] == variant and not row["read_attempted"]
               for row in result["read_recovery"]["receipts"])
    assert not any(f"www.{HOST}" in url for url in wires)


async def test_deadline_cancels_in_flight_attempt_and_keeps_unread_receipt(stock_service, monkeypatch):
    first, slow, untouched = URLS[:3]
    cancelled = False

    async def never():
        nonlocal cancelled
        try:
            await asyncio.Event().wait()
        finally:
            cancelled = True

    service, wires, _ = stock_service({first: fail(), slow: never})
    monkeypatch.setattr(research, "TOTAL_SECONDS", 5)
    async with service.fetcher:
        result = await service.research_web(
            QUERY, urls=[first, slow, untouched], max_pages=2, max_read_attempts=4, save_to_archive=False,
        )
    assert cancelled and targets(wires) == [first, slow]
    assert_counts(result, reads=2, captures=0, restored=0, unread=1)
    assert result["read_recovery"]["stop_reason"] == "total_timeout"
    assert result["read_recovery"]["receipts"][-2:] == [
        {"url": slow, "read_attempted": True, "status": "total_timeout"},
        {"url": untouched, "read_attempted": False, "status": "total_timeout"},
    ]


async def test_fatal_guard_propagates_without_scheduling_next_candidate(stock_service):
    class FatalCaptureStop(BaseException):
        """A non-recoverable stop must never be retried as a failed page."""

    async def fatal():
        raise FatalCaptureStop

    service, wires, _ = stock_service({URLS[0]: fatal})
    async with service.fetcher:
        with pytest.raises(FatalCaptureStop):
            await service.research_web(QUERY, urls=URLS[:2], max_pages=1, max_read_attempts=2)
    assert targets(wires) == URLS[:1]
    assert not service.originals.root.exists()


async def test_aggregate_bytes_stop_recovery_and_keep_receipt_counts_when_candidates_hidden(stock_service, monkeypatch):
    service, wires, _ = stock_service({URLS[0]: (200, {"content-type": "text/html"}, b" " * 500)})
    monkeypatch.setattr(research, "DOWNLOAD_BYTES", 500)
    async with service.fetcher:
        result = await service.research_web(
            QUERY, urls=URLS[:2], max_pages=1, max_read_attempts=2, include_candidates=False,
        )
    assert targets(wires) == URLS[:1]
    assert_counts(result, reads=1, captures=0, restored=0, unread=1)
    assert result["read_recovery"]["stop_reason"] == "download_byte_limit"
    assert result["limits"]["download_charge_bytes"] == 500
    assert result["candidates"] == result["read_recovery"]["receipts"] == []
    assert result["read_recovery"]["receipts_omitted_count"] == 2


async def test_logical_budget_exhaustion_prevents_next_capture(stock_service, monkeypatch):
    budgets = []

    class Budget(research.ResearchBudget):
        def __init__(self, *args, **options):
            super().__init__(*args, **options)
            budgets.append(self)

    async def consume_remaining_budget():
        budgets[0].max_calls = 1
        return httpx.Response(404)

    monkeypatch.setattr(research, "ResearchBudget", Budget)

    service, wires, _ = stock_service({URLS[0]: consume_remaining_budget})
    async with service.fetcher:
        result = await service.research_web(QUERY, urls=URLS[:2], max_pages=1, max_read_attempts=2)
    assert targets(wires) == URLS[:1]
    assert_counts(result, reads=1, captures=0, restored=0, unread=1)
    assert result["read_recovery"]["stop_reason"] == "logical_request_limit"
    assert result["limits"]["logical_fetch_calls"] == 1


async def test_response_bound_accounts_for_omitted_recovery_receipts(stock_service):
    urls = [f"https://{HOST}/{index}/{'a' * 3600}.md" for index in range(5)]
    service, wires, _ = stock_service(dict.fromkeys(urls, fail()))
    async with service.fetcher:
        result = await service.research_web(QUERY, urls=urls, max_pages=3, max_read_attempts=6)
    assert targets(wires) == urls
    assert_counts(result, reads=5, captures=0, restored=0, unread=0)
    assert result["truncated"] and "response_byte_limit" in result["warnings"]
    recovery = result["read_recovery"]
    assert recovery["receipts_total"] == 5
    assert recovery["receipts_omitted_count"] == 5 - len(recovery["receipts"])


@pytest.mark.parametrize("profile", ["legacy_final", "legacy_unknown", "unprofiled", "current", "missing_raw"])
async def test_cached_recovery_uses_only_known_response_identity(stock_service, profile):
    requested, alias, second, unused = URLS[:4]
    service, wires, searches = stock_service({})
    now = datetime.now(UTC)
    markdown = BODY.decode()
    content_hash = hashlib.sha256(BODY).hexdigest()
    raw = b"\xef\xbb\xbf" + BODY

    def seed(url, *, final=None, response_url=None, canonical=alias, raw_saved=True, devdocs=True):
        metadata = {"representation": "markdown-original", "retrieved_at": now.isoformat(),
                    "content_sha256": content_hash, "canonical_url": canonical, "anchors": {},
                    "version_label": {"kind": "unknown", "value": None}}
        original = None
        if raw_saved:
            original = service.originals.save(raw, ".bin", url=url, final_url=final, fetched_at=now.timestamp())
            metadata["raw_sha256"] = original["sha256"]
        if response_url is not None:
            metadata["response_url"] = response_url
        page = {"url": url, "fetched_at": now.isoformat(), "title": QUERY, "markdown": markdown,
                "engine": "synthetic-recovery-fixture"}
        if devdocs:
            page["devdocs"] = metadata
        if raw_saved:
            page["original"] = original
        if final is not None:
            page["final_url"] = final
        service.archive.save(page, fetched_at=now.timestamp())
        return original

    final = alias if profile in {"legacy_final", "current", "missing_raw"} else None
    original = seed(requested, final=final, response_url=alias if profile == "current" else None,
                    raw_saved=profile != "missing_raw", devdocs=profile != "unprofiled")
    seed(alias, final=alias, response_url=alias)
    seed(second, final=second, response_url=second)

    def payloads():
        with sqlite3.connect(service.settings.db_path) as connection:
            return connection.execute("SELECT payload, fetched_at FROM archive_pages ORDER BY url").fetchall()

    before = payloads()
    async with service.fetcher:
        default = await service.research_web(QUERY, urls=[requested], max_pages=1)
        result = await service.research_web(
            QUERY, urls=[requested, requested + "#duplicate", alias, second, unused],
            max_pages=2, max_read_attempts=4,
        )
    assert payloads() == before and not wires and not searches
    assert_counts(result, reads=2, captures=2, restored=int(final is not None), unread=2)
    assert result["limits"]["logical_fetch_calls"] == 0 and not result["failed_urls"]
    assert "read_recovery" not in default
    receipts = {row["url"]: row for row in result["read_recovery"]["receipts"]}
    assert receipts[requested]["status"] == "cached"
    if final is None:
        assert receipts[requested]["response_url_status"] == "unknown"
        assert receipts[alias]["status"] == "cached"
    else:
        assert "response_url_status" not in receipts[requested]
        assert receipts[alias]["status"] == "duplicate_response_url"
        assert receipts[alias]["duplicate_of"] == requested and not receipts[alias]["read_attempted"]
    page = next(row for row in result["pages"] if row["url"] == requested)
    default_page = default["pages"][0]
    for field in ("content_sha256", "raw_sha256", "read_archive_hint", "raw_original_stored", "final_url"):
        assert page[field] == default_page[field]
    assert page["archive_saved"] and page["cached"] and page["content_sha256"] == content_hash
    if original:
        assert page["raw_sha256"] == original["sha256"] and service.originals.read(original) == raw
    else:
        assert page["raw_sha256"] is None and not page["raw_original_stored"]
    passages = [row for row in result["sections"] if row["url"] == requested]
    assert passages and len(passages) == len(default["sections"])
    for actual, prior in zip(passages, default["sections"], strict=True):
        start, end = actual["char_range"]
        assert actual["char_range"] == prior["char_range"]
        assert actual["text"] == prior["text"] == markdown[start:end]
        assert actual["content_sha256"] == prior["content_sha256"] == content_hash


@pytest.mark.parametrize("bad", [False, "6", 2, 7])
async def test_attempt_option_rejects_invalid_bounds_before_calls(stock_service, bad):
    with pytest.raises(ValueError):
        ResearchWebInput(query=QUERY, max_read_attempts=bad)
    service, wires, searches = stock_service({})
    async with service.fetcher:
        with pytest.raises(ValueError):
            await service.research_web(QUERY, max_read_attempts=bad)
    assert not wires and not searches
