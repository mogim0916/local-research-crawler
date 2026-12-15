"""Offline contracts for the official Responses web search adapter."""
import asyncio
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
import hashlib
import json
import time

import httpx
import pytest

from local_crawler import openai_search
from local_crawler.discovery import WebDiscovery
from local_crawler.openai_search import OpenAIWebSearch


URL = "https://papers.example/verified"
SECOND = "https://papers.example/other"
PROSE_URL = "https://prose.example/unverified"


def _tool(status="completed", action="search", sources=(URL,)):
    return {
        "type": "web_search_call", "status": status,
        "action": {"type": action, "sources": [{"type": "url", "url": url} for url in sources]},
    }


def _message(*annotations, status="completed"):
    return {
        "type": "message", "status": status, "content": [{
            "type": "output_text", "text": f"Generated prose [{URL}]({PROSE_URL})",
            "annotations": list(annotations),
        }],
    }


def _citation(url=URL, title="Verified title"):
    return {"type": "url_citation", "url": url, "title": title, "start_index": 0, "end_index": 2}


def _payload(*output, **fields):
    return {"status": "completed", "output": list(output), **fields}


@pytest.fixture
def clients(request):
    """Unique synthetic identities allow production cap state to remain process-global."""
    return _Clients(f"test-only-credential-for-{request.node.name}")


class _Clients:
    def __init__(self, key):
        self.key = key

    def make(self, handler, **kwargs):
        return OpenAIWebSearch(self.key, transport=httpx.MockTransport(handler), **kwargs)

    def responding(self, payload, **kwargs):
        return self.make(lambda _: httpx.Response(200, json=payload), **kwargs)


async def _search(provider, *, limit=5, seconds=5, query="공개 연구 질의", **kwargs):
    return await provider.search(query, limit, deadline=time.monotonic() + seconds, **kwargs)


class _Stream(httpx.AsyncByteStream):
    def __init__(self, chunks=(), stall=False):
        self.chunks = chunks
        self.stall = stall
        self.reads = 0
        self.started = asyncio.Event()
        self.closed = asyncio.Event()

    async def __aiter__(self):
        self.started.set()
        if self.stall:
            await asyncio.Future()
        for chunk in self.chunks:
            self.reads += 1
            yield chunk

    async def aclose(self):
        self.closed.set()


async def test_fixed_request_lazy_client_and_no_secret_repr(clients, monkeypatch):
    calls = []
    options = []
    original = httpx.AsyncClient
    monkeypatch.setenv("HTTPS_PROXY", "http://reserved.invalid:99")

    def make_client(**kwargs):
        options.append(kwargs)
        return original(**kwargs)

    def handler(request):
        assert request.method == "POST"
        assert str(request.url) == "https://api.openai.com/v1/responses"
        assert request.headers["authorization"] == f"Bearer {clients.key}"
        assert request.headers["accept-encoding"] == "identity"
        assert clients.key.encode() not in request.content
        calls.append(request.content)
        return httpx.Response(200, json=_payload(_tool()))

    monkeypatch.setattr(httpx, "AsyncClient", make_client)
    provider = clients.make(handler)
    assert provider.enabled and provider.name == "openai_web_search"
    assert not options and clients.key not in repr(provider)
    async with asyncio.TaskGroup() as tasks:
        identified = tasks.create_task(_search(provider, context="추가 문맥", language="ko-KR"))
        plain = tasks.create_task(_search(provider, query="이미 있는 문맥", context="있는   문맥"))
    assert identified.result().outcome == plain.result().outcome == "ok"
    assert len(options) == 1
    assert options[0]["trust_env"] is False
    assert options[0]["follow_redirects"] is False
    assert options[0]["verify"] is True
    assert options[0]["timeout"] == 20.0
    expected = [
        {
            "model": "gpt-6-luna", "input": "공개 연구 질의\nContext: 추가 문맥\nPreferred source language: ko-KR",
            "tools": [{"type": "web_search"}], "tool_choice": "required",
            "include": ["web_search_call.action.sources"], "store": False,
            "max_tool_calls": 1, "max_output_tokens": 2048, "reasoning": {"effort": "none"},
        },
        {
            "model": "gpt-6-luna", "input": "이미 있는 문맥", "tools": [{"type": "web_search"}],
            "tool_choice": "required", "include": ["web_search_call.action.sources"], "store": False,
            "max_tool_calls": 1, "max_output_tokens": 2048, "reasoning": {"effort": "none"},
        },
    ]
    assert calls == [
        json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8") for body in expected
    ]
    client = provider._client
    await provider.aclose()
    await provider.aclose()
    assert client.is_closed
    assert (await _search(provider)).outcome == "skipped_unconfigured"
    assert len(calls) == 2


