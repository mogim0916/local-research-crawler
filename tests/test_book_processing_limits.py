"""Small synthetic documents with tight, local processing limits."""
from collections import Counter
from io import BytesIO
from zipfile import ZipFile

from docx import Document
import pytest

from local_crawler import docx_reader, xml_package
from local_crawler.documents import DocumentParseError, parse_document_bytes
from scripts.generate_synthetic_epub import make_epub


def test_epub_shared_resources_read_once_without_losing_spine_positions(monkeypatch):
    stream = BytesIO()
    with ZipFile(BytesIO(make_epub(chapters=2))) as source, ZipFile(stream, "w") as target:
        for name in source.namelist():
            data = source.read(name)
            if name == "OPS/book.opf":
                data = data.replace(
                    b"</spine>", b'<itemref idref="c1" linear="no"/><itemref idref="nav"/></spine>'
                )
            target.writestr(name, data)
    reads = Counter()
    original = xml_package.Package.read

    def observe(package, name):
        reads[name] += 1
        return original(package, name)

    monkeypatch.setattr(xml_package.Package, "read", observe)
    page = parse_document_bytes(stream.getvalue(), ".epub")
    assert [entry["path"] for entry in page["chapters"]] == [
        "OPS/text/c1.xhtml", "OPS/text/c2.xhtml", "OPS/text/c1.xhtml", "OPS/nav.xhtml"
    ]
    assert len(page["toc"]) == 2 and page["coverage"]["status"] == "complete"
    assert page["markdown"].count("[linear=no]") == 1
    assert reads["OPS/text/c1.xhtml"] == reads["OPS/nav.xhtml"] == 1


def _docx(document):
    stream = BytesIO()
    document.save(stream)
    return stream.getvalue()


def test_docx_expansion_limit_counts_parts_together(monkeypatch):
    document = Document()
    document.add_paragraph("본문")
    document.sections[0].header.paragraphs[0].text = "머리말"
    content = _docx(document)
    assert parse_document_bytes(content, ".docx")["markdown"] == "본문"
    with ZipFile(BytesIO(content)) as archive:
        styles = archive.getinfo("word/styles.xml").file_size
    monkeypatch.setattr(xml_package, "MAX_XML_BYTES", styles)       # every part fits, all of them do not
    with pytest.raises(DocumentParseError, match="expanded ZIP"):
        parse_document_bytes(content, ".docx")


def test_docx_output_includes_separators_and_table_markup(monkeypatch):
    document = Document()
    document.add_paragraph("원문")
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "−2|3", "값"
    document.add_table(rows=1, cols=2)  # An empty table has no separator cost.
    content = _docx(document)
    expected = "원문\n\n|  |  |\n| --- | --- |\n| −2\\|3 | 값 |"
    monkeypatch.setattr(docx_reader, "MAX_OUTPUT_CHARS", len(expected))
    assert parse_document_bytes(content, ".docx")["markdown"] == expected
    monkeypatch.setattr(docx_reader, "MAX_OUTPUT_CHARS", len(expected) - 1)
    with pytest.raises(DocumentParseError, match="character limit"):
        parse_document_bytes(content, ".docx")
