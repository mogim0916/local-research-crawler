"""Round-one Astra boundary regressions with synthetic bodies and isolated DBs."""

import copy
import sqlite3
from io import BytesIO
from unittest.mock import AsyncMock

import pytest
from pypdf import PdfReader, PdfWriter

from local_crawler.config import Settings
from local_crawler.service import CrawlerService

from test_independent_preservation_identity import assert_fts
from test_read_paper_candidates import Fetcher, article_html, html, long_pdf, pdf
from test_usability_citation_lineage import stored_row


URL = "https://publisher.example/shared"
FINAL = "https://publisher.example/actual.pdf"


def paper(key="a", **changes):
    return {"id": "doi:10.1000/" + key, "title": "Work " + key, "authors": ["Author " + key],
            "year": 2020, "identifiers": {"doi": "10.1000/" + key}, "source_engine": "crossref",
            "sources": ["crossref"], "landing_url": URL, "open_access": False,
            "fulltext_urls": [{"url": URL, "format": "html", "access": "open"}], **changes}


def explicit_html():
    return article_html(title="Document A").replace(
        b"</head>", b'<meta name="citation_doi" content="10.1000/a">'
        b'<meta name="author" content="Document Author A"></head>')


@pytest.fixture
def crawler(tmp_path, monkeypatch):
    monkeypatch.setattr("local_crawler.service._fulltext_sources_module", lambda: None)
    instance = CrawlerService(Settings(db_path=tmp_path / "archive.db"), fetcher=Fetcher())
    instance.fetcher.responses[URL] = html(URL, article_html())
    return instance


async def later_service(crawler, boundary):
    if boundary == "new_service":
        await crawler.aclose()
        return CrawlerService(crawler.settings, fetcher=Fetcher())
    crawler._citation_registry = type(crawler._citation_registry)(
        (url, (0, entry[1])) for url, entry in crawler._citation_registry.items())
    return crawler


@pytest.mark.parametrize("boundary", ["new_service", "expired_registry"])
@pytest.mark.parametrize("ttl_hours", [0, 24])
@pytest.mark.parametrize("entry", ["doi", "selected_url"])
async def test_prior_source_cannot_bypass_identity_in_new_selection(crawler, boundary, ttl_hours, entry):
    crawler.fetcher.responses[URL] = html(URL, explicit_html())
    crawler._remember_bibliography([paper()])
    await crawler.scrape_url(URL)
    _, before_time = stored_row(crawler, URL)
    crawler = await later_service(crawler, boundary)
    crawler.fetcher.responses[URL] = html(URL, explicit_html())
    selected = paper("b")
    crawler.scholarly.resolve = AsyncMock(return_value={"results": [selected]})
    if entry == "selected_url":
        crawler._remember_bibliography([selected])
    result = await crawler.read_paper("doi:10.1000/b" if entry == "doi" else URL, ttl_hours=ttl_hours)
    assert result["status"] == "unavailable"
    assert result["paper"] is result["document"] is None
    assert result["attempts"][0]["reason"] == "bibliographic_identity_conflict"
    saved, saved_time = stored_row(crawler, URL)
    assert saved["title"] == "Document A" and saved["authors"] == ["Document Author A"]
    assert saved["identifiers"]["doi"] == "10.1000/a"
    if ttl_hours:
        assert saved["bibliographic_source"]["identifiers"]["doi"] == "10.1000/a"
        assert any(row.get("provider", {}).get("identifiers", {}).get("doi") == "10.1000/b"
                   for row in saved["bibliographic_conflicts"] if row["field"] == "bibliographic_source")
        assert saved_time == before_time
    assert_fts(crawler, saved)
    await crawler.aclose()


@pytest.mark.parametrize("boundary", ["new_service", "expired_registry"])
async def test_same_doi_provider_metadata_difference_is_not_wrong_work(crawler, boundary):
    crawler.fetcher.responses[URL] = html(URL, explicit_html())
    crawler._remember_bibliography([paper()])
    await crawler.scrape_url(URL)
    crawler = await later_service(crawler, boundary)
    selected = paper("A", authors=["A. Author"], year=2021)
    crawler.scholarly.resolve = AsyncMock(return_value={"results": [selected]})
    result = await crawler.read_paper("doi:10.1000/a")
    assert result["status"] == "read"
    assert result["document"]["bibliographic_link"]["status"] == "conflicting_session_metadata"
    assert result["document"]["authors"] == ["Document Author A"]
    assert result["document"]["bibliographic_source"]["authors"] == ["Author a"]
    assert result["document"]["bibliographic_conflicts"][-1]["provider"]["authors"] == ["A. Author"]
    await crawler.aclose()


