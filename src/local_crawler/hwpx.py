"""Text of HWPX documents: the XML form of Hangul documents (KS X 6101), read into the same body as the binary form.

Element names: Hancom's hwpx-owpml-model, https://github.com/hancom-io/hwpx-owpml-model. Nothing in the file is run or
fetched: scripts, pictures and embedded objects are never unpacked.
"""
from __future__ import annotations

import posixpath
import re
from functools import lru_cache
from urllib.parse import unquote, urlsplit

from ._hwp5_records import DocInfo, Numbering
from .document_base import MAX_SPAN, Output
from .hwp5 import HangulBody, Paragraph, link_target
from .ocr import parse_pictures
from .xml_package import Package, bounded

MAX_SECTIONS = 300
MAX_LEVELS = 10
_MIME = b"application/hwp+zip"
_HP, _HS, _HH = (f"{{http://www.hancom.co.kr/hwpml/2011/{name}}}" for name in ("paragraph", "section", "head"))
_OPF = re.compile(r"\{http://www\.idpf\.org/2007/opf/?\}package")       # Hancom writes the slash
_SECTION = re.compile(r"(?:^|/)section[0-9]+(?:\.xml)?$")
# The number shapes of the binary form (table 41 of its description) by their names here.
_SHAPES = {name: number for number, name in enumerate((
    "DIGIT CIRCLED_DIGIT ROMAN_CAPITAL ROMAN_SMALL LATIN_CAPITAL LATIN_SMALL CIRCLED_LATIN_CAPITAL CIRCLED_LATIN_SMALL"
    " HANGUL_SYLLABLE CIRCLED_HANGUL_SYLLABLE HANGUL_JAMO CIRCLED_HANGUL_JAMO HANGUL_PHONETIC IDEOGRAPH"
    " CIRCLED_IDEOGRAPH DECAGON_CIRCLE DECAGON_CIRCLE_HANJA").split())}
_HEADS = {"OUTLINE": 1, "NUMBER": 2, "BULLET": 3}
_CHARS = {"lineBreak": "\n", "tab": "\t", "nbSpace": "\u00a0", "fwSpace": "\u3000", "hyphen": "-"}
_DRAWINGS = frozenset("rect ellipse polygon curve line arc connectLine container textart unknownObject".split())
_OBJECTS = {"pic": "image", "ole": "ole_object", "chart": "chart", "video": "video", "audio": "audio"} | dict.fromkeys(
    "btn radioBtn checkBtn comboBox listBox edit scrollBar".split(), "form_object")
_LEFT_OUT = {"header": "header", "footer": "footer", "hiddenComment": "hidden_comment", "pageNum": "page_number"}
# What sets the page or marks a place, and shows no text of its own.
_SILENT = frozenset("secPr colPr newNum pageHiding pageNumCtrl bookmark indexmark linesegarray titleMark markpenBegin"
                    " markpenEnd insertBegin insertEnd".split())


@lru_cache(maxsize=1024)
def _tag(name) -> str:
    return name.rpartition("}")[2] if isinstance(name, str) else ""


def _whole(value: str | None, default: int = 0, most: int = 1_000_000) -> int:
    return min(int(value), most) if value and re.fullmatch(r"[0-9]{1,10}", value) else default


def _path(value: str, base: str, package: Package) -> str:
    """The part that a reference names: from the root of the package, as Hancom writes it, or from the referring part."""
    try:
        parts = urlsplit(value)
    except ValueError as exc:
        raise package.error("invalid_path", "malformed package reference.") from exc
    path = unquote(parts.path)
    if (parts.scheme or parts.netloc or parts.query or parts.fragment or not path
            or path.startswith("/") or "\\" in path or "\x00" in path or ":" in path or ".." in path.split("/")):
        raise package.error("invalid_path", "external or escaping package reference.")
    path = posixpath.normpath(path)
    relative = posixpath.join(posixpath.dirname(base), path)
    return relative if path not in package and relative in package else path


