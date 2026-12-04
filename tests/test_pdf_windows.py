"""Long PDFs are read in page windows (v0.4 W2-1/W2-2)."""

import itertools
import time

import pytest
from pdf_factory import make_blank_pdf, make_text_pdf

from local_crawler import documents
from local_crawler.documents import DocumentParseError, parse_document_bytes, parse_page_spec


@pytest.fixture(scope="module")
def book_900():
    return make_text_pdf(900)


def _window(book, pages=None, **kwargs):
    return parse_document_bytes(book, ".pdf", pages=pages, **kwargs)


def test_900_page_pdf_reads_in_three_windows_with_a_next_pages_chain(book_900):
    pages, seen = None, []
    for _ in range(4):
        result = _window(book_900, pages)
        seen.append(result)
        pages = result["next_pages"]
        if pages is None:
            break
    assert [item["page_window"]["start"] for item in seen] == [1, 301, 601]
    assert [item["page_window"]["end"] for item in seen] == [300, 600, 900]
    assert [item["next_pages"] for item in seen] == ["301-600", "601-900", None]
    for item in seen:
        assert item["page_count"] == 900
        assert item["windows_total"] == 3
        assert item["complete"] is True
        assert item["failed_pages"] == []
        assert item["quality"]["text_page_coverage_ratio"] == 1.0
        assert "truncated_reason" not in item
    # Headings keep absolute page numbers and nothing is skipped or repeated.
    text = "\n\n".join(item["markdown"] for item in seen)
    for number in (1, 300, 301, 600, 601, 900):
        assert f"## Page {number}\n\nSynthetic page {number} marker-{number}" in text
    assert text.count("## Page ") == 900
    assert "covers PDF pages 301-600 of 900; read pages 601-900 next." in " ".join(seen[1]["warnings"])


def test_page_offsets_point_at_each_page_heading(book_900):
    result = _window(book_900, "301-310")
    markdown = result["markdown"]
    assert [number for number, _ in result["page_offsets"]] == list(range(301, 311))
    for number, offset in result["page_offsets"]:
        assert markdown[offset:].startswith(f"## Page {number}\n\n")


@pytest.mark.parametrize(("spec", "window", "next_pages"), [
    ("301", (301, 301), "302-601"),
    ("850-", (850, 900), None),
    ("890-2000", (890, 900), None),
    ("10-20", (10, 20), "21-320"),
    ("1-10", (1, 10), "11-310"),
])
def test_page_specs_clamp_to_the_document(book_900, spec, window, next_pages):
    result = _window(book_900, spec)
    assert (result["page_window"]["start"], result["page_window"]["end"]) == window
    assert result["next_pages"] == next_pages


def test_page_range_beyond_the_document_names_the_real_page_count(book_900):
    with pytest.raises(DocumentParseError, match="starts at 901, but this PDF has 900 pages"):
        _window(book_900, "901-950")


def test_one_read_never_exceeds_the_window_size(book_900):
    result = _window(book_900, "1-900")
    assert result["page_window"] == {"start": 1, "end": 300, "size": 300}
    assert result["next_pages"] == "301-600"
    narrow = _window(book_900, "1-60", window_pages=50)
    assert narrow["page_window"]["end"] == 50 and narrow["next_pages"] == "51-100"


@pytest.mark.parametrize("bad", ["0", "abc", "5-3", "-5", "1--2", "1,2", " ", 7])
def test_invalid_page_specs_are_rejected(bad):
    with pytest.raises(ValueError):
        parse_page_spec(bad)


def test_pages_on_docx_is_rejected():
    with pytest.raises(DocumentParseError, match="only to PDF"):
        parse_document_bytes(b"PK\x03\x04", ".docx", pages="1-2")


def test_document_page_cap_rejects_longer_pdfs():
    pdf = make_text_pdf(31)
    with pytest.raises(DocumentParseError, match="exceeds the 30-page Lite limit"):
        parse_document_bytes(pdf, ".pdf", max_pages=30, window_pages=10)


def test_default_document_cap_is_2000_pages(monkeypatch):
    assert documents.MAX_PDF_PAGES == 2000
    monkeypatch.setattr(documents, "MAX_PDF_PAGES", 20)
    with pytest.raises(DocumentParseError, match="exceeds the 20-page Lite limit"):
        parse_document_bytes(make_text_pdf(21), ".pdf")


