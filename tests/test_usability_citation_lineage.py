"""Citation handoff stays unverified, exact, bounded and independent of capture freshness."""

import copy
from hashlib import sha256
import json
import time
from unittest.mock import AsyncMock

import pytest

from local_crawler import bibliography as module
from local_crawler.config import Settings
from local_crawler.network import FetchResult
from local_crawler.service import CrawlerService

from test_read_paper_candidates import Fetcher, article_html, html, long_pdf, pdf
from test_usability_fulltext import URL as NATURE_URL, argument_body, nature_preview


URL = "https://repository.example/selected.pdf"
AUTHORS = ["Ada Lovelace", "Emmy Noether", "Sofia Kovalevskaya", "Mary Cartwright"]


def paper(**changes):
    return {"id": "doi:10.1000/lineage", "title": "Selected bibliographic title",
            "authors": AUTHORS, "year": 2020, "published_at": None,
            "identifiers": {"doi": "10.1000/lineage"}, "source_engine": "crossref",
            "sources": ["crossref"], "provenance": [{"source_engine": "crossref"}],
            "fulltext_urls": [{"url": URL, "format": "pdf", "access": "open"}], **changes}


@pytest.fixture
def crawler(tmp_path, monkeypatch):
    monkeypatch.setattr("local_crawler.service._fulltext_sources_module", lambda: None)
    instance = CrawlerService(Settings(db_path=tmp_path / "archive.db"), fetcher=Fetcher())
    instance.fetcher.responses[URL] = pdf(URL, long_pdf())
    return instance


def stored_row(crawler, url=URL):
    with crawler.archive._connect() as connection:
        row = connection.execute("SELECT payload, fetched_at FROM archive_pages WHERE url = ?",
                                 (url,)).fetchone()
    return json.loads(row["payload"]), row["fetched_at"]


async def test_doi_keeps_authors_year_and_unverified_source_in_document_archive(crawler):
    record = paper()
    crawler.scholarly.resolve = AsyncMock(return_value={"results": [record]})
    result = await crawler.read_paper("doi:10.1000/lineage")
    assert result["status"] == "read"
    for value in (result["document"], crawler.read_archive(URL), stored_row(crawler)[0]):
        assert value["authors"] == AUTHORS and value["year"] == 2020
        assert value["published_at"] is None
        assert value["author_provenance"]["verified"] is False
        assert value["year_provenance"]["sources"] == ["crossref"]
        assert value["quality"]["bibliographic_metadata_verified"] is False
        assert value["bibliographic_source"]["identifiers"] == record["identifiers"]
    assert crawler.search_archive("Research sample")[0]["url"] == URL
    # Provider input is never mutated by extraction/storage.
    assert record == paper()


async def test_year_precision_is_not_an_invented_calendar_day(crawler):
    crawler.scholarly.resolve = AsyncMock(return_value={"results": [paper(published_at="2020")]})
    result = await crawler.read_paper("doi:10.1000/lineage")
    assert result["document"]["published_at"] is None
    assert result["document"]["year"] == 2020
    assert result["document"]["bibliographic_source"]["published_at"] == "2020"


@pytest.mark.parametrize("detail", ["compact", "full"])
async def test_search_exact_url_uses_full_authors_before_compact_projection(crawler, detail):
    crawler.scholarly.search = AsyncMock(return_value={"results": [paper()], "sources": []})
    found = await crawler.search_literature("selected", detail=detail)
    if detail == "compact":
        assert found["results"][0]["authors"].endswith("et al.")
        selected = found["results"][0]["fulltext_url"]
    else:
        selected = found["results"][0]["fulltext_urls"][0]["url"]
    result = await crawler.scrape_url(selected)
    assert result["authors"] == AUTHORS
    assert result["bibliographic_link"]["status"] == "exact_url"


async def test_resolve_then_selected_url_and_other_process_are_distinct(crawler, tmp_path):
    crawler.scholarly.resolve = AsyncMock(return_value={"results": [paper()]})
    await crawler.resolve_paper("doi:10.1000/lineage")
    assert (await crawler.parse_document(URL))["authors"] == AUTHORS
    other = CrawlerService(Settings(db_path=tmp_path / "other.db"), fetcher=Fetcher())
    other.fetcher.responses[URL] = crawler.fetcher.responses[URL]
    unknown = await other.scrape_url(URL)
    assert unknown["authors"] == [] and unknown["published_at"] is None
    assert "bibliographic_source" not in unknown


