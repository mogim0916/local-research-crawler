"""Mocked provider scheduling, status, and safe receipt integration."""

import asyncio
import hashlib
import json
import sys
import time
import types
from uuid import uuid4

import httpx
import pytest

from local_crawler import discovery as module
from local_crawler import openai_search
from local_crawler.discovery import WebDiscovery
from local_crawler.provider_health import ProviderHealth, ProviderResult


@pytest.fixture(autouse=True)
def isolate_breaker_identity(monkeypatch, request):
    monkeypatch.setattr(
        WebDiscovery,
        "_health_identity",
        lambda _, provider: f"orchestration:{request.node.nodeid}:{provider}",
    )


@pytest.fixture
async def caller_deadline(monkeypatch):
    loop = asyncio.get_running_loop()
    now = loop.time()

    def start():
        deadline = now + 0.05

        def expire():
            nonlocal now
            now = deadline

        return deadline, expire

    # Advance the clocks used to compute and enforce the deadline together.
    clock = types.SimpleNamespace(monotonic=lambda: now)
    monkeypatch.setattr(module, "time", clock)
    monkeypatch.setattr(openai_search, "time", clock)
    monkeypatch.setattr(loop, "time", clock.monotonic)
    return start


def found(*paths):
    return [dict(url=f"https://example.org/{path}", title=path) for path in paths]


def official(*paths):
    return [
        dict(
            url=f"https://example.org/{path}",
            title="",
            title_available=False,
            title_generated=False,
            structured_source=True,
            provider_return_order=position,
        )
        for position, path in enumerate(paths, 1)
    ]


def engine(monkeypatch, discovery, name, rows):
    calls = []

    async def search(query, limit):
        module._DISPATCHED.set(True)
        calls.append(query)
        return rows

    monkeypatch.setattr(discovery, f"_search_{name}", search)
    return calls


def reply(*paths, outcome="ok"):
    return ProviderResult(
        results=official(*paths),
        outcome=outcome,
        backend="responses",
        estimated_cost_usd=0.01,
        metadata={"request_dispatched": True, "completed_search_count": 1},
    )


class Official:
    name = "openai_web_search"

    def __init__(self, *results, enabled=True):
        self.results = iter(results)
        self.enabled = enabled
        self.calls = []
        self.closed = False

    async def search(self, query, limit, *, deadline, language=None, context=None):
        self.calls.append((query, limit, deadline, language, context))
        return next(self.results)

    async def aclose(self):
        self.closed = True


@pytest.mark.asyncio
async def test_explicit_ddgs_off_makes_openai_primary_and_preserves_unknown_title(monkeypatch):
    raw_row = official("record")[0]
    raw_row.update(snippet="fake prose", title="invented title", title_generated=True)
    provider = Official(ProviderResult([raw_row], metadata={"request_dispatched": True}))
    discovery = WebDiscovery(None, ddgs_search="off", openai_provider=provider)
    legacy = engine(monkeypatch, discovery, "ddgs", found("should-not-run"))
    answer = await discovery.search(
        "raw wording",
        limit=2,
        domains=["example.org"],
        queries=["topic context"],
        language="ko",
        context="context",
    )
    assert answer["status"] == "ok" and answer["completeness"] == "complete"
    assert answer["provider_chain"] == ["openai_web_search"] and not answer["fallback_used"]
    assert not legacy and provider.calls[0][:2] == ("topic context site:example.org", 6)
    assert provider.calls[0][3:] == ("ko", "context")
    (result,) = answer["results"]
    assert result["title"] == result["snippet"] == ""
    assert not result["title_generated"] and not result["title_available"]
    assert result["metadata_only"] and not result["content_read"]
    assert result["structured_source"] and result["provider_return_order"] == 1
    (attempt,) = answer["attempts"]
    assert attempt["query_role"] == "primary" and attempt["request_dispatched"]
    await discovery.aclose()
    assert provider.closed


