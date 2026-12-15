"""Research tool projection of synthetic discovery receipts and source bodies."""
import asyncio
import time

import pytest

from local_crawler import universal_research as research
from test_universal_research import URL, check_sections, make_service as make_service, response


def attempt(provider, effective_query, outcome, *, dispatched=True, retry_after=None):
    return {"provider": provider, "backend": None, "query_role": "primary",
            "effective_query": effective_query, "t_offset_ms": 0, "elapsed_ms": 1,
            "request_dispatched": dispatched, "outcome": outcome, "result_count": int(outcome == "ok"),
            "error_type": None, "error_class": None, "error_message_sha256": None,
            "retry_after_s": retry_after, "estimated_cost_usd": None,
            "breaker_before": "open" if not dispatched and retry_after is not None else "closed",
            "breaker_after": "open" if retry_after is not None else "closed"}


def reply(status, completeness, attempts, *, results=(), fallback=False):
    return {"status": status, "completeness": completeness, "attempts": attempts,
            "provider_chain": list(dict.fromkeys(row["provider"] for row in attempts)),
            "effective_query": attempts[0]["effective_query"] if attempts else None,
            "fallback_used": fallback, "warnings": [], "results": list(results)}


async def test_research_projects_dispatched_queries_and_partial_source_body(make_service):
    service = make_service({URL: response()})
    original = '  엘든 링 피해량을 찾아줘  '
    context = '게임 전투'
    calls = []

    async def discover(query, **kwargs):
        calls.append((query, kwargs))
        assert kwargs["language"] == "ko" and kwargs["context"] == context
        assert kwargs["domains"] == ["culture.example.test"]
        assert len(kwargs["queries"]) == 1
        formatted = kwargs["queries"][0]
        assert "엘든 링" in formatted and "12.5%" in formatted and formatted.count(context) == 1
        assert "site:" not in formatted
        effective = formatted + " site:culture.example.test"
        return reply("ok", "partial", [attempt("ddgs", effective, "ratelimited", retry_after=300),
            attempt("openai_web_search", effective, "ok")], fallback=True, results=[{
                "url": URL, "title": "", "title_available": False, "title_generated": False,
                "source_engine": "openai_web_search", "structured_source": True,
                "provider_return_order": 1, "provider_local_rank": 0, "snippet": "poisoned model prose",
            }])

    service.discovery.search = discover
    before = time.monotonic()
    result = await service.research_web(original, language="ko", context=context, must_include=["12.5%"],
                                        domains=["culture.example.test"])
    assert result["query"] == original and len(calls) == 1
    assert before < calls[0][1]["deadline"] <= time.monotonic() + 25
    assert result["limits"]["discovery_timeout_seconds"] == 25
    discovery = result["discovery"]
    assert result["status"] == discovery["completeness"] == "partial"
    assert "discovery_partial" in result["warnings"] and discovery["fallback_used"]
    assert discovery["provider_chain"] == ["ddgs", "openai_web_search"]
    assert [row["outcome"] for row in discovery["attempts"]] == ["ratelimited", "ok"]
    assert result["routing"]["provider_queries"] == [discovery["attempts"][0]["effective_query"]]
    assert result["intent_diagnostics"]["caller_handoff"]["recovery"]["retry_after_seconds"] == 300
    first = result["candidates"][0]
    assert first["title"] == first["snippet"] == ""
    assert first["title_available"] is first["title_generated"] is False
    assert first["metadata_only"] and first["fetched"] and first["provider_return_order"] == 1
    assert len(service.fetcher.calls) == 1 and service.fetcher.calls[0][1]["respect_robots"]
    assert result["sections"] and "중첩되지 않습니다" in result["sections"][0]["text"]
    assert "poisoned model prose" not in str(result)
    check_sections(result, service)


@pytest.mark.parametrize("status,completeness,outcome,dispatched,retry_after,expected", [
    ("no_results", "complete", "empty", True, None, "no_results"),
    ("error", "failed", "ambiguous_empty_or_error", True, None, "discovery_failed"),
    ("error", "failed", "skipped_open_circuit", False, 91.5, "discovery_failed"),
    ("unconfigured", "failed", "skipped_unconfigured", False, None, "discovery_failed"),
])
async def test_research_distinguishes_empty_failed_and_nondispatched(make_service, status, completeness,
                                                            outcome, dispatched, retry_after, expected):
    service = make_service({})

    async def discover(query, **kwargs):
        return reply(status, completeness, [attempt("ddgs", kwargs["queries"][0], outcome,
                                                     dispatched=dispatched, retry_after=retry_after)])

    service.discovery.search = discover
    result = await service.research_web("상호작용 기록")
    assert not service.fetcher.calls and not result["pages"] and result["status"] == expected
    assert result["discovery"]["completeness"] == completeness
    assert result["routing"]["provider_queries"] == (["상호작용 기록"] if dispatched else [])
    handoff = result["intent_diagnostics"]["caller_handoff"]
    if expected == "discovery_failed":
        assert handoff["recovery"]["retry_after_seconds"] == retry_after
        assert any("scrape_url" in action for action in handoff["recovery"]["suggested_actions"])
    else:
        assert "recovery" not in handoff


