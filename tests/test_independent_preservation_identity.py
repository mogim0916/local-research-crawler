"""ASTRA-01..03: retained capture history and document/redirect work identity.

All inputs are synthetic. HTML tests start at the actual parser, without
manually supplying the DOI whose absence caused the original identity bug.
"""

import copy
import hashlib
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import AsyncMock

import pytest

from local_crawler.archive import Archive
from local_crawler.config import Settings
from local_crawler.extraction import extract_html_page
from local_crawler.network import FetchResult
from local_crawler.service import CrawlerService

from test_read_paper_candidates import Fetcher, article_html, html
from test_usability_citation_lineage import seed_legacy, stored_row
from test_usability_fulltext import URL as NATURE_URL, nature_preview


REQUEST = "https://publisher.example/request"
FINAL = "https://publisher.example/final"


@pytest.fixture
def crawler(tmp_path, monkeypatch):
    monkeypatch.setattr("local_crawler.service._fulltext_sources_module", lambda: None)
    return CrawlerService(Settings(db_path=tmp_path / "archive.db"), fetcher=Fetcher())


def record(url=REQUEST, doi="10.1000/work-a", **changes):
    return {"id": "doi:" + doi, "title": "Provider title A", "authors": ["Provider Author A"],
            "year": 2020, "identifiers": {"doi": doi}, "source_engine": "crossref",
            "landing_url": url, **changes}


def with_dois(*dois, extra=""):
    tags = "".join(f'<meta name="citation_doi" content="{doi}">' for doi in dois)
    return article_html(title="Document title B").replace(b"</head>", (tags + extra + "</head>").encode())


def current(crawler, marker="New capture"):
    return {"url": NATURE_URL, "final_url": NATURE_URL, "title": marker,
            "engine": "text", "published_at": None, "markdown": marker + " body content"}


def assert_fts(crawler, page):
    with crawler.archive._connect() as connection:
        rows = connection.execute("SELECT title, markdown FROM archive_fts WHERE url = ?",
                                  (page["url"],)).fetchall()
    assert [tuple(row) for row in rows] == [(page["title"], page["markdown"])]


@pytest.mark.parametrize("first_ttl", [0, 1, 24])
@pytest.mark.parametrize("later_ttl", [0, 1])
async def test_original_capture_survives_first_and_later_ttl_bypasses(crawler, monkeypatch, first_ttl, later_ttl):
    original, timestamp = seed_legacy(crawler)
    # Force expiry through the TTL clock, without modifying the original capture.
    monkeypatch.setattr("local_crawler.archive.time.time", lambda: timestamp + 48 * 3600)
    crawler.fetcher.responses[NATURE_URL] = html(NATURE_URL, nature_preview())
    first = await crawler.scrape_url(NATURE_URL, ttl_hours=first_ttl)
    second = await crawler.scrape_url(NATURE_URL, ttl_hours=later_ttl)
    saved, fetched = stored_row(crawler, NATURE_URL)
    history = saved["cache_revalidation"]
    assert history["previous_capture"] == original
    assert history["previous_fetched_at"] == timestamp
    assert "cache_revalidation" not in history["previous_capture"]
    assert first["cached"] is second["cached"] is False
    assert len(crawler.fetcher.urls) == 2 and fetched > timestamp
    assert_fts(crawler, saved)


async def test_failed_refresh_preserves_payload_timestamp_and_fts(crawler):
    original, _ = seed_legacy(crawler)
    crawler.fetcher.responses[NATURE_URL] = html(NATURE_URL, nature_preview())
    await crawler.scrape_url(NATURE_URL)
    before = stored_row(crawler, NATURE_URL)
    crawler.fetcher.responses[NATURE_URL] = RuntimeError("synthetic fetch failure")
    with pytest.raises(RuntimeError, match="synthetic fetch failure"):
        await crawler.scrape_url(NATURE_URL, ttl_hours=0)
    assert stored_row(crawler, NATURE_URL) == before
    assert before[0]["cache_revalidation"]["previous_capture"] == original
    assert_fts(crawler, before[0])