@pytest.mark.asyncio
async def test_default_fallback_stops_after_three_primary_results(monkeypatch):
    provider = Official(reply("unused"))
    discovery = WebDiscovery(None, openai_provider=provider, searxng_url="https://searx.example")
    engine(monkeypatch, discovery, "ddgs", found("a", "b", "c"))
    searx = engine(monkeypatch, discovery, "searxng", found("unused"))
    answer = await discovery.search("research", limit=1)
    assert answer["provider_chain"] == ["ddgs"]
    assert not answer["fallback_used"] and not searx and not provider.calls
    assert len(answer["results"]) == 1 and answer["completeness"] == "complete"


@pytest.mark.asyncio
async def test_round_robin_and_url_dedupe_preserve_provider_local_ranks(monkeypatch):
    provider = Official(reply("same", "open-2", "open-3"))
    discovery = WebDiscovery(
        None,
        openai_provider=provider,
        discovery_policy="parallel",
        searxng_url="https://searx.example",
    )
    engine(monkeypatch, discovery, "ddgs", found("same?utm_source=x", "ddg-2"))
    engine(monkeypatch, discovery, "searxng", found("searx-1", "searx-2"))
    answer = await discovery.search("research", limit=6)
    assert [row["url"].removeprefix("https://example.org/") for row in answer["results"]] == [
        "same",
        "searx-1",
        "ddg-2",
        "open-2",
        "searx-2",
        "open-3",
    ]
    assert [row["provider_local_rank"] for row in answer["results"]] == [1, 1, 2, 2, 2, 3]
    assert answer["provider_chain"] == ["ddgs", "openai_web_search", "searxng"]
    assert not answer["fallback_used"]


@pytest.mark.asyncio
async def test_full_configured_searx_first_and_ddgs_never_selected(monkeypatch):
    provider = Official(reply("o1", "o2"))
    discovery = WebDiscovery(
        None, profile="full", openai_provider=provider, searxng_url="https://searx.example"
    )
    searx = engine(monkeypatch, discovery, "searxng", found("only"))
    ddgs = engine(monkeypatch, discovery, "ddgs", found("unused"))
    answer = await discovery.search("topic")
    assert searx == ["topic"] and not ddgs
    assert answer["provider_chain"] == ["searxng", "openai_web_search"]
    assert answer["fallback_used"] and answer["completeness"] == "complete"


@pytest.mark.asyncio
@pytest.mark.parametrize("needed", ["empty", "skipped_daily_cap", "invalid_response"])
async def test_empty_requires_normal_completion_of_needed_attempts(monkeypatch, needed):
    result = ProviderResult(
        outcome=needed, metadata={"request_dispatched": needed != "skipped_daily_cap"}
    )
    discovery = WebDiscovery(None, openai_provider=Official(result))
    engine(monkeypatch, discovery, "ddgs", [])
    answer = await discovery.search("research")
    assert not answer["results"]
    assert [row["outcome"] for row in answer["attempts"]] == ["empty", needed]
    assert answer["status"] == ("no_results" if needed == "empty" else "error")
    assert answer["completeness"] == ("complete" if needed == "empty" else "failed")


@pytest.mark.asyncio
async def test_disabled_is_absent_and_explicit_unconfigured_is_a_skip(monkeypatch):
    no_provider = await WebDiscovery(None, ddgs_search="off").search("topic")
    assert no_provider["status"] == "error"
    assert no_provider["attempts"] == no_provider["provider_chain"] == []
    missing = Official(enabled=False)
    discovery = WebDiscovery(None, openai_provider=missing)
    engine(monkeypatch, discovery, "ddgs", [])
    answer = await discovery.search("topic")
    assert answer["status"] == "error" and not answer["fallback_used"]
    assert answer["attempts"][-1]["outcome"] == "skipped_unconfigured"
    assert answer["attempts"][-1]["request_dispatched"] is False and not missing.calls


