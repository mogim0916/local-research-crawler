"""Citation tools use isolated archives and synthetic providers, without network."""

import copy
import json
from urllib.parse import parse_qs, urlsplit

import pytest

from local_crawler.config import Settings
from local_crawler.network import FetchResult
from local_crawler.service import CrawlerService


class NoNetwork:
    def __init__(self):
        self.calls = []

    async def fetch(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        raise AssertionError("External network is forbidden in citation service tests.")

    fetch_api = fetch

    async def aclose(self):
        pass


@pytest.fixture
async def crawler(tmp_path):
    fetcher = NoNetwork()
    service = CrawlerService(Settings(db_path=tmp_path / "isolated.sqlite", document_root=tmp_path / "unused-inbox"),
                             allow_local_files=False, fetcher=fetcher)
    yield service
    await service.aclose()
    assert not fetcher.calls


def page(url="https://example.org/paper", **fields):
    return {"url": url, "final_url": url, "title": "Original page", "markdown": "Synthetic body.",
            "engine": "synthetic", **fields}


def provider_record(doi="10.1234/a", **fields):
    return {"id": "doi:" + doi, "doi": doi, "identifiers": {"doi": doi}, "title": "Provider work",
            "authors": ["WHO and Collaborators"], "published_at": "2024", "year": 2024,
            "landing_url": "https://example.org/paper", "source_engine": "synthetic",
            "provenance": [{"provider": "synthetic", "retrieved_at": "2026-12-06T00:00:00Z"}], **fields}


async def test_known_ambiguous_url_cannot_be_promoted_to_page_extracted_citation(crawler):
    original = page()
    crawler.archive.save(original)
    crawler._remember_bibliography([provider_record("10.1234/a"), provider_record("10.1234/b")])
    assert crawler._bibliography_for_url(original["url"])[1] == "ambiguous_url"
    result = await crawler.export_citations([original["url"]], resolve=False)
    assert result["exported"] == 0
    assert result["items"][0]["status"] == "ambiguous"


async def test_offline_archived_bibliography_preserves_same_work_conflict_report(crawler):
    claim = provider_record(authors=["W.H.O."])
    conflicts = [{"field": "authors", "document": ["W.H.O."], "provider": ["WHO"]}]
    stored = page(doi=claim["doi"], authors=["WHO"], bibliographic_source=claim,
                  bibliographic_link={"status": "conflicting_session_metadata"}, bibliographic_conflicts=conflicts)
    crawler.archive.save(stored)
    result = await crawler.export_citations([stored["url"]], resolve=False)
    assert result["exported"] == 1
    assert result["items"][0]["metadata_basis"] == "archived_bibliographic_source"
    assert result["items"][0]["conflicts"] == conflicts


async def test_claim_and_page_conflict_evidence_stays_distinct_without_archive_mutation(crawler):
    first = {"field": "title", "document": "Earlier", "provider": "Current"}
    second = {"field": "year", "document": 2023, "provider": 2024}
    third = {"field": "authors", "document": ["W.H.O."], "provider": ["WHO"]}
    claim = provider_record(bibliographic_conflicts=[first], conflicts=[second])
    stored = page(doi=claim["doi"], bibliographic_source=claim, bibliographic_conflicts=[first, third])
    crawler.archive.save(stored)
    before = crawler.archive.get(stored["url"], 10**12)
    result = await crawler.export_citations([stored["url"]], resolve=False)
    assert result["exported"] == 1
    assert result["items"][0]["conflicts"] == [first, second, third]
    assert crawler.archive.get(stored["url"], 10**12) == before


@pytest.mark.parametrize("format", ["bibtex", "ris", "csl_json"])
async def test_offline_archive_url_export_uses_stored_bibliography_and_provenance(crawler, monkeypatch, format):
    claim = provider_record(title="Archived provider title", published_at="2024-02", year=2024)
    stored = page(title="Page title", bibliographic_source=claim, doi=claim["doi"])
    crawler.archive.save(stored)
    before = crawler.archive.get(stored["url"], 10**12)

    async def forbidden(_item):
        pytest.fail("resolve=False must not invoke the resolver.")

    monkeypatch.setattr(crawler, "resolve_paper", forbidden)
    result = await crawler.export_citations(["  " + stored["url"] + "  "], format=format, resolve=False)
    assert result["exported"] == 1 and "Archived provider title" in result["content"]
    assert "Page title" not in result["content"]
    assert result["items"][0]["metadata_basis"] == "archived_bibliographic_source"
    assert result["items"][0]["provenance"] == claim["provenance"]
    assert crawler.archive.get(stored["url"], 10**12) == before
    if format == "csl_json":
        record = json.loads(result["content"])[0]
        assert record["author"] == [{"literal": "WHO and Collaborators"}]
        assert record["issued"]["date-parts"] == [[2024, 2]]


async def test_offline_page_only_missing_fields_remain_unverified_and_absent(crawler):
    stored = page()
    crawler.archive.save(stored)
    result = await crawler.export_citations([stored["url"]], format="csl_json", resolve=False)
    record = json.loads(result["content"])[0]
    assert record["type"] == "webpage"
    assert not {"author", "issued", "DOI"} & record.keys()
    assert result["items"][0]["metadata_basis"] == "page_extracted_unverified"
    assert result["items"][0]["source"]["url"] == stored["url"]


class ExactProvider:
    def __init__(self, record):
        self.record = record
        self.calls = []

    async def resolve(self, identifier):
        self.calls.append(identifier)
        return {"status": "ok", "results": [copy.deepcopy(self.record)], "warnings": []}


async def test_string_identifier_uses_real_resolve_path_exact_identity_and_shared_provider_cache(crawler):
    provider = ExactProvider(provider_record())
    # Retain real ScholarlySearch/resolve_paper normalization, identity checks,
    # registry and cache; only the external provider is synthetic.
    crawler.scholarly.providers = {"crossref": provider}
    first = await crawler.resolve_paper("doi:10.1234/a")
    assert len(first["results"]) == 1
    for format in ("bibtex", "ris", "csl_json"):
        exported = await crawler.export_citations(["doi:10.1234/a"], format=format)
        assert exported["exported"] == 1
        assert exported["items"][0]["metadata_basis"] == "resolved_provider"
        assert exported["items"][0]["provenance"][0]["provider"] == "synthetic"
    assert provider.calls == ["doi:10.1234/a"]


async def test_single_provider_record_for_another_doi_is_filtered_before_export(crawler):
    provider = ExactProvider(provider_record("10.1234/b", title="Different work B"))
    crawler.scholarly.providers = {"crossref": provider}
    result = await crawler.export_citations(["doi:10.1234/a"])
    assert provider.calls == ["doi:10.1234/a"]
    assert result["exported"] == 0 and "Different work B" not in result["content"]


@pytest.mark.parametrize("count", [0, 2])
async def test_zero_or_two_resolved_records_are_never_mixed_into_one_citation(crawler, monkeypatch, count):
    calls = []

    async def resolved(item):
        calls.append(item)
        return {"results": [provider_record("10.1234/" + str(i), title="Unselected claim " + str(i))
                            for i in range(count)]}

    monkeypatch.setattr(crawler, "resolve_paper", resolved)
    result = await crawler.export_citations(["doi:10.1234/a"])
    assert calls == ["doi:10.1234/a"]
    assert result["exported"] == 0 and "Unselected claim" not in result["content"]
    assert result["items"][0]["status"] == ("ambiguous" if count == 2 else "empty")


async def test_provider_empty_can_fall_back_to_page_without_promoting_it(crawler, monkeypatch):
    stored = page()
    crawler.archive.save(stored)

    async def empty(_item):
        return {"results": []}

    monkeypatch.setattr(crawler, "resolve_paper", empty)
    result = await crawler.export_citations([stored["url"]])
    assert result["exported"] == 1
    assert result["items"][0]["metadata_basis"] == "page_extracted_unverified"


async def test_resolved_metadata_precedes_archive_only_for_same_stable_work(crawler, monkeypatch):
    claim = provider_record(title="Archived claim")
    stored = page(doi=claim["doi"], bibliographic_source=claim)
    crawler.archive.save(stored)

    async def resolved(_item):
        return {"results": [provider_record(title="Current provider", authors=["Explicit Full Name"], published_at="2024")]}

    monkeypatch.setattr(crawler, "resolve_paper", resolved)
    result = await crawler.export_citations([stored["url"]], format="csl_json")
    record = json.loads(result["content"])[0]
    assert record["title"] == "Current provider"
    assert record["author"] == [{"literal": "Explicit Full Name"}]
    assert record["issued"]["date-parts"] == [[2024]]


async def test_original_doi_b_and_rejected_old_claim_a_stay_ambiguous_and_unchanged(crawler, monkeypatch):
    original = page(doi="10.1234/b", identifiers={"doi": "10.1234/b"},
                    bibliographic_source=provider_record("10.1234/a", title="Rejected A"),
                    bibliographic_link={"status": "conflicting_session_metadata"},
                    bibliographic_conflicts=[{"field": "bibliographic_source", "document": "A", "provider": "B"}])
    crawler.archive.save(original)
    before = crawler.archive.get(original["url"], 10**12)

    async def forbidden(_item):
        pytest.fail("Intrinsic/rejected-claim ambiguity must be excluded before resolver promotion.")

    monkeypatch.setattr(crawler, "resolve_paper", forbidden)
    result = await crawler.export_citations([original["url"]])
    assert result["exported"] == 0
    assert result["items"][0]["status"] == "ambiguous"
    assert result["items"][0]["conflicts"] == original["bibliographic_conflicts"]
    assert crawler.archive.get(original["url"], 10**12) == before


@pytest.mark.parametrize("status", ["identity_conflict", "ambiguous_url"])
async def test_stored_identity_status_excludes_export_without_resolution(crawler, status):
    stored = page(bibliographic_link={"status": status})
    crawler.archive.save(stored)
    result = await crawler.export_citations([stored["url"]], resolve=False)
    assert result["exported"] == 0 and result["items"][0]["status"] == "ambiguous"


async def test_fifty_string_items_are_accepted_offline(crawler):
    stored = page()
    crawler.archive.save(stored)
    result = await crawler.export_citations([stored["url"]] * 50, resolve=False)
    assert result["exported"] == 50 and len(result["items"]) == 50


@pytest.mark.parametrize("items", [[], ["x"] * 51, "doi:10.1234/a", ("doi:10.1234/a",),
                                    [None], [{"doi": "10.1234/a"}], [" "], ["x" * 4097]])
async def test_invalid_item_inputs_are_rejected_before_acquisition(crawler, items):
    with pytest.raises(ValueError):
        await crawler.export_citations(items)


@pytest.mark.parametrize("options", [{"format": "csv"}, {"resolve": "false"}])
async def test_invalid_export_options_do_not_resolve(crawler, options):
    with pytest.raises(ValueError):
        await crawler.export_citations(["doi:10.1234/a"], **options)


class GraphFetcher:
    """Only the fixed OpenAlex API is simulated; public fetch is forbidden."""

    def __init__(self):
        self.calls = []

    async def fetch_api(self, url, *, authorization=None):
        parts = urlsplit(url)
        assert parts.scheme == "https" and parts.hostname == "api.openalex.org"
        assert parts.path == "/works" or parts.path == "/works/W1"
        assert authorization == "Bearer synthetic-openalex-service-key"
        self.calls.append(url)
        params = parse_qs(parts.query)
        if parts.path == "/works/W1":
            body = {"id": "https://openalex.org/W1", "title": "Seed", "cited_by_count": 15,
                    "referenced_works_count": 7, "referenced_works": ["https://openalex.org/W2"]}
        elif "cites:W1" in params["filter"][0]:
            assert params["cursor"] == ["*"]
            body = {"meta": {"count": 15, "next_cursor": None}, "results": []}
        else:
            assert "openalex:W2" in params["filter"][0]
            body = {"results": [{"id": "https://openalex.org/W2", "title": "Reference", "publication_year": 2024}]}
        return FetchResult(url, json.dumps(body).encode(), "application/json", 200)

    async def fetch(self, *_args, **_kwargs):
        pytest.fail("Citation exploration must not request a publisher or public document.")

    async def aclose(self):
        pass


async def test_service_graph_uses_actual_client_shared_key_fixed_endpoint_and_argument_bounds(tmp_path):
    fetcher = GraphFetcher()
    service = CrawlerService(Settings(db_path=tmp_path / "graph.sqlite", document_root=tmp_path / "unused",
                                      openalex_api_key="synthetic-openalex-service-key"),
                             allow_local_files=False, fetcher=fetcher)
    try:
        result = await service.explore_citations("openalex:W1", direction="both", limit=3, year_from=2020, year_to=2025)
        assert result["status"] == "ok"
        assert result["references"]["reported_count"] == 7 and result["references"]["returned"] == 1
        assert result["cited_by"]["reported_count"] == 15 and result["cited_by"]["returned"] == 0
        assert len(fetcher.calls) == 3
        assert "synthetic-openalex-service-key" not in json.dumps(result)
        assert all("from_publication_date:2020-01-01" in parse_qs(urlsplit(url).query)["filter"][0]
                   for url in fetcher.calls[1:])
        before = len(fetcher.calls)
        with pytest.raises(ValueError):
            await service.explore_citations("openalex:W1", limit=51)
        assert len(fetcher.calls) == before
    finally:
        await service.aclose()