async def test_complete_fallback_does_not_downgrade_source_body(make_service):
    service = make_service({URL: response()})

    async def discover(query, **kwargs):
        openai = "openai_web_search"
        return reply("ok", "complete", [attempt("ddgs", query, "empty"), attempt(openai, query, "ok")],
                     fallback=True, results=[{
                         "url": URL, "title": "엘든 링 피해량", "source_engine": openai,
                         "structured_source": True, "title_available": True, "provider_local_rank": 2,
                     }])

    service.discovery.search = discover
    result = await service.research_web("엘든 링 피해량")
    assert result["status"] == "ok" and result["discovery"]["fallback_used"]
    assert "recovery" not in result["intent_diagnostics"]["caller_handoff"]
    candidate = result["candidates"][0]
    assert candidate["title_available"] and candidate["title"] == "엘든 링 피해량"
    assert candidate["provider_local_rank"] == 2
    check_sections(result, service)


async def test_metadata_source_timeout_leaves_time_to_read_completed_web_lead(make_service, monkeypatch):
    service = make_service({URL: response()})
    monkeypatch.setattr(research, "DISCOVERY_SECONDS", .25)
    cancelled = []

    async def discover(query, **kwargs):
        return reply("ok", "complete", [attempt("ddgs", query, "ok")],
                     results=[{"url": URL, "title": "엘든 링 피해량"}])

    async def slow(*args, **kwargs):
        try:
            await asyncio.Future()
        finally:
            cancelled.append(True)

    service.discovery.search = discover
    monkeypatch.setattr(research.LibraryOfCongress, "search", slow)
    monkeypatch.setattr(research.InternetArchive, "search", slow)
    result = await service.research_web("엘든 링 피해량", sources=["web", "primary_sources"])
    assert len(cancelled) == 1 and result["status"] == "partial"
    assert result["discovery"]["providers"][-1]["status"] == "skipped_deadline"
    assert result["routing"]["provider_queries"] == ["엘든 링 피해량"]
    assert "total_timeout" not in result["limits"]["limits_reached"] and result["sections"]
    check_sections(result, service)


async def test_budget_keeps_attempt_truth_and_explicit_failure(make_service):
    service = make_service({})

    async def discover(query, **kwargs):
        first = attempt("ddgs", query, "network_error")
        second = attempt("openai_web_search", query, "skipped_daily_cap", dispatched=False)
        first["provider_metadata"] = {"synthetic_optional_usage": "가" * research.RESPONSE_BYTES}
        return reply("error", "failed", [first, second], fallback=False)

    service.discovery.search = discover
    result = await service.research_web("공급자 상태 확인")
    assert result["status"] == "discovery_failed" and result["truncated"]
    assert result["discovery"]["attempt_details_omitted_count"] == 1
    assert [row["outcome"] for row in result["discovery"]["attempts"]] == ["network_error", "skipped_daily_cap"]
    assert result["routing"]["provider_queries"] == ["공급자 상태 확인"]
    assert research._size(result) <= research.RESPONSE_BYTES


async def test_refinement_preserves_long_hints_and_sends_nothing(make_service):
    service = make_service({})
    service.discovery.search = lambda *args, **kwargs: pytest.fail("Overlong formulation was sent")
    result = await service.research_web("source history", context="a" * 200,
        must_include=[character * 80 for character in "bcdefg"])
    assert result["status"] == "needs_query_refinement"
    assert not result["discovery"]["attempts"] and not result["routing"]["provider_queries"]
    assert not service.fetcher.calls


async def test_refinement_retains_unsafe_protected_quote_without_dispatch(make_service):
    service = make_service({})
    service.discovery.search = lambda *args, **kwargs: pytest.fail("Unsupported query whitespace was sent")
    query = 'Find "original\nquotation"'
    result = await service.research_web(query)
    assert result["status"] == "needs_query_refinement" and result["query"] == query
    assert "provider_query_unsafe" in result["warnings"]
    assert not result["discovery"]["attempts"] and not result["routing"]["provider_queries"]
