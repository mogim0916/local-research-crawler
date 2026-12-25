from io import BytesIO
from zipfile import ZipFile, ZIP_DEFLATED

import pytest

from local_crawler.documents import DocumentParseError, parse_document_bytes
from local_crawler.document_types import document_suffix
from local_crawler.response_projection import project_archive_response
from scripts.generate_synthetic_epub import make_epub


def replace_part(content, name, replacement):
    stream = BytesIO()
    with ZipFile(BytesIO(content)) as source, ZipFile(stream, "w") as target:
        for item in source.infolist():
            target.writestr(item, replacement if item.filename == name else source.read(item))
    return stream.getvalue()


@pytest.mark.parametrize("version", [2, 3])
def test_epub_metadata_spine_toc_and_window(version):
    content = make_epub(version=version, linear_no=2)
    assert document_suffix("https://example.org/x", "", content) == ".epub"
    page = parse_document_bytes(content, ".epub", chapters="2-3")
    assert page["title"] == f"합성 EPUB {version}" and page["authors"] == ["Fixture Author"]
    assert page["epub_metadata"]["language"] == ["ko"]
    assert page["document_date"] == "2026" and page["published_at"] is None
    assert len(page["toc"]) == 3 and page["toc"][0]["path"] == "OPS/text/c1.xhtml"
    assert page["coverage"]["status"] == "partial" and page["full_text"] is False
    assert page["chapter_window"] == "2-3" and "[linear=no]" in page["markdown"]
    assert "Chapter 1</" not in page["markdown"]
    response = project_archive_response(page, chapters="1-3")
    assert response["chapters_returned"] == [2, 3] and response["missing_chapters"] == [1]


def test_epub_structure_code_table_notes_and_original_characters():
    source = '<p>NOT −3.25 ≠ 3.25; naïve 한글.</p><ul><li>First</li></ul><pre><code>x = 1\n  y != 2</code></pre><table><tr><th>A</th><th>B</th></tr><tr><td>1.25</td><td>−2</td></tr></table><p><a epub:type="noteref" href="#n1">1</a></p><aside epub:type="footnote" id="n1"><p>Note: not a correction.</p></aside><ruby>漢<rt>한</rt></ruby>'
    page = parse_document_bytes(make_epub(chapters=1, texts=[source]), ".epub")
    text = page["markdown"]
    assert "NOT −3.25 ≠ 3.25; naïve 한글." in text
    assert "x = 1\n  y != 2" in text and "```" in text
    assert "| A | B |" in text and "1.25" in text and "−2" in text
    assert "[1](#n1)" in text and '<a id="n1"></a>' in text and "Note: not a correction." in text
    assert "<ruby>漢<rt>한</rt></ruby>" in text
    assert page["coverage"]["status"] == "complete"


@pytest.mark.parametrize("name, codec", [("EUC-KR", "cp949"), ("punycode", "utf-8")])       # Python needs hours for the second
def test_epub_page_in_its_declared_encoding(name, codec):
    page = f'<?xml version="1.0" encoding="{name}"?><html><body><p>관람 안내 a-b</p></body></html>'.encode(codec)
    content = replace_part(make_epub(chapters=1), "OPS/text/c1.xhtml", page)
    assert "관람 안내 a-b" in parse_document_bytes(content, ".epub")["markdown"]


@pytest.mark.parametrize("name", ["../escape", "/absolute", "C:/drive", "x\\bad", "OPS/../bad", "OPS/TEXT/C1.XHTML", "inside.zip"])
def test_epub_zip_bad_paths_duplicates_nested(name):
    content = make_epub(extra={name: b"PK\x03\x04"})
    if "\\" in name:
        # Windows zipfile normalizes writestr paths; mutate both ZIP name records.
        content = content.replace(name.replace("\\", "/").encode(), name.encode())
    with pytest.raises(DocumentParseError):
        parse_document_bytes(content, ".epub")


def test_epub_zip_bomb_ratio_rejected():
    stream = BytesIO(make_epub())
    with ZipFile(stream, "a") as archive:
        archive.writestr("bomb.txt", b"0" * 500_000, compress_type=ZIP_DEFLATED)
    with pytest.raises(DocumentParseError, match="compression ratio"):
        parse_document_bytes(stream.getvalue(), ".epub")


