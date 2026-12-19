"""Synthetic captures through the real public fetcher, parsers, archive and transports."""
import asyncio
from hashlib import sha256
import json
import sys
from types import SimpleNamespace

from fastapi.testclient import TestClient
from fastmcp import Client
import httpx
from pydantic_core import to_json
import pytest

from local_crawler import batch_scrape as batch, server, universal_research as research
from local_crawler.config import Settings
from local_crawler.documents import PDF_QUOTE_HOLD
from local_crawler.html_encoding import HTML_ENCODING_HOLD
from local_crawler.network import CrawlerNetworkError, FetchResult, SafeFetcher
from local_crawler.service import CrawlerService
from pdf_factory import make_text_pdf

ROOT = "https://source.example.test"
A, B, C = [f"{ROOT}/{name}" for name in "abc"]
OTHER = "https://other.example.test/ok"
TOKEN = "synthetic-batch-test-bearer-0123456789"
TEXT = "# 요금표\n\n2027년의 수수료는 1,500원이다. 단, 면제 대상자에게는 부과하지 않는다.\n"
HTML = "text/html; charset=utf-8"
ROBOTS = b"User-agent: *\nAllow: /"
REFRESH = b'<html><head><meta http-equiv="refresh" content="0;url=/c"></head></html>'


def body(raw=TEXT.encode(), mime="text/markdown"):
    return 200, {"content-type": mime}, raw


@pytest.fixture
async def web(tmp_path, monkeypatch):
    routes, wire = {}, []

    async def resolve(host, _port):
        return ["10.0.0.1"] if host == "blocked.test" else ["93.184.216.34"]

    async def mock(request):
        assert request.url.host == "93.184.216.34"
        assert "authorization" not in request.headers and "cookie" not in request.headers
        url = str(request.url.copy_with(host=request.headers["host"]))
        wire.append(url)
        if url not in routes:
            if request.url.path == "/robots.txt":
                return httpx.Response(200, content=ROBOTS)
            pytest.fail(f"Unexpected synthetic request {url}")
        if callable(routes[url]):
            return await routes[url]()
        status, headers, raw = routes[url]
        return httpx.Response(status, headers=headers, content=raw)

    async def unexpected(*args, **kwargs):
        pytest.fail("Discovery and browser rendering are outside a static batch")

    fetcher = SafeFetcher(transport=httpx.MockTransport(mock), resolver=resolve, interval=0)
    settings = Settings(db_path=tmp_path / "archive.db", document_root=tmp_path / "inbox",
                        bearer_token=TOKEN, ddgs_search="off", decisions_api="off")
    service = CrawlerService(settings, fetcher=fetcher)
    monkeypatch.setattr(service.discovery, "search", unexpected)
    monkeypatch.setattr(service.browser, "render", unexpected)
    try:
        yield service, routes, wire
    finally:
        await service.aclose()


def targets(wire):
    return [url for url in wire if not url.endswith("/robots.txt")]


def check_size(result):
    compact = json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode()
    assert max(len(compact), len(to_json(result))) <= 48 * 1024


async def test_static_article_and_javascript_notice_are_distinct(web):
    service, routes, _ = web
    article = ("<html><title>지원 안내</title><body><article><h1>지원 안내</h1>"
               "<p>수수료는 1,500원이다. 단, 면제 대상자는 내지 않는다.</p>"
               "<script>private_script_value</script></article></body></html>")
    shell = b'<html><body><main><p>Please enable JavaScript to continue.</p><div id="app"></div></main></body></html>'
    routes.update({A: body(article.encode(), HTML), B: body(shell, HTML)})
    result = await service.batch_scrape([A, B])
    page, limited = result["pages"]
    assert "1,500원" in page["markdown"] and "내지 않는다" in page["markdown"]
    assert "private_script_value" not in str(result)
    assert service.read_archive(**page["read_archive_hint"])["markdown"] == page["markdown"]
    assert limited["quote_eligible"] is False and limited["quote_omission_reason"] == "possible_js_shell"


