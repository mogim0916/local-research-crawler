"""The one reader of zipped XML packages: OOXML, OpenDocument, HWPX and EPUB.

Everything in a package is hostile until it is counted. The directory is checked before a part is touched, a part is
inflated piece by piece and never past its declared size, and no DTD, entity, link or embedded file is ever followed.
Pictures, media and embedded files are never unpacked at all, so their sizes do not count.
"""

from __future__ import annotations

import posixpath
import re
import struct
import zlib
from collections.abc import Callable, Iterable, Iterator
from functools import wraps
from io import BytesIO
from pathlib import PurePosixPath
from typing import NamedTuple
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

from lxml import etree

from .document_base import DocumentParseError
from .ole_file import MAGIC as OLE

MAX_ENTRIES = 10_000                   # ZipFile makes an object of each; document_types accepts as many
MAX_PART_BYTES = 64 * 1024 * 1024      # one part whose whole tree stands in memory
MAX_XML_BYTES = 128 * 1024 * 1024      # all of these together
MAX_XML_NODES = 2_000_000              # their opening and closing tags: about 100 bytes of memory each
MAX_XML_ATTRIBUTES = 3_000_000
MAX_MARKUP_NODES = 600_000             # tags of the XHTML pages of a book: writing them as Markdown takes half a minute
MAX_STREAM_BYTES = 512 * 1024 * 1024   # parts that are walked and freed again cost only time: some seconds
MAX_STREAM_NODES = 8_000_000
SEALED_RATIO = 200                     # text of real books and HWPX files packs 70 times at best
_CHUNK = 1 << 16
_ZIP = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")
_PACKAGE = re.compile(r"\.(?:zip|epub|docx|jar)$", re.I)
_PICTURE = re.compile(r"\.(?:bmp|gif|jpe?g|png|tiff?|wmf|emf)$", re.I)      # an empty bitmap packs like a bomb
# A document type that declares nothing itself only names a public DTD, as XHTML does; that is never loaded.
_DECLARATION = re.compile(rb"<!(?:ENTITY|ATTLIST|ELEMENT|NOTATION)", re.I)
_STRICT_NAMESPACE = re.compile(rb"http://purl\.oclc\.org/ooxml/(\w+)/")
_XML = {"resolve_entities": False, "no_network": True, "load_dtd": False, "huge_tree": False,
        "remove_comments": True, "remove_pis": True}


def bounded(engine: str) -> Callable:
    """Every way in which a broken file can end a parser becomes one of its own errors."""
    def decorate(parse):
        @wraps(parse)
        def run(content: bytes, **options) -> dict:
            if not isinstance(content, bytes) or not content:
                raise DocumentParseError("expected nonempty bytes.", code="unsupported_format",
                                         diagnostic=f"{engine}_invalid_input")
            try:
                return parse(content, **options)
            except RecursionError as exc:
                raise DocumentParseError("the content is nested too deeply.", code="parser_limit",
                                         diagnostic=f"{engine}_too_deep") from exc
        return run
    return decorate


class Relation(NamedTuple):
    kind: str = ""      # the last word of its type
    target: str = ""    # a part of the package, or an outside address
    external: bool = False


class Relations(dict[str, Relation]):
    """What one OOXML part refers to, by the identifier that it uses."""

    def __missing__(self, identifier) -> Relation:
        return Relation()

    def of(self, kind: str, default: str = "") -> str:
        """The first part of this kind."""
        return next((item.target for item in self.values() if item.kind == kind and not item.external), default)


