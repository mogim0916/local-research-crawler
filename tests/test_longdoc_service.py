"""Synthetic document-window service integration; temporary archives and fake I/O only."""
from io import BytesIO
from zipfile import ZIP_STORED, ZipFile
import hashlib
import json
import sqlite3

import pytest

from local_crawler.config import Settings
from local_crawler.documents import parse_document_bytes
from local_crawler.network import FetchResult
from local_crawler.service import CrawlerService
from pdf_factory import make_text_pdf
from scripts.generate_synthetic_epub import make_epub

URL = "https://example.org/synthetic-book.pdf"
EPUB_URL = "https://example.org/synthetic-book.epub"
BODY = "Original research results preserve numeric 1.25 NOT 12.5 and a negative finding. " * 100


class ExactFetcher:
    def __init__(self):
        self.responses = {}
        self.calls = []
        self.closed = False

    def add(self, url, content, mime="application/pdf"):
        self.responses[url] = FetchResult(url, content, mime, 200, headers={"etag": "synthetic"})

    async def fetch(self, url, **kwargs):
        self.calls.append(url)
        if url not in self.responses:
            raise AssertionError("Unexpected synthetic fetch; real network is forbidden.")
        return self.responses[url]

    async def aclose(self):
        self.closed = True


@pytest.fixture
async def services(tmp_path):
    created = []

    def factory(*, keep="documents", allow_local=True):
        root = tmp_path / str(len(created))
        inbox = root / "inbox"
        inbox.mkdir(parents=True)
        settings = Settings(db_path=root / "archive.db", document_root=inbox, browser=False,
                            keep_originals=keep)
        fetcher = ExactFetcher()
        crawler = CrawlerService(settings, allow_local_files=allow_local, fetcher=fetcher)
        created.append(crawler)
        return crawler, fetcher

    yield factory
    for crawler in created:
        await crawler.aclose()


def snapshot(crawler):
    with sqlite3.connect(crawler.settings.db_path) as connection:
        rows = connection.execute("SELECT url,payload,fetched_at FROM archive_pages").fetchall()
        fts = connection.execute("SELECT url,title,markdown FROM archive_fts").fetchall()
    return {"rows": rows, "fts": fts}


def stored(crawler, url=URL):
    with sqlite3.connect(crawler.settings.db_path) as connection:
        row = connection.execute("SELECT payload,fetched_at FROM archive_pages WHERE url=?", (url,)).fetchone()
    assert row
    return json.loads(row[0]), row[1]


def original_path(crawler, page):
    original = page["original"]
    return crawler.settings.db_path.parent / "originals" / original["sha256"][:2] / (original["sha256"] + "." + original["ext"])


