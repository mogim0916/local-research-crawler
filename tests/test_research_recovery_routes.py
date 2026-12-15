"""Recovery decisions at the boundary between discovery, redirects and the archive."""
import asyncio
import hashlib

import pytest

from local_crawler.network import FetchResult
from pdf_factory import make_text_pdf
from test_research_read_recovery import (
    BODY, HOST, QUERY, URLS, assert_counts, body, fail, stock_service as stock_service, targets,
)


OTHER = "https://museum.example.test/guide.md"
THIRD = "https://library.example.test/chapter.md"
VARIANT = f"https://www.{HOST}/also.md"


def redirect(url):
    return 302, {"location": url}, b"hop"


def receipt(result, url):
    return next(row for row in result["read_recovery"]["receipts"] if row["url"] == url)


@pytest.fixture
def setup(stock_service):
    def make(*args, **kwargs):
        service, wires, searches = stock_service(*args, **kwargs)
        service.fetcher.interval = 0
        return service, wires, searches

    return make


@pytest.mark.parametrize("max_pages", [1, 3])
async def test_new_host_only_after_initial_slots_and_original_order_resumes(setup, max_pages):
    same = URLS[:2 * max_pages]
    pool = [*same, OTHER]
    service, wires, searches = setup({**dict.fromkeys(same, fail()), OTHER: body()}, pool)
    async with service.fetcher:
        default = await service.research_web(QUERY, max_pages=max_pages, save_to_archive=False)
        assert not default["pages"] and targets(wires) == same[:max_pages]
        assert "read_recovery" not in default
        wires.clear()
        result = await service.research_web(
            QUERY, max_pages=max_pages, max_read_attempts=2 * max_pages, save_to_archive=False,
        )
    assert [q for q, _ in searches] == [QUERY] * 2
    assert targets(wires) == [*same[:max_pages], OTHER, *same[max_pages:-1]]
    assert_counts(result, reads=2 * max_pages, captures=1, restored=1, unread=1)
    assert [row["url"] for row in result["sections"]] == [OTHER]
    assert receipt(result, same[0])["http_status_code"] == 404
    assert result["intent_diagnostics"]["caller_handoff"]["followup_candidates_count"] == 1
    last = next(row for row in result["candidates"] if row["url"] == same[-1])
    stop = "page_selection_limit" if max_pages == 1 else "read_attempt_limit"
    assert result["read_recovery"]["stop_reason"] == stop
    assert last["selection_reason"] == ("not_read_page_selection_limit" if max_pages == 1
                                          else "not_read_attempt_limit")


async def test_new_hosts_once_each_before_returning_to_ranked_pool(setup):
    initial, later = URLS[:3], URLS[3]
    another = OTHER + "?part=2"
    pool = [*initial, later, VARIANT, OTHER, another, THIRD]
    service, wires, searches = setup({**dict.fromkeys(pool, fail()), later: body()}, pool)
    async with service.fetcher:
        result = await service.research_web(QUERY, max_read_attempts=6, save_to_archive=False)
    assert len(searches) == 1
    assert targets(wires) == [*initial, OTHER, THIRD, later]
    assert_counts(result, reads=6, captures=1, restored=1, unread=2)


@pytest.mark.parametrize("mode", ["direct", "excluded", "low_score", "domains"])
async def test_diversity_does_not_override_user_order_or_relevance(setup, mode):
    pool = [*URLS[:2], OTHER]
    options = {}
    service, wires, searches = setup({URLS[0]: fail(), URLS[1]: body()}, pool)
    if mode == "direct":
        options["urls"] = pool
    elif mode == "domains":
        options["domains"] = [HOST]
    else:
        if mode == "excluded":
            options["exclude_terms"] = ["baseball"]

        async def search(query, **kwargs):
            searches.append((query, kwargs))
            title = QUERY + " baseball" if mode == "excluded" else "archive recovery"
            return {"status": "ok", "results": [
                {"url": url, "title": title if url == OTHER else QUERY} for url in pool
            ]}

        service.discovery.search = search
    async with service.fetcher:
        result = await service.research_web(
            QUERY, max_pages=1, max_read_attempts=2, save_to_archive=False, **options,
        )
    assert len(searches) == int(mode != "direct")
    assert targets(wires) == URLS[:2]
    assert [row["url"] for row in result["sections"]] == [URLS[1]]


