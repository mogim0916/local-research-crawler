from __future__ import annotations

import copy
import json
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from local_crawler.network import CrawlerNetworkError
from local_crawler.providers.openalex import OpenAlexProvider, _reconstruct_abstract


@pytest.mark.asyncio
async def test_declared_work_type_is_selected_and_preserved():
    fetcher = FakeFetcher({"results": [work(type="supplementary-materials")]})
    response = await OpenAlexProvider(fetcher).search("supplement", limit=1)
    assert response["results"][0]["work_type"] == "supplementary-materials"
    query = parse_qs(urlsplit(fetcher.calls[0][1]).query)
    assert "type" in query["select"][0].split(",")


@pytest.mark.asyncio
async def test_openalex_retraction_boolean_keeps_false_distinct_from_unknown():
    fetcher = FakeFetcher({"results": [
        work("W101", is_retracted=True), work("W102", is_retracted=False),
        work("W103", is_retracted="false"), work("W104"),
    ]})
    await_result = await OpenAlexProvider(fetcher).search("study", limit=4)
    flagged, unflagged, malformed, missing = await_result["results"]
    assert "is_retracted" in parse_qs(urlsplit(fetcher.calls[0][1]).query)["select"][0].split(",")
    for record, value in [(flagged, True), (unflagged, False)]:
        claim, = record["publication_status_claims"]
        assert claim["is_retracted"] is value and claim["value"] is value
        assert claim["record_id"] == record["provenance"][0]["record_id"]
        assert claim["retrieved_at"] == record["provenance"][0]["retrieved_at"]
    assert all("publication_status_claims" not in record for record in (malformed, missing))


def work(identifier="W1234567890", **changes):
    item = {
        "id": f"https://openalex.org/{identifier}",
        "doi": "https://doi.org/10.1234/Study.1",
        "title": "A careful scholarly study",
        "type": "article",
        "authorships": [
            {"author": {"display_name": "Ada Researcher"}},
            {"author": {"display_name": "김연구"}},
        ],
        "publication_date": "2024-03-17",
        "publication_year": 2024,
        "abstract_inverted_index": {"A": [0], "useful": [1], "study.": [2]},
        "ids": {
            "openalex": f"https://openalex.org/{identifier}",
            "doi": "https://doi.org/10.1234/Study.1",
            "pmid": "https://pubmed.ncbi.nlm.nih.gov/123",
        },
        "primary_location": {
            "landing_page_url": "https://publisher.example/study",
            "pdf_url": "https://publisher.example/study.pdf",
            "is_oa": False,
            "license": "publisher-specific",
        },
        "best_oa_location": {
            "landing_page_url": "https://repository.example/record",
            "pdf_url": "https://repository.example/study.pdf",
            "is_oa": True,
            "license": None,
        },
        "locations": [],
        "open_access": {
            "is_oa": True,
            "oa_status": "green",
            "oa_url": "https://repository.example/study.pdf",
        },
    }
    item.update(changes)
    return item


class FakeFetcher:
    def __init__(self, payload=None, *, raw=None, error=None):
        self.payload = payload
        self.raw = raw
        self.error = error
        self.calls = []

    def _response(self):
        if self.error:
            raise self.error
        return SimpleNamespace(
            content=self.raw if self.raw is not None else json.dumps(self.payload).encode()
        )

    async def fetch(self, url, **kwargs):
        self.calls.append(("fetch", url, kwargs))
        return self._response()

    async def fetch_api(self, url, **kwargs):
        self.calls.append(("fetch_api", url, kwargs))
        return self._response()


@pytest.mark.asyncio
async def test_anonymous_first_page_search_is_allowed_and_normalizes_metadata():
    fetcher = FakeFetcher({"results": [work()]})
    result = await OpenAlexProvider(fetcher).search("quantum & filter=malicious", limit=3)
    assert result["status"] == "ok"
    assert result["auth_mode"] == "anonymous"
    assert result["source_engine"] == "openalex"
    method, url, kwargs = fetcher.calls[0]
    assert method == "fetch_api"
    assert urlsplit(url).netloc == "api.openalex.org"
    assert urlsplit(url).path == "/works"
    params = parse_qs(urlsplit(url).query)
    assert params["search"] == ["quantum & filter=malicious"]
    assert params["per_page"] == ["3"]
    assert "filter" not in params and "cursor" not in params and "api_key" not in params
    assert kwargs == {"authorization": None}
    record = result["results"][0]
    assert record["id"] == "openalex:W1234567890"
    assert record["doi"] == "10.1234/study.1"
    assert record["authors"] == ["Ada Researcher", "김연구"]
    assert record["abstract"] == "A useful study."
    assert record["published_at"] == "2024-03-17"
    assert record["year"] == 2024
    assert record["landing_url"] == "https://publisher.example/study"
    assert record["provenance"][0]["record_id"] == "https://openalex.org/W1234567890"


