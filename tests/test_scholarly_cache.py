"""Repeated searches preserve provenance, exact filters, and failure visibility."""

import asyncio
from types import SimpleNamespace

import pytest

from local_crawler.metadata_cache import MetadataCache
from local_crawler.scholarly import ScholarlySearch, annotate_related_work


def metadata(doi="10.1234/work", title="A recorded paper", **fields):
    return {"title": title, "identifiers": {"doi": doi}, "authors": ["R. Scholar"],
            "year": 2025, "provenance": {"retrieved_at": "2026-11-30T09:00:00+00:00"}, **fields}


class Provider:
    def __init__(self, *responses):
        self.responses = list(responses) or [{"results": [metadata()]}]
        self.calls = []

    async def search(self, query, **options):
        self.calls.append((query, options))
        response = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(response, Exception):
            raise response
        return response

    async def resolve(self, identifier):
        return await self.search(identifier)


@pytest.mark.asyncio
async def test_success_admission_reuses_provider_across_routing_order_and_keeps_provenance():
    crossref = Provider()
    pubmed = Provider({"results": [{**metadata(), "title": "Same DOI in PubMed"}]})
    search = ScholarlySearch(None, SimpleNamespace(), providers={"crossref": crossref, "pubmed": pubmed})
    first = await search.search(" paper ", sources=["crossref", "pubmed"], limit=3)
    record = first["results"][0]
    assert record["title"] == "A recorded paper"
    record["provenance"][0]["retrieved_at"] = "corrupted by the caller"
    second = await search.search("paper", sources=["pubmed", "crossref"], limit=3)

    assert second["results"][0]["title"] == "Same DOI in PubMed"
    assert [p["retrieved_at"] for p in second["results"][0]["provenance"]] == [
        "2026-11-30T09:00:00+00:00", "2026-11-30T09:00:00+00:00",
    ]
    assert all(s["cache_state"] == "hit" and not s["attempted"] and s["cache_age_seconds"] >= 0
               for s in second["sources"])
    assert len(crossref.calls) == len(pubmed.calls) == 1

    for filters in ({"year_from": 2024}, {"open_access_only": True}, {"limit": 9}):
        result = await search.search("paper", sources=["crossref"], **({"limit": 3} | filters))
        assert result["sources"][0]["cache_state"] == "miss"
    assert len(crossref.calls) == 4
    await search.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("degraded, status", [
    ({"results": [], "warnings": []}, "empty"),
    ({"results": [metadata()], "status": "partial"}, "partial"),
    ({"results": [metadata()], "warnings": ["Incomplete feed"]}, "partial"),
    ({"results": [metadata()], "errors": [{"provider": "europepmc", "code": "network_error"}]}, "partial"),
    (RuntimeError("Temporary service failure"), "error"),
])
async def test_degraded_response_is_retried_and_later_success_is_reused(degraded, status):
    provider = Provider(degraded, {"results": [metadata(title="Recovered result")]})
    search = ScholarlySearch(None, SimpleNamespace(), providers={"crossref": provider})
    first, second, third = [await search.search("paper", sources=["crossref"]) for _ in range(3)]
    assert [item["sources"][0]["status"] for item in (first, second, third)] == [status, "ok", "ok"]
    assert [item["sources"][0]["cache_state"] for item in (first, second, third)] == ["miss", "miss", "hit"]
    assert third["results"][0]["title"] == "Recovered result"
    assert len(provider.calls) == 2
    await search.aclose()


@pytest.mark.asyncio
async def test_resolve_retries_unmatched_identifier_and_does_not_reuse_search_key():
    provider = Provider({"results": [metadata("10.1234/wrong")]}, {"results": [metadata()]})
    search = ScholarlySearch(None, SimpleNamespace(), providers={"crossref": provider})
    wrong = await search.resolve("10.1234/work", ["crossref"])
    corrected = await search.resolve("https://doi.org/10.1234/work", ["crossref"])
    hit = await search.resolve("doi:10.1234/work", ["crossref"])
    queried = await search.search("doi:10.1234/work", sources=["crossref"])
    assert not wrong["results"] and wrong["warnings"]
    assert hit["results"] == corrected["results"]
    assert hit["sources"][0]["cache_state"] == "hit"
    assert queried["sources"][0]["cache_state"] == "miss"
    assert len(provider.calls) == 3
    await search.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["search", "resolve"])
