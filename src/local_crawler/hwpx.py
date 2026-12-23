"""Bounded HWPX body extraction; no office runtime, OCR or resource fetching.

Package/element references: Hancom's official hwpx-owpml-model, specifically
OWPMLApi/OWPMLSerialize.cpp and OWPML/Class/{Etc/SpineType,Para/cellSpan}.cpp:
https://github.com/hancom-io/hwpx-owpml-model/tree/1453388472c703a4b299a0834f425cdac16644b9
This is a limited text/table reader, not an HWPX validator or page renderer.
"""
from __future__ import annotations

from collections import Counter
from html import escape
from io import BytesIO
import posixpath
import re
import struct
from urllib.parse import unquote, urlsplit
from zipfile import BadZipFile, ZipFile, ZIP_DEFLATED, ZIP_STORED
from zlib import error as ZlibError

from defusedxml import ElementTree as ET
from defusedxml.common import DefusedXmlException

from .document_base import DocumentParseError
from .zip_safety import UnsafeZipError, validate_zip

MAX_INPUT_BYTES = 64 * 1024 * 1024
MAX_ENTRIES = 2000
MAX_CENTRAL_DIRECTORY_BYTES = 2 * 1024 * 1024
MAX_ENTRY_BYTES = 8 * 1024 * 1024
MAX_EXPANDED_BYTES = 40 * 1024 * 1024
MAX_XML_NODES = 150_000
MAX_XML_DEPTH = 64
MAX_XML_CHARS = 6_000_000
MAX_OUTPUT_CHARS = 2_000_000
MAX_SECTIONS = 300
_MIME = b"application/hwp+zip"
_OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_HP = "http://www.hancom.co.kr/hwpml/2011/paragraph"
_HS = "http://www.hancom.co.kr/hwpml/2011/section"
_HH = "http://www.hancom.co.kr/hwpml/2011/head"
# Hancom's NamespacePrefix.cpp declares the trailing slash. Keep the explicit
# slashless variant readable too, but require one namespace throughout the OPF.
_OPF = "http://www.idpf.org/2007/opf/"
_OPF_VARIANTS = {_OPF, "http://www.idpf.org/2007/opf"}
_UNSUPPORTED = {"equation", "pic", "ole", "chart", "video", "audio", "footNote", "endNote",
                "header", "footer", "textart", "drawText", "rect", "ellipse", "polygon",
                "curve", "line", "connectLine", "container", "switch", "fieldBegin", "fieldEnd"}
_LAYOUT = {"secPr", "ctrlData", "linesegarray", "lineseg", "cellAddr", "cellSpan", "cellSz",
           "cellMargin", "sz", "pos", "outMargin", "inMargin", "caption"}
_WRAPPERS = {"sec", "p", "run", "t", "subList", "ctrl"}