@pytest.mark.parametrize("first_is_final", [False, True])
async def test_alias_chain_stops_before_duplicate_with_bytes_and_original_intact(setup, first_is_final):
    alias, second, middle, final = URLS[:4]
    first = final if first_is_final else alias
    service, wires, searches = setup({
        alias: redirect(final), second: redirect(middle), middle: redirect(final + "?utm_source=a#f"),
        final: body(), OTHER: body(),
    })
    async with service.fetcher:
        result = await service.research_web(
            QUERY, urls=[first, second, OTHER], max_pages=2, max_read_attempts=4,
        )
    assert not searches
    assert targets(wires) == ([] if first_is_final else [alias]) + [final, second, middle, OTHER]
    assert_counts(result, reads=3, captures=2, restored=1, unread=0)
    assert result["limits"]["logical_fetch_calls"] == 3
    charged = 2 * len(BODY) + (2 if first_is_final else 3) * len(b"hop")
    assert result["limits"]["download_charge_bytes"] == result["limits"]["downloaded_bytes"] == charged
    stopped = receipt(result, second)
    assert stopped["read_attempted"] and stopped["status"] == "duplicate_response_url"
    assert stopped["duplicate_of"] == first
    assert [p["final_url"] for p in result["pages"]] == [final, OTHER]
    assert {s["url"] for s in result["sections"]} == {first, OTHER}
    assert service.archive.get(second, 3600) is None
    for url in (first, OTHER):
        page = service.archive.get(url, 3600)
        assert service.originals.read(page["original"]) == BODY
        assert page["devdocs"]["raw_sha256"] == hashlib.sha256(BODY).hexdigest()


async def test_cached_alias_collision_retains_one_copy_and_does_not_fetch_the_final(setup):
    alias, second, final = URLS[:3]
    service, wires, _ = setup({alias: redirect(final), second: redirect(final), final: body(), OTHER: body()})
    async with service.fetcher:
        for url in (alias, second, OTHER):
            await service.research_web(QUERY, urls=[url])
        before = service.archive.get(second, 3600)
        wires.clear()
        result = await service.research_web(
            QUERY, urls=[alias, second, final, OTHER], max_pages=2, max_read_attempts=4,
        )
    assert not wires and result["limits"]["logical_fetch_calls"] == 0
    assert_counts(result, reads=3, captures=2, restored=1, unread=1)
    assert [page["url"] for page in result["pages"]] == [alias, OTHER]
    assert all(page["cached"] for page in result["pages"])
    assert receipt(result, second)["cached"] and receipt(result, second)["read_attempted"]
    assert not receipt(result, final)["read_attempted"]
    for url in (second, final):
        assert receipt(result, url)["status"] == "duplicate_response_url"
        assert receipt(result, url)["duplicate_of"] == alias
    assert before == service.archive.get(second, 3600)
    assert result["limits"]["followup_candidates_count"] == 0


@pytest.mark.parametrize("later", [BODY.replace(b"preserves", b"changes"), b"\x00\x00"])
async def test_foreign_fetcher_cannot_replace_first_original_or_gain_extra_page_slot(setup, later):
    alias, second, final = URLS[:3]
    service, wires, _ = setup({})

    async def fetch(url, *, scope_prefix, respect_robots, max_bytes):
        assert respect_robots and scope_prefix and max_bytes > 0
        wires.append(url)
        return FetchResult(final, BODY if url == alias else later, "text/markdown", 200)

    service.fetcher.fetch = fetch
    async with service.fetcher:
        result = await service.research_web(
            QUERY, urls=[alias, second, OTHER], max_pages=2, max_read_attempts=4,
        )
    assert wires == [alias, second]
    assert_counts(result, reads=2, captures=2, restored=0, unread=1)
    assert result["limits"]["downloaded_bytes"] == len(BODY) + len(later)
    assert result["limits"]["duplicate_captures_withheld"] == 1
    assert receipt(result, second)["status"] == "duplicate_response_url"
    assert receipt(result, second)["capture_counted"]
    assert [page["url"] for page in result["pages"]] == [alias]
    assert [section["url"] for section in result["sections"]] == [alias]
    assert service.archive.get(second, 3600) is None
    assert service.originals.read(service.archive.get(alias, 3600)["original"]) == BODY


async def test_foreign_http_error_receipt_accounts_for_consumed_bytes(setup):
    service, wires, _ = setup({})

    async def fetch(url, **kwargs):
        wires.append(url)
        return FetchResult(url, b"denied", "text/plain", 403, downloaded_bytes=9, download_charge_bytes=10)

    service.fetcher.fetch = fetch
    async with service.fetcher:
        result = await service.research_web(QUERY, urls=URLS[:2], max_pages=1, max_read_attempts=2)
    assert wires == URLS[:1]
    assert receipt(result, URLS[0])["http_status_code"] == 403
    assert result["limits"]["downloaded_bytes"] == 9 and result["limits"]["download_charge_bytes"] == 10
    assert receipt(result, URLS[1])["status"] == "source_host_stopped"


