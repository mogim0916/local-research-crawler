"""Long PDFs through the service: windows, one archive record, raw cache (v0.4 W2 acceptance)."""

import json
import os
import time

import pytest
from pdf_factory import make_text_pdf
from test_service import FakeFetcher

from local_crawler.config import MIB, Settings
from local_crawler.longdoc import RawCache, merge_window, page_chunks, sha256_hex
from local_crawler.service import CrawlerService

URL = "https://example.com/books/long.pdf"


@pytest.fixture(scope="module")
def book_900():
    return make_text_pdf(900)


def make_crawler(tmp_path, content=None, **settings):
    fetcher = FakeFetcher()
    if content is not None:
        fetcher.add(URL, content, "application/pdf")
    crawler = CrawlerService(Settings(db_path=tmp_path / "archive.db", document_root=tmp_path,
                                      **settings), fetcher=fetcher)
    return crawler, fetcher


async def read_all(crawler, order):
    results = []
    for pages in order:
        results.append(await crawler.scrape_url(URL, pages=pages))
    return results


async def test_900_pages_in_windows_make_one_archive_record(tmp_path, book_900):
    crawler, fetcher = make_crawler(tmp_path, book_900)
    first, second, third = await read_all(crawler, [None, "301-600", "601-900"])
    assert [item["next_pages"] for item in (first, second, third)] == ["301-600", "601-900", None]
    assert [item["archive"]["stored_pages"] for item in (first, second, third)] == [
        "1-300 of 900", "1-600 of 900", "1-900 of 900"]
    assert third["archive"]["next_unread_pages"] is None
    # The PDF was downloaded once; later windows reused the verified raw cache.
    assert fetcher.downloaded == [URL]
    record = crawler.archive.get(URL, 3600)
    assert record["stored_ranges"] == [[1, 900]] and record["complete_document"] is True
    assert record["markdown"].count("## Page ") == 900
    assert len(record["pdf_windows"]) == 3
    assert len({window["source_sha256"] for window in record["pdf_windows"]}) == 1
    page = crawler.read_archive(URL, page=750, max_chars=500)
    assert page["markdown"].startswith("## Page 750\n\nSynthetic page 750 marker-750")
    assert page["page_hint"]["stored_ranges"] == [[1, 900]]
    hits = crawler.search_archive("marker", 5)
    assert hits[0]["stored_pages"] == "1-900 of 900"


async def test_window_order_does_not_change_the_archived_text(tmp_path, book_900):
    forward, _ = make_crawler(tmp_path / "a", book_900)
    backward, _ = make_crawler(tmp_path / "b", book_900)
    await read_all(forward, ["1-300", "301-600", "601-900"])
    await read_all(backward, ["601-900", "1-300", "301-600"])
    assert forward.archive.get(URL, 3600)["markdown"] == backward.archive.get(URL, 3600)["markdown"]


async def test_stored_window_is_served_from_the_archive(tmp_path, book_900):
    crawler, fetcher = make_crawler(tmp_path, book_900)
    await read_all(crawler, [None, "301-600"])
    fetcher.responses.clear()  # no network is needed for stored pages
    again = await crawler.scrape_url(URL, pages="350-360")
    assert again["cached"] is True
    assert again["page_window"] == {"start": 350, "end": 360, "size": 300}
    assert again["markdown"].startswith("## Page 350\n\n") and "## Page 361" not in again["markdown"]
    assert again["next_pages"] == "361-660"


async def test_unread_page_in_read_archive_names_the_window_to_read(tmp_path, book_900):
    crawler, _ = make_crawler(tmp_path, book_900)
    await crawler.scrape_url(URL)
    with pytest.raises(ValueError, match='not archived yet; read it with pages="750-900"'):
        crawler.read_archive(URL, page=750)
    with pytest.raises(ValueError, match="beyond this PDF's 900 pages"):
        crawler.read_archive(URL, page=901)