@pytest.mark.asyncio
async def test_key_is_only_sent_to_api_transport_and_never_in_returned_metadata():
    key = "dummy-openalex-key-for-offline-testing"
    fetcher = FakeFetcher({"results": [work()]})
    result = await OpenAlexProvider(fetcher, key).search("science")
    method, url, kwargs = fetcher.calls[0]
    assert method == "fetch_api"
    assert kwargs == {"authorization": f"Bearer {key}"}
    assert key not in url and "api_key" not in url
    assert key not in json.dumps(result)
    assert result["auth_mode"] == "api_key"


@pytest.mark.asyncio
async def test_link_and_license_presence_do_not_imply_open_access():
    item = work()
    item["locations"] = [copy.deepcopy(item["best_oa_location"])]
    result = await OpenAlexProvider(FakeFetcher({"results": [item]})).search("science")
    links = {link["url"]: link for link in result["results"][0]["fulltext_urls"]}
    assert links["https://publisher.example/study.pdf"]["access"] == "unknown"
    assert links["https://publisher.example/study.pdf"]["license"] == "publisher-specific"
    assert "https://publisher.example/study" not in links
    assert links["https://repository.example/study.pdf"]["access"] == "open"
    assert "license" not in links["https://repository.example/study.pdf"]
    assert (
        len(
            [
                link
                for link in result["results"][0]["fulltext_urls"]
                if link["url"] == "https://repository.example/study.pdf"
            ]
        )
        == 1
    )


@pytest.mark.asyncio
async def test_date_and_oa_filters_are_sent_and_enforced_against_upstream_records():
    records = [
        work(),
        work("W2", publication_year=2019, publication_date="2019-01-01"),
        work("W3", publication_year=None, publication_date=None),
        work("W4", open_access={"is_oa": False}),
        work("W5", open_access={"is_oa": "true"}),
    ]
    fetcher = FakeFetcher({"results": records})
    result = await OpenAlexProvider(fetcher).search(
        "science", limit=5, year_from=2020, year_to=2024, open_access_only=True
    )
    params = parse_qs(urlsplit(fetcher.calls[0][1]).query)
    assert params["filter"] == [
        "from_publication_date:2020-01-01,to_publication_date:2024-12-31,is_oa:true"
    ]
    assert len(result["results"]) == 1
    assert result["results"][0]["open_access"] is True
    assert "4" in result["warnings"][0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "identifier",
    ["W1234567890", "w1234567890", "openalex:W1234567890", "https://openalex.org/W1234567890"],
)
async def test_resolve_openalex_identifier_forms(identifier):
    fetcher = FakeFetcher(work())
    result = await OpenAlexProvider(fetcher).resolve(identifier)
    assert result["results"][0]["id"] == "openalex:W1234567890"
    assert urlsplit(fetcher.calls[0][1]).path == "/works/W1234567890"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "identifier",
    [
        "10.1234/Study.1",
        "doi:10.1234/Study.1",
        "https://doi.org/10.1234/Study.1",
        "http://dx.doi.org/10.1234/Study.1",
    ],
)
async def test_resolve_doi_forms(identifier):
    fetcher = FakeFetcher(work())
    result = await OpenAlexProvider(fetcher).resolve(identifier)
    assert result["status"] == "ok"
    assert unquote(urlsplit(fetcher.calls[0][1]).path) == "/works/doi:10.1234/study.1"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "identifier",
    [
        "https://evil.example/W123",
        "https://user:password@openalex.org/W123",
        "https://openalex.org/W123?api_key=leak",
        "https://doi.org/10.1234/a?api_key=leak",
        "10.1234/../../secrets",
        "file:///secret",
        "10.12/not-a-valid-prefix",
        "W123/../secrets",
    ],
)
async def test_resolve_rejects_unsafe_or_unsupported_identifiers_without_network(identifier):
    fetcher = FakeFetcher(work())
    with pytest.raises(ValueError):
        await OpenAlexProvider(fetcher).resolve(identifier)
    assert fetcher.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kwargs",
    [
        {"query": ""},
        {"query": "a" * 501},
        {"query": "a\nb"},
        {"query": "x", "limit": True},
        {"query": "x", "limit": 51},
        {"query": "x", "year_from": True},
        {"query": "x", "year_to": 10000},
        {"query": "x", "year_from": 2025, "year_to": 2024},
        {"query": "x", "open_access_only": "yes"},
    ],
)
async def test_invalid_search_arguments_do_not_make_requests(kwargs):
    fetcher = FakeFetcher({"results": []})
    with pytest.raises(ValueError):
        await OpenAlexProvider(fetcher).search(**kwargs)
    assert fetcher.calls == []


