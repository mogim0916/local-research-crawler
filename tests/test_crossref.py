from __future__ import annotations

import json
from contextlib import asynccontextmanager
from copy import deepcopy
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from local_crawler.network import CrawlerNetworkError
from local_crawler.providers.crossref import CrossrefProvider, canonical_doi


class Fetcher:
    def __init__(self, message=None, *, content=None, error=None):
        self.message = message
        self.content = content
        self.error = error
        self.calls = []

    async def fetch(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if self.error:
            raise self.error
        content = (
            self.content
            if self.content is not None
            else json.dumps({"status": "ok", "message": self.message}).encode()
        )
        return SimpleNamespace(content=content)


@pytest.fixture(autouse=True)
def no_wait(monkeypatch):
    class Gate:
        @asynccontextmanager
        async def turn(self):
            yield

    monkeypatch.setattr("local_crawler.providers.crossref._API_GATE", Gate())


@pytest.fixture
def work():
    return {
        "DOI": "10.1234/Example",
        "title": ["<i>Research</i> &amp; evidence"],
        "author": [{"given": "Ada", "family": "Example"}, {"name": "Research group"}],
        "abstract": "<jats:p>Careful <jats:bold>measurements</jats:bold> &amp; observations.</jats:p><script>never expose script</script>",
        "published": {"date-parts": [[2024, 2, 29]]},
        "URL": "https://doi.org/10.1234/Example",
        "link": [
            {
                "URL": "https://publisher.example/full.pdf",
                "content-type": "application/pdf",
                "content-version": "vor",
                "intended-application": "text-mining",
            }
        ],
    }


@pytest.mark.asyncio
async def test_search_fixed_endpoint_and_normalized_metadata(work):
    work["type"] = "journal-article"
    fetcher = Fetcher({"items": [work]})
    response = await CrossrefProvider(fetcher).search(
        "research evidence", limit=4, year_from=2020, year_to=2025
    )
    assert response["status"] == "ok"
    assert response["results"][0]["work_type"] == "journal-article"
    assert response["auth_mode"] == "anonymous"
    url, kwargs = fetcher.calls[0]
    assert urlsplit(url).netloc == "api.crossref.org"
    assert urlsplit(url).path == "/works"
    query = parse_qs(urlsplit(url).query)
    fields = query.pop("select")[0].split(",")
    assert {"DOI", "title", "container-title", "is-referenced-by-count", "abstract"} <= set(fields)
    assert "reference" not in fields
    assert query == {
        "query": ["research evidence"],
        "rows": ["4"],
        "filter": ["from-pub-date:2020-01-01,until-pub-date:2025-12-31"],
    }
    assert kwargs == {"respect_robots": False, "scope_prefix": "https://api.crossref.org/works"}
    record = response["results"][0]
    assert record["doi"] == "10.1234/example"
    assert record["authors"] == ["Ada Example", "Research group"]
    assert record["abstract"] == "Careful measurements & observations."
    assert record["title"] == "Research & evidence"
    assert record["published_at"] == "2024-02-29"
    assert record["fulltext_urls"][0]["access"] == "unknown"
    assert record["open_access"] is None
    assert record["provenance"]["publication_date_field"] == "published"


@pytest.mark.asyncio
async def test_oa_filter_requires_active_compatible_license_not_pdf_link(work):
    licensed = deepcopy(work)
    licensed["license"] = [
        {
            "URL": "https://creativecommons.org/licenses/by/4.0/",
            "content-version": "vor",
            "start": {"date-time": "2024-01-01T00:00:00Z"},
        }
    ]
    future = deepcopy(licensed)
    future["license"][0]["start"]["date-time"] = "2999-01-01T00:00:00Z"
    unknown_license = deepcopy(licensed)
    unknown_license["license"][0]["URL"] = "https://publisher.example/tdm-policy"
    tdm = deepcopy(licensed)
    tdm["license"][0]["content-version"] = "tdm"
    fetcher = Fetcher({"items": [work, future, unknown_license, tdm, licensed]})
    response = await CrossrefProvider(fetcher).search("research", limit=2, open_access_only=True)
    assert len(response["results"]) == 1
    location = response["results"][0]["fulltext_urls"][0]
    assert location["access"] == "open"
    assert location["license"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "has-license:true" in parse_qs(urlsplit(fetcher.calls[0][0]).query)["filter"][0]
    assert response["warnings"]


@pytest.mark.asyncio
async def test_doi_relations_are_evidence_and_preserve_version_identifiers(work):
    work["relation"] = {
        "is-version-of": [
            {"id-type": "doi", "id": "10.1234/Older_V1", "asserted-by": "subject"},
            {"id-type": "url", "id": "https://example.org/work", "asserted-by": "subject"},
            {"id-type": "doi", "id": "10.1234/Example", "asserted-by": "subject"},
        ],
        "has-version": [
            {"id-type": "doi", "id": "10.1234/Newer_V3", "asserted-by": "object"},
        ],
        "is-supplement-to": [
            {"id-type": "doi", "id": "10.1234/Supplement", "asserted-by": "subject"},
        ],
    }
    response = await CrossrefProvider(Fetcher({"items": [work]})).search("research")
    record = response["results"][0]
    assert record["identifiers"] == {"doi": "10.1234/example"}
    assert [(r["type"], r["target_doi"], r["asserted_by"]) for r in record["work_relationships"]] == [
        ("is-version-of", "10.1234/older_v1", "subject"),
        ("has-version", "10.1234/newer_v3", "object"),
    ]


@pytest.mark.asyncio
async def test_update_to_points_from_notice_to_affected_work_without_self_retraction(work):
    work["update-to"] = [
        {"DOI": "10.1234/Original", "type": "retraction", "source": "publisher",
         "label": "Retraction", "updated": {"date-parts": [[2023, 4, 22]]}},
        {"DOI": "10.1234/Example", "type": "retraction", "source": "retraction-watch",
         "record-id": 44124, "updated": {"date-parts": [[2023, 4, 22]]}},
        {"DOI": "10.1234/Corrigible", "type": "correction", "source": "publisher"},
    ]
    result = await CrossrefProvider(Fetcher({"items": [work]})).search("notice")
    record, = result["results"]
    notice, correction = record["publication_update_relations"]
    assert notice["field"] == "update-to" and notice["relationship"] == "updates"
    assert notice["source_identifiers"] == record["identifiers"] == {"doi": "10.1234/example"}
    assert notice["target_identifiers"] == {"doi": "10.1234/original"} and notice["type"] == "retraction"
    assert notice["asserted_by"] == "publisher" and notice["update_published_at"] == "2023-04-22"
    assert correction["type"] == "correction" and correction["target_identifiers"] == {"doi": "10.1234/corrigible"}
    unresolved, = record["publication_status_claims"]
    assert unresolved["reported_doi"] == record["doi"] == "10.1234/example"
    assert unresolved["assertion_status"] == "unresolved_self_reference"
    assert unresolved["asserted_by"] == "retraction-watch" and unresolved["type"] == "retraction"
    assert unresolved["assertion_record_id"] == 44124 and unresolved["update_published_at"] == "2023-04-22"
    assert all(key not in unresolved for key in ("is_retracted", "publication_role", "relationship"))
    assert "work_relationships" not in record


@pytest.mark.asyncio
async def test_license_version_does_not_grant_unrelated_link_access(work):
    work["license"] = [
        {"URL": "https://creativecommons.org/licenses/by/4.0/", "content-version": "am"}
    ]
    response = await CrossrefProvider(Fetcher({"items": [work]})).search("research")
    record = response["results"][0]
    assert record["open_access"] is True
    assert record["fulltext_urls"][0]["content_version"] == "vor"
    assert record["fulltext_urls"][0]["access"] == "unknown"
    assert "license" not in record["fulltext_urls"][0]


@pytest.mark.asyncio
async def test_partial_publication_date_is_not_invented_and_unknown_year_excluded(work):
    year_only = deepcopy(work)
    year_only["published"] = {"date-parts": [[2023]]}
    unknown = deepcopy(work)
    unknown["published"] = {"date-parts": [[2023, 2, 31]]}
    response = await CrossrefProvider(Fetcher({"items": [year_only, unknown]})).search(
        "research", year_from=2022
    )
    assert len(response["results"]) == 1
    assert response["results"][0]["published_at"] == "2023"


@pytest.mark.parametrize(
    "raw",
    [
        "10.1234/AbC)",
        "doi:10.1234/AbC)",
        "https://doi.org/10.1234%2FAbC)",
        "https://dx.doi.org/10.1234/AbC)",
    ],
)
def test_doi_forms_keep_significant_punctuation(raw):
    assert canonical_doi(raw) == "10.1234/abc)"


def test_doi_unicode_remains_distinct():
    assert canonical_doi("10.1234/Ä") != canonical_doi("10.1234/ä")
    assert canonical_doi("10.1234/a/").endswith("a/")
    with pytest.raises(ValueError):
        canonical_doi("10.1234/has\u00a0space")


@pytest.mark.asyncio
async def test_resolve_encodes_identifier_and_confirms_returned_doi(work):
    fetcher = Fetcher(work)
    response = await CrossrefProvider(fetcher).resolve("doi:10.1234/EXAMPLE")
    assert response["results"][0]["doi"] == "10.1234/example"
    assert urlsplit(fetcher.calls[0][0]).path == "/works/10.1234%2Fexample"
    other = deepcopy(work)
    other["DOI"] = "10.9999/different"
    assert (await CrossrefProvider(Fetcher(other)).resolve("10.1234/example"))["status"] == "error"


@pytest.mark.asyncio
async def test_invalid_identifiers_never_fetch():
    fetcher = Fetcher({})
    provider = CrossrefProvider(fetcher)
    for raw in [
        "https://evil.example/10.1234/x",
        "https://doi.org.evil/10.1234/x",
        "https://user@doi.org/10.1234/x",
        "https://doi.org/10.1234/%zz",
        "https://doi.org/10.1234/x?api_key=secret",
        "not-a-doi",
        "10.1234/has space",
    ]:
        with pytest.raises(ValueError):
            await provider.resolve(raw)
    assert fetcher.calls == []


@pytest.mark.asyncio
async def test_failure_redacts_urls_and_configured_contact_email():
    contact = "person@example.test"
    fetcher = Fetcher(
        error=CrawlerNetworkError(f"sensitive URL contains {contact}", status_code=429)
    )
    response = await CrossrefProvider(fetcher, contact_email=contact).search("research")
    assert response["status"] == "error"
    assert response["error_code"] == "http_429"
    assert contact not in json.dumps(response)
    assert parse_qs(urlsplit(fetcher.calls[0][0]).query)["mailto"] == [contact]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [b"not json", b"[]", b'{"status":"ok","message":[]}', b'{"status":"ok","message":{}}'],
)
async def test_malformed_response_reported(payload):
    result = await CrossrefProvider(Fetcher(content=payload)).search("research")
    assert result["status"] == "error"
    assert result["warnings"]


@pytest.mark.asyncio
async def test_malformed_records_skipped_without_discarding_good_record(work):
    result = await CrossrefProvider(Fetcher({"items": [None, {"DOI": "wrong"}, work]})).search(
        "research"
    )
    assert len(result["results"]) == 1
    assert "2 malformed" in result["warnings"][0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kwargs",
    [
        {"query": ""},
        {"query": "x", "limit": True},
        {"query": "x", "limit": 101},
        {"query": "x", "year_from": 2025, "year_to": 2020},
        {"query": "x", "year_from": True},
    ],
)
async def test_invalid_search_never_fetch(kwargs):
    fetcher = Fetcher({})
    with pytest.raises(ValueError):
        await CrossrefProvider(fetcher).search(**kwargs)
    assert fetcher.calls == []


@pytest.mark.asyncio
async def test_license_lookalike_future_or_unknown_date_never_grants_open_access(work):
    for url, start in [
        ("https://creativecommons.org.evil/licenses/by/4.0/", None),
        ("https://creativecommons.org:1234/licenses/by/4.0/", None),
        ("https://creativecommons.org/licenses/by/4.0/", {"date-parts": [[2024]]}),
        ("https://creativecommons.org/licenses/by/4.0/", {"date-time": "not-a-date"}),
    ]:
        work["license"] = [{"URL": url, "content-version": "vor"}]
        if start is not None:
            work["license"][0]["start"] = start
        result = await CrossrefProvider(Fetcher({"items": [work]})).search("research")
        assert result["results"][0]["open_access"] is None
        assert result["results"][0]["fulltext_urls"][0]["access"] == "unknown"


@pytest.mark.asyncio
async def test_abstract_external_entities_never_resolved(work):
    work["abstract"] = (
        '<!DOCTYPE abstract [<!ENTITY xxe SYSTEM "file:///secret">]><jats:p>Visible &xxe;</jats:p>'
    )
    result = await CrossrefProvider(Fetcher({"items": [work]})).search("research")
    abstract = result["results"][0]["abstract"]
    assert "file:///secret" not in abstract
    assert "Visible" in abstract


@pytest.mark.asyncio
async def test_process_gate_spaces_attempts_and_releases_on_failure(monkeypatch):
    from local_crawler.providers.crossref import _Gate

    clock = [100.0]
    waits = []

    async def sleep(seconds):
        waits.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr("local_crawler.providers.crossref.time.monotonic", lambda: clock[0])
    monkeypatch.setattr("local_crawler.providers.crossref.asyncio.sleep", sleep)
    gate = _Gate()
    with pytest.raises(RuntimeError):
        async with gate.turn():
            raise RuntimeError("failed request")
    assert not gate.lock.locked()
    async with gate.turn():
        assert clock[0] == 101.0
    assert waits == [0.0, 1.0]


@pytest.mark.asyncio
async def test_citation_count_and_venue_are_normalized_and_bad_values_ignored(work):
    work["is-referenced-by-count"] = 321
    work["container-title"] = ["Journal of <i>Careful</i> Studies", "Alt title"]
    other = deepcopy(work) | {"DOI": "10.1234/other", "is-referenced-by-count": True,
                              "container-title": [], "title": ["Second"]}
    response = await CrossrefProvider(Fetcher({"items": [work, other]})).search("x", limit=5)
    first, second = response["results"]
    assert first["cited_by"] == 321 and first["venue"] == "Journal of Careful Studies"
    assert "cited_by" not in second and "venue" not in second


@pytest.mark.asyncio
async def test_pool_sized_requests_and_open_access_row_cap(work):
    fetcher = Fetcher({"items": [work]})
    await CrossrefProvider(fetcher).search("x", limit=75)
    assert parse_qs(urlsplit(fetcher.calls[0][0]).query)["rows"] == ["75"]
    await CrossrefProvider(fetcher).search("x", limit=75, open_access_only=True)
    assert parse_qs(urlsplit(fetcher.calls[1][0]).query)["rows"] == ["100"]
    await CrossrefProvider(fetcher).search("x", limit=10, open_access_only=True)
    assert parse_qs(urlsplit(fetcher.calls[2][0]).query)["rows"] == ["30"]
    with pytest.raises(ValueError):
        await CrossrefProvider(fetcher).search("x", limit=101)
