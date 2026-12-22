"""Bounded document routing and attachment hints, independent of extraction.

MIME, URL extensions and filenames are hints. Known byte signatures override
them; selected parsers still validate their complete input packages.
"""
from __future__ import annotations

from collections.abc import Mapping
import codecs
from io import BytesIO
from pathlib import PurePosixPath
import re
import struct
import unicodedata
from urllib.parse import unquote_to_bytes, urlsplit
from zipfile import BadZipFile, ZipFile
from zlib import error as ZlibError

_SUPPORTED = {"pdf", "docx", "epub", "hwpx"}
_MIME_FORMATS = {
    "application/pdf": "pdf",
    "application/epub+zip": "epub",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/hwp+zip": "hwpx",
    "application/vnd.hancom.hwpx": "hwpx",
    "application/x-hwp": "hwp",
    "application/hwp": "hwp",
    "application/vnd.hancom.hwp": "hwp",
    "application/msword": "doc",
    "application/vnd.ms-excel": "xls",
    "application/vnd.ms-powerpoint": "ppt",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    "application/gzip": "gzip",
    "application/x-gzip": "gzip",
    "application/zip": "zip",
    "application/x-7z-compressed": "7z",
    "application/x-rar-compressed": "rar",
}
_PARAMETER = re.compile(r'(?:^|;)\s*(filename\*?)\s*=\s*("(?:[^"\\]|\\.)*"|[^;]*)', re.I)
_PDF_HEADER = re.compile(br"\A[ \t\r\n\f\v]*(?:\xef\xbb\xbf[ \t\r\n\f\v]*)?%PDF-")


def safe_attachment_header(value: str) -> bool:
    """Allow bounded HTTP field text, including legacy filename bytes."""
    return (isinstance(value, str) and len(value) <= 1024
            and not any(ord(char) < 32 or ord(char) == 127 for char in value))


def _decode_filename(value: str, *, extended: bool = False) -> str | None:
    if extended:
        parts = value.split("'", 2)
        if len(parts) != 3 or parts[0].lower() not in {"utf-8", "utf8", "cp949", "euc-kr"}:
            return None
        try:
            return unquote_to_bytes(parts[2]).decode(parts[0], errors="strict")
        except (UnicodeError, LookupError):
            return None
    if re.search(r"%[0-9a-fA-F]{2}", value):
        raw = unquote_to_bytes(value)
        for encoding in ("utf-8", "cp949"):
            try:
                return raw.decode(encoding, errors="strict")
            except UnicodeError:
                pass
        return None
    try:
        raw = value.encode("latin-1", errors="strict")
    except UnicodeError:
        return value
    for encoding in ("utf-8", "cp949"):
        try:
            return raw.decode(encoding, errors="strict")
        except UnicodeError:
            pass
    return value


def attachment_filename(headers: Mapping[str, str] | None) -> str | None:
    """Return a safe basename hint without changing the original header."""
    value = next((v for k, v in (headers or {}).items()
                  if k.lower() == "content-disposition"), "")
    if not safe_attachment_header(value):
        return None
    parameters = {}
    for match in _PARAMETER.finditer(value):
        key, candidate = match.groups()
        candidate = candidate.strip()
        if candidate.startswith('"') and candidate.endswith('"'):
            candidate = candidate[1:-1].replace('\\"', '"')
        parameters.setdefault(key.lower(), candidate)
    for key in ("filename*", "filename"):
        if key not in parameters:
            continue
        decoded = _decode_filename(parameters[key], extended=key.endswith("*"))
        if decoded is None or any(unicodedata.category(char).startswith("C") for char in decoded):
            continue
        basename = decoded.replace("\\", "/").rsplit("/", 1)[-1].strip()
        if basename and basename not in {".", ".."} and len(basename) <= 512:
            return basename
    return None


def _zip_format(content: bytes) -> str:
    # Decompress only one tiny marker. Complete archive limits belong to the
    # document parser; neither XML nor member document bodies are read here.
    if len(content) > 64 * 1024 * 1024:
        return "zip"
    # Bound the central directory before ZipFile allocates ZipInfo objects.
    # EPUB's parser supports 10,000 entries. DOCX/HWPX enforce their smaller
    # format-specific limits themselves; this is only a global allocation cap.
    # ZIP64/multipart packages cannot establish this small routing budget.
    trailer = content[-(65535 + 22):]
    end = trailer.rfind(b"PK\x05\x06")
    if end < 0 or end + 22 > len(trailer):
        return "zip"
    try:
        _, disk, directory_disk, disk_count, count, size, _, comment_size = struct.unpack_from(
            "<4s4H2LH", trailer, end)
    except struct.error:
        return "zip"
    if (disk or directory_disk or disk_count != count or count > 10_000
            or size > 2 * 1024 * 1024 or end + 22 + comment_size != len(trailer)):
        return "zip"
    try:
        with ZipFile(BytesIO(content)) as package:
            if len(package.infolist()) > 10_000:
                return "zip"
            names = set(package.namelist())
            if "xl/workbook.xml" in names:
                return "xlsx"
            if "ppt/presentation.xml" in names:
                return "pptx"
            if {"[Content_Types].xml", "word/document.xml"} <= names:
                return "docx"
            if "mimetype" in names:
                item = package.getinfo("mimetype")
                if item.file_size <= 100 and item.compress_size <= 1024 and not item.flag_bits & 1:
                    with package.open(item) as stream:
                        marker = stream.read(101).strip()
                    if marker == b"application/epub+zip":
                        return "epub"
                    if marker == b"application/hwp+zip" and names & {
                            "Contents/content.hpf", "META-INF/container.xml"}:
                        return "hwpx"
    except (BadZipFile, OSError, ValueError, RuntimeError, NotImplementedError, ZlibError):
        pass
    return "zip"


