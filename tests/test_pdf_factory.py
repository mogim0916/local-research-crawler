from io import BytesIO

from pypdf import PdfReader

from pdf_factory import make_blank_pdf, make_text_pdf


def test_text_pdf_has_numbered_markers_across_900_pages():
    reader = PdfReader(BytesIO(make_text_pdf(900)))
    assert len(reader.pages) == 900
    for number in (1, 300, 301, 600, 601, 750, 900):
        assert reader.pages[number - 1].extract_text() == f"Synthetic page {number} marker-{number}"


def test_pdf_factory_supports_literal_text_and_blank_pages():
    text = "Custom (page 1)\\backslash"
    custom = PdfReader(BytesIO(make_text_pdf(1, lambda _: text)))
    assert custom.pages[0].extract_text() == text
    blank = PdfReader(BytesIO(make_blank_pdf(3)))
    assert len(blank.pages) == 3
    assert [page.extract_text() for page in blank.pages] == ["", "", ""]
