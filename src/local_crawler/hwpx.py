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
from urllib.parse import unquote, urlsplit
from zipfile import BadZipFile, ZipFile

from defusedxml import ElementTree as ET
from defusedxml.common import DefusedXmlException

from .documents import DocumentParseError
from .zip_safety import UnsafeZipError, validate_zip

MAX_INPUT_BYTES = 64 * 1024 * 1024
MAX_ENTRIES = 2000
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


def _tag(node) -> str:
    return node.tag.rsplit("}", 1)[-1] if isinstance(node.tag, str) else ""


def is_hwpx(content: bytes, mime: str = "") -> bool:
    """Sniff a bounded marker; MIME is a routing hint, never validation."""
    if (mime or "").split(";", 1)[0].strip().lower() in {
            "application/hwp+zip", "application/vnd.hancom.hwpx"}:
        return True
    if not isinstance(content, bytes) or len(content) > MAX_INPUT_BYTES:
        return False
    try:
        with ZipFile(BytesIO(content)) as archive:
            if len(archive.infolist()) > MAX_ENTRIES:
                return False
            marker = archive.getinfo("mimetype")
            return (marker.file_size == len(_MIME) and not marker.flag_bits & 1
                    and archive.read(marker) == _MIME)
    except (BadZipFile, KeyError, OSError, RuntimeError, ValueError):
        return False


def _path(value: str, *, base: str = "", names: set[str] | None = None) -> str:
    try:
        parts = urlsplit(value)
    except ValueError as exc:
        raise DocumentParseError("hwpx_invalid_path: malformed package reference.") from exc
    path = unquote(parts.path)
    if (parts.scheme or parts.netloc or parts.query or parts.fragment or not path
            or path.startswith("/") or "\\" in path or "\x00" in path or ":" in path
            or ".." in path.split("/")):
        raise DocumentParseError("hwpx_invalid_path: external or escaping package reference.")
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

    def xml(self, name: str):
        try:
            raw = self.archive.read(name)
            depth = 0
            parser = ET.iterparse(BytesIO(raw), events=("start", "end"), forbid_dtd=True,
                                  forbid_entities=True, forbid_external=True)
            for event, node in parser:
                if event == "start":
                    depth += 1
                    self.nodes += 1
                    if depth > MAX_XML_DEPTH or self.nodes > MAX_XML_NODES:
                        raise DocumentParseError("hwpx_xml_limit: XML depth or node budget exceeded.")
                else:
                    self.chars += len(node.text or "") + len(node.tail or "")
                    depth -= 1
                    if self.chars > MAX_XML_CHARS:
                        raise DocumentParseError("hwpx_xml_limit: XML character budget exceeded.")
            return parser.root
        except (KeyError, ET.ParseError, DefusedXmlException) as exc:
            raise DocumentParseError("hwpx_invalid_xml: missing, malformed or unsafe XML.") from exc

    def emit(self, text: str) -> str:
        self.output += len(text)
        if self.output > MAX_OUTPUT_CHARS:
            raise DocumentParseError("hwpx_output_limit: extracted output is too large.")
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
                        raise DocumentParseError("hwpx_invalid_table: invalid cell span.")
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
            parts.append(self.emit(escape(node.text or "")))
        for child in node:
            parts.append(self.render(child, html=html))
            if tag == "t" and child.tail:
                self.text_chars += len(child.tail)
                parts.append(self.emit(escape(child.tail)))
        text = "".join(parts)
        if tag == "p":
            self.paragraphs += 1
            text = (self.emit("<div>") + text + self.emit("</div>")) if html else text + self.emit("\n\n")
        return text


