"""Citation graph from OpenAlex: explore_citations (W3-5) and foundational works (W3-4).

Responses are synthetic values in the field layout of real OpenAlex calls (see fixtures/NOTICE.md).
"""

import copy
import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from local_crawler.providers.openalex import OpenAlexProvider
from local_crawler.scholarly import ScholarlySearch

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "scholarly_apis" / "openalex_citations.json")
                     .read_text(encoding="utf-8"))


class RoutingFetcher:
    """Answers OpenAlex URLs by shape; ``routes`` maps a name to a payload or an exception."""

    def __init__(self, **routes):
        self.routes = {"seed": FIXTURE["seed"], "references": FIXTURE["references"],
                       "cited_by": FIXTURE["cited_by"], "search": {"results": []}, **routes}
        self.calls: list[str] = []

    def route(self, url: str) -> str:
        parts = urlsplit(url)
        query = parse_qs(parts.query)
        filters = query.get("filter", [""])[0]
        if parts.path != "/works":
            return "seed"
        if filters.startswith("cites:"):
            return "cited_by"
        if filters.startswith("ids.openalex:"):
            return "reference_lists" if query["select"] == ["id,referenced_works"] else "references"
        return "search"

    async def fetch_api(self, url, **kwargs):
        self.calls.append(url)
        payload = self.routes[self.route(url)]
        if isinstance(payload, Exception):
            raise payload
        return SimpleNamespace(content=json.dumps(payload).encode())


def search_engine(fetcher, **settings):
    return ScholarlySearch(None, SimpleNamespace(**settings),
                           providers={"openalex": OpenAlexProvider(fetcher)})


def query_of(url):
    return {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}


# ------------------------------------------------------------------ provider requests


async def test_provider_builds_documented_filters_and_reads_counts():
    fetcher = RoutingFetcher()
    provider = OpenAlexProvider(fetcher)
    seed = await provider.work_with_references("doi:10.5555/synthetic.seed")
    record = seed["results"][0]
    assert unquote(urlsplit(fetcher.calls[0]).path) == "/works/doi:10.5555/synthetic.seed"
    assert "referenced_works" in query_of(fetcher.calls[0])["select"].split(",")
    assert record["referenced_works"] == ["W1000000011", "W1000000012", "W1000000013"]
    assert record["referenced_works_count"] == 3 and record["page_range"] == "436-444"

    batch = await provider.works_by_ids(["W1000000011", "https://openalex.org/W1000000012"],
                                        sort="cited_by_count", limit=2, year_from=1980)
    params = query_of(fetcher.calls[-1])
    assert params["filter"] == "ids.openalex:W1000000011|W1000000012,from_publication_date:1980-01-01"
    assert params["sort"] == "cited_by_count:desc" and params["per_page"] == "2"
    assert batch["total_available"] == 3

    citing = await provider.citing_works("W1000000001", limit=2, sort="year", year_to=2020)
    params = query_of(fetcher.calls[-1])
    assert params["filter"] == "cites:W1000000001,to_publication_date:2020-12-31"
    assert params["sort"] == "publication_year:desc"
    assert citing["total_available"] == 1200 and len(citing["results"]) == 2


@pytest.mark.parametrize("ids", [[], ["not-an-id"], [f"W{n}" for n in range(1000, 1101)], "W1"])
async def test_provider_refuses_bad_id_lists_without_requests(ids):
    fetcher = RoutingFetcher()
    with pytest.raises(ValueError):
        await OpenAlexProvider(fetcher).works_by_ids(ids)
    assert fetcher.calls == []


async def test_provider_refuses_unknown_lookup_targets():
    with pytest.raises(ValueError):
        await OpenAlexProvider(RoutingFetcher()).work_with_references("isbn:9780860917595")


# ------------------------------------------------------------------ explore_citations