async def test_order_isolation_pinned_exact_text_and_continuation(web):
    service, routes, wire = web
    text = TEXT + "긴 문장에서 예외를 빠뜨리면 " * 40 + "안 된다."
    routes.update({A: body(text.encode()), B: (404, {}, b"secret failure details"), C: body()})
    result = await service.batch_scrape([A + "?utm_source=test", B, A + "#copy", C],
                                        max_chars_per_page=100)
    assert result["status"] == "partial" and result["truncated"]
    assert targets(wire) == [A, B, C] and "secret" not in str(result)
    first, missing, repeated, last = result["pages"]
    assert [r["index"] for r in result["pages"]] == list(range(4))
    assert first["url"] == A and first["char_range"] == [0, 100] and first["markdown"] == text[:100]
    assert first["truncated"] and first["quote_eligible"] is False
    assert first["content_sha256"] == sha256(text.encode()).hexdigest()
    assert missing["http_status_code"] == 404 and missing["status"] == "failed"
    assert "markdown" not in missing and not missing["archive_saved"]
    assert repeated["duplicate_of"] == 0 and not repeated["read_attempted"]
    assert last["markdown"] == TEXT and not last["truncated"]
    hint = first["read_archive_hint"]
    assert hint == {"url": A, "expected_content_sha256": first["content_sha256"], "offset": 0}
    assert service.read_archive(**hint)["markdown"] == text
    assert service.read_archive(**(hint | {"offset": first["next_offset"]}))["markdown"] == text[100:]
    routes[A] = body()
    await service.batch_scrape([A])
    with pytest.raises(ValueError):
        service.read_archive(**hint)


@pytest.mark.parametrize("save", [False, True])
async def test_documents_encoding_holds_and_archive_choice(web, save):
    service, routes, _ = web
    pdf = make_text_pdf(1, lambda _: "unverified-pdf-body")
    corrupt = b"<html><body><article><h1>Survey</h1><p>unverified-html-body &#xFFFD;.</p></article></body></html>"
    routes.update({A: body(pdf, "application/pdf"), B: body(corrupt, HTML), C: body()})
    report = await service.batch_scrape([A, B, C], save_to_archive=save)
    first, second, good = report["pages"]
    assert first["quote_omission_reason"] == PDF_QUOTE_HOLD
    assert second["quote_omission_reason"] == HTML_ENCODING_HOLD
    assert good["markdown"] == TEXT and good["archive_saved"] is save
    for item in [first, second]:
        assert item["status"] == "held" and item["quote_eligible"] is False
        assert item["read_attempted"] and item["archive_saved"] is save
        assert "markdown" not in item and "char_range" not in item and "next_offset" not in item
        assert ("read_archive_hint" in item) is save
        if save:
            reopened = service.read_archive(**item["read_archive_hint"])
            assert reopened["quote_eligible"] is False and "unverified" in reopened["markdown"]
    assert "unverified-pdf-body" not in str(report) and "unverified-html-body" not in str(report)
    assert first["raw_original_stored"] is save and not second["raw_original_stored"]
    if save:
        assert service.originals.read(service.archive.get_stored(A, 3600)["original"]) == pdf
    else:
        assert not service.originals.root.exists()
        assert not any(service.archive.get_stored(url, 3600) for url in routes)


async def test_no_archive_bypasses_cache_and_does_not_modify_saved_text(web):
    service, routes, wire = web
    routes[A] = body()
    original = await service.scrape_url(A)
    routes[A] = body((TEXT * 10).encode())
    row, = (await service.batch_scrape([A], save_to_archive=False, max_chars_per_page=100))["pages"]
    assert targets(wire) == [A, A]
    assert row["truncated"] and not row["archive_saved"]
    assert "read_archive_hint" not in row and "next_offset" not in row
    assert row["markdown"] == (TEXT * 10)[:100]
    assert service.read_archive(A)["markdown"] == original["markdown"]


