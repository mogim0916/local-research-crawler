"""Optional OCR reads only text-layer-empty PDF pages, uncorrected and bounded (v0.4 W2-7)."""

import shutil
from itertools import count

import pytest
from pdf_factory import make_text_pdf

from local_crawler.config import Settings
from local_crawler.documents import DocumentParseError, parse_document_bytes
from local_crawler.ocr import LANGS_PATTERN, _join_words, _mean_confidence, tesseract_status


class FakeOcr:
    name = "fake"

    def __init__(self, text=lambda n: f"Scanned page {n}: not 1919 but 1918 -- x² ≠ 2x"):
        self.text = text
        self.requested: list[int] = []
        self.calls: list[dict] = []

    def iter_pages(self, content, numbers, *, dpi, langs):
        numbers = list(numbers)
        self.calls.append({"numbers": numbers, "dpi": dpi, "langs": langs})
        for number in numbers:
            self.requested.append(number)
            yield number, self.text(number), 87.5


def scanned_with_text_on(pages: int, text_pages: set[int]) -> bytes:
    return make_text_pdf(pages, lambda n: f"Text layer page {n}" if n in text_pages else "")


def ocr(engine, **overrides):
    return {"engine": engine, "langs": "eng+kor", "max_pages": 50, "dpi": 300, **overrides}


def test_only_empty_pages_are_recognized_and_text_is_kept_verbatim():
    engine = FakeOcr()
    result = parse_document_bytes(scanned_with_text_on(4, {1, 3}), ".pdf", ocr=ocr(engine))
    assert engine.requested == [2, 4]
    assert engine.calls[0]["dpi"] == 300 and engine.calls[0]["langs"] == "eng+kor"
    markdown = result["markdown"]
    assert [number for number, _ in result["page_offsets"]] == [1, 2, 3, 4]
    assert "## Page 2\n\nScanned page 2: not 1919 but 1918 -- x² ≠ 2x" in markdown
    assert result["ocr_pages"] == [{"page": 2, "confidence": 87.5}, {"page": 4, "confidence": 87.5}]
    assert result["extraction_method"] == "text_layer+ocr"
    assert result["quality"]["empty_text_pages"] == []
    # Half the text pages came from OCR, so the window is flagged for review.
    assert "ocr_text" in result["quality"]["body_usable_reasons"]
    assert any("read by OCR (fake, languages eng+kor)" in warning for warning in result["warnings"])
    assert not any("does not perform OCR" in warning for warning in result["warnings"])
    methods = {item["page_number"]: item.get("extraction_method") for item in result["page_text_metrics"]}
    assert methods == {1: None, 2: "ocr", 3: None, 4: "ocr"}


def test_fully_scanned_pdf_becomes_readable_with_ocr_and_stays_an_error_without():
    pdf = scanned_with_text_on(3, set())
    with pytest.raises(DocumentParseError, match="require OCR"):
        parse_document_bytes(pdf, ".pdf")
    result = parse_document_bytes(pdf, ".pdf", ocr=ocr(FakeOcr()))
    assert result["markdown"].count("## Page ") == 3
    assert result["full_text"] is False  # OCR-only text is never presented as verified full text


def test_ocr_that_finds_nothing_reports_it():
    with pytest.raises(DocumentParseError, match="OCR recognized none"):
        parse_document_bytes(scanned_with_text_on(2, set()), ".pdf", ocr=ocr(FakeOcr(lambda n: "  ")))


def test_ocr_page_cap_and_time_budget_leave_pages_listed():
    engine = FakeOcr()
    result = parse_document_bytes(scanned_with_text_on(6, {1}), ".pdf", ocr=ocr(engine, max_pages=2))
    assert engine.requested == [2, 3]
    assert result["quality"]["empty_text_pages"] == [4, 5, 6]
    assert any("OCR stopped before PDF pages 4, 5, 6" in warning for warning in result["warnings"])

    ticks = count()
    timed = parse_document_bytes(scanned_with_text_on(40, {1}), ".pdf", pages="1-", window_pages=40,
                                 window_seconds=45, clock=lambda: float(next(ticks)), ocr=ocr(FakeOcr()))
    assert timed["ocr_pages"] and len(timed["ocr_pages"]) < 39
    assert any("OCR stopped before" in warning for warning in timed["warnings"])


def test_ocr_inside_a_later_window_uses_absolute_page_numbers():
    engine = FakeOcr()
    pdf = make_text_pdf(330, lambda n: "" if n == 310 else f"Text {n}")
    result = parse_document_bytes(pdf, ".pdf", pages="301-330", ocr=ocr(engine))
    assert engine.requested == [310]
    assert "## Page 310\n\nScanned page 310" in result["markdown"]
    assert "ocr_text" not in result["quality"]["body_usable_reasons"]


def test_tesseract_word_table_is_joined_without_changing_words():
    data = {"text": ["", "Not", "1919", "", "x²", "≠"], "conf": ["-1", "90", "80", "-1", "60", "70"],
            "block_num": [1, 1, 1, 1, 1, 1], "par_num": [1, 1, 1, 1, 2, 2], "line_num": [1, 1, 1, 2, 1, 1]}
    assert _join_words(data) == "Not 1919\n\nx² ≠"
    assert _mean_confidence(data) == 75.0