async def test_refresh_discards_old_hit_and_replaces_it_only_after_success(operation):
    provider = Provider({"results": [metadata()]}, RuntimeError("Upstream unavailable"),
                        {"results": [metadata(title="Updated record")]})
    search = ScholarlySearch(None, SimpleNamespace(), providers={"crossref": provider})
    request = getattr(search, operation)
    options = {"sources": ["crossref"]}
    first = await request("10.1234/work", **options)
    prior_hit = await request("10.1234/work", **options)
    refreshed = await request("10.1234/work", refresh=True, **options)
    after_failure = await request("10.1234/work", **options)
    new_hit = await request("10.1234/work", **options)
    assert first["results"] == prior_hit["results"]
    assert refreshed["status"] == "error" and not refreshed["results"]
    assert refreshed["sources"][0]["cache_state"] == "refresh"
    assert refreshed["sources"][0]["attempted"] is True
    assert after_failure["sources"][0]["cache_state"] == "miss"
    assert new_hit["sources"][0]["cache_state"] == "hit"
    assert new_hit["results"][0]["title"] == "Updated record"
    assert len(provider.calls) == 3
    await search.aclose()


@pytest.mark.asyncio
async def test_cancelling_one_waiter_does_not_cancel_the_other_or_reuse_across_services():
    started, release = asyncio.Event(), asyncio.Event()

    class HeldProvider(Provider):
        async def search(self, query, **options):
            started.set()
            await release.wait()
            return await super().search(query, **options)

    provider = HeldProvider()
    first_service = ScholarlySearch(None, SimpleNamespace(), providers={"crossref": provider})
    other_service = ScholarlySearch(None, SimpleNamespace(), providers={"crossref": provider})
    first = asyncio.create_task(first_service._call("crossref", "search", "paper"))
    await started.wait()
    second = asyncio.create_task(first_service._call("crossref", "search", "paper"))
    await asyncio.sleep(0)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    release.set()
    records, status, _ = await second
    assert records[0]["title"] == "A recorded paper"
    assert status["cache_state"] == "coalesced"
    assert len(provider.calls) == 1
    assert (await other_service._call("crossref", "search", "paper"))[1]["cache_state"] == "miss"
    assert len(provider.calls) == 2
    await first_service.aclose()
    await other_service.aclose()


@pytest.mark.asyncio
async def test_coalesced_waiters_do_not_share_result_mutations():
    cache = MetadataCache()
    started, release = asyncio.Event(), asyncio.Event()

    async def load():
        started.set()
        await release.wait()
        return [metadata()], {}, []

    first = asyncio.create_task(cache.get("key", load, cacheable=bool))
    await started.wait()
    second = asyncio.create_task(cache.get("key", load, cacheable=bool))
    await asyncio.sleep(0)
    release.set()
    cold, coalesced = await asyncio.gather(first, second)
    assert [cold[1], coalesced[1]] == ["miss", "coalesced"]
    cold[0][0][0]["authors"].append("Unrelated Person")
    assert coalesced[0][0][0]["authors"] == ["R. Scholar"]
    hit = await cache.get("key", load, cacheable=bool)
    assert hit[0][0][0]["authors"] == ["R. Scholar"]
    await cache.aclose()


@pytest.mark.asyncio
async def test_last_waiter_cancels_provider_and_close_joins_active_provider():
    cache = MetadataCache()
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def load():
        started.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    for cancel_by_caller in (True, False):
        waiter = asyncio.create_task(cache.get("key", load, cacheable=bool))
        await started.wait()
        if cancel_by_caller:
            waiter.cancel()
        else:
            await cache.aclose()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        await cancelled.wait()
        started.clear()
        cancelled.clear()
    with pytest.raises(RuntimeError, match="closed"):
        await cache.get("key", load, cacheable=bool)


@pytest.mark.asyncio
async def test_entry_size_ttl_and_lru_limits_are_enforced():
    now = 0
    cache = MetadataCache(clock=lambda: now, ttl_seconds=10, max_entries=2,
                          max_bytes=1_000, max_entry_bytes=400)

    async def request(key, chars=1):
        async def load():
            return [metadata(title="x" * chars)], {}, []
        return (await cache.get(key, load, cacheable=bool))[1:]

    assert await request("first") == ("miss", None)
    assert await request("second") == ("miss", None)
    now = 5
    assert await request("first") == ("hit", 5)
    assert await request("third") == ("miss", None)
    assert await request("first") == ("hit", 5)
    assert await request("second") == ("miss", None)
    now = 10
    assert await request("first") == ("miss", None)
    assert await request("oversized", 450) == await request("oversized", 450) == ("miss", None)
    await cache.aclose()