async def test_structured_return_order_exact_titles_and_reported_usage(clients):
    annotated_only = "https://papers.example/annotation-only"
    payload = _payload(
        _tool("searching", "search", (PROSE_URL,)),
        _tool("searching", "open_page", (PROSE_URL,)),
        {"type": "reasoning", "summary": [{"text": f"Untrusted {PROSE_URL}"}]},
        _message(_citation(URL + "/", "Different URL"), _citation(SECOND), _citation(annotated_only)),
        _tool(sources=(URL, SECOND, URL)),
        _message(_citation(URL, "Incomplete title"), status="in_progress"),
        usage={
            "input_tokens": 12_000, "output_tokens": 1_200, "total_tokens": 13_200,
            "input_tokens_details": {"cached_tokens": 2_000, "cache_write_tokens": 24},
            "output_tokens_details": {"reasoning_tokens": 500},
        },
        tool_usage={"web_search": {"num_requests": 1}, "ignored": {"num_requests": 100}},
    )
    provider = clients.responding(payload)
    try:
        receipt = await _search(provider, limit=4)
        limited = await _search(provider, limit=1)
    finally:
        await provider.aclose()
    assert receipt.outcome == "ok"
    assert [row["url"] for row in receipt.results] == [URL + "/", SECOND, annotated_only, URL]
    assert [row["title"] for row in receipt.results] == [
        "Different URL", "Verified title", "Verified title", "",
    ]
    assert [row["title_available"] for row in receipt.results] == [True, True, True, False]
    assert [row["provider_return_order"] for row in receipt.results] == [3, 2, 4, 1]
    assert all(
        row["snippet"] == "" and row["structured_source"] and row["metadata_only"]
        and row["source_engine"] == "openai_web_search"
        and not row["content_read"] and not row["title_generated"]
        for row in receipt.results
    )
    assert limited.results == receipt.results[:1]
    assert receipt.metadata["response_status"] == "completed"
    assert receipt.metadata["request_dispatched"] is True
    assert receipt.metadata["web_search_status_counts"] == {
        "search": {"searching": 1, "completed": 1}, "open_page": {"searching": 1},
    }
    assert receipt.metadata["tool_usage"] == {"web_search": {"num_requests": 1}}
    assert receipt.metadata["usage"] == payload["usage"]
    assert receipt.metadata["cost_basis"] == "reported_search_requests"
    assert receipt.metadata["cost_uncertain"] is True
    assert receipt.estimated_cost_usd == 0.01162
    assert receipt.metadata["budget_debit_usd"] == 0.0218
    assert PROSE_URL not in repr(receipt)


