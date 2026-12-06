import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from local_crawler.citation_graph import CitationGraphClient


def work(identifier, **fields):
    return {"id": "https://openalex.org/" + identifier, "title": "Synthetic " + identifier,
            "publication_year": 2024, "cited_by_count": 20, **fields}


class Fetcher:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    async def fetch_api(self, url, **options):
        self.calls.append((url, options))
        payload = self.responses.pop(0)
        if isinstance(payload, Exception):
            raise payload
        return SimpleNamespace(content=json.dumps(payload).encode())


@pytest.mark.asyncio
async def test_reference_batches_order_reported_counts_and_context_bound_cursor():
    refs = [f"https://openalex.org/W{i}" for i in range(2, 55)]
    seed = work("W1", referenced_works=refs, referenced_works_count=60)
    fetcher = Fetcher(seed, {"results": [work(f"W{i}") for i in range(51, 1, -1)]}, seed,
                      {"results": [work("W54"), work("W52"), work("W53")]})
    client = CitationGraphClient(fetcher)
    result = await client.explore("W1", direction="references", limit=50)
    branch = result["references"]
    assert branch["reported_count"] == 60 and branch["seed_reference_count"] == 53
    assert branch["returned"] == 50
    assert [r["identifiers"]["openalex"] for r in branch["results"]] == [f"W{i}" for i in range(2, 52)]
    assert branch["results"][0]["reference_index"] == 0
    params = parse_qs(urlsplit(fetcher.calls[1][0]).query)
    assert params["per_page"] == ["50"] and params["filter"][0].count("|") == 49
    next_result = await client.explore("W1", "references", 50, result["next_cursor"])
    assert [r["identifiers"]["openalex"] for r in next_result["references"]["results"]] == ["W52", "W53", "W54"]
    assert next_result["next_cursor"] is None
    with pytest.raises(ValueError, match="another query"):
        await client.explore("W2", "references", 50, result["next_cursor"])


@pytest.mark.asyncio
async def test_citing_cursor_key_guard_existing_bearer_path_and_year_filter():
    seed = work("W1", referenced_works=[])
    page = {"meta": {"count": 200, "next_cursor": "opaque+/="}, "results": [work("W2")]}
    fetcher = Fetcher(seed, page, seed)
    client = CitationGraphClient(fetcher)
    result = await client.explore("W1", "cited_by", year_from=2020, year_to=2025)
    assert result["cited_by"]["reported_count"] == 200
    params = parse_qs(urlsplit(fetcher.calls[1][0]).query)
    assert params["cursor"] == ["*"]
    assert "cites:W1" in params["filter"][0]
    assert "from_publication_date:2020-01-01" in params["filter"][0]
    continued = await client.explore("W1", "cited_by", cursor=result["next_cursor"], year_from=2020, year_to=2025)
    assert continued["cited_by"]["error_code"] == "api_key_required"
    assert len(fetcher.calls) == 3  # seed only; no anonymous continuation
    auth_fetcher = Fetcher(seed, {"meta": {"count": 200, "next_cursor": None}, "results": [work("W3")]})
    keyed = await CitationGraphClient(auth_fetcher, "synthetic-secret").explore(
        "W1", "cited_by", cursor=result["next_cursor"], year_from=2020, year_to=2025)
    assert keyed["cited_by"]["returned"] == 1
    assert auth_fetcher.calls[0][1]["authorization"] == "Bearer synthetic-secret"
    assert all("synthetic-secret" not in url for url, _ in auth_fetcher.calls)
    assert "synthetic-secret" not in str(keyed)


@pytest.mark.asyncio
async def test_partial_reference_results_and_year_filter_are_not_full_coverage():
    fetcher = Fetcher(work("W1", referenced_works=["https://openalex.org/W2", "https://openalex.org/W3", "bad"]),
                      {"results": [work("W2", publication_year=1999), work("W3", publication_year=2024)]})
    result = await CitationGraphClient(fetcher).explore("W1", "references", year_from=2020)
    assert result["status"] == "partial"
    assert result["references"]["returned"] == 1
    assert result["references"]["unreturned_count"] == 2
    assert "not exhaustive" in result["coverage"]


@pytest.mark.asyncio
async def test_rate_limit_cooldown_and_safe_errors():
    error = RuntimeError("sensitive upstream request")
    error.status_code = 429
    fetcher = Fetcher(error)
    client = CitationGraphClient(fetcher)
    result = await client.explore("W1")
    assert result["error_code"] == "rate_limited"
    again = await client.explore("W1")
    assert again["error_code"] == "cooling_down"
    assert len(fetcher.calls) == 1 and "sensitive" not in str(result)


@pytest.mark.asyncio
async def test_seed_mismatches_and_provider_supplied_urls_never_followed():
    fetcher = Fetcher(work("W2", cited_by_api_url="http://127.0.0.1/private"))
    result = await CitationGraphClient(fetcher).explore("W1")
    assert result["error_code"] == "seed_identity_mismatch"
    assert len(fetcher.calls) == 1
    doi_fetcher = Fetcher(work("W2", doi="https://doi.org/10.1234/other"))
    result = await CitationGraphClient(doi_fetcher).explore("10.1234/requested")
    assert result["error_code"] == "seed_identity_mismatch"


@pytest.mark.asyncio
@pytest.mark.parametrize("options", [{"limit": 51}, {"limit": True}, {"year_from": 2025, "year_to": 2020},
                                           {"cursor": "not-base64"}, {"direction": "recursive"}])
async def test_invalid_inputs_do_not_fetch(options):
    fetcher = Fetcher()
    with pytest.raises(ValueError):
        await CitationGraphClient(fetcher).explore("W1", **options)
    assert not fetcher.calls