def test_time_budget_ends_a_window_early_and_resumes_from_the_stop_page():
    ticks = itertools.count()

    def clock():
        # Each check costs one "second"; the budget allows the first few pages only.
        return float(next(ticks))

    pdf = make_text_pdf(40)
    result = parse_document_bytes(pdf, ".pdf", pages="1-", window_pages=30,
                                  window_seconds=5, clock=clock)
    assert result["complete"] is False
    assert result["truncated_reason"] == "time_budget"
    end = result["page_window"]["end"]
    assert 1 <= end < 30
    assert result["next_pages"] == f"{end + 1}-{end + 30}"
    resumed = parse_document_bytes(pdf, ".pdf", pages=result["next_pages"], window_pages=30)
    assert resumed["page_window"]["start"] == end + 1
    assert f"## Page {end + 1}\n" in resumed["markdown"]


def test_short_documents_keep_the_whole_document_contract():
    result = parse_document_bytes(make_text_pdf(3), ".pdf")
    assert result["page_window"] == {"start": 1, "end": 3, "size": 300}
    assert result["next_pages"] is None and result["complete"] is True
    assert not any("covers PDF pages" in warning for warning in result["warnings"])


def test_failed_page_in_a_window_is_listed_not_hidden(monkeypatch, book_900):
    original = documents._extract_pdf_page

    def failing(page, number, budget):
        if number == 305:
            raise DocumentParseError(f"PDF parser_limit_reached or incomplete form on page {number}: test")
        return original(page, number, budget)

    monkeypatch.setattr(documents, "_extract_pdf_page", failing)
    result = _window(book_900, "301-600")
    assert result["failed_pages"] == [{"page": 305, "code": "page_parse_limit"}]
    assert "## Page 305\n" not in result["markdown"]
    assert "## Page 306\n" in result["markdown"]
    assert result["quality"]["coverage_status"] == "pages_without_extracted_text"
    assert any("pages 305;" in warning for warning in result["warnings"])
    # One page in 300 is below the review threshold; a long failing run is not.
    assert "many_failed_pages" not in result["quality"]["body_usable_reasons"]


def test_many_failed_pages_block_the_window_as_full_text(monkeypatch, book_900):
    original = documents._extract_pdf_page

    def failing(page, number, budget):
        if 320 <= number < 345:
            raise DocumentParseError("PDF parser_limit_reached or incomplete form: test")
        return original(page, number, budget)

    monkeypatch.setattr(documents, "_extract_pdf_page", failing)
    result = _window(book_900, "301-600")
    assert len(result["failed_pages"]) == 25
    assert "many_failed_pages" in result["quality"]["body_usable_reasons"]
    assert result["full_text"] is False


def test_window_of_only_failed_pages_raises_the_first_failure(monkeypatch, book_900):
    def failing(page, number, budget):
        raise DocumentParseError(f"PDF parser_limit_reached or incomplete form on page {number}: test")

    monkeypatch.setattr(documents, "_extract_pdf_page", failing)
    with pytest.raises(DocumentParseError, match="on page 301"):
        _window(book_900, "301-302")


def test_blank_window_still_requests_ocr():
    with pytest.raises(DocumentParseError, match="require OCR"):
        parse_document_bytes(make_blank_pdf(400), ".pdf", pages="301-")


def test_window_budgets_are_fresh_per_window(monkeypatch, book_900):
    # The aggregate stream budget ends a long window early instead of rejecting the book.
    page_stream = len(b"BT /F1 12 Tf 72 720 Td (Synthetic page 400 marker-400) Tj ET")
    monkeypatch.setattr(documents, "MAX_PDF_TOTAL_STREAM_BYTES", page_stream * 50)
    first = _window(book_900, "301-600")
    assert first["complete"] is False and first["truncated_reason"] == "stream_budget"
    stop = first["page_window"]["end"]
    assert 340 <= stop < 360
    second = _window(book_900, first["next_pages"])
    assert second["page_window"]["start"] == stop + 1


def test_900_page_window_runs_quickly(book_900):
    started = time.perf_counter()
    _window(book_900, "601-900")
    assert time.perf_counter() - started < 30