class _Body(HangulBody):
    def __init__(self, info: DocInfo):
        super().__init__(info)
        self.deleted = 0                # open marks of tracked deletions; they may span paragraphs

    def paragraphs(self, parent, *, plain: bool) -> list[str]:
        """The blocks of a list of paragraphs: a section, or the `subList` of a cell, a box or a note."""
        blocks = []
        for node in parent:
            written = Paragraph(self, plain)
            for child in node if node.tag == _HP + "p" else (node,):
                for item in child if child.tag == _HP + "run" else (child,):
                    self._inline(item, written)
            blocks += self.compose(written, _whole(node.get("paraPrIDRef"), -1), _whole(node.get("styleIDRef"), -1))
        return blocks

    def _inline(self, node, written: Paragraph) -> None:
        name = _tag(node.tag)
        if name == "t":
            self._text(node, written)
        elif name == "ctrl":
            for child in node:
                self._inline(child, written)
        elif name == "switch":                  # the same thing for newer and for older programs
            for child in next((branch for branch in node if len(branch)), ()):
                self._inline(child, written)
        elif name == "tbl":
            written.blocks(self._table(node, written.plain))
        elif name in _OBJECTS or name in _DRAWINGS:
            written.blocks(self._drawing(node, written.plain))
        elif name == "equation":
            script = "".join(node.itertext(_HP + "script")).strip()
            self.equations += bool(script)
            self.omitted["equation"] += not script
            written.text(script and f"[수식: {script}]")
        elif name in {"footNote", "endNote"}:
            self.note_count += 1
            number = self.note_count
            written.text(self.note(self._lists(node, True), number))
        elif name == "autoNum":
            self._automatic(node, written)
        elif name == "fieldBegin":
            self._field(node, written)
        elif name == "fieldEnd":
            written.close_field()
        elif name == "dutmal":                  # ruby: main text, then the text above or below it
            main, sub = ("".join(node.itertext(_HP + part)) for part in ("mainText", "subText"))
            written.text(f"{main}({sub})" if sub else main)
        elif name == "compose":                 # overlapping characters
            written.text(node.get("composeText", ""))
        elif name in _LEFT_OUT:
            self.omitted[_LEFT_OUT[name]] += 1
        elif name and name not in _SILENT:
            self.omitted["unknown_control"] += 1
            written.blocks(self._lists(node, written.plain))

    def _text(self, node, written: Paragraph) -> None:
        def put(text: str | None) -> None:
            if text and not self.deleted:
                written.text(text)

        put(node.text)
        for child in node:
            name = _tag(child.tag)
            if name in _CHARS:
                put(_CHARS[name])
            elif name == "deleteBegin":
                self.deleted += 1
                self.omitted["deleted_text"] += 1
            elif name == "deleteEnd":
                self.deleted = max(0, self.deleted - 1)
            elif name not in _SILENT:
                self._inline(child, written)
            put(child.tail)

    def _automatic(self, node, written: Paragraph) -> None:
        kind = node.get("numType", "")
        if kind == "PAGE":
            self.omitted["page_number"] += 1
        elif kind not in {"FOOTNOTE", "ENDNOTE"}:       # the note's own number: our mark stands for it
            form = node.find(_HP + "autoNumFormat")
            form = {} if form is None else form
            number = self.number(_whole(node.get("num"), 1), _SHAPES.get(form.get("type"), 0))
            written.text(form.get("prefixChar", "") + number + form.get("suffixChar", ""))

    def _field(self, node, written: Paragraph) -> None:
        kind, address = node.get("type", ""), ""
        if kind == "HYPERLINK":
            command = next((item.text for item in node.iter(_HP + "stringParam") if item.get("name") == "Command"), "")
            address = link_target(command or "")
        elif kind == "MEMO":
            self.omitted["memo"] += 1
        written.open_field(address)

    def _lists(self, node, plain: bool) -> list[str]:
        return [block for part in node.iterchildren(_HP + "subList") for block in self.paragraphs(part, plain=plain)]

    def _captions(self, node, plain: bool) -> tuple[list[str], list[str]]:
        """The captions that stand before their object, and the ones behind it."""
        before, after = [], []
        for caption in node.iterchildren(_HP + "caption"):
            (before if caption.get("side") in {"LEFT", "TOP"} else after).extend(self._lists(caption, plain))
        return before, after

    def _table(self, node, plain: bool) -> list[str]:
        cells = []
        for number, row in enumerate(node.iterchildren(_HP + "tr")):
            for column, cell in enumerate(row.iterchildren(_HP + "tc")):
                place, span = cell.find(_HP + "cellAddr"), cell.find(_HP + "cellSpan")
                place, span = ({} if found is None else found for found in (place, span))
                cells.append((_whole(place.get("rowAddr"), number), _whole(place.get("colAddr"), column),
                              *(max(1, _whole(span.get(name), 1, MAX_SPAN + 1)) for name in ("rowSpan", "colSpan")), cell))
        before, after = self._captions(node, plain)
        return before + self.grid(cells, repeat_header=node.get("repeatHeader") == "1", plain=plain, read=self._lists) + after

    def _drawing(self, node, plain: bool) -> list[str]:
        """Text boxes, text art, captions; pictures, OLE objects and bare shapes are counted."""
        name = _tag(node.tag)
        before, after = self._captions(node, plain)
        middle = []
        if name in _OBJECTS:
            self.omitted[_OBJECTS[name]] += 1
        elif name == "textart":
            middle = [self.take(node.get("text", "").strip())]
        elif name == "container":
            for child in node:
                if _tag(child.tag) in _OBJECTS or _tag(child.tag) in _DRAWINGS:
                    middle += self._drawing(child, plain)
        elif (box := node.find(_HP + "drawText")) is not None:
            middle = self._lists(box, plain)
        else:
            self.omitted["drawing"] += 1
        return before + middle + after


