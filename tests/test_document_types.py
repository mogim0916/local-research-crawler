from io import BytesIO
from urllib.parse import quote_from_bytes
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from local_crawler.document_types import (
    attachment_filename, document_suffix, reject_unsupported_binary,
)


def package(items):
    stream = BytesIO()
    with ZipFile(stream, "w", compression=ZIP_DEFLATED) as archive:
        for name, data in items.items():
            archive.writestr(name, data)
    return stream.getvalue()


@pytest.mark.parametrize("content, suffix", [
    (b"%PDF-1.7\n", ".pdf"),
    (package({"[Content_Types].xml": b"x", "word/document.xml": b"x"}), ".docx"),
    (package({"mimetype": b"application/hwp+zip", "Contents/content.hpf": b"x"}), ".hwpx"),
    (package({"mimetype": b"application/epub+zip"}), ".epub"),
])
def test_content_identity_overrides_mime_url_and_attachment(content, suffix):
    headers = {"content-disposition": 'attachment; filename="wrong.hwp"'}
    assert document_suffix("https://example.org/wrong.pdf", "text/html", content, headers) == suffix
    assert reject_unsupported_binary(content, "text/html", headers=headers) is None


@pytest.mark.parametrize("content, expected", [
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 100, "hwp_or_ole"),
    (b"HWP Document File V3.00" + b"\x00" * 20, "hwp"),
    (b"\x1f\x8b" + b"x" * 20, "gzip"),
    (package({"[Content_Types].xml": b"x", "xl/workbook.xml": b"x"}), "xlsx"),
    (package({"[Content_Types].xml": b"x", "ppt/presentation.xml": b"x"}), "pptx"),
    (package({"unknown.txt": b"x"}), "zip"),
    (b"PK\x03\x04broken", "zip"),
    (b"\x89PNG\r\n\x1a\n", "image"),
    (b"\x00\x01binary", "binary"),
])
def test_unsupported_bytes_cannot_enter_html_or_text_parsing(content, expected):
    assert document_suffix("https://example.org/fake.pdf", "application/pdf", content) is None
    with pytest.raises(ValueError, match="unsupported_document_format:" + expected):
        reject_unsupported_binary(content, "text/html")


@pytest.mark.parametrize("content", [
    "<html><body>안내 문서입니다.</body></html>".encode("utf-8"),
    "<html><body>안내 문서입니다.</body></html>".encode("utf-16"),
    "<html><body>안내 문서입니다.</body></html>".encode("utf-32"),
    "안내 문서입니다.\n본문을 그대로 보존합니다.".encode("cp949"),
])
def test_text_encodings_are_not_binary(content):
    assert reject_unsupported_binary(content, "text/html") is None


def test_package_marker_read_is_bounded_and_not_mime_override():
    raw = package({"mimetype": b"application/hwp+zip" + b" " * 1_000_000,
                   "Contents/content.hpf": b"x"})
    assert document_suffix("https://example.org/file.hwpx", "application/hwp+zip", raw) is None
    with pytest.raises(ValueError, match="unsupported_document_format:zip"):
        reject_unsupported_binary(raw, "application/hwp+zip")


def test_zip_directory_budget_is_checked_before_zipfile_allocation(monkeypatch):
    import local_crawler.document_types as formats

    raw = package({str(index): b"x" for index in range(10001)})

    def must_not_construct(*args, **kwargs):
        raise AssertionError("over-budget central directory must not be parsed")

    monkeypatch.setattr(formats, "ZipFile", must_not_construct)
    assert document_suffix("https://example.org/file.docx", "application/pdf", raw) is None


def test_utf16_sniff_boundary_does_not_split_a_valid_surrogate_pair():
    content = ("a" * 2046 + "😀" + "<body>안내</body>").encode("utf-16")
    assert reject_unsupported_binary(content, "text/html") is None


def test_malformed_utf16_is_not_excused_by_the_bom():
    with pytest.raises(ValueError, match="unsupported_document_format:binary"):
        reject_unsupported_binary(b"\xff\xfe\x00", "text/html")


@pytest.mark.parametrize("encoding", ["utf-8", "cp949"])
def test_percent_encoded_korean_filename(encoding):
    name = "2027학년도 모집요강.pdf"
    header = 'attachment; filename="' + quote_from_bytes(name.encode(encoding)) + '"'
    assert attachment_filename({"Content-Disposition": header}) == name


def test_rfc5987_filename_wins_and_preserves_original_header():
    name = "2027학년도 모집요강.pdf"
    value = "attachment; filename=wrong.pdf; filename*=UTF-8''" + quote_from_bytes(name.encode())
    headers = {"content-disposition": value}
    assert attachment_filename(headers) == name
    assert headers == {"content-disposition": value}


@pytest.mark.parametrize("encoding", ["utf-8", "cp949"])
def test_latin1_decoded_korean_filename_is_recovered_strictly(encoding):
    name = "모집요강.pdf"
    mojibake = name.encode(encoding).decode("latin-1")
    assert attachment_filename({"content-disposition": f'attachment; filename="{mojibake}"'}) == name


def test_attachment_paths_are_removed_after_decoding():
    assert attachment_filename({"content-disposition": 'attachment; filename="C:\\folder\\guide.pdf"'}) == "guide.pdf"
    assert attachment_filename({"content-disposition": 'attachment; filename="..%2Fguide.pdf"'}) == "guide.pdf"


@pytest.mark.parametrize("value", [
    'attachment; filename="bad\r\nname.pdf"',
    'attachment; filename="' + "a" * 1024 + '.pdf"',
    "attachment; filename*=UTF-8''bad%00name.pdf",
])
def test_unsafe_attachment_filename_is_ignored(value):
    assert attachment_filename({"content-disposition": value}) is None


def test_filename_is_routing_hint_not_content_identity():
    headers = {"content-disposition": 'attachment; filename="모집요강.hwpx"'}
    assert document_suffix("https://example.org/download.do", "application/octet-stream", b"", headers) == ".hwpx"
    assert document_suffix("https://example.org/download.do", "text/plain", b"%PDF-1.7", headers) == ".pdf"