def _zip_metadata(content: bytes) -> bytes:
    """Validate metadata and return a private, bounded ZipFile reading view.

    Single-disk classic ZIP and ZIP64 records within the same input/entry caps
    are supported, including small members written with force_zip64. No member
    data is decompressed here. Count actual directory records, not just EOCD's
    untrusted entry count. Only after validation, remove ZIP64 end-record
    extension bytes from this private view: older CPython ZipFile assumes a
    fixed 56-byte ZIP64 end record. Members, central records and their offsets
    are unchanged. The caller's immutable original bytes remain untouched.
    """
    end = content.rfind(b"PK\x05\x06", max(0, len(content) - 65557))
    if end < 0 or end + 22 > len(content):
        raise DocumentParseError("missing or truncated ZIP end record.", code="unsupported_format",
            diagnostic="hwpx_invalid_package")
    _, disk, start_disk, disk_count, count, size, offset, comment = struct.unpack_from("<4s4H2IH", content, end)
    if end + 22 + comment != len(content) or disk or start_disk or disk_count != count:
        raise DocumentParseError("invalid or multi-disk ZIP end record.", code="unsupported_format",
            diagnostic="hwpx_zip_metadata")
    central_end = end
    extension = None
    locator = end - 20
    if locator >= 0 and content[locator:locator + 4] == b"PK\x06\x07":
        _, zip64_disk, location, disks = struct.unpack_from("<4sIQI", content, locator)
        if zip64_disk or disks != 1:
            raise DocumentParseError("multi-disk ZIP64 is unsupported.", code="unsupported_format",
                diagnostic="hwpx_zip_metadata")
        # Match CPython's prepended-data fallback without allocating a record.
        if location + 56 > locator or content[location:location + 4] != b"PK\x06\x06":
            location = locator - 56
        if location < 0 or location + 56 > locator or content[location:location + 4] != b"PK\x06\x06":
            raise DocumentParseError("invalid ZIP64 end record.", code="unsupported_format",
                diagnostic="hwpx_zip_metadata")
        (_, record_size, _, _, disk, start_disk, disk_count, count, size, offset) = struct.unpack_from(
            "<4sQ2H2I4Q", content, location)
        if (record_size < 44 or location + 12 + record_size != locator or disk or start_disk
                or disk_count != count):
            raise DocumentParseError("invalid ZIP64 bounds.", code="unsupported_format", diagnostic="hwpx_zip_metadata")
        central_end = location
        if record_size > 44:
            extension = location, locator
    elif count == 65535 or size == 0xFFFFFFFF or offset == 0xFFFFFFFF:
        raise DocumentParseError("ZIP64 end record is required.", code="unsupported_format",
            diagnostic="hwpx_zip_metadata")
    if count > MAX_ENTRIES or size > MAX_CENTRAL_DIRECTORY_BYTES:
        raise DocumentParseError("too many entries or oversized central directory.", code="parser_limit",
            diagnostic="hwpx_zip_metadata_limit")
    start = central_end - size
    if start < 0 or offset > start:
        raise DocumentParseError("invalid central directory bounds.", code="unsupported_format",
            diagnostic="hwpx_zip_metadata")
    position, actual_count = start, 0
    while position < central_end:
        if position + 46 > central_end or content[position:position + 4] != b"PK\x01\x02":
            raise DocumentParseError("malformed central directory record.", code="unsupported_format",
                diagnostic="hwpx_zip_metadata")
        name, extra, annotation = struct.unpack_from("<3H", content, position + 28)
        position += 46 + name + extra + annotation
        actual_count += 1
        if actual_count > MAX_ENTRIES:
            raise DocumentParseError("too many actual central directory entries.", code="parser_limit",
                diagnostic="hwpx_zip_metadata_limit")
        if position > central_end:
            raise DocumentParseError("central directory record exceeds its bounds.", code="unsupported_format",
                diagnostic="hwpx_zip_metadata")
    if actual_count != count:
        raise DocumentParseError("central directory entry count disagrees with EOCD.", code="unsupported_format",
            diagnostic="hwpx_zip_metadata")
    if extension is None:
        return content
    # The complete directory and ZIP64 bounds have passed all limits. Make
    # one bounded copy, changing only record_size and dropping extension data.
    # No global stdlib patch or version-specific ZipFile override is needed.
    location, locator = extension
    fixed_record = bytearray(content[location:location + 56])
    struct.pack_into("<Q", fixed_record, 4, 44)
    return b"".join((memoryview(content)[:location], fixed_record, memoryview(content)[locator:]))


class _BoundedInflater:
    """Count output *before* ZipExtFile clips it to the declared file_size.

    CPython's read(n) is bounded but _read1 may inflate at least 4096 bytes,
    then clip to _left. A forged prefix CRC can conceal that overflow. Wrap
    this member's decoder, never the process-wide zipfile factory, and lower
    its max_length to the declared/aggregate budgets plus one detection byte.
    """
    def __init__(self, decoder, reader, expected: int):
        self.decoder, self.reader, self.expected, self.produced = decoder, reader, expected, 0

    def __getattr__(self, name):
        return getattr(self.decoder, name)

    def decompress(self, data, max_length=0):
        if max_length <= 0:
            raise DocumentParseError("an unbounded inflate was refused.", code="parser_limit",
                diagnostic="hwpx_zip_limit")
        limit = min(max_length, self.expected - self.produced + 1,
                    MAX_EXPANDED_BYTES - self.reader.charged_bytes + 1)
        result = self.decoder.decompress(data, max(1, limit))
        self.produced += len(result)
        self.reader.charge(len(result))
        if self.produced > self.expected:
            raise DocumentParseError("inflated member exceeds declared size.", code="unsupported_format",
                diagnostic="hwpx_zip_size_mismatch")
        return result

    def flush(self):
        # ZipExtFile calls unbounded flush() even after a truncated stream.
        # At a real DEFLATE end-of-stream, all output has already been returned
        # by bounded decompress(); otherwise reject without calling flush().
        if not self.decoder.eof:
            raise DocumentParseError("truncated DEFLATE stream.", code="unsupported_format",
                diagnostic="hwpx_zip_size_mismatch")
        return b""


