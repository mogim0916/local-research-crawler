from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import sqlite3

import pytest

from local_crawler.archive import Archive
from local_crawler.documents import (DocumentParseError, document_index, extract_pdf_window,
                                     indexed_blocks, parse_document_bytes, parse_range)
from local_crawler.response_projection import project_archive_response
from test_documents import make_pdf


def window(first, last, *, digest="a" * 64, total=900):
    blocks = {str(n): f"## Page {n}\n\nSource {n} numeric 1.25 NOT 12.5" for n in range(first, last + 1)}
    text, index = indexed_blocks(blocks, total)
    return {"url": "https://example.org/book.pdf", "title": "Synthetic book", "engine": "pypdf",
            "markdown": text, "page_index": index, "page_count": total, "page_window": f"{first}-{last}",
            "windows": [f"{first}-{last}"], "original": {"sha256": digest, "stored": False, "size": 10, "ext": "pdf"}}


@pytest.mark.parametrize("value", ["0", "-1", "4-3", "1-301", "1,3", "1-2-3", "1-3001", True, 1, "1--2", "1 - 2"])
def test_range_rejects_invalid(value):
    with pytest.raises(DocumentParseError, match="invalid_range"):
        parse_range(value, 900)


def test_900_page_pdf_windows_and_quality_preserve_numbers():
    content = make_pdf(*(f"Marker page {n} x=1.25 NOT 12.5" for n in range(1, 901)))
    default = parse_document_bytes(content, ".pdf")
    assert default["page_window"] == "1-300"
    assert default["next_pages"] == "301-600"
    assert default["coverage"]["extracted"] == 300
    assert default["full_text"] is False
    last = extract_pdf_window(content, 601, 900)
    assert last["quality"]["text_page_coverage_ratio"] == 1
    assert last["quality"]["document_coverage_ratio"] == 0.333333
    assert "## Page 900" in last["markdown"] and "x=1.25 NOT 12.5" in last["markdown"]
    assert "Marker page 600 " not in last["markdown"]
    clipped = parse_document_bytes(content, ".pdf", pages="899-999")
    assert clipped["page_window"] == "899-900" and any("clipped" in w for w in clipped["warnings"])


def test_default_small_pdf_matches_old_path_without_new_fields():
    result = parse_document_bytes(make_pdf("One", None, "Three"), ".pdf")
    assert "page_index" not in result and "coverage" not in result and "page_window" not in result
    assert result["markdown"] == "## Page 1\n\nOne\n\n## Page 3\n\nThree"
    index = document_index(result)
    assert result["markdown"][slice(*index["3"])] == "## Page 3\n\nThree"
    selected = project_archive_response(result, pages="2-3")
    assert selected["pages_returned"] == [2, 3] and selected["missing_pages"] == []


def test_document_too_long_is_not_partial():
    with pytest.raises(DocumentParseError, match="document_too_long"):
        parse_document_bytes(make_pdf(*(["x"] * 3001)), ".pdf")


def test_merge_concurrent_atomic_timestamp_and_search(tmp_path):
    archive = Archive(tmp_path / "archive.db")
    first = window(1, 300)
    first["bibliographic_source"] = {"provider": "test", "id": "verified-record"}
    archive.merge_document_window(first, fetched_at=123)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(archive.merge_document_window, [window(301, 600), window(601, 900)]))
    with sqlite3.connect(archive.path) as connection:
        row = connection.execute("SELECT payload,fetched_at FROM archive_pages").fetchone()
        assert connection.execute("SELECT count(*) FROM archive_fts").fetchone()[0] == 1
    page = json.loads(row[0])
    assert row[1] == 123 and page["coverage"] == {"status": "complete", "extracted": 900, "total": 900, "ratio": 1}
    assert page["bibliographic_source"] == first["bibliographic_source"]
    assert "not extracted" not in page["markdown"]
    assert len(page["page_index"]) == 900 and page["next_pages"] is None
    assert archive.search("numeric")