async def test_explore_citations_by_doi_returns_seed_both_directions_and_totals():
    fetcher = RoutingFetcher()
    result = await search_engine(fetcher).explore_citations("10.5555/synthetic.seed", limit=2)
    assert result["status"] == "ok"
    assert result["seed"]["title"] == "Layered representations in synthetic networks"
    assert result["seed"]["openalex"] == "W1000000001" and result["seed"]["references_listed"] == 3
    assert [r["openalex"] for r in result["references"]] == ["W1000000012", "W1000000011", "W1000000013"]
    assert [r["openalex"] for r in result["cited_by"]] == ["W1000000021", "W1000000022"]
    assert result["total_available"] == {"references": 3, "cited_by": 1200}
    assert all("abstract" not in r or len(r["abstract"]) <= 300 for r in result["references"])
    references_call = next(url for url in fetcher.calls if "ids.openalex" in url)
    assert query_of(references_call)["per_page"] == "2"
    assert {s["operation"] for s in result["sources"]} == {"work_with_references", "works_by_ids",
                                                           "citing_works"}


@pytest.mark.parametrize(("identifier", "path"), [
    ("arXiv:1706.03762v5", "/works/doi:10.48550/arxiv.1706.03762"),
    ("https://openalex.org/W1000000001", "/works/W1000000001"),
    ("PMID:12345", "/works/pmid:12345"),
    ("PMC12345", "/works/pmcid:PMC12345"),
])
async def test_identifier_forms_map_to_openalex_lookups(identifier, path):
    fetcher = RoutingFetcher()
    await search_engine(fetcher).explore_citations(identifier, direction="cited_by")
    assert unquote(urlsplit(fetcher.calls[0]).path) == path


async def test_one_direction_only_and_none_listed_references_are_not_failures():
    seed = copy.deepcopy(FIXTURE["seed"])
    seed["referenced_works"], seed["referenced_works_count"] = [], 0
    fetcher = RoutingFetcher(seed=seed)
    result = await search_engine(fetcher).explore_citations("W1000000001", direction="references")
    assert result["status"] == "ok" and result["references"] == []
    assert result["references_status"] == "none_listed" and "cited_by" not in result
    assert result["total_available"] == {"references": 0}
    assert len(fetcher.calls) == 1  # nothing to look up


async def test_unknown_work_is_not_indexed_and_failed_direction_is_partial():
    from local_crawler.network import CrawlerNetworkError

    missing = CrawlerNetworkError("not found")
    missing.status_code = 404
    result = await search_engine(RoutingFetcher(seed=missing)).explore_citations("10.5555/none")
    assert result["status"] == "not_indexed"
    broken = await search_engine(RoutingFetcher(cited_by=RuntimeError("boom"))).explore_citations(
        "10.5555/synthetic.seed")
    assert broken["status"] == "partial" and broken["cited_by_status"] == "error"
    assert len(broken["references"]) == 3 and "cited_by" not in broken["total_available"]


async def test_title_resolves_only_on_an_exact_match_otherwise_candidates():
    search = {"results": [FIXTURE["seed"], FIXTURE["cited_by"]["results"][0]]}
    fetcher = RoutingFetcher(search=search)
    found = await search_engine(fetcher).explore_citations("Layered Representations in Synthetic Networks",
                                                           direction="cited_by")
    assert found["status"] == "ok" and found["resolved_by"].startswith("exact title")
    vague = await search_engine(RoutingFetcher(search=search)).explore_citations("layered networks")
    assert vague["status"] == "ambiguous" and len(vague["candidates"]) == 2
    assert "seed" not in vague and vague["hint"]
    nothing = await search_engine(RoutingFetcher()).explore_citations("no such title anywhere")
    assert nothing["status"] == "not_indexed"


@pytest.mark.parametrize("kwargs", [{"direction": "sideways"}, {"limit": 0}, {"limit": 51},
                                    {"sort": "relevance"}, {"year_from": 2020, "year_to": 2010}])
async def test_invalid_arguments_fail_before_requests(kwargs):
    fetcher = RoutingFetcher()
    with pytest.raises(ValueError):
        await search_engine(fetcher).explore_citations("10.5555/synthetic.seed", **kwargs)
    assert fetcher.calls == []


async def test_unknown_url_is_not_fetched():
    fetcher = RoutingFetcher()
    result = await search_engine(fetcher).explore_citations("https://publisher.example/article/1")
    assert result["status"] == "unsupported" and fetcher.calls == []


# ------------------------------------------------------------------ foundational works