async def test_cited_canonical_aliases_are_selected_before_a_full_cap(clients):
    uncited = [f"https://papers.example/uncited/{index}" for index in range(65)]
    source_alias = URL + "?utm_source=search"
    blank_alias = URL + "#blank"
    titled_alias = URL + "?gclid=annotation#heading"
    duplicate_title = URL + "?utm_source=other"
    payload = _payload(
        _tool(sources=(*uncited, source_alias, URL)),
        _message(
            _citation(blank_alias, ""),
            _citation(titled_alias, "Actual annotation title"),
            _citation(duplicate_title, "Later conflicting title"),
            _citation(SECOND, ""),
        ),
        _message(_citation(uncited[0], "Partial title"), status="incomplete"),
    )
    provider = clients.responding(payload)
    try:
        receipt = await _search(provider, limit=3)
    finally:
        await provider.aclose()
    first, second, third = receipt.results
    assert [row["url"] for row in receipt.results] == [URL, SECOND, uncited[0]]
    assert [row["title"] for row in receipt.results] == ["Actual annotation title", "", ""]
    assert [row["provider_return_order"] for row in receipt.results] == [66, 71, 1]
    assert first["provider_source_url"] == source_alias
    assert first["provider_citation_url"] == titled_alias
    assert first["provider_citation_order"] == 2
    assert first["provider_source_origin"] == "search_and_citation"
    assert first["provider_selection_reason"] == "typed_url_citation"
    assert second["provider_source_origin"] == "citation"
    assert second["provider_selection_reason"] == "typed_url_citation"
    assert third["provider_source_origin"] == "search"
    assert third["provider_selection_reason"] == "search_source_order"
    assert PROSE_URL not in repr(receipt)


async def test_discovery_keeps_citation_provenance_and_filters_candidates(clients):
    source_url = URL + "?utm_source=search"
    citation_url = URL + "#section"
    provider = clients.responding(_payload(
        _tool(sources=(SECOND, source_url)),
        _message(
            _citation("http://127.0.0.1/private"),
            _citation("https://private.internal/path"),
            _citation("https://fake@papers.example/bad"),
            _citation("https://other.example/outside"),
            _citation(citation_url, "Annotation title"),
        ),
    ))
    discovery = WebDiscovery(None, ddgs_search="off", openai_provider=provider)
    try:
        receipt = await discovery.search("research", limit=2, domains=["papers.example"])
    finally:
        await discovery.aclose()
    assert receipt["status"] == "ok"
    first, second = receipt["results"]
    assert [first["url"], second["url"]] == [URL, SECOND]
    assert first["title"] == "Annotation title"
    assert first["provider_return_order"] == 2
    assert first["provider_local_rank"] < second["provider_local_rank"]
    assert first["provider_source_origin"] == "search_and_citation"
    assert first["provider_selection_reason"] == "typed_url_citation"
    assert first["provider_source_url"] == source_url
    assert first["provider_citation_url"] == citation_url


async def test_citation_only_with_completed_search_and_unknown_usage(clients):
    provider = clients.responding(_payload(_tool(sources=()), _message(_citation())))
    try:
        receipt = await _search(provider)
    finally:
        await provider.aclose()
    assert receipt.outcome == "ok"
    assert receipt.results[0]["url"] == URL
    assert receipt.metadata["tool_usage"] == {}
    assert receipt.metadata["cost_basis"] == "unknown"
    assert receipt.estimated_cost_usd is None


async def test_different_keyword_with_context_substring_and_unpriced_model(clients):
    seen = []

    def handler(request):
        seen.append(request.content)
        return httpx.Response(200, json=_payload(
            _tool(), usage={"input_tokens": 200, "output_tokens": 80},
            tool_usage={"web_search": {"num_requests": 1}},
        ))

    provider = clients.make(handler, model="other-configured-model")
    try:
        receipt = await _search(provider, query="cart museum", context="art")
    finally:
        await provider.aclose()
    assert seen == [b'{"model":"other-configured-model","input":"cart museum\\nContext: art",'
                    b'"tools":[{"type":"web_search"}],"tool_choice":"required",'
                    b'"include":["web_search_call.action.sources"],"store":false,'
                    b'"max_tool_calls":1,"max_output_tokens":2048}']
    assert receipt.outcome == "ok" and receipt.metadata["tool_usage"]["web_search"]["num_requests"] == 1
    assert receipt.estimated_cost_usd is None and receipt.metadata["cost_basis"] == "unknown"