def parse_hwpx(content: bytes) -> dict:
    """Read declared body sections in spine order, keeping raw table structure."""
    if not isinstance(content, bytes) or not content:
        raise DocumentParseError("hwpx_invalid_input: expected nonempty bytes.")
    if content.startswith(_OLE):
        raise DocumentParseError("legacy_hwp_unsupported: provide HWPX or PDF instead of binary HWP.")
    if len(content) > MAX_INPUT_BYTES:
        raise DocumentParseError("hwpx_input_limit: HWPX exceeds the input limit.")
    try:
        with ZipFile(BytesIO(content)) as archive:
            names = validate_zip(archive, max_entries=MAX_ENTRIES, max_entry_bytes=MAX_ENTRY_BYTES,
                                 max_expanded_bytes=MAX_EXPANDED_BYTES, max_ratio=200)
            if "mimetype" not in names or archive.read("mimetype") != _MIME:
                raise DocumentParseError("hwpx_invalid_package: HWPX mimetype is missing or invalid.")
            reader = _Reader(archive)
            for name in names:
                # Reject disguised nested packages too. No member is unpacked.
                with archive.open(name) as member:
                    if member.read(4) in {b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"}:
                        raise DocumentParseError("hwpx_nested_package: nested ZIP content is unsupported.")
                if "encrypt" in name.lower():
                    raise DocumentParseError("hwpx_encrypted_unsupported: encrypted HWPX is unsupported.")
            if "META-INF/manifest.xml" in names:
                manifest_xml = reader.xml("META-INF/manifest.xml")
                if any("encrypt" in _tag(n).lower() for n in manifest_xml.iter()):
                    raise DocumentParseError("hwpx_encrypted_unsupported: encrypted HWPX is unsupported.")
            package_path = "Contents/content.hpf"
            if "META-INF/container.xml" in names:
                container = reader.xml("META-INF/container.xml")
                roots = [n for n in container.iter() if _tag(n) == "rootfile"
                         and n.get("media-type") == "application/hwpml-package+xml"]
                if len(roots) != 1:
                    raise DocumentParseError("hwpx_invalid_package: expected one package rootfile.")
                package_path = _path(roots[0].get("full-path", ""))
            package = reader.xml(package_path)
            opf = next((namespace for namespace in _OPF_VARIANTS
                        if package.tag == f"{{{namespace}}}package"), None)
            if (opf is None or len(package.findall(f"{{{opf}}}manifest")) != 1
                    or len(package.findall(f"{{{opf}}}spine")) != 1):
                raise DocumentParseError("hwpx_invalid_package: expected one OPF manifest and spine.")
            manifest = {}
            for node in package.findall(f"{{{opf}}}manifest/{{{opf}}}item"):
                identity = node.get("id")
                path = _path(node.get("href", ""), base=package_path, names=names)
                if not identity or identity in manifest or path not in names:
                    raise DocumentParseError("hwpx_invalid_manifest: missing resource or duplicate item id.")
                manifest[identity] = path
            spine = package.findall(f"{{{opf}}}spine/{{{opf}}}itemref")
            if not spine or len(spine) > MAX_SECTIONS + 1:
                raise DocumentParseError("hwpx_invalid_spine: missing or excessive section references.")
            sections, seen, header_counts = [], set(), []
            for ref in spine:
                path = manifest.get(ref.get("idref"))
                if path is None or path in seen:
                    raise DocumentParseError("hwpx_invalid_spine: missing or repeated spine resource.")
                seen.add(path)
                section = reader.xml(path)
                if section.tag == f"{{{_HS}}}sec":
                    sections.append((path, section))
                elif section.tag == f"{{{_HH}}}head":
                    header_counts.append(section.get("secCnt"))
                else:
                    raise DocumentParseError("hwpx_invalid_spine: unsupported non-section resource.")
            declared = {path for identity, path in manifest.items()
                        if re.fullmatch(r"section[0-9]+", identity) or re.search(r"/section[0-9]+\.xml$", path)}
            if not sections or len(sections) > MAX_SECTIONS or declared - {path for path, _ in sections}:
                raise DocumentParseError("hwpx_missing_section: declared body sections are missing from spine.")
            if any(count is not None and count != str(len(sections)) for count in header_counts):
                raise DocumentParseError("hwpx_missing_section: header section count disagrees with spine.")
            text = "\n\n".join(reader.render(section).strip() for _, section in sections).strip()
            if len(text) > MAX_OUTPUT_CHARS:
                raise DocumentParseError("hwpx_output_limit: extracted output is too large.")
            if not reader.text_chars or not text:
                raise DocumentParseError("hwpx_no_text: no supported body text; OCR and graphics are unsupported.")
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
        raise DocumentParseError(f"hwpx_unsafe_package: {exc}") from exc
    except (BadZipFile, OSError, RuntimeError, NotImplementedError, ValueError) as exc:
        raise DocumentParseError("hwpx_invalid_package: malformed, encrypted or unsupported package.") from exc