async def test_originals_off_preserves_pdf_hold_and_extraction_hint_only(web):
    service, routes, _ = web
    service.originals.enabled = False
    routes[A] = body(make_text_pdf(1), "application/pdf")
    row, = (await service.batch_scrape([A]))["pages"]
    assert row["archive_saved"] and not row["raw_original_stored"] and not service.originals.root.exists()
    reopened = service.read_archive(**row["read_archive_hint"])
    assert reopened["quote_omission_reason"] == PDF_QUOTE_HOLD
    assert "read_pdf_page_hint" not in reopened


async def test_batch_pdf_reopens_the_same_acquisition_offline(web):
    service, routes, wire = web
    pdf = make_text_pdf(2)
    routes.update({A: (302, {"location": B}, b""), B: body(pdf, "application/pdf")})
    row, = (await service.batch_scrape([A]))["pages"]
    assert row["status"] == "held" and row["quote_omission_reason"] == PDF_QUOTE_HOLD
    reopened = service.read_archive(**row["read_archive_hint"])
    hint = reopened["read_pdf_page_hint"]["arguments"]
    assert hint["url"] == A and hint["capture_sha256"] == sha256(pdf).hexdigest()
    image = await service.read_pdf_page(**hint, pixels=True)
    assert image._png and image.metadata["quote_eligible"] is False
    assert image.metadata["parent"]["final_url"] == B and targets(wire) == [A, B]


async def test_changed_archive_during_batch_and_storage_error_do_not_lose_text(web, monkeypatch):
    service, routes, _ = web

    async def replace():
        page = service.archive.get_stored(A, 3600)
        service.archive.save({**page, "markdown": "another capture"})
        return httpx.Response(200, headers=body()[1], content=TEXT.encode())

    save = service._save_capture

    def fail_one(page, **kwargs):
        if page["url"] == B:
            raise OSError("secret local archive path")
        return save(page, **kwargs)

    monkeypatch.setattr(service, "_save_capture", fail_one)
    routes.update({A: body(), B: replace, C: body()})
    result = await service.batch_scrape([A, B, C])
    first, second, good = result["pages"]
    assert result["status"] == "partial" and "secret" not in str(result)
    assert first["archive_issue"] == "archive_link_unavailable" and second["archive_issue"] == "save_failed"
    for row in [first, second]:
        assert row["markdown"] == TEXT and not row["archive_saved"] and "read_archive_hint" not in row
    assert good["archive_saved"]


async def test_redirect_refresh_and_failure_bodies_charge_once_and_stop_later_reads(web, monkeypatch):
    service, routes, wire = web
    failed = f"{ROOT}/error"
    routes.update({failed: (404, {}, b"gone"), A: (302, {"location": B}, b"redirect"),
                   B: body(REFRESH, HTML), C: body()})
    total = len(b"goneredirect" + REFRESH + TEXT.encode())
    monkeypatch.setattr(research, "DOWNLOAD_BYTES", total)
    result = await service.batch_scrape([failed, A, C, OTHER])
    assert targets(wire) == [failed, A, B, C] and wire.count(ROOT + "/robots.txt") == 1
    _, page, duplicate, unread = result["pages"]
    assert page["final_url"] == C and page["markdown"] == TEXT and page["read_archive_hint"]["url"] == A
    assert duplicate["status"] == "duplicate" and duplicate["duplicate_of"] == 1
    assert unread["status"] == "unread" and unread["reason"] == "download_byte_limit"
    limits = result["limits"]
    assert limits["logical_fetch_calls"] == 3
    assert limits["downloaded_bytes"] == limits["download_charge_bytes"] == total
    assert limits["http_requests"] == len(wire) == 5
    assert limits["http_body_bytes"] == limits["http_body_charge_bytes"] == total + len(ROBOTS)


async def test_redirect_to_already_read_page_stops_before_repeat(web):
    service, routes, wire = web
    routes.update({A: body(), B: (302, {"location": A}, b"redirect")})
    result = await service.batch_scrape([A, B, B])
    assert targets(wire) == [A, B]
    _, alias, repeated = result["pages"]
    assert alias["status"] == "duplicate" and alias["duplicate_of"] == 0 and alias["read_attempted"]
    assert repeated["duplicate_of"] == 0 and not repeated["read_attempted"]
    assert result["limits"]["downloaded_bytes"] == len(TEXT.encode()) + len(b"redirect")