@pytest.mark.parametrize("stop", ["denied", "metadata", "duplicate"])
async def test_unread_guards_still_classified_after_cap_without_retry_guidance(setup, stop):
    first, final = URLS[:2]
    blocked = "https://docs.nvidia.com/cuda/"
    if stop == "denied":
        routes, pool, reason = {first: fail(403)}, [first, final, VARIANT], "source_host_stopped"
    elif stop == "metadata":
        routes, pool, reason = {first: fail()}, [first, blocked], "metadata_only"
    else:
        routes, pool, reason = {first: redirect(final), final: body()}, [first, final], "duplicate_response_url"
    service, wires, _ = setup(routes)
    async with service.fetcher:
        result = await service.research_web(
            QUERY, urls=pool, max_pages=1, max_read_attempts=1, save_to_archive=False,
        )
    assert targets(wires) == list(routes)
    handoff = result["intent_diagnostics"]["caller_handoff"]
    assert handoff["unread_candidates_count"] == len(pool) - 1
    assert handoff["followup_candidates_count"] == result["limits"]["followup_candidates_count"] == 0
    assert handoff["suggested_next_tools"] == []
    assert all(receipt(result, url)["status"] == reason for url in pool[1:])


async def test_registered_scope_does_not_escape_domains_or_reenter_stopped_host(setup):
    first, final = URLS[:2]
    service, wires, _ = setup({first: fail(429), OTHER: redirect(final), THIRD: redirect(final)})
    service.devdocs.registry = [{
        "id": "fixture", "scopes": [f"https://{HOST}/", "https://museum.example.test/",
                                    "https://library.example.test/"],
    }]
    async with service.fetcher:
        denied = await service.research_web(
            QUERY, site="fixture", urls=[first, OTHER], max_pages=1, max_read_attempts=2,
        )
        scoped = await service.research_web(
            QUERY, site="fixture", urls=[THIRD], domains=["library.example.test"], max_read_attempts=4,
        )
    assert targets(wires) == [first, OTHER, THIRD]
    assert receipt(denied, OTHER)["status"] == "source_host_stopped"
    assert receipt(scoped, THIRD)["status"] == "redirect_out_of_scope"
    assert not scoped["pages"] and not denied["pages"]


async def test_root_outside_domains_cannot_start_discovery(setup):
    service, wires, searches = setup({})
    async with service.fetcher:
        with pytest.raises(ValueError, match="outside domains"):
            await service.research_web(
                QUERY, root_url=f"https://{HOST}/docs/", domains=["museum.example.test"], max_read_attempts=6,
            )
    assert not wires and not searches


async def test_registered_discovery_does_not_follow_secondary_scope_outside_domains(setup):
    root = f"https://{HOST}/"
    service, wires, searches = setup({root: redirect(OTHER), URLS[0]: body()})
    service.devdocs.registry = [{
        "id": "fixture", "scopes": [root, "https://museum.example.test/"],
        "discovery": {"llms_txt": [], "sitemap": [], "seed_urls": [URLS[0]]},
    }]
    async with service.fetcher:
        result = await service.research_web(
            QUERY, site="fixture", domains=[HOST], max_read_attempts=6, save_to_archive=False,
        )
    assert not searches and targets(wires) == [root, URLS[0]]
    assert [row["url"] for row in result["pages"]] == URLS[:1]


async def test_concurrent_research_guards_are_local_to_the_call(setup):
    first, second, final = URLS[:3]
    service, wires, _ = setup({first: redirect(final), second: redirect(final), final: body()})
    async with service.fetcher:
        results = await asyncio.gather(*(
            service.research_web(QUERY, urls=[first, second], max_pages=2,
                                 max_read_attempts=4, save_to_archive=False) for _ in range(2)
        ))
        # Normal fetches on the shared client have no inherited guard.
        assert (await service.fetcher.fetch(second)).url == final
    assert targets(wires).count(final) == 3
    for result in results:
        assert [page["url"] for page in result["pages"]] == [first]
        assert receipt(result, second)["status"] == "duplicate_response_url"