@pytest.mark.parametrize("operation", ["save", "import", "cas", "metadata"])
async def test_all_shared_update_paths_retain_history(crawler, operation):
    original, timestamp = seed_legacy(crawler)
    crawler.archive.save_capture(current(crawler), fetched_at=timestamp + 1)
    before, fetched = stored_row(crawler, NATURE_URL)
    replacement = current(crawler, operation)
    if operation == "save":
        assert crawler.archive.save(replacement, fetched_at=fetched + 1)
    elif operation == "import":
        with crawler.archive.import_writer() as save:
            assert save(replacement, fetched_at=fetched + 1)
    elif operation == "cas":
        with crawler.archive._connect() as connection:
            raw = connection.execute("SELECT payload FROM archive_pages WHERE url = ?", (NATURE_URL,)).fetchone()[0]
        assert crawler.archive.save(replacement, fetched_at=fetched - 1, preserve_newer=True,
                                    expected_previous_payload_sha256=hashlib.sha256(raw.encode()).hexdigest())
    else:
        crawler._remember_bibliography([record(NATURE_URL, doi="10.1038/nbt.3127")])
        await crawler.scrape_url(NATURE_URL)
    saved, saved_at = stored_row(crawler, NATURE_URL)
    assert saved["cache_revalidation"] == before["cache_revalidation"]
    assert saved["cache_revalidation"]["previous_capture"] == original
    assert saved["cache_revalidation"]["previous_fetched_at"] == timestamp
    if operation == "metadata":
        assert saved_at == fetched
    assert_fts(crawler, saved)


@pytest.mark.parametrize("operation", ["rejected_import", "invalid", "fts_failure"])
def test_rejected_or_failed_save_cannot_change_evidence(crawler, monkeypatch, operation):
    _, timestamp = seed_legacy(crawler)
    crawler.archive.save_capture(current(crawler), fetched_at=timestamp + 10)
    before = stored_row(crawler, NATURE_URL)
    page = current(crawler, "Rejected update")
    if operation == "rejected_import":
        with crawler.archive.import_writer() as save:
            assert not save(page, fetched_at=timestamp)
    elif operation == "invalid":
        page["not_json"] = object()
        with pytest.raises(TypeError):
            crawler.archive.save_capture(page, fetched_at=timestamp + 20)
    else:
        monkeypatch.setattr("local_crawler.archive._INSERT_FTS", "INSERT INTO missing_synthetic_fts VALUES (?, ?, ?)")
        with pytest.raises(sqlite3.OperationalError, match="missing_synthetic_fts"):
            crawler.archive.save_capture(page, fetched_at=timestamp + 20)
    assert stored_row(crawler, NATURE_URL) == before
    assert_fts(crawler, before[0])


def test_concurrent_refreshes_read_latest_history_under_writer_lock(crawler):
    original, timestamp = seed_legacy(crawler)
    barrier = Barrier(2)

    def refresh(index):
        archive = Archive(crawler.archive.path)
        barrier.wait(timeout=10)
        return archive.save_capture(current(crawler, f"Concurrent {index}"), fetched_at=timestamp + index + 1)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(refresh, range(2)))
    saved, _ = stored_row(crawler, NATURE_URL)
    for page in [*results, saved]:
        assert page["cache_revalidation"]["previous_capture"] == original
        assert page["cache_revalidation"]["previous_fetched_at"] == timestamp
    assert_fts(crawler, saved)


async def test_refresh_uses_latest_legacy_row_instead_of_pre_fetch_snapshot(crawler):
    original, timestamp = seed_legacy(crawler)
    latest = copy.deepcopy(original)
    latest["markdown"] += " Latest original evidence."
    fetch = crawler.fetcher.fetch

    async def interleaved_fetch(url, **kwargs):
        crawler.archive.save(latest, fetched_at=timestamp + 1)
        return await fetch(url, **kwargs)

    crawler.fetcher.fetch = interleaved_fetch
    crawler.fetcher.responses[NATURE_URL] = html(NATURE_URL, nature_preview())
    await crawler.scrape_url(NATURE_URL)
    saved, _ = stored_row(crawler, NATURE_URL)
    assert saved["cache_revalidation"]["previous_capture"] == latest
    assert saved["cache_revalidation"]["previous_fetched_at"] == timestamp + 1


@pytest.mark.parametrize("cached", [False, True])
async def test_html_explicit_other_doi_prevents_selected_identity_injection(crawler, cached):
    raw = with_dois("10.1000/work-b", extra='<meta name="author" content="Document Author B">')
    crawler.fetcher.responses[REQUEST] = html(REQUEST, raw)
    if cached:
        await crawler.scrape_url(REQUEST)
    crawler._remember_bibliography([record()])
    result = await crawler.scrape_url(REQUEST)
    assert result["bibliographic_link"]["status"] == "identity_conflict"
    assert result["title"] == "Document title B"
    assert result["authors"] == ["Document Author B"]
    assert result["identifiers"]["doi"] == "10.1000/work-b"
    assert "year" not in result
    assert result["doi_observations"][0]["raw"] == "10.1000/work-b"
    assert result["doi_observations"][0]["source"] == "html head meta citation_doi"
    assert result["quality"]["bibliographic_metadata_verified"] is False
    saved, _ = stored_row(crawler, REQUEST)
    assert saved["identifiers"] == result["identifiers"]
    assert_fts(crawler, saved)