async def test_robots_redirect_cannot_turn_an_unread_target_into_a_duplicate(web):
    service, routes, wire = web
    routes[A] = body()
    routes["https://other.example.test/robots.txt"] = 302, {"location": A}, b""
    _, blocked = (await service.batch_scrape([A, OTHER]))["pages"]
    assert targets(wire) == [A]
    assert blocked["status"] == "failed" and blocked["reason"] == "robots_unavailable"
    assert "duplicate_of" not in blocked


@pytest.mark.parametrize("limit", ["bytes", "calls"])
async def test_limits_apply_inside_refresh_chain(web, monkeypatch, limit):
    service, routes, wire = web
    routes.update({A: body(REFRESH, HTML), C: body()})
    if limit == "calls":
        monkeypatch.setattr(research, "MAX_REQUESTS", 1)
    else:
        monkeypatch.setattr(research, "DOWNLOAD_BYTES", len(REFRESH) + 1)
    result = await service.batch_scrape([A, B])
    assert targets(wire) == ([A] if limit == "calls" else [A, C])
    first, unread = result["pages"]
    assert first["status"] == "failed" and first["read_attempted"]
    assert unread["status"] == "unread" and not unread["read_attempted"]
    assert unread["reason"] == ("logical_request_limit" if limit == "calls" else "download_byte_limit")
    assert result["limits"]["downloaded_bytes"] == len(REFRESH)
    assert result["limits"]["download_charge_bytes"] == len(REFRESH) + int(limit == "bytes")
    assert not service.archive.get_stored(A, 3600)


@pytest.mark.parametrize("limit", ["http_request_limit", "http_body_byte_limit"])
async def test_physical_limits_include_robots_redirects_and_rejected_reservations(web, monkeypatch, limit):
    service, routes, wire = web
    robots, policy = ROOT + "/robots.txt", ROOT + "/policy"
    routes.update({robots: (302, {"location": policy}, b"one"), policy: body(ROBOTS, "text/plain"),
                   A: (302, {"location": B}, b"two"), B: body()})
    received = len(b"onetwo" + ROBOTS)
    if limit == "http_request_limit":
        monkeypatch.setattr(batch, "MAX_HTTP_REQUESTS", 3)
    else:
        monkeypatch.setattr(batch, "MAX_HTTP_BODY_BYTES", received + 1)
    result = await service.batch_scrape([A, OTHER])
    first, unread = result["pages"]
    assert first["status"] == "failed" and first["reason"] == unread["reason"] == limit
    assert unread["status"] == "unread" and not unread["read_attempted"]
    assert wire == [robots, policy, A] + ([B] if limit == "http_body_byte_limit" else [])
    assert result["limits"]["http_requests"] == len(wire)
    assert result["limits"]["http_body_bytes"] == received
    assert result["limits"]["http_body_charge_bytes"] == received + int(limit == "http_body_byte_limit")
    assert limit in result["limits"]["limits_reached"]
    assert (await service.scrape_url(B))["markdown"] == TEXT  # scope restored after early failure


async def test_concurrent_batches_use_independent_http_limits(web, monkeypatch):
    service, routes, _ = web
    started, release = asyncio.Event(), asyncio.Event()

    async def first():
        started.set()
        await release.wait()
        return httpx.Response(200, headers=body()[1], content=TEXT.encode())

    routes.update({A: first, OTHER: body()})
    monkeypatch.setattr(batch, "MAX_HTTP_REQUESTS", 2)
    task = asyncio.create_task(service.batch_scrape([A]))
    try:
        await asyncio.wait_for(started.wait(), 3)
        other = await service.batch_scrape([OTHER])
    finally:
        release.set()
    for result in [await task, other]:
        assert result["pages"][0]["markdown"] == TEXT
        assert result["limits"]["http_requests"] == 2
        assert result["limits"]["http_body_bytes"] == len(ROBOTS + TEXT.encode())