def _tag(node) -> str:
    return node.tag.rsplit("}", 1)[-1] if isinstance(node.tag, str) else ""


def is_hwpx(content: bytes, mime: str = "") -> bool:
    """Sniff a bounded marker; MIME is a routing hint, never validation."""
    if not isinstance(content, bytes) or len(content) > MAX_INPUT_BYTES:
        return False
    if (mime or "").split(";", 1)[0].strip().lower() in {
            "application/hwp+zip", "application/vnd.hancom.hwpx"}:
        if content.startswith(b"PK"):
            try:
                _zip_metadata(content)
            except DocumentParseError:
                return False
        return True
    try:
        content = _zip_metadata(content)
        with ZipFile(BytesIO(content)) as archive:
            if len(archive.infolist()) > MAX_ENTRIES:
                return False
            marker = archive.getinfo("mimetype")
            return (marker.file_size == len(_MIME) and not marker.flag_bits & 1
                    and _Reader(archive).read("mimetype", cap=len(_MIME)) == _MIME)
    except (BadZipFile, KeyError, OSError, EOFError, RuntimeError, ValueError, ZlibError):
        return False


def _path(value: str, *, base: str = "", names: set[str] | None = None) -> str:
    try:
        parts = urlsplit(value)
    except ValueError as exc:
        raise DocumentParseError("malformed package reference.", code="unsupported_format",
            diagnostic="hwpx_invalid_path") from exc
    path = unquote(parts.path)
    if (parts.scheme or parts.netloc or parts.query or parts.fragment or not path
            or path.startswith("/") or "\\" in path or "\x00" in path or ":" in path
            or ".." in path.split("/")):
        raise DocumentParseError("external or escaping package reference.", code="unsupported_format",
            diagnostic="hwpx_invalid_path")
    path = posixpath.normpath(path)
    # Hancom's writer uses package-root paths in Contents/content.hpf. Accept
    # unambiguous relative resources too, without ever reading outside the ZIP.
    relative = posixpath.join(posixpath.dirname(base), path)
    if names is not None and path not in names and relative in names:
        path = relative
    return path