@pytest.mark.parametrize("target", ["https://evil.example/chapter.xhtml", "../../evil.xhtml", "%2e%2e/%2e%2e/evil.xhtml", "//evil.example/x"])
def test_epub_manifest_escape_and_remote_blocked(target):
    content = make_epub()
    with ZipFile(BytesIO(content)) as archive:
        opf = archive.read("OPS/book.opf").replace(b'text/c1.xhtml', target.encode())
    with pytest.raises(DocumentParseError, match="external_or_invalid_path"):
        parse_document_bytes(replace_part(content, "OPS/book.opf", opf), ".epub")


@pytest.mark.parametrize("part", ["META-INF/container.xml", "OPS/book.opf", "OPS/text/c1.xhtml"])
def test_epub_xxe_dtd_is_rejected(part):
    malicious = b'<!DOCTYPE html [<!ENTITY stolen SYSTEM "file:///secret">]><html>&stolen;</html>'
    with pytest.raises(DocumentParseError, match="invalid_xml"):
        parse_document_bytes(replace_part(make_epub(), part, malicious), ".epub")


def test_epub_drm_rejected_but_idpf_font_obfuscation_allowed():
    encryption = b'<encryption><EncryptedData><EncryptionMethod Algorithm="http://www.idpf.org/2008/embedding"/><CipherData><CipherReference URI="OPS/text/c1.xhtml"/></CipherData></EncryptedData></encryption>'
    content = make_epub(extra={"META-INF/encryption.xml": encryption})
    with pytest.raises(DocumentParseError, match="drm_or_encrypted_unsupported"):
        parse_document_bytes(content, ".epub")
    with ZipFile(BytesIO(content)) as archive:
        opf = archive.read("OPS/book.opf").replace(b'</manifest>', b'<item id="font" href="font.otf" media-type="font/otf"/></manifest>')
    content = make_epub(extra={"META-INF/encryption.xml": encryption.replace(b'text/c1.xhtml', b'font.otf'), "OPS/font.otf": b'font'})
    content = replace_part(content, "OPS/book.opf", opf)
    assert parse_document_bytes(content, ".epub")["coverage"]["status"] == "complete"


def test_epub_declared_encoding_and_nonfetching_image_reference():
    xhtml = '<?xml version="1.0" encoding="ISO-8859-1"?><html><body><h1>Résumé</h1><p>naïve 1.25 NOT 2</p><img src="https://example.org/image.png" alt="Figure"/></body></html>'.encode("iso-8859-1")
    content = replace_part(make_epub(chapters=1), "OPS/text/c1.xhtml", xhtml)
    page = parse_document_bytes(content, ".epub")
    assert "naïve" in page["markdown"] and "https://example.org/image.png" in page["markdown"]


def test_epub_chapter_limit_is_honest_partial_and_continuable():
    content = make_epub(chapters=301)
    page = parse_document_bytes(content, ".epub")
    assert page["coverage"]["status"] == "partial" and page["next_chapters"] == "301-301"
    page = parse_document_bytes(content, ".epub", chapters="301")
    assert page["chapter_window"] == "301" and "Chapter 301" in page["markdown"]

def test_epub_windows_merge_by_original_and_keep_chapter_records(tmp_path):
    from local_crawler.archive import Archive
    archive = Archive(tmp_path / "archive.db")
    content = make_epub()
    for number in (3, 1, 2):
        page = parse_document_bytes(content, ".epub", chapters=str(number))
        page.update(url="https://example.org/book.epub", original={"sha256": "e" * 64})
        merged = archive.merge_document_window(page, fetched_at=10 if number == 3 else None)
    assert merged["coverage"]["status"] == "complete"
    assert [chapter["number"] for chapter in merged["chapters"]] == [1, 2, 3]
    assert merged["markdown"].index("[Chapter 1]") < merged["markdown"].index("[Chapter 3]")
    assert merged["next_chapters"] is None


def test_epub_mathml_not_flattened_into_ambiguous_numbers():
    page = parse_document_bytes(make_epub(chapters=1, texts=['<math xmlns="http://www.w3.org/1998/Math/MathML"><mfrac><mn>1</mn><mn>2</mn></mfrac></math>']), ".epub")
    assert "<mfrac><mn>1</mn><mn>2</mn></mfrac>" in page["markdown"]