@pytest.mark.parametrize(
    ("fixture", "failure"),
    [
        ({"status": "incomplete", "output": [_tool(), _message(_citation())]}, "response_not_completed"),
        ({"status": "in_progress", "output": [_tool(), _message(_citation())]}, "response_not_completed"),
        (_payload(_tool(), error={"message": "bad response"}), "response_not_completed"),
        (_payload(_message(_citation())), "completed_search_missing"),
        (_payload(_tool("searching"), _message(_citation())), "completed_search_missing"),
        (_payload(_tool("completed", "open_page"), _message(_citation())), "completed_search_missing"),
        (_payload(_tool(sources=()), _message()), "structured_sources_missing"),
        (_payload(_tool(sources=("not a URL",))), "structured_sources_missing"),
        (_payload(_tool(sources=()), _message({"type": "hyperlink", "url": URL})),
         "structured_sources_missing"),
    ],
)
async def test_incomplete_and_unproven_empty_are_invalid(clients, fixture, failure):
    provider = clients.responding(fixture)
    try:
        receipt = await _search(provider)
    finally:
        await provider.aclose()
    assert receipt.outcome == "invalid_response" and receipt.error_class == failure
    assert receipt.results == [] and receipt.metadata["request_dispatched"] is True
    assert PROSE_URL not in repr(receipt)


async def test_unknown_metadata_and_secret_echo_are_discarded(clients):
    echoed_url = f"{URL}?echo={clients.key}"
    provider = clients.responding(_payload(
        _tool(sources=(echoed_url, URL)), _tool(clients.key, clients.key),
        _message(_citation(URL, clients.key), _citation(echoed_url)),
        tool_usage={"web_search": {"num_requests": clients.key}},
        usage={"input_tokens": 10, "output_tokens": 2, "extra": clients.key},
    ))
    try:
        result = await _search(provider)
    finally:
        await provider.aclose()
    assert clients.key not in repr(result)
    assert [row["url"] for row in result.results] == [URL]
    assert result.results[0]["title"] == ""
    assert result.metadata["web_search_status_counts"] == {
        "search": {"completed": 1}, "unknown": {"unknown": 1},
    }
    assert result.metadata["cost_basis"] == "observed_search_records"
    assert result.estimated_cost_usd == 0.010002


@pytest.mark.parametrize(
    ("status", "code", "outcome", "error_class", "retry"),
    [
        (401, "ignored", "auth_error", "authentication_or_permission", None),
        (403, "ignored", "auth_error", "authentication_or_permission", None),
        (429, "insufficient_quota", "quota_exhausted", "insufficient_quota", None),
        (429, "api_key_spend_limit_exceeded", "quota_exhausted", "api_key_spend_limit_exceeded", None),
        (429, "rate_limit_exceeded", "ratelimited", "request_rate_limit", 300.0),
        (500, "ignored", "http_error", "server_error", 300.0),
        (400, "ignored", "http_error", "http_status", None),
    ],
)
async def test_http_failure_is_bounded_and_redacted(clients, status, code, outcome, error_class, retry):
    raw_error = f"Raw service error with {clients.key}"
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(
            status, headers={"Retry-After": "999"},
            json={"error": {"code": code, "message": raw_error, "type": clients.key}},
        )

    provider = clients.make(handler)
    try:
        result = await _search(provider)
    finally:
        await provider.aclose()
    assert len(seen) == 1
    assert result.outcome == outcome and result.error_class == error_class
    assert result.retry_after_s == retry
    assert result.error_message_sha256 == hashlib.sha256(raw_error.encode()).hexdigest()
    assert result.metadata == {"http_status": status, "request_dispatched": True, "cost_uncertain": True}
    assert clients.key not in repr(result)


