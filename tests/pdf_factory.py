"""Small, deterministic PDF generators for long-document tests."""

from collections.abc import Callable
from io import BytesIO

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, TextStringObject


def _pages(page_count: int) -> PdfWriter:
    if type(page_count) is not int or page_count < 1:
        raise ValueError("page_count must be a positive integer")
    writer = PdfWriter()
    for _ in range(page_count):
        writer.add_blank_page(width=612, height=792)
    return writer


def _pdf_bytes(writer: PdfWriter) -> bytes:
    with BytesIO() as output:
        writer.write(output)
        return output.getvalue()


def make_text_pdf(
    page_count: int,
    text_for_page: Callable[[int], str] = lambda n: f"Synthetic page {n} marker-{n}",
) -> bytes:
    """Build pages with distinct, extractable Helvetica text. Page numbers start at 1."""
    writer = _pages(page_count)
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    resources = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
    })
    for number, page in enumerate(writer.pages, 1):
        with BytesIO() as literal:
            TextStringObject(text_for_page(number)).write_to_stream(literal)
            content = b"BT /F1 12 Tf 72 720 Td " + literal.getvalue() + b" Tj ET"
        stream = DecodedStreamObject()
        stream.set_data(content)
        page[NameObject("/Resources")] = resources
        page[NameObject("/Contents")] = stream
    return _pdf_bytes(writer)


def make_blank_pdf(page_count: int) -> bytes:
    """Build a no-text PDF for testing scan-like pages."""
    return _pdf_bytes(_pages(page_count))