def compact_bytes(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def selected(page, numbers, *, key="page_index"):
    return "\n\n".join(page["markdown"][slice(*page[key][str(number)])] for number in numbers)


async def test_pdf_url_windows_merge_once_keep_capture_and_fts(services):
    crawler, fetcher = services()
    raw = make_text_pdf(4, lambda n: f"Unique observation page {n}: 1.25 NOT 12.5.")
    fetcher.add(URL, raw)
    first = await crawler.parse_document(URL, pages="1-2")
    prior, timestamp = stored(crawler)
    path = original_path(crawler, prior)
    mtime = path.stat().st_mtime_ns
    assert first["markdown"].startswith("## Page 1\n") and first["full_text"] is False
    assert first["next_pages"] == first["next_extraction_pages"] == "3-4"
    assert first["range_next_pages"] is None
    second = await crawler.parse_document(URL, pages="3-4")
    page, after_timestamp = stored(crawler)
    assert second["markdown"].startswith("## Page 3\n") and "## Page 1\n" not in second["markdown"]
    assert second["page_window"] == "3-4" and second["coverage"]["status"] == "complete"
    assert second["cached"] is True
    assert fetcher.calls == [URL]
    assert timestamp == after_timestamp and prior["fetched_at"] == page["fetched_at"]
    assert prior["capture_id"] == page["capture_id"]
    assert page["original"]["sha256"] == hashlib.sha256(raw).hexdigest()
    assert crawler.originals.read(page["original"]) == raw and path.stat().st_mtime_ns == mtime
    assert len(page["page_index"]) == 4 and "not extracted" not in page["markdown"]
    database = snapshot(crawler)
    assert len(database["rows"]) == len(database["fts"]) == 1
    assert database["fts"][0][2] == page["markdown"]
    assert crawler.search_archive("observation")[0]["url"] == URL


async def test_default_long_pdf_partial_and_explicit_second_window(services):
    crawler, fetcher = services()
    fetcher.add(URL, make_text_pdf(301))
    first = await crawler.parse_document(URL)
    assert first["page_window"] == "1-300" and first["coverage"]["extracted"] == 300
    assert first["full_text"] is False and first["next_pages"] == "301"
    last = await crawler.parse_document(URL, pages="301")
    assert last["markdown"].startswith("## Page 301\n")
    assert last["coverage"]["status"] == "complete" and len(fetcher.calls) == 1


@pytest.mark.parametrize("kind", ["pdf", "epub"])
async def test_inbox_window_merge_is_offline_and_reuses_original(services, kind):
    crawler, fetcher = services()
    raw = make_text_pdf(4) if kind == "pdf" else make_epub(chapters=4)
    path = crawler.settings.document_root / f"synthetic.{kind}"
    path.write_bytes(raw)
    args1 = {"pages": "1-2"} if kind == "pdf" else {"chapters": "1-2"}
    args2 = {"pages": "3-4"} if kind == "pdf" else {"chapters": "3-4"}
    await crawler.parse_document(path.name, **args1)
    first, first_time = stored(crawler, path.as_uri())
    second = await crawler.parse_document(path.name, **args2)
    page, second_time = stored(crawler, path.as_uri())
    assert second["markdown"].startswith("## Page 3\n" if kind == "pdf" else "## [Chapter 3]")
    assert page["coverage"]["status"] == "complete" and first_time == second_time
    assert first["capture_id"] == page["capture_id"] and fetcher.calls == []
    assert crawler.originals.read(page["original"]) == raw and path.read_bytes() == raw


async def test_scrape_url_window_and_read_archive_do_not_refetch(services):
    crawler, fetcher = services()
    fetcher.add(URL, make_text_pdf(3))
    first = await crawler.scrape_url(URL, pages="1")
    assert first["next_pages"] == "2-3"
    second = await crawler.scrape_url(URL, pages="2-3")
    before = snapshot(crawler)
    response = crawler.read_archive(URL, pages="1-3")
    assert response["pages_returned"] == [1, 2, 3] and response["missing_pages"] == []
    assert "## Page 2\n" in response["markdown"] and second["coverage"]["status"] == "complete"
    assert snapshot(crawler) == before and fetcher.calls == [URL]


async def test_read_paper_partial_window_has_body_evidence_but_not_full_document(services):
    crawler, fetcher = services()
    fetcher.add(URL, make_text_pdf(4, lambda n: f"Page {n} {BODY}"))
    response = await crawler.read_paper(URL, pages="1-2")
    assert response["status"] == "read" and response["body_presence"] == "window_body_evidence"
    assert response["coverage"]["status"] == "partial" and response["document"]["full_text"] is False
    assert response["document"]["page_window"] == "1-2"
    next_window = await crawler.read_paper(URL, pages="3-4")
    assert next_window["status"] == "read" and fetcher.calls == [URL]


async def test_read_paper_partial_window_keeps_bad_quality_rejection(services):
    crawler, fetcher = services()
    glyph_text = "/ABC/DEF/GHI " * 400
    fetcher.add(URL, make_text_pdf(3, lambda n: glyph_text))
    response = await crawler.read_paper(URL, pages="1-2")
    assert response["status"] != "read"
    page, _ = stored(crawler)
    assert page["coverage"]["status"] == "partial" and page["full_text"] is False
    assert page["quality"]["body_usable"] is False
    assert "severe_glyph_name_runs" in page["quality"]["body_usable_reasons"]
    assert any("severe_glyph_name_runs" in attempt.get("body_usable_reasons", []) for attempt in response["attempts"])


@pytest.mark.parametrize("cached_kind", ["partial", "legacy_complete", "merged_complete"])
@pytest.mark.parametrize("selected", ["1", "2-3"])
async def test_read_paper_selected_window_uses_its_own_body_evidence(services, cached_kind, selected):
    crawler, fetcher = services()
    fetcher.add(URL, make_text_pdf(3, lambda n: "" if n == 1 else BODY))
    if cached_kind == "legacy_complete":
        await crawler.parse_document(URL)
    else:
        await crawler.parse_document(URL, pages="1-2")
        if cached_kind == "merged_complete":
            await crawler.parse_document(URL, pages="3")
    response = await crawler.read_paper(URL, pages=selected)
    if selected == "1":
        assert response["status"] != "read"
        assert all(attempt.get("chars", 0) < 100 for attempt in response["attempts"])
    else:
        assert response["status"] == "read"
        assert response["body_presence"] == "window_body_evidence"
        assert response["document"]["pages_returned"] == [2, 3]
        assert response["attempts"][-1]["chars"] == len(response["document"]["markdown"].strip())
    assert fetcher.calls == [URL]


async def test_complete_pdf_window_retains_explicit_full_text_rejection(services):
    crawler, fetcher = services()
    fetcher.add(URL, make_text_pdf(3, lambda n: BODY))
    await crawler.parse_document(URL)
    page, timestamp = stored(crawler)
    page["full_text"] = False
    crawler.archive.save(page, fetched_at=timestamp)
    response = await crawler.read_paper(URL, pages="1-2")
    assert response["status"] != "read"
    assert fetcher.calls == [URL]


async def test_different_raw_sha_keeps_independent_capture_and_original(services):
    crawler, fetcher = services()
    old_raw, fresh_raw = make_text_pdf(2, lambda n: "Oldversion " + str(n)), make_text_pdf(2, lambda n: "Newversion " + str(n))
    fetcher.add(URL, old_raw)
    await crawler.scrape_url(URL, pages="1")
    previous, _ = stored(crawler)
    old_path = original_path(crawler, previous)
    fetcher.add(URL, fresh_raw)
    await crawler.scrape_url(URL, pages="2", ttl_hours=0)
    current, _ = stored(crawler)
    assert list(current["page_index"]) == ["2"] and current["coverage"]["status"] == "partial"
    assert current["capture_id"] != previous["capture_id"]
    assert current["previous_originals"][-1] == previous["original"]
    assert current["document_captures"][-1]["capture"]["markdown"] == previous["markdown"]
    assert old_path.read_bytes() == old_raw and crawler.originals.read(current["original"]) == fresh_raw
    assert crawler.search_archive("Oldversion") == [] and crawler.search_archive("Newversion")
    assert len(snapshot(crawler)["rows"]) == len(snapshot(crawler)["fts"]) == 1


async def test_local_changed_bytes_start_another_capture(services):
    crawler, fetcher = services()
    path = crawler.settings.document_root / "changing.pdf"
    path.write_bytes(make_text_pdf(2, lambda n: "Local original " + str(n)))
    await crawler.parse_document(path.name, pages="1")
    previous, _ = stored(crawler, path.as_uri())
    path.write_bytes(make_text_pdf(2, lambda n: "Local replacement " + str(n)))
    await crawler.parse_document(path.name, pages="2")
    current, _ = stored(crawler, path.as_uri())
    assert previous["original"]["sha256"] != current["original"]["sha256"]
    assert list(current["page_index"]) == ["2"] and current["document_captures"]
    assert fetcher.calls == []


async def test_keep_originals_off_refetches_only_unextracted_ranges(services):
    crawler, fetcher = services(keep="off")
    fetcher.add(URL, make_text_pdf(2))
    await crawler.parse_document(URL, pages="1")
    await crawler.parse_document(URL, pages="1")
    assert fetcher.calls == [URL]
    await crawler.parse_document(URL, pages="2")
    page, _ = stored(crawler)
    assert fetcher.calls == [URL, URL] and page["original"]["stored"] is False
    assert not crawler.originals.root.exists() and page["coverage"]["status"] == "complete"


@pytest.mark.parametrize("condition", ["missing-file", "missing-reference", "invalid-reference"])
async def test_missing_original_or_reference_refetches_without_claiming_cached_extraction(services, condition):
    crawler, fetcher = services()
    fetcher.add(URL, make_text_pdf(2))
    await crawler.parse_document(URL, pages="1")
    prior, timestamp = stored(crawler)
    if condition == "missing-file":
        original_path(crawler, prior).unlink()
    else:
        if condition == "missing-reference":
            prior.pop("original")
        else:
            prior["original"] = {"stored": True, "sha256": "../outside", "size": 1, "ext": "pdf"}
        crawler.archive.save(prior, fetched_at=timestamp)
    response = await crawler.parse_document(URL, pages="2")
    page, _ = stored(crawler)
    assert len(fetcher.calls) == 2 and response["cached"] is False
    assert crawler.originals.read(page["original"]) == fetcher.responses[URL].content
    assert "## Page 2\n" in response["markdown"]


async def test_corrupt_immutable_original_reports_error_without_overwriting_evidence(services):
    crawler, fetcher = services()
    fetcher.add(URL, make_text_pdf(2))
    await crawler.parse_document(URL, pages="1")
    page, _ = stored(crawler)
    path = original_path(crawler, page)
    path.write_bytes(b"synthetic-corruption")
    before = snapshot(crawler)
    with pytest.raises(OSError, match="Existing original differs"):
        await crawler.parse_document(URL, pages="2")
    assert path.read_bytes() == b"synthetic-corruption" and snapshot(crawler) == before
    assert len(fetcher.calls) == 2


async def test_old_small_pdf_without_raw_reference_projects_known_pages(services):
    crawler, fetcher = services()
    page = parse_document_bytes(make_text_pdf(2), ".pdf")
    page.update(url=URL)
    crawler.archive.save(page)
    before = snapshot(crawler)
    response = await crawler.parse_document(URL, pages="2")
    assert response["markdown"].startswith("## Page 2\n") and response["pages_returned"] == [2]
    assert response["cached"] is True and fetcher.calls == [] and snapshot(crawler) == before


async def test_epub_url_windows_merge_and_archive_read_is_side_effect_free(services):
    crawler, fetcher = services()
    fetcher.add(EPUB_URL, make_epub(chapters=4, linear_no=3), "application/epub+zip")
    first = await crawler.parse_document(EPUB_URL, chapters="1-2")
    assert first["chapter_window"] == "1-2" and first["next_chapters"] == "3-4"
    second = await crawler.parse_document(EPUB_URL, chapters="3-4")
    page, _ = stored(crawler, EPUB_URL)
    assert second["markdown"].startswith("## [Chapter 3]") and "[linear=no]" in second["markdown"]
    assert page["coverage"]["status"] == "complete" and len(page["chapters"]) == 4
    before = snapshot(crawler)
    response = crawler.read_archive(EPUB_URL, chapters="2-3")
    assert response["chapters_returned"] == [2, 3] and response["missing_chapters"] == []
    assert response["markdown"] == selected(page, [2, 3], key="chapter_index")
    assert snapshot(crawler) == before and fetcher.calls == [EPUB_URL]


async def test_epub_range_response_budget_and_offset_continuation(services):
    crawler, fetcher = services()
    text = '<p>' + '한글 NOT −1.25 "원문". ' * 7000 + '</p>'
    compressed = make_epub(chapters=2, texts=[text, '<p>Last source chapter.</p>'])
    raw = BytesIO()
    with ZipFile(BytesIO(compressed)) as source, ZipFile(raw, "w", compression=ZIP_STORED) as target:
        for entry in source.infolist():
            target.writestr(entry.filename, source.read(entry))
    fetcher.add(EPUB_URL, raw.getvalue(), "application/epub+zip")
    response = await crawler.parse_document(EPUB_URL, chapters="1")
    assert compact_bytes(response) <= 48 * 1024
    assert response["truncated"] and response["next_offset"] is not None
    assert response["next_chapters"] == response["next_extraction_chapters"] == "2"
    assert response["range_next_chapters"] == "1"
    page, _ = stored(crawler, EPUB_URL)
    before = snapshot(crawler)
    assert response["next_offset"] == len(response["markdown"])
    pieces, offset = [response["markdown"]], response["next_offset"]
    while True:
        view = crawler.read_archive(EPUB_URL, chapters="1", offset=offset, max_chars=40000)
        assert compact_bytes(view) <= 48 * 1024
        pieces.append(view["markdown"])
        if view["next_offset"] is None:
            break
        assert view["next_offset"] > offset
        offset = view["next_offset"]
    assert ''.join(pieces) == selected(page, [1], key="chapter_index")
    assert snapshot(crawler) == before and fetcher.calls == [EPUB_URL]


@pytest.mark.parametrize("arguments", [{"pages": "0"}, {"pages": "1-301"}, {"pages": "1", "chapters": "1"}])
async def test_invalid_range_is_rejected_before_fetch(services, arguments):
    crawler, fetcher = services()
    with pytest.raises(ValueError):
        await crawler.parse_document(URL, **arguments)
    assert fetcher.calls == [] and snapshot(crawler)["rows"] == []


async def test_ranges_require_matching_document_kind_and_http_rejects_local(services):
    crawler, fetcher = services(allow_local=False)
    fetcher.add(URL, make_text_pdf(2))
    fetcher.add(EPUB_URL, make_epub(), "application/epub+zip")
    for url, kwargs in [(URL, {"chapters": "1"}), (EPUB_URL, {"pages": "1"})]:
        with pytest.raises(ValueError, match="pages requires PDF"):
            await crawler.parse_document(url, **kwargs)
    with pytest.raises(ValueError, match="HTTP"):
        await crawler.parse_document("synthetic.pdf", pages="1")

async def test_pdf_range_response_budget_and_offset_continuation(services):
    crawler, fetcher = services()
    text = 'Escaped \\"literal\\" numeric 1.25 NOT 12.5. ' * 3000
    fetcher.add(URL, make_text_pdf(3, lambda n: text))
    response = await crawler.parse_document(URL, pages="1")
    assert compact_bytes(response) <= 48 * 1024
    assert response["truncated"] and response["next_offset"] is not None
    assert response["next_pages"] == response["next_extraction_pages"] == "2-3"
    assert response["range_next_pages"] == "1"
    page, _ = stored(crawler)
    before = snapshot(crawler)
    assert response["next_offset"] == len(response["markdown"])
    pieces, offset = [response["markdown"]], response["next_offset"]
    while True:
        view = crawler.read_archive(URL, pages="1", offset=offset, max_chars=40000)
        assert compact_bytes(view) <= 48 * 1024
        pieces.append(view["markdown"])
        if view["next_offset"] is None:
            break
        assert view["next_offset"] > offset
        offset = view["next_offset"]
    assert ''.join(pieces) == selected(page, [1])
    assert snapshot(crawler) == before and fetcher.calls == [URL]


async def test_archive_missing_pages_and_chapters_never_trigger_extraction(services):
    crawler, fetcher = services()
    fetcher.add(URL, make_text_pdf(3))
    fetcher.add(EPUB_URL, make_epub(), "application/epub+zip")
    await crawler.parse_document(URL, pages="1")
    await crawler.parse_document(EPUB_URL, chapters="1")
    before = snapshot(crawler)
    pdf = crawler.read_archive(URL, pages="2-3")
    epub = crawler.read_archive(EPUB_URL, chapters="2-3")
    assert pdf["missing_pages"] == [2, 3] and pdf["pages_returned"] == []
    assert epub["missing_chapters"] == [2, 3] and epub["chapters_returned"] == []
    assert pdf["extraction_required"] and epub["extraction_required"]
    assert snapshot(crawler) == before and fetcher.calls == [URL, EPUB_URL]


@pytest.mark.parametrize("guard", ["quality", "content_scope"])
async def test_read_paper_partial_coverage_does_not_retire_explicit_rejection(services, guard):
    crawler, fetcher = services()
    fetcher.add(URL, make_text_pdf(3, lambda n: BODY))
    await crawler.parse_document(URL, pages="1-2")
    page, timestamp = stored(crawler)
    if guard == "quality":
        page["quality"].update(body_usable=False, body_usable_reasons=["reviewed_extraction_hold"])
    else:
        page["content_scope"] = "cover_metadata_only"
    crawler.archive.save(page, fetched_at=timestamp)
    response = await crawler.read_paper(URL, pages="1-2")
    assert response["status"] != "read" and fetcher.calls == [URL]

async def test_cached_original_extension_preserves_registered_bibliography(services):
    crawler, fetcher = services()
    record = {"title": "Resolved synthetic book", "authors": ["Fixture Author"], "year": 2020,
              "url": URL, "fulltext_url": URL, "identifiers": {}, "sources": ["fixture-provider"]}
    crawler._remember_bibliography([record])
    fetcher.add(URL, make_text_pdf(2))
    await crawler.parse_document(URL, pages="1")
    first, timestamp = stored(crawler)
    await crawler.parse_document(URL, pages="2")
    merged, after_timestamp = stored(crawler)
    assert first["title"] == merged["title"] == record["title"]
    assert first["authors"] == merged["authors"] == record["authors"]
    assert first["bibliographic_source"] == merged["bibliographic_source"]
    for field in ("title_provenance", "author_provenance", "bibliographic_injections", "bibliographic_link"):
        assert first[field] == merged[field]
    assert timestamp == after_timestamp and fetcher.calls == [URL]