@pytest.mark.parametrize("read_entry", ["scrape", "url", "doi"])
@pytest.mark.parametrize("ttl_hours", [0, 24])
async def test_late_requested_ambiguity_withdraws_injected_fields(crawler, read_entry, ttl_hours):
    crawler._remember_bibliography([paper()])
    first = await crawler.scrape_url(URL)
    assert first["authors"] == ["Author a"]
    _, timestamp = stored_row(crawler, URL)
    crawler._remember_bibliography([paper("b")])
    if read_entry == "scrape":
        document = await crawler.scrape_url(URL, ttl_hours=ttl_hours)
    else:
        crawler.scholarly.resolve = AsyncMock(return_value={"results": [paper("b")]})
        result = await crawler.read_paper("doi:10.1000/b" if read_entry == "doi" else URL, ttl_hours=ttl_hours)
        if read_entry == "doi":
            assert result["status"] == "unavailable"
            assert result["document"] is None
            document = stored_row(crawler, URL)[0]
        else:
            assert result["status"] == "read" and result["paper"] is None
            document = result["document"]
    assert document["bibliographic_link"]["status"] == "ambiguous_url"
    assert document["authors"] == [] and "year" not in document and not document.get("identifiers")
    if ttl_hours:
        assert document["bibliographic_source"]["identifiers"]["doi"] == "10.1000/a"
        assert stored_row(crawler, URL)[1] == timestamp
    assert_fts(crawler, stored_row(crawler, URL)[0])


@pytest.mark.parametrize("scope", ["requested", "final"])
async def test_ambiguity_never_withdraws_document_explicit_fields(crawler, scope):
    final_html = FINAL.replace(".pdf", ".html")
    crawler.fetcher.responses[URL] = html(final_html if scope == "final" else URL, explicit_html())
    crawler._remember_bibliography([paper()])
    await crawler.scrape_url(URL)
    target = final_html if scope == "final" else URL
    crawler._remember_bibliography([paper(landing_url=target, fulltext_urls=[]),
                                   paper("b", landing_url=target, fulltext_urls=[])])
    document = await crawler.scrape_url(URL)
    assert document["title"] == "Document A" and document["authors"] == ["Document Author A"]
    assert document["identifiers"]["doi"] == "10.1000/a"
    assert document["identity_provenance"]["source"] == "html head DOI metadata"
    assert document["bibliographic_source"]["identifiers"]["doi"] == "10.1000/a"
    assert document["bibliographic_link"]["status"] == "ambiguous_url"


def titleless_pdf():
    writer = PdfWriter(clone_from=PdfReader(BytesIO(long_pdf())))
    writer.metadata = None
    stream = BytesIO()
    writer.write(stream)
    return stream.getvalue()


@pytest.mark.parametrize("scope", ["requested", "final"])
@pytest.mark.parametrize("format", ["marker", "legacy_string", "legacy_dict"])
async def test_pdf_injected_title_is_withdrawn_in_all_supported_cache_formats(crawler, scope, format):
    crawler.fetcher.responses[URL] = pdf(FINAL, titleless_pdf())
    crawler.scholarly.resolve = AsyncMock(return_value={"results": [paper()]})
    first = await crawler.read_paper("doi:10.1000/a")
    assert first["status"] == "read" and first["document"]["title"] == "Work a"
    assert first["document"]["title_provenance"]["basis"] == "resolved_identifier"
    saved, timestamp = stored_row(crawler, URL)
    if format != "marker":
        saved.pop("bibliographic_injections")
        if format == "legacy_string":
            saved["title_provenance"] = "Resolved scholarly metadata (crossref)"
        crawler.archive.save(saved, fetched_at=timestamp)
    target = FINAL if scope == "final" else URL
    crawler._remember_bibliography([paper("b", landing_url=target, fulltext_urls=[])])
    second = await crawler.scrape_url(URL)
    assert second["title"] == "actual.pdf"
    assert second["authors"] == [] and "year" not in second and not second.get("identifiers")
    assert second["bibliographic_source"]["title"] == "Work a"
    assert second["title_provenance"] == "url_filename_fallback"
    assert stored_row(crawler, URL)[1] == timestamp
    assert_fts(crawler, stored_row(crawler, URL)[0])
    # A new service with no registry still sees the withdrawn fields, not A.
    second_service = await later_service(crawler, "new_service")
    third = await second_service.scrape_url(URL)
    assert third["title"] == "actual.pdf" and third["authors"] == []
    assert stored_row(second_service, URL)[1] == timestamp
    await second_service.aclose()