async def test_retry_after_http_date_and_malformed_header(clients, monkeypatch):
    now = datetime.now(UTC).replace(microsecond=0)
    monkeypatch.setattr(openai_search, "_utc_now", lambda: now)
    retries = iter([format_datetime(now + timedelta(seconds=25), usegmt=True), "-5", "nonsense"])
    provider = clients.make(lambda _: httpx.Response(503, headers={"Retry-After": next(retries)}))
    try:
        receipts = [await _search(provider) for _ in range(3)]
    finally:
        await provider.aclose()
    assert [item.retry_after_s for item in receipts] == [25.0, None, None]
    assert all(item.outcome == "http_error" for item in receipts)


async def test_redirect_closes_response_and_never_dispatches_to_location(clients):
    calls = []
    stream = _Stream(stall=True)

    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(307, headers={"Location": PROSE_URL}, stream=stream)

    provider = clients.make(handler)
    try:
        result = await _search(provider)
    finally:
        await provider.aclose()
    assert result.outcome == "http_error" and result.error_class == "redirect_blocked"
    assert calls == ["https://api.openai.com/v1/responses"]
    assert stream.closed.is_set() and not stream.started.is_set()
    assert PROSE_URL not in repr(result)


@pytest.mark.parametrize(
    ("headers", "chunks", "error", "reads"),
    [
        ({"Content-Length": str(2**21 + 1)}, (b"{}",), "response_too_large", 0),
        ({}, (b"x" * 2**20, b"x" * (2**20 + 1), b"unread"), "response_too_large", 2),
        ({"Content-Encoding": "gzip"}, (b"compressed",), "unexpected_encoding", 0),
        ({}, (b"[[]]",), "invalid_json_object", 1),
        ({}, (b"unparseable",), "invalid_json", 1),
    ],
)
async def test_response_bodies_are_bounded_and_closed(clients, headers, chunks, error, reads):
    stream = _Stream(chunks)
    provider = clients.make(lambda _: httpx.Response(200, headers=headers, stream=stream))
    try:
        result = await _search(provider)
    finally:
        await provider.aclose()
    assert result.outcome == "invalid_response" and result.error_class == error
    assert stream.closed.is_set() and stream.reads == reads


async def test_exactly_two_mib_is_accepted(clients):
    data = json.dumps(_payload(_tool())).encode()
    stream = _Stream((data, b" " * (2**21 - len(data))))
    provider = clients.make(lambda _: httpx.Response(200, stream=stream))
    try:
        result = await _search(provider)
    finally:
        await provider.aclose()
    assert result.outcome == "ok"
    assert stream.reads == 2 and stream.closed.is_set()


@pytest.mark.parametrize(
    "options",
    [
        {"language": "Korean"},
        {"language": "ko-"},
        {"context": "가" * 201},
        {"context": "with\ncontrol"},
        {"query": " "},
        {"query": "a" * 4097},
        {"query": "with\x00control"},
        {"limit": True},
        {"limit": 0},
        {"seconds": float("nan")},
    ],
)
async def test_invalid_inputs_do_not_create_client_or_dispatch(clients, options):
    provider = clients.make(lambda _: pytest.fail("unexpected request"))
    result = await _search(provider, **options)
    await provider.aclose()
    assert result.outcome == "invalid_response" and result.error_class == "invalid_input"
    assert result.metadata["request_dispatched"] is False and provider._client is None


async def test_expired_disabled_and_high_length_scoped_query_never_overtruncate(clients):
    disabled = OpenAIWebSearch("", transport=httpx.MockTransport(
        lambda _: pytest.fail("unexpected request"),
    ))
    assert not disabled.enabled
    assert (await _search(disabled)).outcome == "skipped_unconfigured"
    received = []

    def handler(request):
        received.append(json.loads(request.content)["input"])
        return httpx.Response(200, json=_payload(_tool()))

    provider = clients.make(handler, daily_cap=1)
    query = ("공" * 500) + " site:papers.example"
    try:
        expired = await _search(provider, seconds=-1)
        good = await _search(provider, query=query)
    finally:
        await provider.aclose()
    assert expired.outcome == "skipped_deadline"
    assert expired.metadata["request_dispatched"] is False and good.outcome == "ok"
    assert received == [query]


