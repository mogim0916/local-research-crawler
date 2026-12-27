"""Synthetic DNS and HTTP only, including a real httpcore pool over an in-memory backend."""

import asyncio
import gzip
import json
import logging
import time
from contextlib import aclosing, asynccontextmanager
from unittest.mock import AsyncMock

import httpcore
import httpx
import pytest

from local_crawler import provider_health
from local_crawler.config import Settings
from local_crawler.discovery import WebDiscovery
from local_crawler.network import CrawlerNetworkError, HTTPBudget, SafeFetcher
from local_crawler.search_providers import SEARCH_BODY_LIMIT, keyed_providers

KEY = "Fake-Kakao-Key"
CREDENTIALS = {"kakao_rest_api_key": KEY}
OTHER = "Other-Naver-ID"
URL = "https://dapi.kakao.com/v2/search/web"
PUBLIC = "93.184.216.34"
OK = b'{"documents":[]}'


@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    monkeypatch.setattr(provider_health, "_STATES", {})


@asynccontextmanager
async def wire(respond, resolver=None, **options):
    async with httpx.MockTransport(respond) as transport, SafeFetcher(
        interval=0, resolver=resolver or AsyncMock(return_value=[PUBLIC]), transport=transport, **options
    ) as fetcher:
        settings = Settings(**CREDENTIALS, naver_client_id=OTHER)
        engine = WebDiscovery(fetcher, ddgs_search="off", keyed_providers=keyed_providers(settings, fetcher))
        async with aclosing(engine):
            yield engine


async def call(fetcher, name="kakao", query="자료", limit=2, credentials=CREDENTIALS):
    return await fetcher.fetch_search_api(name, query, limit, credentials=credentials, on_dispatch=lambda: None)


@pytest.mark.parametrize("options", [
    {"name": URL}, {"name": "naver"}, {"name": "brave"}, {"query": KEY},
    {"query": "Fake%252DKakao%252DKey"}, {"query": "x\r\n"}, {"query": "\ud800"},
    {"limit": 21}, {"limit": True}, {"limit": -1}, {"query": "가" * 4097}, {"query": "🤖" * 800},
    {"credentials": {}}, {"credentials": {"kakao_rest_api_key": "a\nb"}},
    {"credentials": {"kakao_rest_api_key": KEY, "host": "example.test"}},
    {"credentials": {"brave_search_api_key": KEY}}, {"credentials": {"kakao_rest_api_key": "a" * 1025}},
])
async def test_no_unscoped_keyed_fetch(options):
    resolve = AsyncMock(return_value=[PUBLIC])
    async with wire(AsyncMock(), resolve) as engine:
        with pytest.raises(ValueError) as error:
            await call(engine.fetcher, **options)
        assert KEY not in repr(error.value)
    resolve.assert_not_awaited()


async def test_no_broadening_old_authentication_scopes():
    resolve = AsyncMock(return_value=[PUBLIC])
    async with wire(AsyncMock(), resolve) as engine:
        with pytest.raises(CrawlerNetworkError):
            await engine.fetcher.fetch_api(URL, authorization="Bearer " + KEY)
        with pytest.raises(CrawlerNetworkError):
            await engine.fetcher.fetch_api_keyed(URL, header_name="x-api-key", header_value=KEY, scope_prefix=URL)
    resolve.assert_not_awaited()


@pytest.mark.parametrize("answer", [[PUBLIC, "127.0.0.1"], ["169.254.169.254"], ["::1"]])
async def test_a_private_address_stops_the_authenticated_request(answer):
    resolve = AsyncMock(return_value=answer)
    respond = AsyncMock()
    async with wire(respond, resolve) as engine:
        result = await engine.search("자료")
    attempt, = result["attempts"]
    assert resolve.await_count == 1 and respond.await_count == 0
    assert not attempt["request_dispatched"] and attempt["outcome"] == "blocked"
    assert attempt["error_type"] == "non_public_destination"