async def test_changed_source_is_reported_not_merged(tmp_path, book_900):
    crawler, fetcher = make_crawler(tmp_path, book_900, raw_cache_mb=0)
    await crawler.scrape_url(URL)
    fetcher.add(URL, make_text_pdf(900, lambda n: f"Revised page {n}"), "application/pdf")
    changed = await crawler.scrape_url(URL, pages="301-600")
    assert changed["archive"] == {"archived": False, "reason": "source_changed",
                                  "stored_pages": "1-300 of 900", "next_unread_pages": "301-600"}
    assert "Revised page 301" in changed["markdown"]
    record = crawler.archive.get(URL, 3600)
    assert record["stored_ranges"] == [[1, 300]] and "Revised" not in record["markdown"]
    # An explicit refresh replaces the stored capture with the new edition.
    refreshed = await crawler.scrape_url(URL, pages="301-600", ttl_hours=0)
    assert refreshed["archive"]["archived"] is True
    assert crawler.archive.get(URL, 3600)["stored_ranges"] == [[301, 600]]


async def test_short_pdf_keeps_the_whole_document_record(tmp_path):
    crawler, _ = make_crawler(tmp_path, make_text_pdf(5))
    result = await crawler.scrape_url(URL)
    assert "archive" not in result and result["next_pages"] is None
    record = crawler.archive.get(URL, 3600)
    assert "pdf_windows" not in record and record["markdown"].count("## Page ") == 5
    # A page range on a stored short PDF is a view of that record.
    view = await crawler.scrape_url(URL, pages="2-3")
    assert view["cached"] is True and view["markdown"].count("## Page ") == 2
    assert crawler.read_archive(URL, page=4)["markdown"].startswith("## Page 4\n\n")


async def test_pages_on_html_is_ignored_with_a_warning(tmp_path):
    crawler, fetcher = make_crawler(tmp_path)
    fetcher.add("https://example.com/article", b"<html><head><title>T</title></head><body><main>"
                + b"<p>Readable article text that is long enough to keep.</p>" * 20 + b"</main></body></html>")
    result = await crawler.scrape_url("https://example.com/article", pages="2-3")
    assert any("pages applies only to PDF" in warning for warning in result["warnings"])


async def test_invalid_pages_fail_before_any_request(tmp_path, book_900):
    crawler, fetcher = make_crawler(tmp_path, book_900)
    with pytest.raises(ValueError, match="pages must look like"):
        await crawler.scrape_url(URL, pages="ten")
    with pytest.raises(ValueError, match="pages must look like"):
        await crawler.read_paper("10.1234/example", pages="0-5")
    assert fetcher.calls == []


async def test_local_inbox_pdf_reads_windows(tmp_path):
    crawler, _ = make_crawler(tmp_path)
    (tmp_path / "book.pdf").write_bytes(make_text_pdf(320))
    first = await crawler.parse_document("book.pdf")
    second = await crawler.parse_document("book.pdf", pages=first["next_pages"])
    assert second["archive"]["stored_pages"] == "1-320 of 320"
    (tmp_path / "notes.docx").write_bytes(b"PK\x03\x04")
    with pytest.raises(ValueError, match="only to PDF"):
        await crawler.parse_document("notes.docx", pages="1-2")


async def test_archive_doc_limit_returns_the_window_unarchived(tmp_path, book_900, monkeypatch):
    from local_crawler import service as service_module

    monkeypatch.setattr(service_module, "ARCHIVE_MAX_DOC_CHARS", 1000)
    crawler, _ = make_crawler(tmp_path, book_900)
    result = await crawler.scrape_url(URL)
    assert result["archive"]["archived"] is False and result["archive"]["reason"] == "archive_doc_limit"
    assert crawler.archive.get(URL, 3600) is None