@pytest.mark.parametrize("format", ["marker", "legacy"])
async def test_changed_injected_values_are_not_silently_reverted(crawler, format):
    crawler._remember_bibliography([paper()])
    await crawler.scrape_url(URL)
    saved, timestamp = stored_row(crawler, URL)
    if format == "legacy":
        saved.pop("bibliographic_injections")
    saved.update(title="Corrected title", authors=["Corrected Author"], year=2024,
                 identifiers={"doi": "10.1000/correction"})
    crawler.archive.save(saved, fetched_at=timestamp)
    crawler._remember_bibliography([paper("b")])
    result = await crawler.scrape_url(URL)
    assert result["title"] == "Corrected title" and result["authors"] == ["Corrected Author"]
    assert result["year"] == 2024 and result["identifiers"] == {"doi": "10.1000/correction"}
    assert result["bibliographic_source"]["identifiers"]["doi"] == "10.1000/a"
    assert_fts(crawler, stored_row(crawler, URL)[0])


async def test_withdrawal_failure_rolls_back_fields_payload_fts_and_timestamp(crawler, monkeypatch):
    crawler._remember_bibliography([paper()])
    await crawler.scrape_url(URL)
    before = copy.deepcopy(stored_row(crawler, URL))
    crawler._remember_bibliography([paper("b")])
    with monkeypatch.context() as patch:
        patch.setattr("local_crawler.archive._INSERT_FTS", "INSERT INTO missing_withdrawal_fts VALUES (?, ?, ?)")
        with pytest.raises(sqlite3.OperationalError, match="missing_withdrawal_fts"):
            await crawler.scrape_url(URL)
    assert stored_row(crawler, URL) == before
    assert_fts(crawler, before[0])
    after = await crawler.scrape_url(URL)
    assert after["authors"] == [] and stored_row(crawler, URL)[1] == before[1]


def explicit_work_b():
    return explicit_html().replace(b"Document Author A", b"Document Author B").replace(
        b"Document A</title>", b"Document B</title>").replace(
        b"Document A</h1>", b"Document B</h1>").replace(b"10.1000/a", b"10.1000/b")


@pytest.mark.parametrize("boundary", ["new_service", "expired_registry"])
@pytest.mark.parametrize("ttl_hours", [0, 24])
async def test_rejected_prior_claim_does_not_veto_intrinsic_matching_work(crawler, boundary, ttl_hours):
    crawler.fetcher.responses[URL] = html(URL, explicit_work_b())
    crawler.scholarly.resolve = AsyncMock(return_value={"results": [paper()]})
    first = await crawler.read_paper("doi:10.1000/a")
    assert first["status"] == "unavailable"
    before, timestamp = stored_row(crawler, URL)
    assert before["bibliographic_source"]["identifiers"]["doi"] == "10.1000/a"
    crawler = await later_service(crawler, boundary)
    crawler.fetcher.responses[URL] = html(URL, explicit_work_b())
    crawler.scholarly.resolve = AsyncMock(return_value={"results": [paper("b")]})
    result = await crawler.read_paper("doi:10.1000/b", ttl_hours=ttl_hours)
    assert result["status"] == "read"
    document = result["document"]
    assert document["identifiers"]["doi"] == "10.1000/b"
    assert document["authors"] == ["Document Author B"] and document["title"] == "Document B"
    after, after_time = stored_row(crawler, URL)
    assert after["markdown"] == before["markdown"]
    assert after["doi_observations"] == before["doi_observations"]
    if ttl_hours:
        assert after_time == timestamp and after["fetched_at"] == before["fetched_at"]
        assert after["bibliographic_source"] == before["bibliographic_source"]
        assert after["bibliographic_link"]["status"] == "conflicting_session_metadata"
        assert any(row["field"] == "bibliographic_source" and row["provider"]["identifiers"]["doi"] == "10.1000/b"
                   for row in after["bibliographic_conflicts"])
    else:
        assert after_time > timestamp and after["bibliographic_source"]["identifiers"]["doi"] == "10.1000/b"
    assert_fts(crawler, after)
    # A fresh selection must still reject A, independently of registry ambiguity.
    crawler = await later_service(crawler, "new_service")
    crawler.scholarly.resolve = AsyncMock(return_value={"results": [paper()]})
    wrong = await crawler.read_paper("doi:10.1000/a")
    assert wrong["status"] == "unavailable"
    assert wrong["attempts"][0]["reason"] == "bibliographic_identity_conflict"
    await crawler.aclose()


