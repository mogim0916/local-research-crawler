"""Small synthetic documents with tight, local processing limits."""
from collections import Counter
from io import BytesIO
from zipfile import ZipFile

from docx import Document
from docx.table import _Cell
import pytest

from local_crawler import documents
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
    original = ZipFile.read

    def observe(archive, name, *args, **kwargs):
        reads[name] += 1
        return original(archive, name, *args, **kwargs)

    monkeypatch.setattr(ZipFile, "read", observe)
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
    with ZipFile(BytesIO(content)) as archive:
        total = sum(item.file_size for item in archive.infolist())
    monkeypatch.setattr(documents, "MAX_DOCX_EXPANDED_BYTES", total)
    assert parse_document_bytes(content, ".docx")["markdown"] == "본문"
    monkeypatch.setattr(documents, "MAX_DOCX_EXPANDED_BYTES", total - 1)
    with pytest.raises(DocumentParseError, match="expanded ZIP"):
        parse_document_bytes(content, ".docx")


def test_docx_output_includes_separators_and_table_markup(monkeypatch):
    document = Document()
    document.add_paragraph("원문")
    document.add_table(rows=1, cols=1).cell(0, 0).text = "−2|3"
    document.add_table(rows=1, cols=1)  # Ignored empty table has no separator cost.
    content = _docx(document)
    expected = "원문\n\n|  |\n| --- |\n| −2\\|3 |"
    monkeypatch.setattr(documents, "MAX_OUTPUT_CHARS", len(expected))
    assert parse_document_bytes(content, ".docx")["markdown"] == expected
    monkeypatch.setattr(documents, "MAX_OUTPUT_CHARS", len(expected) - 1)
    with pytest.raises(DocumentParseError, match="character limit"):
        parse_document_bytes(content, ".docx")


def test_docx_stops_converting_table_when_remaining_budget_runs_out(monkeypatch):
    document = Document()
    document.add_paragraph("시작")
    table = document.add_table(rows=2, cols=1)
    table.cell(0, 0).text = "가"
    table.cell(1, 0).text = "나"
    content = _docx(document)
    seen = []
    original = _Cell.text

    def observe(cell):
        seen.append(original.fget(cell))
        return seen[-1]

    monkeypatch.setattr(_Cell, "text", property(observe))
    monkeypatch.setattr(documents, "MAX_OUTPUT_CHARS", len("시작\n\n|  |\n| --- |\n|  |"))
    with pytest.raises(DocumentParseError, match="character limit"):
        parse_document_bytes(content, ".docx")
    assert seen == ["가"]