async def test_successful_html_remains_usable_if_an_alternate_denies_read(setup):
    first, alternate, third = URLS[:3]
    raw = (b'<html><head><link rel="alternate" type="text/markdown" href="/1.md"></head>'
           b'<body><article><h1>Archive recovery sample</h1>'
           b'<p>The archive recovery sample preserves a source passage.</p></article></body></html>')
    service, wires, _ = setup({first: (200, {"content-type": "text/html"}, raw), alternate: fail(403)})
    async with service.fetcher:
        result = await service.research_web(
            QUERY, urls=[first, third], max_pages=2, max_read_attempts=4, save_to_archive=False,
        )
    assert targets(wires) == [first, alternate]
    assert receipt(result, first)["status"] == "captured"
    assert receipt(result, first)["logical_fetch_calls"] == 2
    assert receipt(result, third)["status"] == "source_host_stopped"
    assert {row["url"] for row in result["sections"]} == {first}


async def test_metadata_only_redirect_is_refused_before_the_next_hop(setup):
    first, denied = URLS[:2]
    service, wires, _ = setup({first: redirect(denied), OTHER: body()})
    service.devdocs.registry = [{"id": "catalog", "scopes": [denied], "access_policy": "metadata_only"}]
    async with service.fetcher:
        result = await service.research_web(QUERY, urls=[first, OTHER], max_pages=1, max_read_attempts=2)
    assert targets(wires) == [first, OTHER]
    assert receipt(result, first)["status"] == "metadata_only"
    assert receipt(result, first)["profile"] == "catalog"
    assert_counts(result, reads=2, captures=1, restored=1, unread=0)
    assert service.archive.get(first, 3600) is None


async def test_legacy_denied_count_still_means_candidate_entries_not_http_requests(setup):
    service, wires, _ = setup({URLS[0]: fail(403)}, URLS[:4])
    async with service.fetcher:
        result = await service.research_web(QUERY)
    assert targets(wires) == URLS[:1]
    assert "read_recovery" not in result
    assert result["limits"]["candidate_reads"] == 3
    assert result["limits"]["logical_fetch_calls"] == 1
    assert [row["read_status"] for row in result["candidates"][:3]] == [
        "http_error", "source_host_stopped", "source_host_stopped",
    ]
    handoff = result["intent_diagnostics"]["caller_handoff"]
    assert handoff["unread_candidates_count"] == 1 and handoff["followup_candidates_count"] == 0
    assert not handoff["suggested_next_tools"]


async def test_no_retry_suggestion_for_partial_discovery_with_blocked_pool_and_hidden_receipts(setup):
    service, wires, searches = setup({URLS[0]: fail(403)}, URLS[:3])
    original = service.discovery.search

    async def partial(*args, **kwargs):
        return {**await original(*args, **kwargs), "completeness": "partial"}

    service.discovery.search = partial
    async with service.fetcher:
        result = await service.research_web(QUERY, max_pages=1, max_read_attempts=2, include_candidates=False)
    assert targets(wires) == URLS[:1] and len(searches) == 1
    handoff = result["intent_diagnostics"]["caller_handoff"]
    assert handoff["unread_candidates_count"] == 2 and handoff["followup_candidates_count"] == 0
    assert not handoff["suggested_next_tools"]
    assert all("scrape_url" not in row for row in handoff["recovery"]["suggested_actions"])
    assert result["read_recovery"]["receipts"] == []
    assert result["read_recovery"]["unread_by_reason"] == {"source_host_stopped": 2}


async def test_duplicate_pdf_redirect_keeps_quote_hold_without_hiding_another_edition(setup):
    alias, second = URLS[:2]
    first = f"https://{HOST}/download?edition=one"
    other = f"https://{HOST}/download?edition=two"
    source = make_text_pdf(1, lambda _: QUERY)
    pdf = (200, {"content-type": "application/pdf"}, source)
    service, wires, searches = setup({alias: redirect(first), second: redirect(first), first: pdf, other: pdf})

    async def search(query, **kwargs):
        searches.append((query, kwargs))
        return {"status": "ok", "results": [
            {"url": url, "title": QUERY, "snippet": "Search-only excerpt"} for url in (alias, second, other)
        ]}

    service.discovery.search = search
    async with service.fetcher:
        result = await service.research_web(QUERY, max_pages=2, max_read_attempts=4, save_to_archive=False)
    assert len(searches) == 1 and targets(wires) == [alias, first, second, other]
    assert receipt(result, second)["status"] == "duplicate_response_url"
    assert result["limits"]["pdf_extractions_withheld"] == 2
    assert [page["final_url"] for page in result["pages"]] == [first, other]
    assert not result["sections"] and not result["unverified_excerpts"]
    for row in result["candidates"]:
        assert row["snippet"] == "" and row["snippet_omission_reason"] == "pdf_visual_fidelity_unverified"