@pytest.mark.parametrize("format", ["marker", "legacy"])
async def test_injected_identifier_alone_cannot_override_previous_link(crawler, format):
    crawler._remember_bibliography([paper()])
    await crawler.scrape_url(URL)
    saved, timestamp = stored_row(crawler, URL)
    assert "doi_observations" not in saved
    if format == "legacy":
        saved.pop("bibliographic_injections")
        crawler.archive.save(saved, fetched_at=timestamp)
    crawler = await later_service(crawler, "new_service")
    crawler.scholarly.resolve = AsyncMock(return_value={"results": [paper("b")]})
    result = await crawler.read_paper("doi:10.1000/b")
    assert result["status"] == "unavailable"
    assert result["attempts"][0]["reason"] == "bibliographic_identity_conflict"
    assert stored_row(crawler, URL)[0]["bibliographic_source"] == saved["bibliographic_source"]
    assert stored_row(crawler, URL)[1] == timestamp
    await crawler.aclose()


@pytest.mark.parametrize("ambiguity", ["document_dois", "selected_ids"])
async def test_intrinsic_match_never_excuses_other_identifier_ambiguity(crawler, ambiguity):
    raw = explicit_work_b()
    if ambiguity == "document_dois":
        raw = raw.replace(b"</head>", b'<meta name="citation_doi" content="10.1000/c"></head>')
    crawler.fetcher.responses[URL] = html(URL, raw)
    crawler.scholarly.resolve = AsyncMock(return_value={"results": [paper()]})
    assert (await crawler.read_paper("doi:10.1000/a"))["status"] == "unavailable"
    crawler = await later_service(crawler, "new_service")
    selected = paper("b", **({"id": "doi:10.1000/c"} if ambiguity == "selected_ids" else {}))
    crawler.scholarly.resolve = AsyncMock(return_value={"results": [selected]})
    result = await crawler.read_paper("doi:10.1000/b")
    assert result["status"] == "unavailable"
    assert result["attempts"][0]["reason"] == "bibliographic_identity_conflict"
    after, _ = stored_row(crawler, URL)
    assert after["authors"] == ["Document Author B"] and after["title"] == "Document B"
    assert_fts(crawler, after)
    await crawler.aclose()


@pytest.mark.parametrize("format", ["marker", "legacy"])
async def test_edited_provider_identifiers_are_preserved_without_becoming_intrinsic(crawler, format):
    crawler._remember_bibliography([paper()])
    await crawler.scrape_url(URL)
    saved, timestamp = stored_row(crawler, URL)
    if format == "legacy":
        saved.pop("bibliographic_injections")
    saved["identifiers"] = {"doi": "10.1000/b"}
    crawler.archive.save(saved, fetched_at=timestamp)
    crawler = await later_service(crawler, "new_service")
    crawler.scholarly.resolve = AsyncMock(return_value={"results": [paper("b")]})
    result = await crawler.read_paper("doi:10.1000/b")
    assert result["status"] == "unavailable"
    assert result["attempts"][0]["reason"] == "bibliographic_identity_conflict"
    after, after_time = stored_row(crawler, URL)
    assert after["identifiers"] == {"doi": "10.1000/b"}
    assert after["identity_provenance"]["basis"] == "exact_url"
    assert after["bibliographic_source"]["identifiers"]["doi"] == "10.1000/a"
    assert "doi_observations" not in after
    assert after_time == timestamp
    assert_fts(crawler, after)
    await crawler.aclose()
