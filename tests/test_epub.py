"""EPUB books are read chapter by chapter in spine order, inside ZIP safety limits."""

from io import BytesIO
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

import pytest

from local_crawler import documents
from local_crawler.documents import DocumentParseError, parse_document_bytes

CONTAINER = """<?xml version="1.0"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>"""


def chapter(title: str, body: str) -> str:
    return (f'<?xml version="1.0" encoding="utf-8"?><!DOCTYPE html>'
            f'<html xmlns="http://www.w3.org/1999/xhtml"><head><title>{title}</title>'
            f'<style>p {{ color: red }}</style></head><body><h1>{title}</h1>{body}</body></html>')


def make_epub(chapters=None, *, opf=None, extra=None, container=CONTAINER) -> bytes:
    chapters = chapters if chapters is not None else [
        ("chap1.xhtml", chapter("狂人日記", "<p>我翻開歷史一查，這歷史沒有年代。<sup><a href='#n1'>1</a></sup></p>"
                                         "<aside id='n1'><p>Footnote: written in 1918.</p></aside>")),
        ("chap2.xhtml", chapter("Second", "<p>Not 2 + 2 = 5; the date is 4 May 1919.</p>")),
        ("chap3.xhtml", chapter("Third", "<p>Final chapter text.</p><img src='fig.png' alt='figure'/>")),
    ]
    manifest = "".join(f'<item id="c{i}" href="{name}" media-type="application/xhtml+xml"/>'
                       for i, (name, _) in enumerate(chapters))
    spine = "".join(f'<itemref idref="c{i}"/>' for i in range(len(chapters)))
    opf = opf or (
        '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Call to Arms</dc:title>'
        '<dc:creator>Lu Xun</dc:creator><dc:language>zh</dc:language><dc:date>1923</dc:date></metadata>'
        f'<manifest>{manifest}<item id="css" href="style.css" media-type="text/css"/></manifest>'
        f'<spine>{spine}</spine></package>')
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr(ZipInfo("mimetype"), "application/epub+zip", compress_type=ZIP_STORED)
        archive.writestr("META-INF/container.xml", container, compress_type=ZIP_DEFLATED)
        archive.writestr("OEBPS/content.opf", opf, compress_type=ZIP_DEFLATED)
        for name, text in chapters:
            archive.writestr(f"OEBPS/{name}", text, compress_type=ZIP_DEFLATED)
        for name, data in (extra or {}).items():
            archive.writestr(name, data, compress_type=ZIP_DEFLATED)
    return buffer.getvalue()


def test_epub_chapters_are_read_in_spine_order_without_changing_text():
    result = parse_document_bytes(make_epub(), ".epub")
    markdown = result["markdown"]
    assert result["engine"] == "epub" and result["chapter_count"] == 3
    assert result["title"] == "Call to Arms" and result["authors"] == ["Lu Xun"]
    assert result["published_at"] is None and result["epub_package_dates"] == ["1923"]
    assert markdown.index("## Chapter 1: 狂人日記") < markdown.index("## Chapter 2: Second") \
        < markdown.index("## Chapter 3: Third")
    assert "我翻開歷史一查，這歷史沒有年代。" in markdown
    assert "Footnote: written in 1918." in markdown
    assert "Not 2 + 2 = 5; the date is 4 May 1919." in markdown
    assert "color: red" not in markdown and "fig.png" not in markdown


def test_epub_spine_order_wins_over_manifest_order():
    opf = ('<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf"><metadata/>'
           '<manifest><item id="a" href="a.xhtml" media-type="application/xhtml+xml"/>'
           '<item id="b" href="b.xhtml" media-type="application/xhtml+xml"/>'
           '<item id="n" href="n.xhtml" media-type="application/xhtml+xml"/></manifest>'
           '<spine><itemref idref="b"/><itemref idref="n" linear="no"/><itemref idref="a"/></spine></package>')
    epub = make_epub([("a.xhtml", chapter("A", "<p>alpha</p>")), ("b.xhtml", chapter("B", "<p>beta</p>")),
                      ("n.xhtml", chapter("N", "<p>notes</p>"))], opf=opf)
    result = parse_document_bytes(epub, ".epub")
    assert result["markdown"].index("beta") < result["markdown"].index("alpha")
    assert "notes" not in result["markdown"]
    assert any("non-linear" in warning for warning in result["warnings"])