class Package:
    """The parts of one package. `sealed` formats never hold other packages or parts that pack like a bomb."""

    def __init__(self, content: bytes, engine: str, *, sealed: bool = False, legacy: str = ""):
        self.engine, self._content = engine, content
        if content.startswith(OLE):
            if "EncryptedPackage".encode("utf-16-le") in content:
                raise self.error("encrypted", "the file is protected by a password.", "encrypted_document")
            raise DocumentParseError("this is an older binary Office or Hangul file.", code="unsupported_format",
                                     diagnostic=legacy or f"{engine}_wrong_format")
        # Counted before ZipFile makes an object for each of them.
        if content.count(b"PK\x01\x02") > MAX_ENTRIES:
            raise self.limit("too many ZIP entries.")
        try:
            infos = ZipFile(BytesIO(content)).infolist()
        except (BadZipFile, OSError, EOFError, ValueError, RuntimeError, NotImplementedError, struct.error) as exc:
            raise self.damaged(f"this is not a valid {engine.upper()} package.") from exc
        self._parts: dict[str, ZipInfo] = {}
        for info in infos:
            self._check(info, sealed)
        self.names = tuple(info.orig_filename for info in infos)
        self._bytes = self._nodes = self._markup = self._attributes = self._stream_bytes = self._stream_nodes = 0

    def error(self, token: str, reason: str, code: str = "unsupported_format") -> DocumentParseError:
        return DocumentParseError(reason, code=code, diagnostic=f"{self.engine}_{token}")

    def damaged(self, reason: str) -> DocumentParseError:
        return self.error("invalid_package", reason)

    def limit(self, reason: str) -> DocumentParseError:
        return self.error("limit", reason, "parser_limit")

    def _check(self, info: ZipInfo, sealed: bool) -> None:
        name = info.orig_filename
        path = PurePosixPath(name)
        if (not name or "\x00" in name or "\\" in name or path.is_absolute() or ".." in path.parts
                or re.match(r"[A-Za-z]:", name)):
            raise self.error("unsafe_package", "invalid package path.", "unsupported")
        if self._parts.setdefault(str(path).casefold(), info) is not info:
            raise self.error("unsafe_package", "duplicate ZIP entries.", "unsupported")
        if info.flag_bits & 1:
            raise self.error("encrypted", "Encrypted ZIP entries are not opened.", "encrypted_document")
        if info.compress_type not in {ZIP_STORED, ZIP_DEFLATED}:
            raise self.error("zip_compression_unsupported", "only stored and DEFLATE compression is read.")
        if sealed:
            if info.file_size > SEALED_RATIO * max(info.compress_size, 1) and not _PICTURE.search(name):
                raise self.limit("a ZIP compression ratio exceeds the limit.")
            if _PACKAGE.search(name) or self._first_bytes(info) in _ZIP:
                raise self.error("unsafe_package", "nested_package: ZIP files inside are not supported.", "unsupported")

    # -- bytes -------------------------------------------------------------------

    def __contains__(self, name: str) -> bool:
        return name.casefold() in self._parts

    def _raw(self, info: ZipInfo) -> memoryview:
        """The packed bytes of a part; its own header repeats the name with other extra data."""
        at = info.header_offset
        if at < 0 or self._content[at:at + 4] != _ZIP[0] or at + 30 > len(self._content):
            raise self.damaged("a ZIP entry has no header.")
        at += 30 + sum(struct.unpack_from("<2H", self._content, at + 26))
        return memoryview(self._content)[at:at + info.compress_size]

    def _first_bytes(self, info: ZipInfo) -> bytes:
        raw = self._raw(info)[:1024]
        try:
            return bytes(raw[:4]) if info.compress_type == ZIP_STORED else zlib.decompressobj(-15).decompress(raw, 4)
        except zlib.error as exc:
            raise self.damaged("a part cannot be unpacked.") from exc

    def _pieces(self, info: ZipInfo) -> Iterator[bytes]:
        raw, at, left, checksum = self._raw(info), 0, info.file_size, 0
        inflater = zlib.decompressobj(-15) if info.compress_type == ZIP_DEFLATED else None
        while True:
            source = inflater.unconsumed_tail if inflater else b""
            if not source:
                source = raw[at:at + _CHUNK]
                at += len(source)
            if inflater:
                try:
                    # One byte more than declared is enough to see that the size is a lie.
                    piece = inflater.decompress(source, min(_CHUNK, left + 1))
                except zlib.error as exc:
                    raise self.damaged("a part cannot be unpacked.") from exc
            else:
                piece = bytes(source)
            left -= len(piece)
            if left < 0:
                raise self.damaged("a part exceeds declared size.")
            checksum = zlib.crc32(piece, checksum)
            if piece:
                yield piece
            if inflater.eof if inflater else at >= len(raw):
                break
            if not source and not piece:
                raise self.damaged("a part is cut off.")
        if left or checksum != info.CRC or inflater and (inflater.unused_data or at < len(raw)):
            raise self.damaged("a part disagrees with its directory entry.")

    def _part(self, name: str) -> ZipInfo:
        if name not in self:
            raise self.damaged("a part is missing.")
        return self._parts[name.casefold()]

    def read(self, name: str) -> bytes:
        info = self._part(name)
        self._bytes += info.file_size
        if info.file_size > MAX_PART_BYTES or self._bytes > MAX_XML_BYTES:
            raise self.limit("the expanded ZIP content exceeds the size limit.")
        return b"".join(self._pieces(info))

    def markup(self, name: str) -> bytes:
        """The bytes of an XHTML part for a reader that knows no entities of its own; other declarations are refused."""
        data = self.read(name)
        plain = data.replace(b"\x00", b"")
        self._refuse_declarations(plain)
        self._markup += plain.count(b"<")
        if self._markup > MAX_MARKUP_NODES:
            raise self.error("xml_limit", "too many XML nodes.", "parser_limit")
        return data

    # -- XML ---------------------------------------------------------------------

    def _refuse_declarations(self, seen: bytes, root=None) -> None:
        subset = root.getroottree().docinfo.internalDTD if root is not None else None      # an encoding can hide them
        if _DECLARATION.search(seen) or subset is not None and next(subset.iterentities(), None) is not None:
            raise self.error("invalid_xml", "unsafe DTD/entity declarations are not allowed.", "unsupported")

    def _malformed(self, error: etree.XMLSyntaxError) -> DocumentParseError:
        # libxml2 stops at 256 levels and at texts of 10 MB. Before 2.13 it called that an internal or a memory error.
        codes = etree.ErrorTypes
        if error.code in {codes.ERR_INTERNAL_ERROR, codes.ERR_NO_MEMORY, codes.ERR_RESOURCE_LIMIT}:
            return self.error("too_deep", "XML is nested too deeply or holds too long a text.", "parser_limit")
        return self.error("invalid_xml", "malformed XML part.")

    def xml(self, name: str):
        """The root of an XML part, or None if the package has no such part."""
        if name not in self:
            return None
        data = self.read(name)
        plain = data.replace(b"\x00", b"") if b"\x00" in data[:200] else data       # UTF-16 spells markup with NULs
        self._refuse_declarations(plain)
        self._nodes += plain.count(b"<")
        self._attributes += plain.count(b"=")
        if self._nodes > MAX_XML_NODES or self._attributes > MAX_XML_ATTRIBUTES:
            raise self.error("xml_limit", "too many XML nodes.", "parser_limit")
        # The strict variant of OOXML differs only in the names of its namespaces.
        data = _STRICT_NAMESPACE.sub(rb"http://schemas.openxmlformats.org/\1/2006/", data)
        try:
            root = etree.fromstring(data, etree.XMLParser(**_XML))
        except etree.XMLSyntaxError as exc:
            raise self._malformed(exc) from exc
        self._refuse_declarations(b"", root)
        return root

    def walk(self, name: str, tags: Iterable[str], events: tuple[str, ...] = ("end",)) -> Iterator[tuple[str, object]]:
        """(event, element) for the elements with these local names; each is freed after its end was handled."""
        info = self._part(name)
        self._stream_bytes += info.file_size
        if self._stream_bytes > MAX_STREAM_BYTES:
            raise self.limit("the expanded ZIP content exceeds the size limit.")
        parser = etree.XMLPullParser(events, tag=["{*}" + tag for tag in tags], **_XML)
        tail, first = b"", True
        try:
            for piece in self._pieces(info):
                plain = tail + (piece.replace(b"\x00", b"") if b"\x00" in piece else piece)
                self._refuse_declarations(plain)
                self._stream_nodes += piece.count(b"<")
                if self._stream_nodes > MAX_STREAM_NODES:
                    raise self.error("xml_limit", "too many XML nodes.", "parser_limit")
                tail = plain[-10:]
                parser.feed(piece)
                for event, node in _freed(parser.read_events()):
                    if first:
                        self._refuse_declarations(b"", node)
                        first = False
                    yield event, node
            parser.close()
            yield from _freed(parser.read_events())
        except etree.XMLSyntaxError as exc:
            raise self._malformed(exc) from exc

    def relations(self, part: str) -> Relations:
        folder, base = posixpath.split(part)
        root = self.xml(posixpath.join(folder, "_rels", base + ".rels"))
        found = Relations()
        for node in root if root is not None else ():
            target, external = node.get("Target") or "", node.get("TargetMode") == "External"
            if not external:
                target = posixpath.normpath(posixpath.join("/", folder, target)).lstrip("/")
            found[node.get("Id") or ""] = Relation((node.get("Type") or "").rpartition("/")[2], target, external)
        return found


def _freed(events) -> Iterator[tuple[str, object]]:
    for event, node in events:
        yield event, node
        if event == "end":
            node.clear()
            parent = node.getparent()
            while parent is not None and node.getprevious() is not None:
                del parent[0]