async def test_timeout_closes_stream_and_has_no_retries(clients):
    stream = _Stream(stall=True)
    wire_calls = 0

    def handler(_):
        nonlocal wire_calls
        wire_calls += 1
        return httpx.Response(200, stream=stream)

    provider = clients.make(handler, timeout_seconds=0.5)
    try:
        receipt = await asyncio.wait_for(_search(provider, seconds=0.10), timeout=2)
    finally:
        await provider.aclose()
    assert receipt.outcome == "timeout" and receipt.metadata["request_dispatched"] is True
    assert wire_calls == 1 and stream.closed.is_set() and stream.started.is_set()


async def test_two_slots_waiting_cancellation_and_cancelled_dispatch_budget(clients):
    streams = []

    def handler(_):
        stream = _Stream(stall=True)
        streams.append(stream)
        return httpx.Response(200, stream=stream)

    provider = clients.make(handler, daily_cap=2)
    another = clients.make(handler, daily_cap=2)
    first = asyncio.create_task(_search(provider))
    second = asyncio.create_task(_search(provider))
    pending = None
    try:
        await asyncio.sleep(0)
        assert len(streams) == 2 and all(stream.started.is_set() for stream in streams)
        pending = asyncio.create_task(_search(provider))
        await asyncio.sleep(0)
        assert len(streams) == 2 and not pending.done()
        pending.cancel()
        with pytest.raises(asyncio.CancelledError) as waiting:
            await pending
        assert waiting.value.request_dispatched is False
        first.cancel()
        second.cancel()
        for task in (first, second):
            with pytest.raises(asyncio.CancelledError) as dispatched:
                await task
            assert dispatched.value.request_dispatched is True
        assert all(stream.closed.is_set() for stream in streams)
        assert (await _search(another)).outcome == "skipped_daily_cap"
        assert len(streams) == 2
    finally:
        tasks = [task for task in (first, second, pending) if task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await provider.aclose()
        await another.aclose()


async def test_global_daily_count_across_instances_failed_dispatch_and_utc_rollover(clients, monkeypatch):
    now = datetime(2026, 12, 11, 23, 59, 59, tzinfo=UTC)
    monkeypatch.setattr(openai_search, "_utc_now", lambda: now)
    # Scoped state for the simulated midnight keeps unrelated tests on the host clock.
    monkeypatch.setattr(openai_search, "_daily_day", None)
    monkeypatch.setattr(openai_search, "_daily_counts", {})
    counts = 0

    def handler(request):
        nonlocal counts
        counts += 1
        if counts == 1:
            raise httpx.ConnectError(f"transport detail {clients.key}", request=request)
        return httpx.Response(200, json=_payload(_tool()))

    first = clients.make(handler, daily_cap=2)
    second = clients.make(handler, daily_cap=2)
    independent_model = clients.make(handler, model="gpt-6.2-sol", daily_cap=2)
    try:
        receipts = await asyncio.gather(_search(first), _search(second), _search(first))
        assert counts == 2
        assert sorted(result.outcome for result in receipts) == [
            "network_error", "ok", "skipped_daily_cap",
        ]
        assert clients.key not in repr(receipts)
        assert receipts[0].metadata["request_dispatched"] is True
        assert (await _search(second)).outcome == "skipped_daily_cap"
        assert counts == 2
        assert (await _search(independent_model)).outcome == "ok"
        now += timedelta(seconds=1)
        assert (await _search(second)).outcome == "ok"
        assert counts == 4
    finally:
        await asyncio.gather(first.aclose(), second.aclose(), independent_model.aclose())