@pytest.mark.parametrize("raw_doi", ["https://doi.org/10.1000/WORK-A", "doi:10.1000/work-a", "10.1000/WORK-A"])
async def test_equivalent_doi_expressions_compare_equal_and_keep_source_raw(crawler, raw_doi):
    crawler.fetcher.responses[REQUEST] = html(REQUEST, with_dois(raw_doi))
    crawler._remember_bibliography([record()])
    result = await crawler.scrape_url(REQUEST)
    assert result["bibliographic_link"]["status"] == "exact_url"
    assert result["authors"] == ["Provider Author A"]
    assert result["identifiers"]["doi"] == raw_doi
    assert not any(item["field"] == "identifiers" for item in result.get("bibliographic_conflicts", []))


@pytest.mark.parametrize("dois", [("10.1000/work-a", "10.1000/work-b"),
                                  ("10.1000/work-a",) * 100 + ("10.1000/work-b",),
                                  ("10.1000/work-a", "10.1000/" + "x" * 5000)])
async def test_ambiguous_or_truncated_head_dois_never_become_unique_identity(crawler, dois):
    crawler.fetcher.responses[REQUEST] = html(REQUEST, with_dois(*dois))
    crawler._remember_bibliography([record()])
    result = await crawler.scrape_url(REQUEST)
    assert result["doi_ambiguous"] is True
    assert result["bibliographic_link"]["status"] == "identity_conflict"
    assert len(result["doi_observations"]) <= 100
    assert all(len(item["raw"]) <= 4096 for item in result["doi_observations"])
    assert not result.get("identifiers")
    assert "Provider Author A" not in result["authors"] and "year" not in result
    if len(dois) > 100 or any(len(doi) > 4096 for doi in dois):
        assert result["doi_observations_truncated"] is True


def test_only_document_head_doi_claims_define_html_identity():
    raw = with_dois("10.1000/work-a", extra='<meta name="DC.Identifier" content="doi:10.1000/WORK-A">')
    raw = raw.replace(b"</body>", b'<meta name="citation_doi" content="10.1000/reference"></body>')
    page = extract_html_page(raw, REQUEST)
    assert page["doi_ambiguous"] is False
    assert len(page["doi_observations"]) == 2
    assert page["identifiers"]["doi"] == "10.1000/work-a"


@pytest.mark.parametrize("cached", [False, True])
@pytest.mark.parametrize("final_kind", ["different", "ambiguous", "same", "unknown", "pmid_conflict"])
async def test_known_final_identity_controls_fresh_and_cached_linking(crawler, cached, final_kind):
    crawler.fetcher.responses[REQUEST] = FetchResult(FINAL, b"Document work B body. " * 300, "text/plain", 200)
    if cached:
        await crawler.scrape_url(REQUEST)
    requested = record()
    records = [requested]
    if final_kind == "different":
        records += [record(FINAL, doi="10.1000/work-b")]
    elif final_kind == "ambiguous":
        records += [record(FINAL), record(FINAL, doi="10.1000/work-b")]
    elif final_kind == "same":
        records += [record(FINAL, doi="10.1000/WORK-A", title="Alternative title claim")]
    elif final_kind == "pmid_conflict":
        requested.update(id="pmid:1", identifiers={"pmid": "1"})
        records += [record(FINAL, id="pmid:2", identifiers={"pmid": "2"})]
    crawler._remember_bibliography(records)
    result = await crawler.scrape_url(REQUEST)
    if final_kind in {"different", "ambiguous", "pmid_conflict"}:
        assert result["bibliographic_link"]["status"] in {"identity_conflict", "ambiguous_url"}
        assert (result["title"], result["title_provenance"]) == ("final", "url_filename_fallback") and result["authors"] == []
        assert not result.get("identifiers") and "year" not in result
        assert any(item["field"] == "redirect_identity" for item in result["bibliographic_conflicts"])
    else:
        assert result["bibliographic_link"]["status"] == "exact_url"
        assert result["authors"] == ["Provider Author A"]
    assert result["cached"] is cached
    assert_fts(crawler, stored_row(crawler, REQUEST)[0])