async def test_only_the_search_is_requested_and_the_budget_stops_the_next_one():
    # The API hosts forbid crawlers everything (Naver: "Disallow: /"). A keyed API call is no crawl.
    paths = []

    def respond(request):
        paths.append(request.url.path)
        return httpx.Response(200, content=OK, headers={"content-type": "application/json"})

    async with wire(respond) as engine:
        budget = HTTPBudget(1, 1024)
        with budget.active():
            first, second = await engine.search("자료"), await engine.search("다른 자료")
    assert first["status"] == "no_results" and first["attempts"][0]["request_dispatched"]
    attempt, = second["attempts"]
    assert attempt["outcome"] == "blocked" and not attempt["request_dispatched"]
    assert paths == ["/v2/search/web"] and budget.requests == 1


@pytest.mark.parametrize("location", [URL, "https://api.search.brave.com/", "http://127.0.0.1/", "/path"])
async def test_never_follow_even_same_endpoint_redirect_or_echo(location):
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(307, headers={"Location": location + "?token=" + KEY, "Set-Cookie": "auth=" + KEY})

    async with wire(respond) as engine:
        result = await engine.search("자료")
    assert len(calls) == 1 and result["error_code"] == "http_error"
    assert result["attempts"][0]["request_dispatched"] and KEY not in str(result)


@pytest.fixture
def httpcore_logs(caplog, monkeypatch):
    # A desktop host can route httpcore to a file with propagation disabled.
    # Inspect the actual DEBUG events before any desktop redaction, in either test order.
    logger = logging.getLogger("httpcore")
    monkeypatch.setattr(logger, "handlers", [caplog.handler])
    monkeypatch.setattr(logger, "propagate", False)
    caplog.set_level(logging.DEBUG, logger="httpcore")
    return caplog


@pytest.mark.parametrize("kind", ["http", "unexpected", "cancel", "timeout", "denial"])
async def test_errors_cannot_retain_authentication_or_raw_server_diagnostics(kind, httpcore_logs):
    def respond(request):
        if kind == "http":
            raise httpx.ConnectError(KEY, request=request)
        if kind == "unexpected":
            raise RuntimeError(KEY)
        if kind == "cancel":
            raise asyncio.CancelledError(KEY)
        if kind == "timeout":
            raise TimeoutError(KEY)
        return httpx.Response(403, headers={"Retry-After": KEY}, text=KEY)

    httpcore_logs.set_level(logging.DEBUG)
    async with wire(respond) as engine:
        with pytest.raises(asyncio.CancelledError if kind == "cancel" else CrawlerNetworkError) as error:
            await call(engine.fetcher)
        exc = error.value
        assert exc.__context__ is None and exc.__cause__ is None
        assert KEY not in repr((exc, vars(exc)))
        if kind != "cancel":
            result = await engine.search("자료", deadline=time.monotonic() + 6)
            assert "검색 서비스로" in str(result["warnings"])
            assert KEY not in str(result) and result["attempts"][0]["error_message_sha256"] is None
            if kind == "denial":
                assert result["error_code"] == "auth_error"
    assert KEY not in httpcore_logs.text


async def test_httpcore_debug_headers_cannot_reflect_key(httpcore_logs):
    answer = (b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nX-Echo: " + KEY.encode()
              + b"\r\nContent-Length: " + str(len(OK)).encode() + b"\r\n\r\n" + OK)
    backend = httpcore.AsyncMockBackend([answer])
    async with httpx.AsyncHTTPTransport(trust_env=False) as transport:
        transport._pool = httpcore.AsyncConnectionPool(network_backend=backend)
        async with SafeFetcher(resolver=AsyncMock(return_value=[PUBLIC]), interval=0, transport=transport) as fetcher:
            assert await call(fetcher) == OK
    assert httpcore_logs.text.count("receive_response_headers.complete") == 1
    assert KEY not in httpcore_logs.text and "X-Echo" not in httpcore_logs.text


async def test_oversized_denial_still_opens_circuit():
    def respond(request):
        return httpx.Response(429, text=KEY * 100)

    async with wire(respond, max_bytes=20) as engine:
        result = await engine.search("자료")
    attempt, = result["attempts"]
    assert attempt["outcome"] == "ratelimited" and attempt["breaker_after"] == "open"
    assert KEY not in str(result)