@pytest.mark.asyncio
async def test_variant_is_separate_and_only_when_first_query_yielded_no_candidates():
    provider = Official(reply(outcome="empty"), reply("known"))
    discovery = WebDiscovery(None, ddgs_search="off", openai_provider=provider)
    answer = await discovery.search(
        "verbatim", domains=["example.org"], queries=["first form", "second form"]
    )
    assert answer["query"] == "verbatim"
    assert [row["query_role"] for row in answer["attempts"]] == ["primary", "variant"]
    assert [row["effective_query"] for row in answer["attempts"]] == [
        "first form site:example.org",
        "second form site:example.org",
    ]
    assert answer["status"] == "ok" and answer["completeness"] == "complete"
    assert not answer["fallback_used"]


@pytest.mark.asyncio
async def test_network_retry_consumes_second_attempt_and_preserves_failed_receipt():
    error = ProviderResult(outcome="network_error", metadata={"request_dispatched": True})
    provider = Official(error, reply("retried"))
    answer = await WebDiscovery(None, ddgs_search="off", openai_provider=provider).search(
        "topic", queries=["first", "unneeded variant"]
    )
    assert [row["outcome"] for row in answer["attempts"]] == ["network_error", "ok"]
    assert [row["query_role"] for row in answer["attempts"]] == ["primary", "primary"]
    assert [item[0] for item in provider.calls] == ["first", "first"]
    assert answer["status"] == "ok" and answer["completeness"] == "partial"


@pytest.mark.asyncio
async def test_short_budget_never_retries_and_already_elapsed_deadline_never_dispatches():
    error = ProviderResult(outcome="network_error", metadata={"request_dispatched": True})
    provider = Official(error)
    discovery = WebDiscovery(None, ddgs_search="off", openai_provider=provider)
    short = await discovery.search("topic", deadline=time.monotonic() + 1)
    expired = await discovery.search("topic", deadline=time.monotonic() - 1)
    assert len(provider.calls) == 1
    assert [row["outcome"] for row in short["attempts"]] == ["network_error"]
    assert expired["status"] == "error"
    (attempt,) = expired["attempts"]
    assert attempt["outcome"] == "skipped_deadline" and not attempt["request_dispatched"]


@pytest.mark.asyncio
@pytest.mark.parametrize("start", [None, 220.007])
async def test_rate_limit_opens_once_and_fallback_results_remain_partial(monkeypatch, start):
    if start is not None:
        monkeypatch.setattr(module, "ProviderHealth", lambda key: ProviderHealth(key, clock=lambda: start))
    limited = ProviderResult(
        outcome="ratelimited", retry_after_s=60, metadata={"request_dispatched": True}
    )
    provider = Official(limited)
    first = WebDiscovery(
        None, ddgs_search="off", openai_provider=provider, searxng_url="https://searx.example"
    )
    second = WebDiscovery(
        None, ddgs_search="off", openai_provider=provider, searxng_url="https://searx.example"
    )
    for discovery in (first, second):
        engine(monkeypatch, discovery, "searxng", found("fallback"))
    a = await first.search("one")
    b = await second.search("two")
    assert len(provider.calls) == 1
    assert a["completeness"] == b["completeness"] == "partial"
    assert a["attempts"][0]["breaker_after"] == "open"
    assert b["attempts"][0]["outcome"] == "skipped_open_circuit"
    assert not b["attempts"][0]["request_dispatched"]
    assert 0 < b["attempts"][0]["retry_after_s"] <= 300
    assert a["fallback_used"] and b["fallback_used"]