def test_epub_rejects_path_escape_in_spine():
    opf = ('<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf"><metadata/>'
           '<manifest><item id="x" href="../../etc/passwd" media-type="application/xhtml+xml"/></manifest>'
           '<spine><itemref idref="x"/></spine></package>')
    with pytest.raises(DocumentParseError, match="invalid package path"):
        parse_document_bytes(make_epub([], opf=opf), ".epub")


def test_epub_rejects_zip_bombs_and_oversized_parts(monkeypatch):
    bomb = make_epub(extra={"OEBPS/zeros.bin": b"\0" * (3 * 1024 * 1024)})
    with pytest.raises(DocumentParseError, match="compression ratio"):
        parse_document_bytes(bomb, ".epub")
    monkeypatch.setattr(documents, "MAX_EPUB_EXPANDED_BYTES", 500)
    with pytest.raises(DocumentParseError, match="expanded ZIP content"):
        parse_document_bytes(make_epub(), ".epub")


def test_epub_rejects_drm_but_allows_font_obfuscation():
    def encryption(algorithm):
        return {"META-INF/encryption.xml": (
            '<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container" '
            'xmlns:enc="http://www.w3.org/2001/04/xmlenc#"><enc:EncryptedData>'
            f'<enc:EncryptionMethod Algorithm="{algorithm}"/></enc:EncryptedData></encryption>')}

    with pytest.raises(DocumentParseError, match="DRM"):
        parse_document_bytes(make_epub(extra=encryption("http://www.w3.org/2001/04/xmlenc#aes128-cbc")), ".epub")
    result = parse_document_bytes(make_epub(extra=encryption("http://www.idpf.org/2008/embedding")), ".epub")
    assert result["chapter_count"] == 3


def test_epub_package_xml_with_entities_is_refused():
    container = ('<?xml version="1.0"?><!DOCTYPE c [<!ENTITY x "boom">]>'
                 '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
                 '<rootfile full-path="OEBPS/content.opf"/></rootfiles></container>')
    with pytest.raises(DocumentParseError, match="without DTDs"):
        parse_document_bytes(make_epub(container=container), ".epub")


@pytest.mark.parametrize("content", [b"not a zip", b"PK\x03\x04broken"])
def test_non_epub_bytes_fail_clearly(content):
    with pytest.raises(DocumentParseError, match="EPUB"):
        parse_document_bytes(content, ".epub")


def test_epub_without_text_fails_instead_of_returning_empty():
    with pytest.raises(DocumentParseError, match="no readable chapter text"):
        parse_document_bytes(make_epub([("c.xhtml", "<html><body><img src='x.png'/></body></html>")]), ".epub")


def test_pages_is_refused_for_epub():
    with pytest.raises(DocumentParseError, match="only to PDF"):
        parse_document_bytes(make_epub(), ".epub", pages="1-2")


async def test_service_recognizes_and_archives_an_epub(tmp_path):
    from test_service import FakeFetcher

    from local_crawler.config import Settings
    from local_crawler.service import CrawlerService

    fetcher = FakeFetcher()
    fetcher.add("https://example.org/books/download/1", make_epub(), "application/octet-stream")
    crawler = CrawlerService(Settings(db_path=tmp_path / "a.db", document_root=tmp_path), fetcher=fetcher)
    result = await crawler.parse_document("https://example.org/books/download/1")
    assert result["engine"] == "epub" and "## Chapter 2: Second" in result["markdown"]
    assert crawler.search_archive("Footnote", 3)[0]["url"] == "https://example.org/books/download/1"
    (tmp_path / "book.epub").write_bytes(make_epub())
    assert (await crawler.parse_document("book.epub"))["chapter_count"] == 3