def _definitions(head) -> DocInfo:
    """Numberings, bullets, paragraph shapes and style names of the header part."""
    info = DocInfo()
    for node in head.iter(_HH + "numbering"):
        formats, shapes, starts = [""] * MAX_LEVELS, [0] * MAX_LEVELS, [1] * MAX_LEVELS
        for level in node.iterchildren(_HH + "paraHead"):
            at = _whole(level.get("level"), 1) - 1
            if 0 <= at < MAX_LEVELS:
                formats[at], starts[at] = level.text or "", _whole(level.get("start"), 1)
                shapes[at] = _SHAPES.get(level.get("numFormat"), 0)
        info.numberings[_whole(node.get("id"))] = Numbering(formats, shapes, starts)
    for node in head.iter(_HH + "bullet"):
        info.bullets[_whole(node.get("id"))] = node.get("char", "")
    for node in head.iter(_HH + "paraPr"):
        heading = node.find(_HH + "heading")
        if heading is not None and heading.get("type") in _HEADS:
            info.para_shapes[_whole(node.get("id"))] = (
                _HEADS[heading.get("type")], _whole(heading.get("level"), 0, MAX_LEVELS - 1), _whole(heading.get("idRef")))
    for node in head.iter(_HH + "style"):
        info.styles[_whole(node.get("id"))] = node.get("name", "")
    return info