async def test_rejected_last_chunk_is_counted_and_no_further_traffic_occurs(web, monkeypatch):
    service, routes, wire = web

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"abc"
            yield b"def"
            pytest.fail("stream consumed past the rejection")

    async def stream():
        return httpx.Response(200, stream=Stream())

    routes[A] = stream
    monkeypatch.setattr(batch, "MAX_HTTP_BODY_BYTES", len(ROBOTS) + 5)
    result = await service.batch_scrape([A, B])
    assert targets(wire) == [A] and result["limits"]["http_body_bytes"] == len(ROBOTS) + 6
    assert [r["status"] for r in result["pages"]] == ["failed", "unread"]
    assert all(r["reason"] == "http_body_byte_limit" for r in result["pages"])


@pytest.mark.parametrize("denial", ["robots", "403", "429", "login", "challenge"])
async def test_denial_stops_same_host_and_www_preserves_other_hosts(web, denial):
    service, routes, wire = web
    routes[OTHER] = body()
    if denial == "robots":
        routes[ROOT + "/robots.txt"] = body(b"User-agent: *\nDisallow: /", "text/plain")
    elif denial == "login":
        routes[A] = body(b'<html><title>Sign in</title><body><input type="password"></body></html>', HTML)
    elif denial == "challenge":
        routes[A] = body(b"<html><title>Just a moment</title><body>Checking your browser</body></html>", HTML)
    else:
        routes[A] = (int(denial), {}, b"rejection details")
    result = await service.batch_scrape([A, B, "https://www.source.example.test/path", OTHER])
    expected = [OTHER] if denial == "robots" else [A, OTHER]
    assert targets(wire) == expected and not any("www." in u for u in wire)
    first, same, alias, last = result["pages"]
    assert first["status"] == "failed" and first["read_attempted"]
    assert same["reason"] == alias["reason"] == "source_host_stopped"
    assert not same["read_attempted"] and not alias["read_attempted"]
    assert last["markdown"] == TEXT and "rejection details" not in str(result)


@pytest.mark.parametrize("status,headers", [
    (403, {"content-length": "11000000"}), (429, {"content-encoding": "unsupported"}),
])
async def test_rejected_denial_body_still_stops_requested_and_redirected_hosts(web, status, headers):
    service, routes, wire = web
    later, unaffected = OTHER + "/later", "https://third.example.test/a"
    routes.update({A: (302, {"location": OTHER}, b"redirect"), OTHER: (status, headers, b""),
                   B: body(), later: body(), unaffected: body()})
    report = await service.batch_scrape([A, B, later, unaffected])
    failed, same, redirected, good = report["pages"]
    assert targets(wire) == [A, OTHER, unaffected]
    assert failed["status"] == "failed" and failed["http_status_code"] == status
    for unread in [same, redirected]:
        assert unread["status"] == "unread" and unread["reason"] == "source_host_stopped"
        assert not unread["read_attempted"]
    assert good["markdown"] == TEXT
    assert report["limits"]["downloaded_bytes"] == len(b"redirect" + TEXT.encode())


@pytest.mark.parametrize("status,headers", [
    (206, {}), (200, {"Content-Range": "bytes 0-9/1000"}), (200, {"Content-Length": "1000"}),
])
async def test_partial_response_cannot_replace_a_complete_article(web, status, headers):
    service, routes, wire = web
    routes[A] = body()
    await service.scrape_url(A)
    prefix = TEXT.partition(" 단,")[0].encode()
    routes.update({A: (status, {"content-type": "text/markdown", **headers}, prefix), B: body()})
    result = await service.batch_scrape([A, B])
    failed, good = result["pages"]
    assert targets(wire) == [A, A, B] and result["status"] == "partial"
    assert failed["status"] == "failed" and failed["reason"] == "partial_response"
    assert not failed["archive_saved"] and "markdown" not in failed and "read_archive_hint" not in failed
    assert service.read_archive(A)["markdown"] == good["markdown"] == TEXT
    assert result["limits"]["downloaded_bytes"] == len(prefix + TEXT.encode())