@pytest.mark.asyncio
async def test_hedge_receipt_records_dispatched_cancellation_without_false_partial(monkeypatch):
    monkeypatch.setattr(module, "_HEDGE_DELAY", 0.01)
    provider = Official(reply("a", "b", "c"))
    discovery = WebDiscovery(None, openai_provider=provider)
    cancelled = asyncio.Event()

    async def slow_ddgs(query, limit):
        module._DISPATCHED.set(True)
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    monkeypatch.setattr(discovery, "_search_ddgs", slow_ddgs)
    answer = await discovery.search("topic")
    assert cancelled.is_set()
    assert answer["completeness"] == "complete" and answer["fallback_used"]
    assert [row["outcome"] for row in answer["attempts"]] == ["cancelled", "ok"]
    assert all(row["request_dispatched"] for row in answer["attempts"])


@pytest.mark.asyncio
async def test_cancelled_half_open_request_releases_probe_and_caller_cancellation_propagates(
    monkeypatch,
):
    provider = Official(reply("reachable"))
    discovery = WebDiscovery(None, ddgs_search="off", openai_provider=provider)
    started = asyncio.Event()
    clock = [0.0]
    identity = discovery._health_identity(provider.name)
    health = ProviderHealth(identity, clock=lambda: clock[0])
    health.finish(health.begin(), "ratelimited")
    clock[0] = 300
    monkeypatch.setattr(module, "ProviderHealth", lambda _: health)
    original = provider.search

    async def hang(*args, **kwargs):
        started.set()
        await asyncio.Future()

    monkeypatch.setattr(provider, "search", hang)
    task = asyncio.create_task(discovery.search("first"))
    await started.wait()
    competing = await discovery.search("second")
    assert competing["attempts"][0]["outcome"] == "skipped_open_circuit"
    assert competing["attempts"][0]["breaker_before"] == "half_open"
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    monkeypatch.setattr(provider, "search", original)
    resumed = await discovery.search("third")
    (attempt,) = resumed["attempts"]
    assert attempt["breaker_before"] == "half_open" and attempt["breaker_after"] == "closed"


@pytest.mark.asyncio
async def test_caller_deadline_cancels_dispatch_and_retains_dispatched_flag(caller_deadline):
    deadline, expire = caller_deadline()
    dispatched = asyncio.Event()
    cancelled = asyncio.Event()

    async def stall(request):
        assert request.method == "POST"
        dispatched.set()
        expire()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    provider = openai_search.OpenAIWebSearch(
        f"synthetic-deadline-{uuid4()}", transport=httpx.MockTransport(stall)
    )
    discovery = WebDiscovery(None, ddgs_search="off", openai_provider=provider)
    try:
        outcome = await discovery.search("topic", deadline=deadline)
    finally:
        await discovery.aclose()

    assert dispatched.is_set() and cancelled.is_set()
    assert outcome["status"] == "error"
    (attempt,) = outcome["attempts"]
    assert attempt["outcome"] == "timeout" and attempt["request_dispatched"]
    assert attempt["error_class"] == "timeout"


@pytest.mark.asyncio
async def test_ddgs_ambiguous_exact_literal_is_a_hashed_failure(monkeypatch):
    exc_type = type("DDGSException", (Exception,), {"__module__": "ddgs.exceptions"})
    message = "No results found."

    class FakeDDGS:
        def __init__(self, **kwargs):
            pass

        def text(self, query, **kwargs):
            raise exc_type(message)

    fake = types.ModuleType("ddgs")
    fake.DDGS = FakeDDGS
    monkeypatch.setitem(sys.modules, "ddgs", fake)
    answer = await WebDiscovery(None).search("topic")
    (attempt,) = answer["attempts"]
    assert answer["status"] == "error"
    assert attempt["outcome"] == "ambiguous_empty_or_error"
    assert attempt["request_dispatched"]
    assert attempt["error_message_sha256"] == hashlib.sha256(message.encode()).hexdigest()
    assert message not in json.dumps(answer)