async def test_unseen_url_variant_is_not_linked(crawler):
    crawler._remember_bibliography([paper()])
    variant = URL + "?version=other"
    crawler.fetcher.responses[variant] = pdf(variant, long_pdf())
    result = await crawler.scrape_url(variant)
    assert result["authors"] == []
    assert "bibliographic_source" not in result


async def test_compact_author_display_is_never_parsed_into_complete_authors(crawler):
    crawler._remember_bibliography([paper(authors="Ada; Emmy; Sofia et al.")])
    result = await crawler.scrape_url(URL)
    assert result["authors"] == []
    assert result["bibliographic_source"]["authors_display"].endswith("et al.")


async def test_truncated_structured_authors_stay_marked_truncated(crawler):
    crawler._remember_bibliography([paper(authors=AUTHORS[:2], authors_truncated=True)])
    result = await crawler.scrape_url(URL)
    assert result["authors"] == AUTHORS[:2] and result["authors_truncated"] is True
    assert crawler.read_archive(URL)["authors_truncated"] is True


@pytest.mark.parametrize("change", [{"year": 2021}, {"authors": ["Other Author"]},
                                    {"identifiers": {"doi": "10.1000/other"}}])
async def test_shared_url_with_conflicting_records_never_injects_bibliography(crawler, change):
    crawler.scholarly.search = AsyncMock(return_value={"results": [paper(), paper(**change)]})
    await crawler.search_literature("selected", detail="full")
    result = await crawler.read_paper(URL)
    assert result["status"] == "read" and result["paper"] is None
    assert result["document"]["authors"] == []
    assert result["document"]["bibliographic_link"]["status"] == "ambiguous_url"


async def test_resolved_source_claim_keeps_provider_conflicts_without_inferred_name_merging(crawler):
    record = paper(provenance=[{"authors": AUTHORS}, {"authors": ["Different Provider Author"]}])
    crawler._remember_bibliography([record])
    result = await crawler.scrape_url(URL)
    assert result["authors"] == AUTHORS
    assert result["bibliographic_source"]["provenance"] == record["provenance"]
    assert any(conflict["field"] == "authors" for conflict in result["bibliographic_conflicts"])


async def test_document_author_date_identity_conflicts_keep_original_values(crawler):
    raw = article_html().replace(b"</head>", b'<meta name="author" content="Original Author">'
                               b'<meta property="article:published_time" content="2019-08-07">'
                               b'<meta name="citation_doi" content="10.1000/original"></head>')
    url = "https://publisher.example/article"
    crawler.fetcher.responses[url] = html(url, raw)
    await crawler.scrape_url(url)
    original, timestamp = stored_row(crawler, url)
    assert original["identifiers"]["doi"] == "10.1000/original"
    crawler._remember_bibliography([paper(fulltext_urls=[{"url": url}])])
    result = await crawler.scrape_url(url)
    assert result["authors"] == ["Original Author"]
    assert result["published_at"].startswith("2019-08-07")
    assert result["identifiers"]["doi"] == "10.1000/original"
    assert result["bibliographic_link"]["status"] == "identity_conflict"
    assert {conflict["field"] for conflict in result["bibliographic_conflicts"]} >= {"authors", "year"}
    assert result["quality"]["bibliographic_metadata_verified"] is False


@pytest.mark.parametrize("semantics, expected_date_field", [
    ("document_date", "document_date"), ("federal_register_publication_date", "published_at")])
async def test_public_document_dates_keep_their_provider_meaning(crawler, semantics, expected_date_field):
    record = paper(authors=[], published_at="2020-09-12", source_engine="worldbank",
                   provenance={"date_field": "docdt", "date_semantics": semantics,
                               "publication_date_verified": False})
    crawler.public_documents["worldbank"].search = AsyncMock(return_value={"results": [record]})
    await crawler.search_public_documents("selected", sources=["worldbank"])
    result = await crawler.scrape_url(URL)
    assert result[expected_date_field] == "2020-09-12"
    if semantics == "document_date":
        assert result["published_at"] is None
    assert result["authors"] == []
    assert result["date_provenance"]["date_semantics"] == semantics
    assert crawler.read_archive(URL)[expected_date_field] == "2020-09-12"


