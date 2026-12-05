"""Lexical diagnostics and in-instance retry protection, with no external requests."""

import asyncio
import copy
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from types import SimpleNamespace

import pytest

from local_crawler import ranking
from local_crawler.network import CrawlerNetworkError
from local_crawler.providers.pubmed import PubMedProviderError
from local_crawler.scholarly import ScholarlySearch


class Provider:
    def __init__(self, *responses):
        self.responses = list(responses) or [{"results": []}]
        self.calls = 0

    async def search(self, query, **options):
        self.calls += 1
        await asyncio.sleep(0)
        value = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(value, Exception):
            raise value
        return copy.deepcopy(value)

    async def resolve(self, identifier):
        return await self.search(identifier)


def searcher(providers, **settings):
    return ScholarlySearch(None, SimpleNamespace(**settings), providers=providers)


def paper(title, number):
    return {"title": title, "abstract": "", "doi": f"10.1234/{number}", "year": 2025}


@pytest.mark.asyncio
@pytest.mark.parametrize("detail", ["compact", "full"])
async def test_lexical_diagnostics_do_not_certify_direct_evidence(detail):
    records = [paper("quantum gravity entanglement", 1), paper("quantum effects", 2),
               paper("medieval architecture", 3)]
    engine = searcher({"crossref": Provider({"results": records})})
    result = await engine.search("quantum gravity entanglement", sources=["crossref"],
                                 limit=3, detail=detail)
    assert [r["lexical_match"]["status"] for r in result["results"]] == ["above_gate", "low", "none"]
    assert [r["lexical_match"]["coverage"] for r in result["results"]] == [1, .333, 0]
    diagnostic = result["match_diagnostics"]
    assert diagnostic["status"] == "limited" and diagnostic["above_gate_count"] == 1
    assert diagnostic["below_gate_count"] == 2
    assert "not semantic relevance" in diagnostic["note"]
    assert "do not treat them as direct evidence" in diagnostic["note"]


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["한국어 질의", "éducation", "心的外傷", "тревога", "قلق"])
async def test_non_english_guidance_does_not_translate_or_rewrite(query):
    provider = Provider()
    result = await searcher({"crossref": provider}).search(query, sources=["crossref"], detail="compact")
    assert "original language and English separately" in result["match_diagnostics"]["language_guidance"]
    assert "no automatic translation" in result["match_diagnostics"]["language_guidance"]
    assert result["sources"][0]["status"] == "empty"


@pytest.mark.asyncio
async def test_unscorable_query_and_identifier_are_not_marked_as_lexically_verified():
    provider = Provider({"results": [paper("A book", 1)]})
    engine = searcher({"crossref": provider})
    result = await engine.search("the and of", sources=["crossref"])
    assert result["match_diagnostics"]["status"] == "unscorable"
    assert result["results"][0]["lexical_match"]["status"] == "unscorable"
    resolved = await engine.resolve("10.1234/1", sources=["crossref"])
    assert "match_diagnostics" not in resolved
    assert "lexical_match" not in resolved["results"][0]


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["crossref", "openalex"])
async def test_429_serializes_distinct_queries_and_refresh_does_not_bypass_cooldown(source):
    provider = Provider({"results": [], "status": "error", "error_code": "http_429",
                         "retry_after_seconds": 90})
    engine = searcher({source: provider})
    first, second = await asyncio.gather(*(
        engine.search(query, sources=[source], detail="compact") for query in ("first", "second")))
    assert provider.calls == 1
    assert first["sources"][0]["error"] == "rate_limited"
    assert first["sources"][0]["attempted"] is True
    assert second["sources"][0]["error"] == "cooling_down"
    assert second["sources"][0]["attempted"] is False
    assert second["sources"][0]["retry_after_seconds"] >= 89
    deadline = engine._cooling_until[source]
    third = await engine.search("third", sources=[source], refresh=True)
    assert third["sources"][0]["error_code"] == "cooling_down" and provider.calls == 1
    assert engine._cooling_until[source] == deadline


@pytest.mark.asyncio
async def test_429_warning_from_openalex_partial_envelope_is_recognized():
    provider = Provider({"results": [paper("quantum", 1)], "status": "ok",
                         "warnings": ["OpenAlex most-cited request failed (HTTP 429)."]})
    engine = searcher({"openalex": provider})
    result = await engine.search("quantum", sources=["openalex"])
    assert result["sources"][0]["status"] == "partial"
    assert result["sources"][0]["retry_after_seconds"] == 60
    await engine.search("different", sources=["openalex"])
    assert provider.calls == 1


@pytest.mark.asyncio
async def test_429_exception_expiry_and_service_instance_isolation():
    exception = CrawlerNetworkError("HTTP 429 api_key=TEST_SECRET", status_code=429)
    exception.retry_after_seconds = 120
    provider = Provider(exception, {"results": [paper("quantum", 1)]})
    engine = searcher({"crossref": provider}, openalex_api_key="TEST_SECRET")
    result = await engine.search("q", sources=["crossref"])
    assert result["sources"][0]["retry_after_seconds"] == 120
    assert "TEST_SECRET" not in str(result)
    independent = searcher({"crossref": provider})
    await independent.search("q", sources=["crossref"])
    assert provider.calls == 2
    engine._cooling_until["crossref"] = 0
    await engine.search("q", sources=["crossref"])
    assert provider.calls == 3