async def test_partial_response_from_injected_fetcher_is_also_withheld(web, monkeypatch):
    service, _, wire = web

    async def fragment(url, **kwargs):
        return FetchResult(url, TEXT.encode(), "text/markdown", 206)

    monkeypatch.setattr(service.fetcher, "fetch", fragment)
    row, = (await service.batch_scrape([A]))["pages"]
    assert not wire and row["reason"] == "partial_response" and not row["archive_saved"]


@pytest.mark.parametrize("status,headers", [(206, {}), (200, {"Content-Range": "bytes 0-12/256"})])
async def test_partial_robots_does_not_grant_access_or_fill_the_cache(web, status, headers):
    service, routes, wire = web
    policy = ROOT + "/robots.txt"
    routes.update({policy: (status, headers, b"User-agent: *"), A: body(), B: body()})
    # The cache is also shared with non-batch readers.
    with pytest.raises(CrawlerNetworkError, match="robots.txt unavailable"):
        await service.fetcher.check_robots(A)
    failed, unread = (await service.batch_scrape([A, B]))["pages"]
    assert wire == [policy, policy] and failed["reason"] == "robots_unavailable"
    assert unread["reason"] == "source_host_stopped" and not unread["read_attempted"]
    routes[policy] = body(b"User-agent: *\nDisallow: /", "text/plain")
    blocked, = (await service.batch_scrape([A]))["pages"]
    assert wire == [policy] * 3 and blocked["reason"] == "robots_disallowed"


@pytest.mark.parametrize("exhausted", [False, True])
async def test_robot_size_reservation_only_counts_against_http_budget(web, monkeypatch, exhausted):
    service, routes, wire = web
    policy = ROOT + "/robots.txt"
    routes.update({policy: (200, {"content-length": "524289"}, b""), OTHER: body()})
    if exhausted:
        monkeypatch.setattr(batch, "MAX_HTTP_BODY_BYTES", 100)
    result = await service.batch_scrape([A, B, OTHER])
    first, same, last = result["pages"]
    limits = result["limits"]
    assert first["status"] == "failed" and not same["read_attempted"]
    assert limits["download_charge_bytes"] == limits["downloaded_bytes"]
    if exhausted:
        assert wire == [policy] and limits["http_body_charge_bytes"] == 100
        assert first["reason"] == same["reason"] == last["reason"] == "http_body_byte_limit"
    else:
        assert wire.count(policy) == 1 and targets(wire) == [OTHER]
        assert first["reason"] == "robots_unavailable" and same["reason"] == "source_host_stopped"
        assert limits["http_body_charge_bytes"] == limits["http_body_bytes"] + 512 * 1024
        assert last["markdown"] == TEXT


async def test_invalid_addresses_and_secrets_never_dispatch_or_echo(web):
    service, _, wire = web
    urls = ["file:///secret/path", "https://user:secret@example.test/", "https://127.0.0.1/",
            ROOT + "/a?%2574oken=secret", "https://blocked.test/path"]
    result = await service.batch_scrape(urls)
    assert not wire and "secret" not in str(result)
    assert result["status"] == "failed" and len(result["pages"]) == len(urls)
    assert all(row["reason"] == "invalid_public_url" and "url" not in row for row in result["pages"][:4])
    assert result["pages"][-1]["status"] == "failed"


async def test_known_api_url_still_requires_robots(web):
    service, routes, wire = web
    host = "https://www.ebi.ac.uk"
    routes[host + "/robots.txt"] = body(b"User-agent: *\nDisallow: /", "text/plain")
    url = host + "/europepmc/webservices/rest/PMC123/fullTextXML"
    result = await service.batch_scrape([url])
    assert wire == [host + "/robots.txt"]
    assert result["pages"][0]["reason"] == "robots_disallowed"