async def test_cached_enrichment_preserves_db_timestamp_payload_and_fts(crawler):
    await crawler.scrape_url(URL)
    original, fetched = stored_row(crawler)
    crawler._remember_bibliography([paper()])
    result = await crawler.scrape_url(URL)
    stored, enriched_fetched = stored_row(crawler)
    assert result["cached"] is True and len(crawler.fetcher.urls) == 1
    assert enriched_fetched == fetched and stored["fetched_at"] == original["fetched_at"]
    assert stored["markdown"] == original["markdown"] and stored["authors"] == AUTHORS
    assert crawler.search_archive("Body")[0]["url"] == URL
    with crawler.archive._connect() as connection:
        assert connection.execute("SELECT count(*) FROM archive_fts WHERE url = ?", (URL,)).fetchone()[0] == 1


async def test_cache_enrichment_reloads_latest_row_after_interleaved_update(crawler, monkeypatch):
    await crawler.scrape_url(URL)
    old, fetched = stored_row(crawler)
    crawler._remember_bibliography([paper()])
    get_stored = crawler.archive.get_stored

    def interleaved_get_stored(url, ttl):
        stale = get_stored(url, ttl)
        latest = copy.deepcopy(old)
        latest.update(title="Concurrent title", markdown="Concurrent preserved content.",
                      authors=["Concurrent Author"], fetched_at="2026-12-05T00:00:00+00:00")
        crawler.archive.save(latest, fetched_at=fetched + 10)
        return stale

    monkeypatch.setattr(crawler.archive, "get_stored", interleaved_get_stored)
    result = await crawler.scrape_url(URL)
    saved, timestamp = stored_row(crawler)
    assert result["markdown"] == saved["markdown"] == "Concurrent preserved content."
    assert saved["authors"] == ["Concurrent Author"] and timestamp == fetched + 10
    assert crawler.search_archive("Concurrent")[0]["title"] == "Concurrent title"


@pytest.mark.parametrize("quality", [None, {"bibliographic_metadata_verified": True}])
async def test_new_unverified_fields_do_not_inherit_an_old_verification(crawler, quality):
    await crawler.scrape_url(URL)
    saved, timestamp = stored_row(crawler)
    saved["quality"] = quality
    crawler.archive.save(saved, fetched_at=timestamp)
    crawler._remember_bibliography([paper()])
    result = await crawler.scrape_url(URL)
    assert result["quality"]["bibliographic_metadata_verified"] is False
    assert result["author_provenance"]["verified"] is False
    if quality:
        assert result["quality"]["bibliographic_metadata_verified_before_link"] is True


async def test_public_plain_text_without_a_title_gets_the_linked_one_and_is_indexed(crawler):
    url = "https://public.example/report.txt"
    crawler.fetcher.responses[url] = FetchResult(url, b"Public report text. " * 100, "text/plain", 200)
    record = paper(fulltext_urls=[{"url": url}], authors=[], source_engine="worldbank")
    crawler.public_documents["worldbank"].search = AsyncMock(return_value={"results": [record]})
    await crawler.search_public_documents("report", sources=["worldbank"])
    result = await crawler.scrape_url(url)
    assert result["title"] == record["title"]
    assert "title_before_bibliographic_link" not in result      # it had none; its address is not a title
    assert result["title_provenance"]["verified"] is False
    assert crawler.search_archive("bibliographic")[0]["title"] == record["title"]


async def test_registry_expires_and_is_bounded(crawler, monkeypatch):
    now = [1.0]
    monkeypatch.setattr(module, "_monotonic", lambda: now[0])
    monkeypatch.setattr(module, "_CITATION_MAX_URLS", 2)
    for index in range(3):
        crawler._remember_bibliography([paper(fulltext_urls=[{"url": f"{URL}?item={index}"}])])
    assert len(crawler._citation_registry) == 2
    assert crawler._bibliography_for_url(URL + "?item=0") == (None, "unlinked")
    now[0] += module._CITATION_TTL_SECONDS + 1
    assert crawler._bibliography_for_url(URL + "?item=2") == (None, "unlinked")
    crawler._remember_bibliography([paper(authors=["x" * (module._CITATION_MAX_BYTES + 1)])])
    assert not crawler._citation_registry


def seed_legacy(crawler, *, markdown_link=False):
    notice = ("This is a preview of subscription content, "
              + ("[access via your institution](https://wayf.springernature.com/?redirect_uri=synthetic)"
                 if markdown_link else "access via your institution"))
    page = {"url": NATURE_URL, "final_url": NATURE_URL, "title": "Legacy capture", "authors": [],
            "published_at": None, "engine": "trafilatura", "markdown":
            notice + "\n\n"
            + "Legacy ancillary text. " * 700, "fetched_at": "2026-12-04T00:00:00+00:00"}
    timestamp = time.time() - 60
    crawler.archive.save(page, fetched_at=timestamp)
    return stored_row(crawler, NATURE_URL)


