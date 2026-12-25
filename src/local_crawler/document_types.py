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

from .document_formats import BY_SUFFIX, KNOWN, MIME_NAMES, why_unsupported
from .errors import CrawlerError
from .ole_file import MAGIC as _OLE, OleFile

_MIME_FORMATS = {
    "application/gzip": "gzip",
    "application/x-gzip": "gzip",
    "application/zip": "zip",
    "application/x-7z-compressed": "7z",
    "application/x-rar-compressed": "rar",
} | MIME_NAMES
_PARAMETER = re.compile(r'(?:^|;)\s*(filename\*?)\s*=\s*("(?:[^"\\]|\\.)*"|[^;]*)', re.I)
_ODF_KINDS = {b"text": "odt", b"text-template": "odt", b"spreadsheet": "ods", b"spreadsheet-template": "ods",
              b"presentation": "odp", b"presentation-template": "odp"}
_OLD_KINDS = {"hwp3": ", a document of Hangul 3.0 or older,", "ppt95": ", a presentation of PowerPoint 95 or older,",
              "msg": ", an Outlook message,"}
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
            if "[Content_Types].xml" in names:
                for part, kind in (("xl/workbook.xml", "xlsx"), ("xl/workbook.bin", "xlsb"), ("ppt/presentation.xml", "pptx"),
                                   ("word/document.xml", "docx")):
                    if part in names:
                        return kind
                # Some writers number the main part: "word/document2.xml".
                folders = {name.split("/", 1)[0] for name in names if "/" in name}
                for folder, kind in (("word", "docx"), ("xl", "xlsx"), ("ppt", "pptx")):
                    if folder in folders:
                        return kind
            if "mimetype" in names:
                item = package.getinfo("mimetype")
                if item.file_size <= 100 and item.compress_size <= 1024 and not item.flag_bits & 1:
                    with package.open(item) as stream:
                        marker = stream.read(101).strip()
                    if marker == b"application/epub+zip":
                        return "epub"
                    if marker.startswith(b"application/vnd.oasis.opendocument."):
                        return _ODF_KINDS.get(marker.rpartition(b".")[2], "zip")
                    if marker == b"application/hwp+zip" and names & {
                            "Contents/content.hpf", "META-INF/container.xml"}:
                        return "hwpx"
    except (BadZipFile, OSError, ValueError, RuntimeError, NotImplementedError, ZlibError):
        pass
    return "zip"


def _picture_format(content: bytes) -> str | None:
    """The suffix of a picture that can be read with OCR, by its first bytes."""
    for signature, kind in ((b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8\xff", "jpg"), (b"GIF87a", "gif"), (b"GIF89a", "gif"),
                            (b"II*\x00", "tif"), (b"MM\x00*", "tif"), (b"\x00\x00\x00\x0cjP  \r\n\x87\n", "jp2"),
                            (b"\xff\x4f\xff\x51", "j2k")):
        if content.startswith(signature):
            return kind
    if content.startswith(b"RIFF") and content[8:12] == b"WEBP":
        return "webp"
    if content[4:12] in {b"ftypavif", b"ftypavis"}:
        return "avif"
    # "BM" alone also starts ordinary words: the header must give its own size and the offset of the pixels.
    if content.startswith(b"BM") and len(content) > 30 and content[6:10] == bytes(4) and content[14] in {12, 40, 52, 56, 64, 108, 124}:
        return "bmp"
    return None


def _byte_format(content: bytes) -> str | None:
    # Match only an initial header, allowing a BOM/ASCII whitespace within the
    # parser's 1 KiB sniff window. HTML discussing PDF headers is ordinary text.
    if _PDF_HEADER.match(content[:1024]):
        return "pdf"
    if content.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        return _zip_format(content)
    if content.startswith(_OLE):
        try:
            return OleFile(content).kind
        except CrawlerError:
            return "ole"
    if content.startswith(b"{\\rtf"):
        return "rtf"
    if (picture := _picture_format(content)) is not None:
        return picture
    for signature, kind in (
        (b"HWP Document File", "hwp3"), (b"\x1f\x8b", "gzip"), (b"BZh", "bzip2"),
        (b"\xfd7zXZ\x00", "xz"), (b"7z\xbc\xaf\x27\x1c", "7z"),
        (b"Rar!\x1a\x07", "rar"), (b"\x28\xb5\x2f\xfd", "zstd"),
        (b"%!PS", "postscript"), (b"\x7fELF", "executable"),
    ):
        if content.startswith(signature):
            return kind
    if content.startswith(b"RIFF"):
        return "media"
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


_HTML_BODY = re.compile(br"\A(?:\xef\xbb\xbf)?\s*(?:<!--.{0,300}?-->\s*)?<(?:!doctype\s+html|html|head|meta|style|table|div|body)\b", re.I | re.S)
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
    # Pictures are known by their bytes only: "/wiki/File:Map.png" is a page.
    return suffix if suffix in {"gz", "zip"} or suffix in KNOWN and KNOWN[suffix].name != "image" else None


def _format(url: str, content_type: str, content: bytes, headers: Mapping[str, str] | None) -> str | None:
    kind = _byte_format(content)
    if kind is not None:
        return kind
    kind = _hint_format(url, content_type, headers)
    # Many sites deliver a web page as an old Word or Excel file, because Office opens it all the same.
    return None if kind in {"doc", "xls"} and _HTML_BODY.match(content[:1024]) else kind


def _served_as_page(content: bytes, content_type: str) -> bool:
    """A document address that now answers with an ordinary web page, in both its header and its bytes."""
    return (content_type.split(";", 1)[0].strip().lower() in {"text/html", "application/xhtml+xml"}
            and _HTML_START.match(content[:1024]) is not None)


def document_suffix(url: str, content_type: str, content: bytes,
                    headers: Mapping[str, str] | None = None) -> str | None:
    """The suffix, with its dot, of a document that can be opened here; None for everything else."""
    kind = _format(url, content_type, content, headers)
    return "." + kind if kind in BY_SUFFIX and not _served_as_page(content, content_type) else None


def reject_unsupported_binary(content: bytes, mime: str, url: str = "",
                              headers: Mapping[str, str] | None = None) -> None:
    """Reject known unsupported downloads before generic HTML/text decoding."""
    kind = _format(url, mime, content, headers)
    if kind == "encrypted":
        raise CrawlerError("this Office document needs a password.", code="encrypted_document")
    if kind is not None and kind not in BY_SUFFIX:
        raise CrawlerError(why_unsupported("." + kind) if kind in KNOWN else
                           f"this download{_OLD_KINDS.get(kind, '')} cannot be read as HTML or text.",
                           code="unsupported_format", diagnostic=f"unsupported_document_format:{kind}")