async def test_redirect_and_refresh_guards_metadata_policy_and_secret_exception(web):
    service, routes, wire = web
    policy = "https://policy.example.test/"
    service.devdocs.registry = [{"id": "test", "access_policy": "metadata_only", "scopes": [policy]}]

    async def broken():
        raise RuntimeError("secret API key")

    routes.update({A: (302, {"location": policy}, b""), B: (302, {"location": C + "?token=secret"}, b""),
                   C: body(REFRESH.replace(b"/c", b"/d?password=secret"), HTML), OTHER: broken})
    result = await service.batch_scrape([policy, A, B, C, OTHER])
    assert targets(wire) == [A, B, C, OTHER] and "secret" not in str(result)
    assert [row["reason"] for row in result["pages"][:2]] == ["metadata_only"] * 2
    assert all(not row["archive_saved"] for row in result["pages"])


async def test_deadline_cancels_inflight_keeps_prior_capture_and_never_dispatches_tail(web, monkeypatch):
    service, routes, wire = web
    cancelled = asyncio.Event()

    class SlowStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            try:
                yield b"partial"
                await asyncio.Event().wait()
            finally:
                cancelled.set()

    async def stall():
        return httpx.Response(200, stream=SlowStream())

    routes.update({A: body(), B: stall})
    monkeypatch.setattr(research, "TOTAL_SECONDS", 1)
    result = await service.batch_scrape([A, B, C])
    assert cancelled.is_set() and targets(wire) == [A, B]
    first, failed, unread = result["pages"]
    assert first["archive_saved"] and first["markdown"] == TEXT
    assert failed["reason"] == unread["reason"] == "total_timeout"
    assert failed["read_attempted"] and not unread["read_attempted"]
    assert result["limits"]["interrupted_fetch"] and "total_timeout" in result["limits"]["limits_reached"]
    assert result["limits"]["http_body_bytes"] == len(ROBOTS + TEXT.encode() + b"partial")
    assert result["limits"]["downloaded_bytes"] == len(TEXT.encode())