@pytest.mark.parametrize("genuine", [False, True])
@pytest.mark.parametrize("markdown_link", [False, True])
async def test_legacy_nature_cache_is_refetched_classified_and_preserved_once(crawler, genuine, markdown_link):
    previous, timestamp = seed_legacy(crawler, markdown_link=markdown_link)
    extra = '<section data-title="Main">' + argument_body() + '</section>' if genuine else ""
    crawler.fetcher.responses[NATURE_URL] = html(NATURE_URL, nature_preview(extra=extra))
    result = await crawler.read_paper(NATURE_URL)
    assert result["status"] == ("read" if genuine else "unavailable")
    stored, new_timestamp = stored_row(crawler, NATURE_URL)
    revalidation = stored["cache_revalidation"]
    assert revalidation["previous_capture"] == previous
    assert revalidation["previous_fetched_at"] == timestamp and new_timestamp > timestamp
    projected = crawler.read_archive(NATURE_URL)
    assert len(json.dumps(projected, ensure_ascii=False).encode()) <= 48 * 1024
    field = crawler.read_archive(NATURE_URL, field="/cache_revalidation/previous_capture", max_chars=40000)
    assert json.loads(field["value_json"]) == previous
    if genuine:
        assert "previous_capture" not in result["document"]["cache_revalidation"]
        assert result["document"]["cache_revalidation"]["previous_capture_field"]
    await crawler.read_paper(NATURE_URL)
    assert len(crawler.fetcher.urls) == 1
    assert stored_row(crawler, NATURE_URL)[0]["cache_revalidation"]["previous_capture"] == previous


async def test_legacy_refetch_failure_keeps_evidence_but_never_returns_it_as_read(crawler):
    previous, timestamp = seed_legacy(crawler)
    result = await crawler.read_paper(NATURE_URL)
    assert result["status"] == "unavailable" and result["document"] is None
    assert stored_row(crawler, NATURE_URL) == (previous, timestamp)


@pytest.mark.parametrize("change", [{"content_scope": "full_article"},
                                    {"final_url": "https://example.com/articles/other"},
                                    {"markdown": "The author quoted: This is a preview of subscription content, "
                                     "access via your institution. " * 250}])
async def test_legacy_trigger_is_narrow_and_does_not_reject_notice_words(crawler, change):
    previous, timestamp = seed_legacy(crawler)
    previous.update(change)
    crawler.archive.save(previous, fetched_at=timestamp)
    result = await crawler.scrape_url(NATURE_URL)
    assert result["cached"] is True and not crawler.fetcher.urls
    assert result["markdown"] == previous["markdown"]
    assert result["fetched_at"] == previous["fetched_at"] and result["final_url"] == previous["final_url"]
    assert result["extraction_status"] == "visibility_unknown" and result["quote_eligible"] is False
    assert result["historical_source"] == "archived_html_extraction"
    assert result["historical_markdown_sha256"] == sha256(previous["markdown"].encode()).hexdigest()
    assert "공개 범위가 미확인" in result["warnings"][0]
    assert stored_row(crawler, NATURE_URL) == (previous, timestamp)


async def test_historical_html_body_and_field_stay_bounded_and_exact(crawler):
    previous, timestamp = seed_legacy(crawler)
    body = "공개 여부를 확인할 수 없는 과거 추출문. " * 2400
    previous.update(markdown=body, content_scope="full_article")
    crawler.archive.save(previous, fetched_at=timestamp)
    result = await crawler.scrape_url(NATURE_URL)
    offset = result["next_offset"]
    assert offset == len(result["markdown"]) and 0 < offset < len(body)
    later = crawler.read_archive(NATURE_URL, offset=offset, max_chars=40000)
    field = crawler.read_archive(NATURE_URL, field="markdown", max_chars=40000)
    sha = sha256(body.encode()).hexdigest()
    for part in (result, later, field):
        assert part["extraction_status"] == "visibility_unknown" and part["quote_eligible"] is False
        assert part["historical_markdown_sha256"] == sha
        assert len(json.dumps(part, ensure_ascii=False, separators=(",", ":")).encode()) <= 48 * 1024
    assert result["markdown"] == body[:offset]
    assert later["markdown"] == body[offset:offset + len(later["markdown"])]
    serialized = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    assert field["value_json"] == serialized[:field["next_offset"]]
    assert stored_row(crawler, NATURE_URL) == (previous, timestamp) and not crawler.fetcher.urls