def test_merge_keeps_stored_pages_on_overlap():
    def window(start, end, text):
        parts = [f"## Page {n}\n\n{text} {n}" for n in range(start, end + 1)]
        offsets, position = [], 0
        for index, part in enumerate(parts):
            position += 2 if index else 0
            offsets.append([start + index, position])
            position += len(part)
        return {"markdown": "\n\n".join(parts), "page_offsets": offsets, "page_count": 20,
                "page_window": {"start": start, "end": end, "size": 10}, "engine": "pypdf",
                "quality": {"body_usable_reasons": []}, "warnings": []}

    first = merge_window(None, window(1, 10, "old"), source_sha256="a" * 64, fetched_at="t1", window_pages=10)
    merged = merge_window(first, window(5, 14, "new"), source_sha256="a" * 64, fetched_at="t2", window_pages=10)
    chunks = page_chunks(merged)
    assert chunks[5].endswith("old 5") and chunks[11].endswith("new 11")
    assert merged["stored_ranges"] == [[1, 14]] and merged["next_pages"] == "15-20"


def test_raw_cache_verifies_expires_and_evicts(tmp_path):
    cache = RawCache(tmp_path / "raw", max_bytes=3 * MIB, ttl_seconds=60)
    blob = b"%PDF-" + os.urandom(MIB)
    digest = cache.put("https://a/1.pdf", final_url="https://a/1.pdf", content_type="application/pdf",
                       content=blob, fetched_at=time.time())
    assert digest == sha256_hex(blob)
    assert cache.get("https://a/1.pdf")[0] == blob
    assert cache.get("https://a/other.pdf") is None
    # A damaged copy is discarded instead of being parsed.
    (tmp_path / "raw" / f"{digest}.pdf").write_bytes(b"tampered")
    assert cache.get("https://a/1.pdf") is None
    assert not (tmp_path / "raw" / f"{digest}.pdf").exists()
    # Expired copies go first; then the least recently used beyond the size cap.
    old = cache.put("https://a/old.pdf", final_url="x", content_type="application/pdf",
                    content=b"%PDF-old" + os.urandom(MIB), fetched_at=time.time() - 120)
    assert cache.get("https://a/old.pdf") is None
    names = []
    for index in range(4):
        names.append(cache.put(f"https://a/{index}.pdf", final_url="x", content_type="application/pdf",
                               content=b"%PDF-" + os.urandom(MIB), fetched_at=time.time()))
        time.sleep(0.01)
    remaining = {path.stem for path in (tmp_path / "raw").glob("*.pdf")}
    assert old not in remaining and names[-1] in remaining and len(remaining) <= 2
    # Only the cache's own digest-named files are ever removed.
    keep = tmp_path / "raw" / "notes.txt"
    keep.write_text("not a cache file", encoding="utf-8")
    cache.evict()
    assert keep.exists()


def test_raw_cache_index_cannot_point_outside_the_cache(tmp_path):
    cache = RawCache(tmp_path / "raw", max_bytes=MIB, ttl_seconds=60)
    cache.put("https://a/1.pdf", final_url="x", content_type="application/pdf", content=b"%PDF-1",
              fetched_at=time.time())
    index = next((tmp_path / "raw" / "index").glob("*.json"))
    index.write_text(json.dumps({"url": "https://a/1.pdf", "sha256": "../../etc/passwd"}), encoding="utf-8")
    assert cache.get("https://a/1.pdf") is None


def test_disabled_raw_cache_stores_nothing(tmp_path):
    cache = RawCache(tmp_path / "raw", max_bytes=0, ttl_seconds=60)
    assert cache.put("https://a/1.pdf", final_url="x", content_type="application/pdf", content=b"%PDF-1",
                     fetched_at=time.time()) is None
    assert not (tmp_path / "raw").exists()


async def test_read_paper_judges_and_reports_the_requested_window(tmp_path):
    body = ("Chapter text about the May Fourth movement and Lu Xun. " * 12)
    crawler, _ = make_crawler(tmp_path, make_text_pdf(336, lambda n: body + f"marker-{n}"))
    late = await crawler.read_paper(URL, pages="301-336")
    assert late["status"] == "read"
    assert (late["page_count"], late["page_window"]["start"], late["next_pages"]) == (336, 301, None)
    assert late["document"]["archive"]["next_unread_pages"] == "1-300"
    first = await crawler.read_paper(URL)
    assert first["page_window"] == {"start": 1, "end": 300, "size": 300} and first["next_pages"] == "301-336"
    assert first["document"]["archive"]["stored_pages"] == "1-336 of 336"