def test_invalid_key_is_rejected_without_echoing_key():
    key = "sensitive\nheader"
    with pytest.raises(ValueError) as error:
        OpenAlexProvider(FakeFetcher(), key)
    assert key not in str(error.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [None, [], {"results": None}, {"results": "wrong"}])
async def test_invalid_top_level_payload_is_explicit_error(payload):
    result = await OpenAlexProvider(FakeFetcher(payload)).search("science")
    assert result["status"] == "error"
    assert result["results"] == []
    assert result["warnings"]


@pytest.mark.asyncio
async def test_invalid_json_error_is_sanitized():
    result = await OpenAlexProvider(FakeFetcher(raw=b"not-json-sensitive-data")).search("science")
    assert result["status"] == "error"
    assert "sensitive" not in json.dumps(result)


@pytest.mark.asyncio
async def test_rejected_key_never_falls_back_to_anonymous_and_error_cannot_echo_key():
    key = "dummy-sensitive-key"
    error = CrawlerNetworkError(f"upstream body echoes {key}", status_code=403)
    fetcher = FakeFetcher(error=error)
    result = await OpenAlexProvider(fetcher, key).search("science")
    assert len(fetcher.calls) == 1
    assert fetcher.calls[0][0] == "fetch_api"
    assert result["status"] == "error"
    assert "HTTP 403" in result["warnings"][0]
    assert key not in json.dumps(result)


@pytest.mark.asyncio
async def test_not_found_resolve_reports_empty_result():
    fetcher = FakeFetcher(error=CrawlerNetworkError("not found", status_code=404))
    result = await OpenAlexProvider(fetcher).resolve("W123")
    assert result["status"] == "ok"
    assert result["results"] == []
    assert "No matching" in result["warnings"][0]


def test_abstract_preserves_zero_and_handles_sparse_and_invalid_offsets():
    text, incomplete = _reconstruct_abstract(
        {"First": [0], "last": [2], "bad": [True, -1, 10**100, "1"], "conflict": [0]}
    )
    assert text == "First last"
    assert incomplete is True
    assert _reconstruct_abstract({"One": [0], "two": [1, 2]}) == ("One two two", False)


def test_abstract_resource_limits_bound_allocation_and_work():
    text, incomplete = _reconstruct_abstract({"x" * 2000: list(range(20001))})
    assert len(text) <= 100000
    assert incomplete is True
    text, incomplete = _reconstruct_abstract({"word": [0] * 40001, "unvisited": [1]})
    assert text == "word"
    assert incomplete is True


@pytest.mark.asyncio
async def test_malformed_nested_fields_are_omitted_without_losing_valid_work():
    item = work(
        authorships=[None, {}, {"author": "bad"}],
        publication_date="2024-99-99",
        publication_year=True,
        abstract_inverted_index={"A": "not-list"},
        primary_location={"landing_page_url": "javascript:alert(1)", "pdf_url": "file:///secret"},
        best_oa_location=None,
        locations=[None, "bad"],
        open_access=None,
        ids="bad",
    )
    result = await OpenAlexProvider(FakeFetcher({"results": [None, {}, item]})).search(
        "science", limit=3
    )
    assert len(result["results"]) == 1
    record = result["results"][0]
    assert record["authors"] == []
    assert record["year"] is None and record["published_at"] is None
    assert record["open_access"] is None
    assert record["fulltext_urls"] == []
    assert record["landing_url"] == "https://doi.org/10.1234/study.1"
    assert result["warnings"]