def _contents(package: Package) -> tuple[object, list, object]:
    """The package document, the body sections in the order of its spine, and the header part."""
    path = "Contents/content.hpf"
    container = package.xml("META-INF/container.xml")
    if container is not None:
        roots = [node for node in container.iter("{*}rootfile")
                 if node.get("media-type") == "application/hwpml-package+xml"]
        if len(roots) != 1:
            raise package.damaged("expected one package rootfile.")
        path = _path(roots[0].get("full-path", ""), "", package)
    root = package.xml(path)
    if root is None or not _OPF.fullmatch(root.tag):
        raise package.damaged("the package has no content list.")
    space = root.tag.removesuffix("package")
    if any(len(root.findall(space + name)) != 1 for name in ("manifest", "spine")):
        raise package.damaged("expected one OPF manifest and spine.")
    manifest: dict[str, str] = {}
    for node in root.find(space + "manifest").iterchildren(space + "item"):
        if not node.get("id") or node.get("id") in manifest:
            raise package.error("invalid_manifest", "missing or duplicate item id.")
        manifest[node.get("id")] = node.get("href", "")

    sections, seen, head = [], set(), None
    for reference in root.find(space + "spine").iterchildren(space + "itemref"):
        identity = reference.get("idref")
        if identity not in manifest or identity in seen:
            raise package.error("invalid_spine", "missing or repeated spine resource.")
        seen.add(identity)
        if not manifest[identity].lower().endswith(".js"):          # some programs list their scripts here too
            part = package.xml(_path(manifest[identity], path, package))
            if part is None:
                raise package.error("invalid_manifest", "missing resource.")
            if part.tag == _HS + "sec":
                sections.append(part)
            elif part.tag == _HH + "head":
                head = part
            else:
                raise package.error("invalid_spine", "unsupported non-section resource.")
    declared = {identity for identity, target in manifest.items() if _SECTION.search(identity) or _SECTION.search(target)}
    if not sections or len(sections) > MAX_SECTIONS or declared - seen:
        raise package.error("missing_section", "declared body sections are missing from spine.")
    if head is None and "header" in manifest:
        head = package.xml(_path(manifest["header"], path, package))
    if head is not None and head.get("secCnt", str(len(sections))) != str(len(sections)):
        raise package.error("missing_section", "header section count disagrees with spine.")
    return root, sections, head


def _facts(root) -> dict:
    """Title, author and times of the document."""
    values = {node.get("name"): (node.text or "").strip() for node in root.iter("{*}meta")}
    title = next(("".join(node.itertext()).strip() for node in root.iter("{*}title")), "")
    times = {name: values.get(key, "") for name, key in (("saved", "ModifiedDate"), ("created", "CreatedDate"))}
    return {"title": title if any(char.isalpha() for char in title) else "", "author": values.get("creator", "")} | {
        name: value for name, value in times.items() if re.match(r"(?:19|20)[0-9]{2}-", value)}


@bounded("hwpx")
def parse_hwpx(content: bytes) -> dict:
    """Read the body of an HWPX document: text, tables, notes, numbering; everything left out is counted."""
    package = Package(content, "hwpx", sealed=True, legacy="legacy_hwp_unsupported")
    if "mimetype" not in package or package.read("mimetype").strip() != _MIME:
        raise package.damaged("the mimetype is missing or wrong.")
    manifest = package.xml("META-INF/manifest.xml")
    if any("encrypt" in name.lower() for name in package.names) or manifest is not None and any(
            "encrypt" in _tag(node.tag).lower() for node in manifest.iter()):
        raise package.error("encrypted_unsupported", "encrypted documents are not opened.", "encrypted_document")
    root, sections, head = _contents(package)
    body, output = _Body(DocInfo() if head is None else _definitions(head)), Output()
    for section in sections:
        settings = next(section.iter(_HP + "secPr"), None)
        body.outline = _whole(settings.get("outlineShapeIDRef")) if settings is not None else 0
        for block in body.paragraphs(section, plain=False) + body.note_blocks():
            output.add(block)
    if not output.blocks and (pictures := _pictures(package, root, sections)):
        return parse_pictures(map(package.read, pictures), len(pictures))
    return body.page(output, "hwpx", _facts(root), len(sections))


def _pictures(package: Package, root, sections) -> list[str]:
    """The parts that hold the pictures of the body, in its order."""
    parts = {item.get("id"): item.get("href", "") for item in root.iter("{*}item")}
    shown = dict.fromkeys(node.get("binaryItemIDRef") for section in sections for node in section.iter("{*}img"))
    return [parts[name] for name in shown if parts.get(name) in package]