def results(count):
    return {"results": [dict(copy.deepcopy(FIXTURE["cited_by"]["results"][0]),
                             id=f"https://openalex.org/W20000000{n:02d}",
                             doi=None, title=f"Layered networks study {n}") for n in range(count)]}


def reference_lists(lists):
    return {"results": [{"id": f"https://openalex.org/W20000000{n:02d}",
                         "referenced_works": [f"https://openalex.org/{w}" for w in refs]}
                        for n, refs in enumerate(lists)]}


async def test_foundational_lists_works_co_cited_by_top_results():
    lists = [["W9", "W8", "W2000000001"], ["W9", "W8"], ["W9", "W7", "W2000000001"]]
    found = {"results": [dict(copy.deepcopy(FIXTURE["references"]["results"][0]), id="https://openalex.org/W8"),
                         dict(copy.deepcopy(FIXTURE["references"]["results"][1]), id="https://openalex.org/W9")]}
    fetcher = RoutingFetcher(search=results(3), reference_lists=reference_lists(lists), references=found)
    result = await search_engine(fetcher).search("layered networks", sources=["openalex"], foundational=True)
    assert result["foundational_status"] == "ok"
    # W9 is cited by all three, W8 by two; W7 by one and W2000000001 (already a result) are left out.
    assert [(r["identifiers"]["openalex"], r["co_cited_by"]) for r in result["foundational"]] == [("W9", 3), ("W8", 2)]
    batch = next(url for url in fetcher.calls if "ids.openalex" in url and "referenced_works" not in url)
    assert query_of(batch)["filter"] == "ids.openalex:W9|W8"
    assert len(result["results"]) == 3  # the main list is unchanged
    compact = await search_engine(RoutingFetcher(search=results(3), reference_lists=reference_lists(lists),
                                                 references=found)).search(
        "layered networks", sources=["openalex"], foundational=True, detail="compact")
    assert [r["co_cited_by"] for r in compact["foundational"]] == [3, 2]
    assert compact["foundational_status"] == "ok" and "foundational_basis" in compact


@pytest.mark.parametrize(("lists", "status"), [
    ([["W9"], [], []], "insufficient_references"),
    ([["W9"], ["W8"], ["W7"]], "no_shared_references"),
])
async def test_foundational_reports_sparse_reference_lists_instead_of_inventing(lists, status):
    fetcher = RoutingFetcher(search=results(3), reference_lists=reference_lists(lists))
    result = await search_engine(fetcher).search("layered networks", sources=["openalex"], foundational=True)
    assert result["foundational_status"] == status and result["foundational"] == []
    assert len(result["results"]) == 3


async def test_foundational_follows_the_flag_by_default_and_needs_openalex():
    lists = [["W9"], ["W9"], ["W9"]]
    off = RoutingFetcher(search=results(3), reference_lists=reference_lists(lists))
    plain = await search_engine(off).search("layered networks", sources=["openalex"])
    assert "foundational_status" not in plain
    assert not any("ids.openalex" in url for url in off.calls)
    on = RoutingFetcher(search=results(3), reference_lists=reference_lists(lists),
                        references={"results": [dict(FIXTURE["references"]["results"][0],
                                                     id="https://openalex.org/W9")]})
    flagged = await search_engine(on, ranking_v04=True).search("layered networks", sources=["openalex"])
    assert flagged["foundational_status"] == "ok"
    assert sum("ids.openalex" in url for url in on.calls) == 2  # at most two extra requests

    class Other:
        async def search(self, query, **options):
            return {"results": [], "warnings": [], "status": "ok"}

    elsewhere = ScholarlySearch(None, SimpleNamespace(), providers={"crossref": Other()})
    result = await elsewhere.search("layered networks", sources=["crossref"], foundational=True)
    assert result["foundational_status"] == "unavailable"


async def test_failed_reference_lookup_keeps_the_main_results():
    fetcher = RoutingFetcher(search=results(3), reference_lists=RuntimeError("boom"))
    result = await search_engine(fetcher).search("layered networks", sources=["openalex"], foundational=True)
    assert result["foundational_status"] == "error" and len(result["results"]) == 3