class _Reader:
    def __init__(self, archive: ZipFile):
        self.archive = archive
        self.nodes = self.chars = self.output = self.text_chars = 0
        self.tables = self.paragraphs = 0
        self.unsupported: Counter = Counter()
        self.charged_bytes = self.returned_bytes = 0

    def charge(self, count: int) -> None:
        self.charged_bytes += count
        if self.charged_bytes > MAX_EXPANDED_BYTES:
            raise DocumentParseError("cumulative expanded/read budget exceeded.", code="parser_limit",
                diagnostic="hwpx_zip_limit")

    def read(self, name: str, *, prefix: int | None = None, cap: int = MAX_ENTRY_BYTES) -> bytes:
        """Read a bounded member, with actual inflation and repeated reads charged."""
        info = self.archive.getinfo(name)
        if (info.file_size > MAX_ENTRY_BYTES or info.file_size < 0 or info.compress_size < 0
                or (prefix is None and info.file_size > cap)):
            raise DocumentParseError("ZIP member exceeds the read limit.", code="parser_limit",
                diagnostic="hwpx_zip_limit")
        if info.compress_type not in {ZIP_STORED, ZIP_DEFLATED}:
            raise DocumentParseError("only stored/DEFLATE HWPX is supported.", code="unsupported_format",
                diagnostic="hwpx_zip_compression_unsupported")
        if info.flag_bits & 1:
            raise DocumentParseError("encrypted ZIP member.", code="encrypted_document",
                diagnostic="hwpx_encrypted_unsupported")
        if info.file_size / max(info.compress_size, 1) > 200:
            raise DocumentParseError("ZIP member compression ratio exceeds the limit.", code="parser_limit",
                diagnostic="hwpx_zip_limit")
        remaining = MAX_EXPANDED_BYTES - self.charged_bytes
        requested = min(info.file_size + 1, MAX_ENTRY_BYTES + 1, remaining + 1,
                        prefix if prefix is not None else cap + 1)
        if requested <= 0:
            raise DocumentParseError("ZIP read budget exhausted.", code="parser_limit", diagnostic="hwpx_zip_limit")
        with self.archive.open(info) as member:
            if info.compress_type == ZIP_DEFLATED:
                # CPython ZipExtFile exposes the decoder before the first read.
                # Reject unknown runtimes instead of silently losing the bound.
                decoder = getattr(member, "_decompressor", None)
                if decoder is None:
                    raise DocumentParseError("bounded decoder unavailable.", code="unsupported_format",
                        diagnostic="hwpx_zip_runtime_unsupported")
                member._decompressor = _BoundedInflater(decoder, self, info.file_size)
            else:
                if info.compress_size != info.file_size:
                    raise DocumentParseError("stored ZIP sizes disagree.", code="unsupported_format",
                        diagnostic="hwpx_zip_size_mismatch")
                # Stored reads can prefetch ZipExtFile.MIN_READ_SIZE bytes.
                self.charge(min(info.file_size, max(requested, member.MIN_READ_SIZE)))
            data = member.read(requested)
            self.returned_bytes += len(data)
            if len(data) > MAX_ENTRY_BYTES or (prefix is None and (len(data) > cap or len(data) != info.file_size)):
                raise DocumentParseError("ZIP member length disagrees with metadata.", code="unsupported_format",
                    diagnostic="hwpx_zip_size_mismatch")
            if prefix is None and info.compress_type == ZIP_DEFLATED:
                decoder = member._decompressor
                if (not decoder.eof or decoder.unused_data or decoder.unconsumed_tail
                        or getattr(member, "_compress_left", -1) != 0):
                    raise DocumentParseError("DEFLATE stream/size is inconsistent.", code="unsupported_format",
                        diagnostic="hwpx_zip_size_mismatch")
            return data

    def xml(self, name: str):
        try:
            raw = self.read(name)
            depth = 0
            parser = ET.iterparse(BytesIO(raw), events=("start", "end"), forbid_dtd=True,
                                  forbid_entities=True, forbid_external=True)
            for event, node in parser:
                if event == "start":
                    depth += 1
                    self.nodes += 1
                    if depth > MAX_XML_DEPTH or self.nodes > MAX_XML_NODES:
                        raise DocumentParseError("XML depth or node budget exceeded.", code="parser_limit",
                            diagnostic="hwpx_xml_limit")
                else:
                    self.chars += len(node.text or "") + len(node.tail or "")
                    depth -= 1
                    if self.chars > MAX_XML_CHARS:
                        raise DocumentParseError("XML character budget exceeded.", code="parser_limit",
                            diagnostic="hwpx_xml_limit")
            return parser.root
        except (KeyError, ET.ParseError, DefusedXmlException) as exc:
            raise DocumentParseError("missing, malformed or unsafe XML.", code="unsupported_format",
                diagnostic="hwpx_invalid_xml") from exc

    def emit(self, text: str) -> str:
        self.output += len(text)
        if self.output > MAX_OUTPUT_CHARS:
            raise DocumentParseError("extracted output is too large.", code="parser_limit",
                diagnostic="hwpx_output_limit")
        return text

    def render(self, node, *, html: bool = False) -> str:
        tag = _tag(node)
        if not node.tag.startswith(("{" + _HP + "}", "{" + _HS + "}")):
            self.unsupported["unknown_namespace"] += 1
            return self.emit("[HWPX omitted: unknown_namespace]")
        if tag in _LAYOUT:
            # Captions can contain material text, unlike numeric layout data.
            if tag == "caption" and any(_tag(n) == "t" for n in node.iter()):
                self.unsupported["caption"] += 1
            return ""
        if tag in _UNSUPPORTED:
            self.unsupported[tag] += 1
            return self.emit(f"[HWPX omitted: {tag}]")
        if tag == "tbl":
            self.tables += 1
            rows = [child for child in node if _tag(child) == "tr"]
            for child in node:
                if _tag(child) != "tr" and any(_tag(n) == "t" for n in child.iter()):
                    self.unsupported["table_" + _tag(child)] += 1
            if not rows:
                self.unsupported["table_without_rows"] += 1
            return (self.emit("<table>\n") + "".join(self.render(row, html=True) for row in rows)
                    + self.emit("</table>" if html else "</table>\n\n"))
        if tag == "tr":
            for child in node:
                if _tag(child) != "tc":
                    self.unsupported["table_row_" + _tag(child)] += 1
            return (self.emit("<tr>") + "".join(self.render(n, html=True) for n in node if _tag(n) == "tc")
                    + self.emit("</tr>\n"))
        if tag == "tc":
            span = next((n for n in node if _tag(n) == "cellSpan"), None)
            attributes = ""
            if span is not None:
                for source, target in (("rowSpan", "rowspan"), ("colSpan", "colspan")):
                    value = span.get(source, "1")
                    if not re.fullmatch(r"[0-9]{1,4}", value) or not 1 <= int(value) <= 1000:
                        raise DocumentParseError("invalid cell span.", code="unsupported_format",
                            diagnostic="hwpx_invalid_table")
                    if int(value) > 1:
                        attributes += f' {target}="{int(value)}"'
            return (self.emit(f"<td{attributes}>")
                    + "".join(self.render(n, html=True) for n in node)
                    + self.emit("</td>"))
        if tag in {"lineBreak", "br"}:
            return self.emit("<br/>" if html else "\n")
        if tag in {"tab", "fwSpace", "nbSpace"}:
            return self.emit("\t" if tag == "tab" else "\u3000" if tag == "fwSpace" else "\u00a0")
        if tag not in _WRAPPERS:
            self.unsupported[tag or "unknown"] += 1
        parts = []
        if tag == "t":
            self.text_chars += len(node.text or "")
            parts.append(self.emit(escape(node.text or "", quote=False)))
        for child in node:
            parts.append(self.render(child, html=html))
            if tag == "t" and child.tail:
                self.text_chars += len(child.tail)
                parts.append(self.emit(escape(child.tail, quote=False)))
        text = "".join(parts)
        if tag == "p":
            self.paragraphs += 1
            text = (self.emit("<div>") + text + self.emit("</div>")) if html else text + self.emit("\n\n")
        return text