@pytest.mark.parametrize(("langs", "ok"), [("eng", True), ("eng+kor+chi_sim", True), ("eng;rm", False),
                                           ("", False), ("../eng", False)])
def test_ocr_language_setting_is_validated(langs, ok):
    assert bool(LANGS_PATTERN.fullmatch(langs)) is ok
    if ok:
        assert Settings(ocr_langs=langs).ocr_langs == langs
    else:
        with pytest.raises(ValueError, match="CRAWLER_OCR_LANGS"):
            Settings(ocr_langs=langs)


def test_ocr_settings_default_off(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for name in ("CRAWLER_OCR", "CRAWLER_OCR_LANGS", "CRAWLER_OCR_MAX_PAGES", "CRAWLER_OCR_DPI"):
        monkeypatch.delenv(name, raising=False)
    settings = Settings.from_env()
    assert (settings.ocr, settings.ocr_langs, settings.ocr_max_pages, settings.ocr_dpi) == (False, "eng", 50, 300)
    monkeypatch.setenv("CRAWLER_OCR", "maybe")
    with pytest.raises(ValueError, match="CRAWLER_OCR must be off or on"):
        Settings.from_env()


def test_missing_packages_or_executable_are_reported_clearly(monkeypatch):
    status = tesseract_status("/nonexistent/tesseract")
    assert status["available"] is False and status["reason"]


async def test_service_uses_an_injected_engine_only_when_enabled(tmp_path):
    from test_service import FakeFetcher

    from local_crawler.service import CrawlerService

    url = "https://example.com/scan.pdf"
    fetcher = FakeFetcher()
    fetcher.add(url, scanned_with_text_on(2, {1}), "application/pdf")
    engine = FakeOcr()
    off = CrawlerService(Settings(db_path=tmp_path / "off.db"), fetcher=fetcher, ocr_engine=engine)
    assert "ocr_pages" not in await off.scrape_url(url)
    assert engine.requested == []
    on = CrawlerService(Settings(db_path=tmp_path / "on.db", ocr=True, ocr_langs="kor"),
                        fetcher=fetcher, ocr_engine=engine)
    result = await on.scrape_url(url)
    assert result["ocr_pages"] == [{"page": 2, "confidence": 87.5}] and engine.calls[-1]["langs"] == "kor"


async def test_enabled_but_unavailable_ocr_warns_instead_of_failing_text_pdfs(tmp_path, monkeypatch):
    from test_service import FakeFetcher

    from local_crawler import ocr as ocr_module
    from local_crawler.service import CrawlerService

    def unavailable(executable=""):
        raise ocr_module.OcrUnavailable("The Tesseract executable was not found on PATH.")

    monkeypatch.setattr(ocr_module, "TesseractEngine", unavailable)
    url = "https://example.com/text.pdf"
    fetcher = FakeFetcher()
    fetcher.add(url, make_text_pdf(2), "application/pdf")
    crawler = CrawlerService(Settings(db_path=tmp_path / "a.db", ocr=True), fetcher=fetcher)
    result = await crawler.scrape_url(url)
    assert any("OCR is unavailable" in warning for warning in result["warnings"])


def image_only_pdf(lines: list[str]) -> bytes:
    """A scan-like PDF: valid text rendered by pdfium, then saved as a page image only."""
    from io import BytesIO

    import pypdfium2
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
    commands = b"".join(f"BT /F1 20 Tf 72 {700 - 40 * index} Td ({line}) Tj ET\n".encode("latin-1")
                        for index, line in enumerate(lines))
    stream = DecodedStreamObject()
    stream.set_data(commands)
    page[NameObject("/Contents")] = writer._add_object(stream)  # pdfium requires an indirect stream
    with BytesIO() as text_pdf:
        writer.write(text_pdf)
        image = pypdfium2.PdfDocument(text_pdf.getvalue())[0].render(scale=300 / 72).to_pil()
    with BytesIO() as scan:
        image.save(scan, "PDF", resolution=300)
        return scan.getvalue()


_TESSERACT = shutil.which("tesseract") is not None and tesseract_status()["available"]


@pytest.mark.skipif(not _TESSERACT, reason="Tesseract and the [ocr] extra are not installed")
def test_real_tesseract_reads_a_scanned_page_through_the_parser():
    from local_crawler.ocr import TesseractEngine

    scan = image_only_pdf(["Lu Xun wrote A Madman's Diary in 1918.", "It was not published in 1919."])
    with pytest.raises(DocumentParseError, match="require OCR"):
        parse_document_bytes(scan, ".pdf")
    result = parse_document_bytes(scan, ".pdf", ocr=ocr(TesseractEngine(), langs="eng"))
    text = result["markdown"]
    assert text.startswith("## Page 1\n\n")
    assert "Madman" in text and "1918" in text and "not published in 1919" in text
    assert result["ocr_pages"][0]["page"] == 1 and result["ocr_pages"][0]["confidence"] > 50