@pytest.mark.asyncio
async def test_cache_at_capacity_waits_for_a_slot_and_coalesces_queued_duplicates():
    cache = MetadataCache(max_inflight=1)
    started, release, second_started = asyncio.Event(), asyncio.Event(), asyncio.Event()
    second_calls = 0

    async def held():
        started.set()
        await release.wait()
        return [metadata()], {}, []

    async def next_provider():
        nonlocal second_calls
        second_calls += 1
        second_started.set()
        return [metadata()], {}, []

    first = asyncio.create_task(cache.get("first", held, cacheable=bool))
    await started.wait()
    queued = [asyncio.create_task(cache.get("second", next_provider, cacheable=bool)) for _ in range(2)]
    await asyncio.sleep(0)
    assert not second_started.is_set()
    release.set()
    first_result, one, two = await asyncio.gather(first, *queued)
    assert first_result[1] == "miss"
    assert {one[1], two[1]} == {"miss", "coalesced"}
    assert second_calls == 1
    assert (await cache.get("second", next_provider, cacheable=bool))[1] == "hit"
    await cache.aclose()


@pytest.mark.asyncio
async def test_close_cancels_queued_miss_without_starting_it_and_joins_active_cleanup():
    cache = MetadataCache(max_inflight=1)
    active_started, cleaning, finish_cleanup = asyncio.Event(), asyncio.Event(), asyncio.Event()
    overflow_started = asyncio.Event()

    async def active_provider():
        active_started.set()
        try:
            await asyncio.Future()
        finally:
            cleaning.set()
            await finish_cleanup.wait()

    async def overflow_provider():
        overflow_started.set()
        await asyncio.Future()

    active = asyncio.create_task(cache.get("active", active_provider, cacheable=bool))
    await active_started.wait()
    overflow = asyncio.create_task(cache.get("overflow", overflow_provider, cacheable=bool))
    await asyncio.sleep(0)
    close = asyncio.create_task(cache.aclose())
    await asyncio.wait_for(cleaning.wait(), timeout=1)
    assert not close.done()
    try:
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(overflow, timeout=1)
        assert not overflow_started.is_set()
    finally:
        finish_cleanup.set()
        await asyncio.wait_for(close, timeout=1)
    with pytest.raises(asyncio.CancelledError):
        await active


@pytest.mark.asyncio
async def test_cancelling_queued_miss_never_launches_its_loader():
    cache = MetadataCache(max_inflight=1)
    started, release = asyncio.Event(), asyncio.Event()

    async def held():
        started.set()
        await release.wait()
        return [metadata()], {}, []

    async def must_not_start():
        pytest.fail("cancelled queued work started a provider request")

    first = asyncio.create_task(cache.get("first", held, cacheable=bool))
    await started.wait()
    queued = asyncio.create_task(cache.get("second", must_not_start, cacheable=bool))
    await asyncio.sleep(0)
    queued.cancel()
    with pytest.raises(asyncio.CancelledError):
        await queued
    release.set()
    await first
    await cache.aclose()


def test_related_work_preserves_result_rank_across_interleaved_exact_groups():
    records = []
    for index, title in enumerate(("Work—Ａ", "Work B", "work A", "work-B", "WORK A", "Work A")):
        doi = f"10.1234/work{index}"
        record = metadata(doi, title, identifier_aliases={"doi": [doi]})
        records.append(record)
    records[-1]["authors"] = []
    records[0]["related_dois"] = ["10.1234/work4"]
    pairs = annotate_related_work(records)
    assert [(p["left_rank"], p["right_rank"]) for p in pairs] == [(1, 3), (1, 5), (2, 4), (3, 5)]
    assert pairs[1]["relation"] == "reported_other_version_candidate"
    assert [p["target_rank"] for p in records[4]["related_work"]] == [1, 3]
    assert "related_work" not in records[-1]


@pytest.mark.asyncio
async def test_doi_merge_retains_crossref_relationship_evidence_when_crossref_is_second():
    relationship = {"provider": "crossref", "type": "is-version-of", "source_doi": "10.1234/work",
                    "target_doi": "10.1234/other", "asserted_by": "subject"}
    search = ScholarlySearch(None, SimpleNamespace(), providers={
        "openalex": Provider(), "crossref": Provider({"results": [metadata(work_relationships=[relationship])]}),
    })
    result = await search.search("paper", sources=["openalex", "crossref"])
    assert len(result["results"]) == 1
    assert result["results"][0]["work_relationships"] == [relationship]
    await search.aclose()