@pytest.mark.parametrize("body", [
    b"null", b"[]", b"{}", b'{"documents": {}}', b'{"documents": [], "errorType":"login"}',
    b'{"documents": [], "total":NaN}',
    b'{"documents":null,"documents":[]}', b'\xff', b"[" * 5000, b'{"documents":[1]}',
    json.dumps({"documents": [{"url": "https://example.org", "title": "x" * 4001}]}).encode(),
    b'{"documents":[{"url":"https://example.org/","title":"\\ud800"}]}',
])
async def test_invalid_payload_is_not_a_successful_empty_search(body):
    def respond(request):
        return httpx.Response(200, content=body, headers={"content-type": "application/json"})

    async with wire(respond) as engine:
        result = await engine.search("자료")
    assert result["status"] == "error" and result["attempts"][0]["outcome"] == "invalid_response"


class ChunkStream(httpx.AsyncByteStream):
    def __init__(self, body):
        self.body = body
        self.closed = False

    async def __aiter__(self):
        yield self.body

    async def aclose(self):
        self.closed = True


@pytest.mark.parametrize("mode", ["declared", "stream", "gzip", "bad_encoding", "partial", "mime", "api_cap"])
async def test_body_limit_and_cleanup(mode):
    headers = {"content-type": "application/json"}
    body = OK
    if mode in {"stream", "gzip"}:
        body += b" " * 2000
        if mode == "gzip":
            body = gzip.compress(body)
            headers["content-encoding"] = "gzip"
    if mode == "declared":
        headers["content-length"] = "9" * 300
    if mode == "bad_encoding":
        headers["content-encoding"] = "br"
    if mode == "mime":
        headers["content-type"] = "text/html"
    if mode == "api_cap":
        body += b" " * SEARCH_BODY_LIMIT
    stream = ChunkStream(body)

    def respond(request):
        return httpx.Response(206 if mode == "partial" else 200, headers=headers, stream=stream)

    async with wire(respond, max_bytes=SEARCH_BODY_LIMIT * 2 if mode == "api_cap" else 512) as engine:
        result = await engine.search("자료")
    assert stream.closed and result["attempts"][0]["outcome"] == "invalid_response"


async def test_echoes_and_untrusted_fields_do_not_escape_even_encoded_or_in_urls():
    good = {"url": "https://paper.example.org/ok", "title": "독립 기록"}
    bad = [
        {"title": KEY}, {"contents": KEY.swapcase()}, {"url": good["url"] + "?next=Fake%252DKakao%252DKey"},
        {"datetime": KEY}, {"title": OTHER}, {"url": "https://" + KEY + ".example.org/"},
        {"contents": "Fake-<b>Kakao</b>-Key"}, {"title": "Fake&#45;Kakao-Key"},
        {"url": "https://user:pass@example.org"}, {"url": "http://127.0.0.1/"},
        {"url": "http://0x7f.0.0.1/"}, {"url": "file:///local"}, {"url": "javascript:alert(1)"},
        {"title": "bad\x00title"}, {"title": "<![bad]>"}, {"contents": "x" * 8001},
    ]

    def respond(request):
        docs = [{**good, **row} for row in bad] + [{**good, "provider": KEY, "body": KEY, "href": KEY}]
        return httpx.Response(200, headers={"Link": KEY, "ETag": KEY}, json={"documents": docs, "meta": {KEY: OTHER}})

    async with wire(respond) as engine:
        result = await engine.search("자료")
        direct = await engine._keyed_providers["kakao"].search("자료", 20, deadline=time.monotonic() + 4)
    assert result["status"] == "ok" and len(result["results"]) == 1
    assert result["results"][0]["provider_local_rank"] == len(bad) + 1
    assert result["results"][0]["title"] == good["title"]
    assert result["attempts"][0]["candidate_counts"]["invalid"] == len(bad)
    for secret in (KEY, OTHER, "Fake%252D", "Fake&#45;", "Fake-<b>"):
        assert secret.casefold() not in repr((direct, result)).casefold()