def _byte_format(content: bytes) -> str | None:
    # Match only an initial header, allowing a BOM/ASCII whitespace within the
    # parser's 1 KiB sniff window. HTML discussing PDF headers is ordinary text.
    if _PDF_HEADER.match(content[:1024]):
        return "pdf"
    if content.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        return _zip_format(content)
    if content.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        # OLE alone does not prove which legacy office format it contains.
        return "hwp_or_ole"
    for signature, kind in (
        (b"HWP Document File", "hwp"), (b"\x1f\x8b", "gzip"), (b"BZh", "bzip2"),
        (b"\xfd7zXZ\x00", "xz"), (b"7z\xbc\xaf\x27\x1c", "7z"),
        (b"Rar!\x1a\x07", "rar"), (b"\x28\xb5\x2f\xfd", "zstd"),
        (b"\x89PNG\r\n\x1a\n", "image"), (b"\xff\xd8\xff", "image"),
        (b"GIF87a", "image"), (b"GIF89a", "image"),
        (b"II*\x00", "image"), (b"MM\x00*", "image"),
        (b"%!PS", "postscript"), (b"\x7fELF", "executable"),
    ):
        if content.startswith(signature):
            return kind
    if content.startswith(b"RIFF"):
        return "image" if content[8:12] == b"WEBP" else "media"
    if len(content) >= 12 and content[4:8] == b"ftyp":
        return "media"
    sample = content[:4096]
    # BOM-encoded HTML contains NUL bytes but remains text. Decode strictly;
    # UTF-32 BOMs must be checked before the overlapping UTF-16 BOM.
    for bom, encoding in ((b"\xff\xfe\x00\x00", "utf-32"), (b"\x00\x00\xfe\xff", "utf-32"),
                          (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16")):
        if sample.startswith(bom):
            try:
                decoder = codecs.getincrementaldecoder(encoding)(errors="strict")
                decoded = decoder.decode(sample, final=len(content) <= len(sample))
            except UnicodeError:
                return "binary"
            return "binary" if any(ord(c) < 32 and c not in "\t\r\n\f" for c in decoded) else None
    if b"\x00" in sample:
        return "binary"
    if sample and sum(byte < 32 and byte not in {9, 10, 12, 13} for byte in sample) > len(sample) * .02:
        return "binary"
    return None


_HTML_START = re.compile(br"\A(?:\xef\xbb\xbf)?\s*(?:<!--.{0,300}?-->\s*)?<(?:!doctype\s+html|html)[\s>]", re.I | re.S)


def _hint_format(url: str, content_type: str, headers: Mapping[str, str] | None) -> str | None:
    mime = content_type.split(";", 1)[0].strip().lower()
    if mime in _MIME_FORMATS:
        return _MIME_FORMATS[mime]
    if mime.startswith(("image/", "audio/", "video/")):
        return "media"
    filename = attachment_filename(headers)
    try:
        suffix = PurePosixPath(filename or urlsplit(url).path).suffix.lower().lstrip(".")
    except ValueError:
        return None
    return suffix if suffix in _SUPPORTED | {"hwp", "doc", "xls", "xlsx", "ppt", "pptx", "gz", "zip"} else None


def _served_as_page(content: bytes, content_type: str) -> bool:
    """A document address that now answers with an ordinary web page, in both its header and its bytes."""
    return (content_type.split(";", 1)[0].strip().lower() in {"text/html", "application/xhtml+xml"}
            and _HTML_START.match(content[:1024]) is not None)


def document_suffix(url: str, content_type: str, content: bytes,
                    headers: Mapping[str, str] | None = None) -> str | None:
    kind = _byte_format(content) or _hint_format(url, content_type, headers)
    if kind in _SUPPORTED and _served_as_page(content, content_type):
        return None
    return "." + kind if kind in _SUPPORTED else None


def reject_unsupported_binary(content: bytes, mime: str, url: str = "",
                              headers: Mapping[str, str] | None = None) -> None:
    """Reject known unsupported downloads before generic HTML/text decoding."""
    kind = _byte_format(content) or _hint_format(url, mime, headers)
    if kind is not None and kind not in _SUPPORTED:
        raise ValueError(f"unsupported_document_format:{kind}: this download cannot be read as HTML or text.")