def test_changed_original_keeps_capture_and_page_revision(tmp_path):
    archive = Archive(tmp_path / "a.db")
    old = archive.merge_document_window(window(1, 1, total=3), fetched_at=100)
    revised = window(1, 2, total=3)
    revised["markdown"] = revised["markdown"].replace("Source 1", "SOURCE 1")
    merged = archive.merge_document_window(revised)
    assert merged["page_revisions"][0]["previous_markdown"] == old["markdown"][slice(*old["page_index"]["1"])]
    fresh = archive.merge_document_window(window(3, 3, total=3, digest="b" * 64), fetched_at=200)
    assert list(fresh["page_index"]) == ["3"]
    assert fresh["previous_originals"][0]["sha256"] == "a" * 64
    assert fresh["document_captures"][0]["capture"]["markdown"] == merged["markdown"]
    assert fresh["capture_id"] != merged["capture_id"]


def test_cached_extraction_cannot_replace_newer_original(tmp_path):
    archive = Archive(tmp_path / "a.db")
    stale = window(1, 1, total=3)
    archive.merge_document_window(stale, fetched_at=100)
    fresh = archive.merge_document_window(window(3, 3, total=3, digest="b" * 64), fetched_at=200)
    with pytest.raises(DocumentParseError, match="original_capture_changed"):
        archive.merge_document_window(stale)
    with sqlite3.connect(archive.path) as connection:
        payload, timestamp = connection.execute("SELECT payload,fetched_at FROM archive_pages").fetchone()
        assert json.loads(payload) == fresh and timestamp == 200
        assert connection.execute("SELECT markdown FROM archive_fts").fetchone()[0] == fresh["markdown"]


@pytest.mark.parametrize("method", ["save", "save_capture"])
def test_full_capture_keeps_existing_extraction_revisions(tmp_path, method):
    archive = Archive(tmp_path / "a.db")
    archive.merge_document_window(window(1, 1, total=3), fetched_at=100)
    revised = window(1, 2, total=3)
    revised["markdown"] = revised["markdown"].replace("Source 1", "SOURCE 1")
    before = archive.merge_document_window(revised)
    full = window(1, 3, total=3)
    full.pop("page_index")
    full.pop("page_window")
    getattr(archive, method)(full, fetched_at=200)
    stored = archive.get(full["url"], 10**12)
    for key in ("page_revisions", "document_revisions"):
        assert stored[key][:len(before[key])] == before[key]
    assert stored["document_revisions"][-1]["markdown"] == before["markdown"]


def test_legacy_empty_only_window_is_extracted_without_invented_text():
    page = parse_document_bytes(make_pdf("One", None, "Three"), ".pdf")
    selected = project_archive_response(page, pages="2")
    assert selected["pages_returned"] == [2] and selected["missing_pages"] == []
    assert selected["markdown"] == "" and not selected.get("extraction_required")


def test_merge_over_limit_rolls_back_both_payload_and_fts(tmp_path):
    archive = Archive(tmp_path / "a.db")
    before = archive.merge_document_window(window(1, 1), fetched_at=10)
    too_big = window(2, 2)
    too_big["markdown"] = "z" * 6_000_001
    too_big["page_index"] = {"2": [0, 6_000_001]}
    with pytest.raises(DocumentParseError, match="document_output_limit"):
        archive.merge_document_window(too_big)
    with sqlite3.connect(archive.path) as connection:
        after = json.loads(connection.execute("SELECT payload FROM archive_pages").fetchone()[0])
        assert after == before
        assert connection.execute("SELECT markdown FROM archive_fts").fetchone()[0] == before["markdown"]