def parse_hwpx(content: bytes) -> dict:
    """Read declared body sections in spine order, keeping raw table structure."""
    if not isinstance(content, bytes) or not content:
        raise DocumentParseError("expected nonempty bytes.", code="unsupported_format", diagnostic="hwpx_invalid_input")
    if content.startswith(_OLE):
        raise DocumentParseError("legacy_hwp_unsupported: provide HWPX or PDF instead of binary HWP.",
            code="unsupported")
    if len(content) > MAX_INPUT_BYTES:
        raise DocumentParseError("HWPX exceeds the input limit.", code="parser_limit", diagnostic="hwpx_input_limit")
    try:
        content = _zip_metadata(content)
        with ZipFile(BytesIO(content)) as archive:
            names = validate_zip(archive, max_entries=MAX_ENTRIES, max_entry_bytes=MAX_ENTRY_BYTES,
                                 max_expanded_bytes=MAX_EXPANDED_BYTES, max_ratio=200)
            reader = _Reader(archive)
            if "mimetype" not in names or reader.read("mimetype", cap=len(_MIME)) != _MIME:
                raise DocumentParseError("HWPX mimetype is missing or invalid.", code="unsupported_format",
                    diagnostic="hwpx_invalid_package")
            for name in names:
                # Reject disguised nested packages too. No member is unpacked.
                if reader.read(name, prefix=4) in {b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"}:
                    raise DocumentParseError("nested ZIP content is unsupported.", code="unsupported_format",
                        diagnostic="hwpx_nested_package")
                if "encrypt" in name.lower():
                    raise DocumentParseError("encrypted HWPX is unsupported.", code="encrypted_document",
                        diagnostic="hwpx_encrypted_unsupported")
            if "META-INF/manifest.xml" in names:
                manifest_xml = reader.xml("META-INF/manifest.xml")
                if any("encrypt" in _tag(n).lower() for n in manifest_xml.iter()):
                    raise DocumentParseError("encrypted HWPX is unsupported.", code="encrypted_document",
                        diagnostic="hwpx_encrypted_unsupported")
            package_path = "Contents/content.hpf"
            if "META-INF/container.xml" in names:
                container = reader.xml("META-INF/container.xml")
                roots = [n for n in container.iter() if _tag(n) == "rootfile"
                         and n.get("media-type") == "application/hwpml-package+xml"]
                if len(roots) != 1:
                    raise DocumentParseError("expected one package rootfile.", code="unsupported_format",
                        diagnostic="hwpx_invalid_package")
                package_path = _path(roots[0].get("full-path", ""))
            package = reader.xml(package_path)
            opf = next((namespace for namespace in _OPF_VARIANTS
                        if package.tag == f"{{{namespace}}}package"), None)
            if (opf is None or len(package.findall(f"{{{opf}}}manifest")) != 1
                    or len(package.findall(f"{{{opf}}}spine")) != 1):
                raise DocumentParseError("expected one OPF manifest and spine.", code="unsupported_format",
                    diagnostic="hwpx_invalid_package")
            manifest = {}
            for node in package.findall(f"{{{opf}}}manifest/{{{opf}}}item"):
                identity = node.get("id")
                path = _path(node.get("href", ""), base=package_path, names=names)
                if not identity or identity in manifest or path not in names:
                    raise DocumentParseError("missing resource or duplicate item id.", code="unsupported_format",
                        diagnostic="hwpx_invalid_manifest")
                manifest[identity] = path
            spine = package.findall(f"{{{opf}}}spine/{{{opf}}}itemref")
            if not spine or len(spine) > MAX_SECTIONS + 1:
                raise DocumentParseError("missing or excessive section references.", code="unsupported_format",
                    diagnostic="hwpx_invalid_spine")
            sections, seen, header_counts = [], set(), []
            for ref in spine:
                path = manifest.get(ref.get("idref"))
                if path is None or path in seen:
                    raise DocumentParseError("missing or repeated spine resource.", code="unsupported_format",
                        diagnostic="hwpx_invalid_spine")
                seen.add(path)
                section = reader.xml(path)
                if section.tag == f"{{{_HS}}}sec":
                    sections.append((path, section))
                elif section.tag == f"{{{_HH}}}head":
                    header_counts.append(section.get("secCnt"))
                else:
                    raise DocumentParseError("unsupported non-section resource.", code="unsupported_format",
                        diagnostic="hwpx_invalid_spine")
            declared = {path for identity, path in manifest.items()
                        if re.fullmatch(r"section[0-9]+", identity) or re.search(r"/section[0-9]+\.xml$", path)}
            if not sections or len(sections) > MAX_SECTIONS or declared - {path for path, _ in sections}:
                raise DocumentParseError("declared body sections are missing from spine.", code="unsupported_format",
                    diagnostic="hwpx_missing_section")
            if any(count is not None and count != str(len(sections)) for count in header_counts):
                raise DocumentParseError("header section count disagrees with spine.", code="unsupported_format",
                    diagnostic="hwpx_missing_section")
            text = "\n\n".join(reader.render(section).strip() for _, section in sections).strip()
            if len(text) > MAX_OUTPUT_CHARS:
                raise DocumentParseError("extracted output is too large.", code="parser_limit",
                diagnostic="hwpx_output_limit")
            if not reader.text_chars or not text:
                raise DocumentParseError("no supported body text; OCR and graphics are unsupported.", code="empty",
                    diagnostic="hwpx_no_text")
            title = next(("".join(n.itertext()).strip() for n in package.iter()
                          if _tag(n) == "title"), "")
            ignored_scripts = sum("script" in n.lower() or n.lower().endswith((".js", ".vbs")) for n in names)
            unsupported = dict(sorted(reader.unsupported.items()))
            warnings = ["HWPX limited extraction: body text and source-order HTML tables only. "
                        "Page layout, OCR, equations, drawings, notes, headers and footers are not rendered. "
                        "Text fidelity and scientific validity have not been verified against the original."]
            if unsupported:
                warnings.append("Unsupported HWPX content requires original review: " + ", ".join(unsupported) + ".")
            if ignored_scripts:
                warnings.append("Embedded scripts/macros were ignored and never executed.")
            quality = {"status": "limited", "method": "hwpx_text_tables_only", "text_fidelity_verified": False,
                       "layout_preserved": False, "scientific_validity_verified": False,
                       "section_count": len(sections), "sections_extracted": len(sections),
                       "section_paths": [path for path, _ in sections], "paragraph_count": reader.paragraphs,
                       "table_count": reader.tables, "unsupported_elements": unsupported,
                       "ignored_script_members": ignored_scripts, "ocr_supported": False,
                       "table_representation": "escaped_html_source_order_with_spans",
                       "source_completeness_verified": False}
            return {"engine": "hwpx", "markdown": text, "title": title, "authors": [], "links": [],
                    "published_at": None, "title_provenance": "HWPX package title" if title else None,
                    "warnings": warnings, "quality": quality, "extraction_quality": quality.copy(),
                    "full_text": False, "content_scope": "limited_hwpx_body_text_tables"}
    except DocumentParseError:
        raise
    except UnsafeZipError as exc:
        raise DocumentParseError(f"{exc}", code="unsupported_format" if exc.code == "unsupported" else exc.code,
                                 diagnostic="hwpx_unsafe_package") from exc
    except (BadZipFile, OSError, EOFError, RuntimeError, NotImplementedError, ValueError, ZlibError) as exc:
        raise DocumentParseError("malformed, encrypted or unsupported package.", code="unsupported_format",
            diagnostic="hwpx_invalid_package") from exc
