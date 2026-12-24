"""Offline failure receipts, including budgets layered on top of SafeFetcher."""

from contextlib import aclosing
from http import HTTPStatus

import httpx
import pytest

from local_crawler import universal_research as research
from local_crawler.config import Settings
from local_crawler.errors import CrawlerError, error_code
from local_crawler.network import CrawlerNetworkError, FetchResult, PartialResponseError, SafeFetcher
from local_crawler.read_budget import ReadBudget
from local_crawler.service import CrawlerService


ROOT = "https://library.example.test/"
URL = ROOT + "record.md"


async def resolve(host, port):
    return ["93.184.216.34"]


@pytest.mark.parametrize(("case", "code"), [
    ("dns", "dns_error"),
    ("empty_dns", "dns_error"),
    ("private", "non_public_destination"),
    ("loop", "redirect_error"),
    ("bad_location", "redirect_error"),
    ("missing_location", "redirect_error"),
    ("compressed", "decode_error"),
    ("read", "network_error"),
    ("timeout", "timeout"),
    ("denial", "http_error"),
    ("partial", "partial_response"),
])
async def test_transport_reports_the_cause_without_echoing_private_details(case, code):
    async def resolver(host, port):
        if case == "dns":
            raise OSError("private detail")
        if case == "empty_dns":
            return []
        if case == "private":
            return ["127.0.0.1"]
        return await resolve(host, port)

    def respond(request):
        assert case not in {"dns", "empty_dns", "private"}
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if case == "read":
            raise httpx.ReadError("private detail")
        if case == "timeout":
            raise httpx.ReadTimeout("private detail")
        if case == "compressed":
            return httpx.Response(200, headers={"Content-Encoding": "br"})
        if case == "denial":
            return httpx.Response(403, content=b"private detail")
        if case == "partial":
            return httpx.Response(206, content=b"private detail")
        location = {"loop": URL, "bad_location": "http://[private detail"}.get(case)
        return httpx.Response(302, headers={"Location": location} if location else {}, content=b"move")

    async with SafeFetcher(interval=0, transport=httpx.MockTransport(respond), resolver=resolver) as fetcher:
        budget = research.ResearchBudget(fetcher, [], 128)
        with pytest.raises(CrawlerNetworkError) as caught:
            await budget.fetch(URL)
    assert error_code(caught.value) == code
    failure, = budget.failures
    assert "private detail" not in str(failure) + str(caught.value)
    if case in {"partial", "denial"}:
        assert failure["status"] == ("http_206" if case == "partial" else "http_403")
        assert failure.get("error_code", "http_error") == code
    else:
        assert failure["status"] == code
    assert budget.received == budget.charged
    assert budget.received == (14 if case in {"partial", "denial"} else 4 if code == "redirect_error" else 0)
    assert not budget.responses


@pytest.mark.parametrize(("exc", "code"), [
    (httpx.ReadTimeout("unrelated text"), "timeout"),
    (httpx.ConnectError("HTTP private detail"), "network_error"),
    (httpx.DecodingError("size 0"), "decode_error"),
    (UnicodeDecodeError("utf8", b"x", 0, 1, "download failed"), "decode_error"),
    (CrawlerNetworkError("HTTP request failed (ConnectError)."), "network_error"),
    (CrawlerNetworkError("opaque", code="not_a_public_code"), "network_error"),
    (CrawlerNetworkError("HTTP error, size limit", code="dns_error"), "dns_error"),
    (CrawlerNetworkError("Response exceeds download size limit.", code="too_large"), "too_large"),
    (CrawlerNetworkError("unclassified failure"), "network_error"),
    (CrawlerNetworkError("Could not download https://library.example.test/"), "network_error"),
    (CrawlerError("markdown_invalid_utf8", code="decode_error"), "decode_error"),
    (ValueError("unsupported MIME"), "unsupported"),
    (ValueError("download_byte_limit"), "unsupported"),
    (CrawlerError("download_byte_limit", code="download_byte_limit"), "download_byte_limit"),
    (CrawlerError("page_request_limit", code="budget_exhausted"), "budget_exhausted"),
])
def test_unwrapped_and_typed_errors_keep_transport_and_parser_codes_distinct(exc, code):
    assert error_code(exc) == code


@pytest.mark.parametrize(("case", "code"), [
    ("size", "robots_unavailable"), ("range", "robots_unavailable"),
    ("delay", "robots_pacing_limit"), ("deny", "robots_disallowed"),
])
async def test_policy_failure_never_reserves_document_bytes_and_stops_host(case, code):
    paths = []

    def respond(request):
        paths.append(request.url.path)
        if case == "size":
            return httpx.Response(200, headers={"Content-Length": str(512 * 1024 + 1)})
        if case == "range":
            return httpx.Response(206, content=b"User-agent: *\nAllow: /")
        rule = "Crawl-delay: 60" if case == "delay" else "Disallow: /"
        return httpx.Response(200, text=f"User-agent: *\n{rule}\n")

    async with SafeFetcher(interval=0, resolver=resolve, max_pacing_wait=0,
                           transport=httpx.MockTransport(respond)) as fetcher:
        budget = research.ResearchBudget(fetcher, [], 5, read_recovery=True)
        with pytest.raises(CrawlerNetworkError) as caught:
            await budget.fetch(URL)
        assert error_code(caught.value) == code
        with pytest.raises(ValueError, match="source_host_stopped"):
            await budget.fetch("https://www.library.example.test/second")
    assert paths == ["/robots.txt"] and budget.calls == 1
    assert budget.received == budget.charged == 0