def test_projection_budget_pagination_missing_and_no_mutation():
    page = window(1, 1, total=3)
    block = "## Page 1\n\n" + "한글\\\"" * 20_000
    page["markdown"], page["page_index"] = indexed_blocks({"1": block, "3": "## Page 3\n\nLast"}, 3)
    digest = sha256(json.dumps(page, ensure_ascii=False).encode()).hexdigest()
    result = project_archive_response(page, pages="1-3", max_chars=40_000)
    assert len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode()) <= 48 * 1024
    assert result["truncated"] and result["next_pages"] == "1-3"
    assert result["missing_pages"] == [2]
    offset, pieces = 0, []
    while True:
        response = project_archive_response(page, pages="1-3", offset=offset, max_chars=40_000)
        pieces.append(response["markdown"])
        if response["next_offset"] is None:
            break
        offset = response["next_offset"]
    assert "".join(pieces) == block + "\n\n## Page 3\n\nLast"
    assert sha256(json.dumps(page, ensure_ascii=False).encode()).hexdigest() == digest

def test_same_original_recomputes_quality_and_does_not_inherit_review(tmp_path):
    archive = Archive(tmp_path / "a.db")
    content = make_pdf("a" * 10, "b" * 10)
    first = parse_document_bytes(content, ".pdf", pages="1")
    first.update(url="https://example.org/quality.pdf", original={"sha256": "c" * 64})
    first["quality"]["reviewed_extraction_findings"] = [{"reason": "old reviewed finding"}]
    first["warnings"].append("old reviewed finding")
    archive.merge_document_window(first, fetched_at=50)
    second = parse_document_bytes(content, ".pdf", pages="2")
    second.update(url=first["url"], original=first["original"])
    merged = archive.merge_document_window(second)
    assert len(merged["page_text_metrics"]) == 2
    assert merged["quality"]["text_page_coverage_ratio"] == 1
    assert merged["quality"]["document_coverage_ratio"] == 1
    assert "reviewed_extraction_findings" not in merged["quality"]
    assert merged["document_revisions"][0]["quality"]["reviewed_extraction_findings"]


def test_prior_legacy_small_pdf_can_merge_without_losing_extracted_pages(tmp_path):
    archive = Archive(tmp_path / "a.db")
    content = make_pdf("One", "Two", "Three")
    first = parse_document_bytes(content, ".pdf")
    first.update(url="https://example.org/small.pdf", original={"sha256": "d" * 64})
    archive.save(first, fetched_at=20)
    current = parse_document_bytes(content, ".pdf", pages="2")
    current.update(url=first["url"], original=first["original"])
    merged = archive.merge_document_window(current)
    assert merged["coverage"]["extracted"] == 3 and "One" in merged["markdown"] and "Three" in merged["markdown"]


def test_pdf_prior_quality_signal_stays_after_clean_second_window(tmp_path):
    archive = Archive(tmp_path / "a.db")
    first = window(1, 1, total=2)
    block = "## Page 1\n\n" + "\ufffd" * 100
    first["markdown"], first["page_index"] = indexed_blocks({"1": block}, 2)
    archive.merge_document_window(first, fetched_at=10)
    merged = archive.merge_document_window(window(2, 2, total=2))
    assert merged["quality"]["body_usable"] is False
    assert "severe_replacement_characters" in merged["quality"]["body_usable_reasons"]
    assert merged["full_text"] is False
    repaired = window(1, 1, total=2)
    final = archive.merge_document_window(repaired)
    assert "severe_replacement_characters" not in final["quality"]["body_usable_reasons"]
    assert "\ufffd" in final["page_revisions"][0]["previous_markdown"]

def test_explicit_fresh_fetch_timestamp_is_distinct_from_cached_reprocessing(tmp_path):
    archive = Archive(tmp_path / "a.db")
    first = window(1, 1)
    first["fetched_at"] = "original timestamp"
    archive.merge_document_window(first, fetched_at=10)
    fresh = window(2, 2)
    fresh["fetched_at"] = "fresh timestamp"
    result = archive.merge_document_window(fresh, fetched_at=30)
    assert result["fetched_at"] == "fresh timestamp"
    with sqlite3.connect(archive.path) as connection:
        assert connection.execute("SELECT fetched_at FROM archive_pages").fetchone()[0] == 30