async def test_external_cancellation_propagates_without_writes(web):
    service, routes, wire = web
    started = asyncio.Event()

    async def stall():
        started.set()
        await asyncio.Event().wait()

    routes[A] = stall
    task = asyncio.create_task(service.batch_scrape([A, B]))
    await asyncio.wait_for(started.wait(), 3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert targets(wire) == [A] and not service.archive.get_stored(A, 3600)


async def test_deadline_between_original_and_extraction_preserves_actual_save_status(web, monkeypatch):
    service, routes, wire = web
    routes[A] = body(make_text_pdf(1), "application/pdf")
    clock = SimpleNamespace(now=0)
    save = service.originals.save

    def slow_save(*args, **kwargs):
        result = save(*args, **kwargs)
        clock.now += research.TOTAL_SECONDS + 1
        return result

    monkeypatch.setattr(batch, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(service.originals, "save", slow_save)
    first, unread = (await service.batch_scrape([A, B]))["pages"]
    assert targets(wire) == [A] and first["raw_original_stored"]
    assert first["archive_issue"] == unread["reason"] == "total_timeout"
    assert not first["archive_saved"] and "read_archive_hint" not in first
    assert not service.archive.get_stored(A, 3600)


async def test_mcp_rejects_non_boolean_and_honors_no_archive(web):
    service, routes, wire = web
    routes[A] = body()
    async with Client(server.build_mcp(service)) as client:
        rejected = await client.call_tool("batch_scrape", {"urls": [A], "save_to_archive": "false"},
                                          raise_on_error=False)
        assert rejected.is_error and not wire
        call = await client.call_tool("batch_scrape", {"urls": [A], "save_to_archive": False})
        row, = call.structured_content["pages"]
        assert row["markdown"] == TEXT and not row["archive_saved"]
        assert "read_archive_hint" not in row and not service.archive.get_stored(A, 3600)


@pytest.mark.parametrize("long_urls", [False, True])
async def test_real_mcp_registration_and_compact_response_maintain_pinned_prefixes(web, long_urls):
    service, routes, _ = web
    urls = [f"{ROOT}/{i}/".ljust(4096, "x") if long_urls else f"{ROOT}/{i}" for i in range(5)]
    data = "# " + "대상" * 300 + "\n\n" + '한글 🎓 "≤" \\ 42\n' * 2500
    for index, url in enumerate(urls):
        final = f"{ROOT}/final{index}/".ljust(4096, "y") if long_urls else f"{ROOT}/final{index}/"
        routes[url] = 302, {"location": final}, b""
        routes[final] = body(data.encode())
    async with Client(server.build_mcp(service)) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}
        props = tools["batch_scrape"].inputSchema["properties"]
        assert props["urls"]["maxItems"] == 5 and props["max_chars_per_page"]["minimum"] == 100
        assert "query" not in props and props["save_to_archive"]["default"] is True
        call = await client.call_tool("batch_scrape", {"urls": urls, "max_chars_per_page": 12000})
        result = call.structured_content
        assert json.loads(call.content[0].text) == result and len(call.content[0].text.encode()) <= 48 * 1024
        check_size(result)
        assert len(result["pages"]) == 5 and "response_byte_limit" in result["limits"]["limits_reached"]
        for index, row in enumerate(result["pages"]):
            assert row["read_archive_hint"]["url"] == urls[index]
            assert row["truncated"] and row["next_offset"] >= 100
            assert row["char_range"] == [0, row["next_offset"]]
            assert row["markdown"] == data[:row["next_offset"]]
            assert row["read_archive_hint"]["expected_content_sha256"] == sha256(data.encode()).hexdigest()


@pytest.mark.parametrize("arguments", [
    {"urls": []}, {"urls": [A] * 6}, {"urls": A}, {"urls": [None]}, {"urls": [A], "save_to_archive": 0},
    {"urls": [A], "max_chars_per_page": True}, {"urls": [A], "max_chars_per_page": 99},
    {"urls": [A], "max_chars_per_page": 12001},
])
async def test_input_limits_precede_requests(web, arguments):
    service, _, wire = web
    with pytest.raises(ValueError):
        await service.batch_scrape(**arguments)
    with pytest.raises(ValueError):
        server.BatchScrapeInput.model_validate(arguments)
    assert not wire


def test_authenticated_rest_refuses_origin_and_forwards_options(web):
    service, routes, wire = web
    routes[A] = body((TEXT * 100).encode())
    auth = {"Authorization": "Bearer " + TOKEN}
    args = {"urls": [A], "max_chars_per_page": 100, "save_to_archive": False}
    path = "/api/batch-scrape"
    with TestClient(server.create_http_app(service.settings, service), base_url="http://localhost") as client:
        assert client.post(path, json=args).status_code == 401
        assert client.post(path, json=args, headers=auth | {"Origin": ROOT}).status_code == 403
        assert client.post(path, json=args | {"query": "extra"}, headers=auth).status_code == 422
        assert not wire
        response = client.post(path, json=args, headers=auth)
        assert response.status_code == 200 and len(response.content) <= 48 * 1024
        row, = response.json()["pages"]
        assert not row["archive_saved"] and row["char_range"] == [0, 100]


def test_batch_cli_reads_urls_without_query_or_archive(web, monkeypatch, capsys):
    service, routes, wire = web
    routes.update({A: body((TEXT * 100).encode()), B: body()})
    monkeypatch.setattr(server.Settings, "from_env", lambda: service.settings)
    monkeypatch.setattr(server, "CrawlerService", lambda _: service)
    monkeypatch.setattr(sys, "argv", ["crawler", "batch-scrape", A, B, "--max-chars-per-page", "100", "--no-archive"])
    server.main()
    result = json.loads(capsys.readouterr().out)
    assert targets(wire) == [A, B] and not result["save_to_archive"]
    assert [row["markdown"] for row in result["pages"]] == [(TEXT * 100)[:100], TEXT]