@pytest.mark.asyncio
async def test_searx_array_with_unresponsive_engines_is_not_proved_empty(monkeypatch):
    def response(request):
        return httpx.Response(
            200,
            json={
                "results": [],
                "unresponsive_engines": [["provider.internal", "SYNTHETIC RAW FAILURE"]],
            },
        )

    original = httpx.AsyncClient
    transport = httpx.MockTransport(response)
    monkeypatch.setattr(
        module.httpx, "AsyncClient", lambda **kwargs: original(transport=transport, **kwargs)
    )
    answer = await WebDiscovery(None, profile="full", searxng_url="https://searx.example").search(
        "t"
    )
    (attempt,) = answer["attempts"]
    assert answer["status"] == "error" and attempt["outcome"] == "ambiguous_empty_or_error"
    assert attempt["request_dispatched"]
    assert "SYNTHETIC RAW FAILURE" not in json.dumps(answer)


@pytest.mark.asyncio
async def test_only_invalid_openai_urls_and_unstructured_rows_are_failure():
    raw = [
        dict(url="https://example.org/hyperlink-from-prose", title="", structured_source=False),
        dict(url="http://[::ffff:8.8.8.8]/", structured_source=True),
        dict(url="https://example.internal/page", structured_source=True),
        dict(url="https://127.0.0.1/page", structured_source=True),
    ]
    provider = Official(ProviderResult(raw, metadata={"request_dispatched": True}))
    answer = await WebDiscovery(None, ddgs_search="off", openai_provider=provider).search("topic")
    assert not answer["results"] and answer["status"] == "error"
    assert answer["attempts"][0]["outcome"] == "invalid_response"


@pytest.mark.asyncio
async def test_openai_receipt_projects_typed_cost_and_status_only():
    metadata = {
        "request_dispatched": True,
        "http_status": 200,
        "response_status": "completed",
        "web_search_count": 2,
        "completed_search_count": 1,
        "web_search_status_counts": {
            "search": {"completed": 1, "searching": 1, "freeform": "SYNTHETIC SECRET"},
            "freeform": {"completed": 100},
        },
        "usage": {
            "input_tokens": 25,
            "output_tokens": 12,
            "input_tokens_details": {"cached_tokens": 3, "raw": "SYNTHETIC SECRET"},
        },
        "tool_usage": {"web_search": {"num_requests": 1, "body": "SYNTHETIC SECRET"}},
        "cost_basis": "reported_search_requests",
        "cost_uncertain": True,
        "budget_debit_usd": 0.02,
        "raw_body": "SYNTHETIC SECRET",
    }
    provider = Official(ProviderResult(official("one"), estimated_cost_usd=0.01, metadata=metadata))
    answer = await WebDiscovery(None, ddgs_search="off", openai_provider=provider).search("topic")
    (attempt,) = answer["attempts"]
    receipt = attempt["provider_metadata"]
    assert attempt["estimated_cost_usd"] == 0.01 and receipt["budget_debit_usd"] == 0.02
    assert receipt["web_search_status_counts"] == {"search": {"completed": 1, "searching": 1}}
    assert receipt["usage"]["input_tokens_details"] == {"cached_tokens": 3}
    assert receipt["tool_usage"] == {"web_search": {"num_requests": 1}}
    assert "SYNTHETIC SECRET" not in json.dumps(answer)


@pytest.mark.asyncio
async def test_outer_deadline_before_wire_admission_never_opens_provider(caller_deadline):
    cancellations = 0

    class Waiting(Official):
        async def search(self, *args, **kwargs):
            nonlocal cancellations
            expire()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                cancellations += 1
                raise

    discovery = WebDiscovery(None, ddgs_search="off", openai_provider=Waiting())
    for index in range(3):
        deadline, expire = caller_deadline()
        answer = await discovery.search(f"topic {index}", deadline=deadline)
        (attempt,) = answer["attempts"]
        assert attempt["outcome"] == "skipped_deadline"
        assert not attempt["request_dispatched"] and attempt["breaker_after"] == "closed"
    assert cancellations == 3