@pytest.mark.asyncio
async def test_cache_hit_is_safe_during_cooldown_and_other_sources_remain_available():
    provider = Provider({"results": [paper("quantum", 1)]},
                        {"results": [], "status": "error", "error_code": "http_429"})
    other = Provider({"results": []})
    engine = searcher({"crossref": provider, "pubmed": other})
    await engine.search("quantum", sources=["crossref"])
    await engine.search("other", sources=["crossref"])
    result = await engine.search("quantum", sources=["crossref", "pubmed"], detail="compact")
    assert provider.calls == 2 and other.calls == 1
    assert result["sources"][0]["cache_state"] == "hit"
    assert result["sources"][0]["attempted"] is False
    assert result["sources"][1]["status"] == "empty"


@pytest.mark.asyncio
async def test_provider_turn_wait_is_inside_existing_budget(monkeypatch):
    provider = Provider()
    engine = searcher({"crossref": provider})
    original = asyncio.wait_for
    budgets = []

    async def fast_timeout(awaitable, timeout):
        budgets.append(timeout)
        return await original(awaitable, timeout=.01)

    monkeypatch.setattr(asyncio, "wait_for", fast_timeout)
    async with engine._rate_locks["crossref"]:
        result = await engine.search("q", sources=["crossref"], detail="compact")
    assert budgets == [60.0] and provider.calls == 0
    row = result["sources"][0]
    assert row["error"] == "TimeoutError" and row["attempted"] is False


@pytest.mark.asyncio
async def test_existing_provider_cooldown_information_survives_compact():
    provider = Provider(PubMedProviderError("europepmc", "cooling_down", retry_after_seconds=25))
    result = await searcher({"europepmc": provider}).search("q", sources=["europepmc"], detail="compact")
    row = result["sources"][0]
    assert row["error"] == "cooling_down" and row["retry_after_seconds"] == 25
    assert row["retryable"] is True and "elapsed_seconds" in row
    assert row["attempted"] is False


@pytest.mark.asyncio
async def test_semantic_scholar_envelope_cooldown_remains_provider_owned():
    provider = Provider({"results": [], "status": "error", "errors": [{
        "code": "cooling_down", "retryable": True, "retry_after_seconds": 42}]})
    engine = searcher({"semanticscholar": provider})
    result = await engine.search("q", sources=["semanticscholar"], detail="compact")
    row = result["sources"][0]
    assert row["retry_after_seconds"] == 42 and row["retryable"] is True
    assert row["attempted"] is False and "semanticscholar" not in engine._cooling_until


@pytest.mark.asyncio
async def test_query_degraded_is_not_reported_as_empty_and_diagnostics_are_bounded_and_redacted():
    provider = Provider({"results": [], "query_diagnostics": {
        "status": "query_degraded", "query_translation": "date api_key=TEST_SECRET",
        "ignored_terms": ["term" * 30] * 9, "reason": "filters_only_translation",
        "followup_skipped": True}})
    engine = searcher({"pubmed": provider}, openalex_api_key="TEST_SECRET")
    full = await engine.search("q", sources=["pubmed"])
    compact = await engine.search("q", sources=["pubmed"], detail="compact")
    assert full["sources"][0]["status"] == compact["sources"][0]["status"] == "query_degraded"
    assert full["status"] == compact["status"] == "partial"
    assert "TEST_SECRET" not in str(full)
    diagnostic = compact["sources"][0]["query_diagnostics"]
    assert "query_translation" not in diagnostic and len(diagnostic["ignored_terms"]) == 6
    assert diagnostic["ignored_terms_omitted"] == 3
    assert all(len(t) <= 60 for t in diagnostic["ignored_terms"])
    assert diagnostic["followup_skipped"] is True


@pytest.mark.parametrize("value, expected", [(None, 60), (float("nan"), 60), ("nonsense", 60),
                                             ("125", 125), (0, 1), (True, 60)])
def test_retry_after_validation(value, expected):
    assert ScholarlySearch._retry_seconds(value) == expected


def test_retry_after_http_date_is_respected():
    future = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=180))
    assert 178 <= ScholarlySearch._retry_seconds(future) <= 180


def test_lexical_projection_keeps_existing_ranking_signals_and_order():
    records = [paper("medieval architecture", 1), paper("quantum", 2),
               paper("quantum gravity", 3), paper("gravity", 4)]
    expected = ranking.rank_records(records, "quantum gravity", limit=3, now_year=2026)
    before = copy.deepcopy(expected)
    for entry in expected:
        ranking.lexical_match(entry)
    assert expected == before
    assert [r["record"]["doi"] for r in expected] == ["10.1234/3", "10.1234/2", "10.1234/4", "10.1234/1"]