async def test_redirect_reservation_uses_remaining_budget_and_preserves_item_limit(monkeypatch):
    monkeypatch.setattr(research, "DOWNLOAD_BYTES", 9)
    paths = []

    def respond(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        paths.append(request.url.path)
        if request.url.path == "/start":
            return httpx.Response(302, headers={"Location": "/target"}, content=b"ab")
        return httpx.Response(200, headers={"Content-Length": "12"})

    async with SafeFetcher(interval=0, resolver=resolve, transport=httpx.MockTransport(respond)) as fetcher:
        budget = research.ResearchBudget(fetcher, [], 6)
        with pytest.raises(CrawlerNetworkError) as initial:
            await budget.fetch(URL)
        assert error_code(initial.value) == "too_large"
        assert (budget.received, budget.charged, budget.limits) == (0, 6, [])
        with pytest.raises(CrawlerNetworkError) as remaining:
            await budget.fetch(ROOT + "start")
        assert error_code(remaining.value) == "download_byte_limit"
        assert (remaining.value.downloaded_bytes, remaining.value.download_charge_bytes) == (2, 3)
        with pytest.raises(ValueError, match="download_byte_limit") as exhausted:
            await budget.fetch(ROOT + "unread")
        assert error_code(exhausted.value) == "download_byte_limit"
    assert (budget.received, budget.charged, budget.calls) == (2, 9, 2)
    assert [row["status"] for row in budget.failures] == ["too_large", "download_byte_limit"]
    assert paths == ["/record.md", "/start", "/target"]


@pytest.mark.parametrize(("status", "headers"), [
    (206, {}), (200, {"Content-Range": "bytes 0-2/8"}), (200, {"content-length": "8"}),
])
@pytest.mark.parametrize("outer", ["research", "docs"])
async def test_injected_partial_body_never_reaches_the_reader(outer, status, headers):
    class Fetcher:
        async def fetch(self, url, **kwargs):
            return FetchResult(url, b"abc", "text/plain", status, headers, 5, 6)

    if outer == "research":
        budget = research.ResearchBudget(Fetcher(), [], 8)
        with pytest.raises(PartialResponseError):
            await budget.fetch(URL)
        assert not budget.responses
        assert (budget.received, budget.charged) == (5, 6)
    else:
        docs = ReadBudget(Fetcher(), max_calls=1)
        with pytest.raises(PartialResponseError):
            await docs.fetch(URL, scope_prefix=ROOT)
        assert (docs.received, docs.charged) == (5, 6)


@pytest.mark.parametrize(("mode", "expected"), [
    ("unknown_size", (0, 5)), ("large_body", (6, 6)), ("redirect_cost", (6, 7)),
])
async def test_foreign_size_error_reserves_only_unknown_costs(mode, expected):
    class Fetcher:
        async def fetch(self, url, **kwargs):
            if mode == "unknown_size":
                raise CrawlerNetworkError("Response exceeds download size limit.", code="too_large")
            if mode == "redirect_cost":
                return FetchResult(URL, b"abc", "text/plain", 200, {}, 6, 7)
            return FetchResult(URL, b"abcdef", "text/plain", 200)

    budget = research.ResearchBudget(Fetcher(), [], 5)
    with pytest.raises(ValueError) as caught:
        await budget.fetch(URL)
    assert error_code(caught.value) == "too_large"
    assert (budget.received, budget.charged) == expected
    assert not budget.limits and not budget.responses


async def test_untrusted_error_text_is_not_a_parser_code(tmp_path):
    class Fetcher:
        async def fetch(self, url, **kwargs):
            raise httpx.ReadError("docc_C:/private/detail")

        async def aclose(self):
            pass

    settings = Settings(db_path=tmp_path / "archive.db", document_root=tmp_path / "inbox",
                        decisions_api="off", ddgs_search="off")
    async with aclosing(CrawlerService(settings, fetcher=Fetcher(), allow_local_files=False)) as service:
        reading = await service.research_web("record", urls=[URL], ttl_hours=0)
        docs = await service.devdocs.query_docs("record", root_url=ROOT, urls=[URL], ttl_hours=0)
    assert reading["failed_urls"][0]["status"] == docs["pages"][0]["status"] == "network_error"
    assert "private" not in str(reading["failed_urls"]) + str(docs["pages"])


@pytest.mark.parametrize("mode", ["declared", "long_declaration", "compressed", "httpx", "enum"])
async def test_unreadable_denial_still_stops_the_host(mode):
    def respond(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if mode == "compressed":
            return httpx.Response(429, headers={"Content-Encoding": "br"})
        headers = {"Content-Length": "9" * 5000 if mode == "long_declaration" else "12"}
        return httpx.Response(429, headers=headers)

    async def denied(url, **kwargs):
        if mode == "enum":
            return FetchResult(url, b"no", "text/plain", HTTPStatus.TOO_MANY_REQUESTS)
        httpx.Response(429, request=httpx.Request("GET", url), content=b"no").raise_for_status()

    async with SafeFetcher(interval=0, resolver=resolve, transport=httpx.MockTransport(respond)) as fetcher:
        if mode in {"httpx", "enum"}:
            fetcher.fetch = denied
        budget = research.ResearchBudget(fetcher, [], 5, read_recovery=True)
        with pytest.raises((CrawlerNetworkError, httpx.HTTPStatusError)):
            await budget.fetch(URL)
        with pytest.raises(ValueError, match="source_host_stopped"):
            await budget.fetch(ROOT + "second.md")
    assert budget.calls == 1 and budget.failures[0]["status"] == "http_429"
    assert (budget.received, budget.charged) == {
        "declared": (0, 5), "long_declaration": (0, 5), "compressed": (0, 0), "httpx": (2, 2), "enum": (2, 2),
    }[mode]