@pytest.mark.asyncio
async def test_doi_unicode_case_and_reserved_suffix_characters_are_preserved():
    doi = '10.1234/Study.İΣß?(SICI)<2:3>"#part'
    fetcher = FakeFetcher(
        work(doi=doi, primary_location=None, best_oa_location=None, open_access=None)
    )
    result = await OpenAlexProvider(fetcher).resolve(doi)
    expected = '10.1234/study.İΣß?(sici)<2:3>"#part'
    assert result["results"][0]["doi"] == expected
    assert unquote(urlsplit(fetcher.calls[0][1]).path) == "/works/doi:" + expected
    assert urlsplit(result["results"][0]["landing_url"]).query == ""
    assert urlsplit(result["results"][0]["landing_url"]).fragment == ""


@pytest.mark.asyncio
async def test_author_truncation_is_explicit():
    many_authors = [{"author": {"display_name": f"Researcher {i}"}} for i in range(501)]
    fetcher = FakeFetcher({"results": [work(authorships=many_authors)]})
    result = await OpenAlexProvider(fetcher).search("science")
    assert len(result["results"][0]["authors"]) == 500
    assert result["results"][0]["authors_truncated"] is True
    fetcher = FakeFetcher({"results": [work(is_authors_truncated=True)]})
    result = await OpenAlexProvider(fetcher).search("science")
    assert result["results"][0]["authors_truncated"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "identifier",
    [
        "https://doi.org:443/10.1234/a",
        "https://doi.org/10.1234/bad%ZZ",
        "https://openalex.org:443/W123",
        "https://doi.org:bad/10.1234/a",
    ],
)
async def test_identifier_url_ports_and_malformed_escapes_are_rejected(identifier):
    fetcher = FakeFetcher(work())
    with pytest.raises(ValueError):
        await OpenAlexProvider(fetcher).resolve(identifier)
    assert fetcher.calls == []


@pytest.mark.asyncio
async def test_resolve_rejects_unmatched_openalex_work_id():
    result = await OpenAlexProvider(FakeFetcher(work("W999"))).resolve("W123")
    assert result["status"] == "error"
    assert result["results"] == []
    assert "different work ID" in result["warnings"][0]


@pytest.mark.asyncio
async def test_exact_doi_lookup_records_alias_without_overwriting_primary_doi():
    result = await OpenAlexProvider(
        FakeFetcher(work(locations=[{"doi": "10.1234/Extra"}]))
    ).resolve("doi:10.5678/Preprint")
    record = result["results"][0]
    assert record["doi"] == "10.1234/study.1"
    assert record["identifier_aliases"]["doi"] == [
        "10.5678/preprint",
        "10.1234/study.1",
        "10.1234/extra",
    ]
    assert record["provenance"][0]["resolved_identifier"] == "doi:10.5678/preprint"


@pytest.mark.asyncio
async def test_search_collection_404_is_a_provider_error():
    result = await OpenAlexProvider(
        FakeFetcher(error=CrawlerNetworkError("404", status_code=404))
    ).search("science")
    assert result["status"] == "error"
    assert "HTTP 404" in result["warnings"][0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "pmid,pmcid",
    [
        ("123", "PMC456"),
        ("https://pubmed.ncbi.nlm.nih.gov/123/", "https://pmc.ncbi.nlm.nih.gov/articles/PMC456/"),
        (
            "http://www.ncbi.nlm.nih.gov/pubmed/123",
            "http://www.ncbi.nlm.nih.gov/pmc/articles/PMC456/",
        ),
    ],
)
async def test_biomedical_identifiers_are_canonicalized_for_cross_provider_dedup(pmid, pmcid):
    result = await OpenAlexProvider(
        FakeFetcher({"results": [work(ids={"pmid": pmid, "pmcid": pmcid})]})
    ).search("science")
    assert result["results"][0]["identifiers"]["pmid"] == "123"
    assert result["results"][0]["identifiers"]["pmcid"] == "PMC456"


@pytest.mark.asyncio
async def test_untrusted_biomedical_identifier_urls_are_omitted():
    result = await OpenAlexProvider(
        FakeFetcher(
            {
                "results": [
                    work(
                        ids={
                            "pmid": "https://evil.example/123",
                            "pmcid": "https://user:password@pmc.ncbi.nlm.nih.gov/articles/PMC456",
                        }
                    )
                ]
            }
        )
    ).search("science")
    assert "pmid" not in result["results"][0]["identifiers"]
    assert "pmcid" not in result["results"][0]["identifiers"]