async def test_later_final_identity_conflict_withdraws_only_injected_cache_fields(crawler):
    crawler.fetcher.responses[REQUEST] = FetchResult(FINAL, b"Document work B body. " * 300, "text/plain", 200)
    crawler._remember_bibliography([record()])
    first = await crawler.scrape_url(REQUEST)
    assert first["authors"] == ["Provider Author A"]
    _, timestamp = stored_row(crawler, REQUEST)
    crawler._remember_bibliography([record(FINAL, doi="10.1000/work-b")])
    second = await crawler.scrape_url(REQUEST)
    assert second["authors"] == [] and (second["title"], second["title_provenance"]) == ("final", "url_filename_fallback")
    assert not second.get("identifiers") and "year" not in second
    assert second["bibliographic_source"]["identifiers"]["doi"] == "10.1000/work-a"
    assert second["bibliographic_link"]["status"] == "identity_conflict"
    assert stored_row(crawler, REQUEST)[1] == timestamp
    assert_fts(crawler, stored_row(crawler, REQUEST)[0])


@pytest.mark.parametrize("date_semantics", ["publication_date", "document_date"])
async def test_later_redirect_conflict_withdraws_injected_dates_and_truncation(crawler, date_semantics):
    crawler.fetcher.responses[REQUEST] = FetchResult(FINAL, b"Document work B body. " * 300, "text/plain", 200)
    selected = record(published_at="2020-01-01", date_precision="day", authors_truncated=True,
                      provenance={"date_semantics": date_semantics})
    crawler._remember_bibliography([selected])
    await crawler.scrape_url(REQUEST)
    crawler._remember_bibliography([record(FINAL, doi="10.1000/work-b")])
    result = await crawler.scrape_url(REQUEST)
    assert result["published_at"] is None
    assert "document_date" not in result and "date_precision" not in result
    assert "authors_truncated" not in result


async def test_redirect_conflict_keeps_explicit_document_bibliography(crawler):
    raw = with_dois("10.1000/work-b", extra='<meta name="author" content="Document Author B">')
    crawler.fetcher.responses[REQUEST] = html(FINAL, raw)
    crawler._remember_bibliography([record(), record(FINAL, doi="10.1000/work-b")])
    result = await crawler.scrape_url(REQUEST)
    assert result["title"] == "Document title B" and result["authors"] == ["Document Author B"]
    assert result["identifiers"]["doi"] == "10.1000/work-b"
    assert result["identity_provenance"]["verified"] is False


@pytest.mark.parametrize("cached", [False, True])
@pytest.mark.parametrize("kind", ["document_doi", "known_final", "ambiguous_final"])
@pytest.mark.parametrize("fallback", [False, True])
async def test_read_paper_never_reports_other_work_as_selected_paper(crawler, kind, fallback, cached):
    good_url = "https://repository.example/good.html"
    locations = [{"url": REQUEST, "format": "html", "access": "open"}]
    if fallback:
        locations += [{"url": good_url, "format": "html", "access": "open"}]
    selected = record(fulltext_urls=locations, open_access=False)
    final = REQUEST if kind == "document_doi" else FINAL
    crawler.fetcher.responses[REQUEST] = html(final, with_dois("10.1000/work-b")
                                            if kind == "document_doi" else article_html())
    crawler.fetcher.responses[good_url] = html(good_url, with_dois("10.1000/work-a"))
    if cached:
        await crawler.scrape_url(REQUEST)
    if kind == "known_final":
        crawler._remember_bibliography([record(FINAL, doi="10.1000/work-b")])
    elif kind == "ambiguous_final":
        crawler._remember_bibliography([record(FINAL), record(FINAL, doi="10.1000/work-b")])
    crawler.scholarly.resolve = AsyncMock(return_value={"results": [selected]})
    result = await crawler.read_paper("doi:10.1000/work-a")
    assert result["attempts"][0]["status"] == "needs_review"
    assert result["attempts"][0]["reason"] in {"bibliographic_identity_conflict", "ambiguous_work_identity"}
    if fallback:
        assert result["status"] == "read"
        assert result["document"]["url"] == good_url
        assert result["document"]["identifiers"]["doi"] == "10.1000/work-a"
    else:
        assert result["status"] == "unavailable"
        assert result["document"] is result["paper"] is None


@pytest.mark.parametrize("final_kind", ["same", "unknown"])
async def test_read_paper_same_identity_or_unknown_redirect_keeps_existing_policy(crawler, final_kind):
    selected = record(fulltext_urls=[{"url": REQUEST, "format": "html", "access": "open"}], open_access=False)
    crawler.fetcher.responses[REQUEST] = html(FINAL, article_html(title="Different document title claim"))
    if final_kind == "same":
        crawler._remember_bibliography([record(FINAL, doi="10.1000/WORK-A")])
    crawler.scholarly.resolve = AsyncMock(return_value={"results": [selected]})
    result = await crawler.read_paper("doi:10.1000/work-a")
    assert result["status"] == "read"
    assert result["document"]["title"] == "Different document title claim"
    assert result["document"]["bibliographic_link"]["verified"] is False
