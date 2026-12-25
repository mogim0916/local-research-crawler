"""Word documents (.docx, .docm) with the structure a reader sees: list numbers, links, notes, merged tables, text boxes.

The parts are read directly as ECMA-376 WordprocessingML (transitional and strict). Nothing is run, opened or fetched:
macros, embedded files and external targets are never touched, and only the XML parts that hold text are unpacked.
Tracked changes are read as accepted.
"""

from __future__ import annotations

import posixpath
import re
from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass, field, replace
from itertools import groupby

from ._office_text import MARKUP
from .document_base import MAX_OUTPUT_CHARS, MAX_SPAN, Cell, DocumentParseError, Output, document_page, table_markdown
from .docx_marks import Level, format_number, symbol_text
from .docx_math import Uncertain, latex
from .xml_package import Package, bounded

MAX_BLOCKS = 400_000                    # paragraphs and table cells, also empty ones
MAX_LINKS = 5000
_WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_LINKED = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"

# Marks for what the reader writes itself. XML cannot contain these characters, so the source cannot forge them, and
# table_markdown() leaves them alone while it escapes the text around them.
_SUP, _SUP_END, _SUB, _SUB_END, _ESCAPE, _BACKSLASH = "\x01\x02\x03\x04\x05\x06"
_WRITTEN = {_SUP: "<sup>", _SUP_END: "</sup>", _SUB: "<sub>", _SUB_END: "</sub>", _ESCAPE: "\\", _BACKSLASH: "\\"}
_MARKS = re.compile("[\x01-\x06]")
_LINK, _LINK_END = "link", "link_end"

# Text that Markdown would take for markup and not show: a tag, a heading, a quote, the start of a code block.
_BLOCK_LIKE = re.compile(r"(?m)^(?=#{1,6}(?:\s|$)|>|`{3}|~{3})")
_NATIVE_NUMBER = re.compile(r"[0-9]{1,9}[.)]")
_ORDINAL = re.compile(r"[0-9]$")
_URI_UNSAFE = re.compile(r"[^\x21-\x7e]|[<>\\|\"]")
_SUPERSCRIPT = str.maketrans("0123456789+-−=()ni", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁻⁼⁽⁾ⁿⁱ")
_SUBSCRIPT = str.maketrans("0123456789+-−=()", "₀₁₂₃₄₅₆₇₈₉₊₋₋₌₍₎")
_HAS_SUPERSCRIPT = frozenset("0123456789+-−=()ni")
_HAS_SUBSCRIPT = frozenset("0123456789+-−=()")

# Built-in heading styles by name. Word writes them in English; other programs write their own names.
_HEADING_NAME = re.compile(
    r"(?:heading|제목|개요|見出し|标题|標題|überschrift|titre|título|titolo|заголовок|kop|rubrik|nagłówek)\s*([1-9])", re.I)
_TITLE_NAMES = {"title": 1, "제목": 1, "subtitle": 2, "부제": 2}
_WORD_FILE_TITLE = re.compile(r"Microsoft Word\s+-\s+.+\.docx?", re.I)

_WRAPPERS = frozenset(("sdt", "sdtContent", "customXml", "smartTag", "ins", "moveTo", "AlternateContent", "Choice",
                       "Fallback", "dir", "bdo", "body", "document"))
# Properties and markers without text of their own.
_SILENT = frozenset((
    "pPr", "rPr", "sdtPr", "sdtEndPr", "smartTagPr", "customXmlPr", "tblPr", "tblGrid", "trPr", "tcPr", "sectPr",
    "bookmarkStart", "bookmarkEnd", "proofErr", "permStart", "permEnd", "commentRangeStart", "commentRangeEnd",
    "lastRenderedPageBreak", "softHyphen", "instrText", "delText", "delInstrText", "annotationRef", "footnoteRef",
    "endnoteRef", "separator", "continuationSeparator", "background"))
# Fields that show nothing by design, so that a missing result is no loss.
_INVISIBLE_FIELDS = frozenset(("", "TC", "XE", "RD", "TA", "SET", "ASK", "PRIVATE", "ADVANCE", "NEXT", "NEXTIF",
                               "SKIPIF", "BIBLIOGRAPHY", "INDEX", "TOC", "TOA", "HYPERLINK", "DATABASE", "COMMENTS"))


def _local(node) -> str:
    return node.tag.rpartition("}")[2]


def _int(value, default: int, low: int = 0, high: int = 2_000_000_000) -> int:
    if value is None or not re.fullmatch(r"[+-]?[0-9]{1,10}", value.strip()):
        return default
    return min(max(int(value), low), high)


def _enclosed(match) -> str:
    text = match[1].strip()
    return format_number(int(text), "decimalEnclosedCircle")[0] if re.fullmatch(r"[1-9]|1[0-9]|20", text) else f"({text})"


@dataclass(slots=True)
class _Style:
    """What a style says about structure; None means it leaves the question to the style it is based on."""

    heading: int | None = None        # 1..9; 0 means "body text"
    num_id: str | None = None
    ilvl: int | None = None
    vanish: bool | None = None
    vertical: str | None = None
    strike: bool | None = None

    def over(self, base: "_Style") -> "_Style":
        return _Style(*(own if own is not None else inherited for own, inherited in (
            (self.heading, base.heading), (self.num_id, base.num_id), (self.ilvl, base.ilvl),
            (self.vanish, base.vanish), (self.vertical, base.vertical), (self.strike, base.strike))))


@dataclass(slots=True)
class _Field:
    instruction: list[str] = field(default_factory=list)
    shown: bool = False               # past "separate": what follows is the result
    link: str = ""
    form: object = None               # ffData of a form field
    mark: int = 0                     # how much text the paragraph had when the result began


@dataclass(slots=True)
class _Block:
    """One paragraph, heading ("h"), list item ("li") or table ("t") in reading order."""

    kind: str
    text: str = ""
    level: int = 0
    mark: str = ""
    rows: list | None = None
    header: bool = False


@dataclass(slots=True)
class _TableCell:
    blocks: list
    start: int
    end: int
    rowspan: int = 1


class _Reader:
    def __init__(self, package: Package, main: str):
        self.package = package
        root = package.xml(main)
        if root is None or root.tag != _WORD + "document":
            raise DocumentParseError("docx_invalid_package: Input is not a DOCX document package.",
                                     code="unsupported_format")
        self.root, self.w = root, _WORD
        self.val = self.w + "val"
        self.names: dict[str, str] = {}             # tag -> local name
        self.omitted: Counter = Counter()
        self.warnings: list[str] = []
        self.size = self.equations = self.changes = self.paragraph_numbers = self.seen = 0
        self.links: dict[tuple[str, str], None] = {}
        self.relations = self.main_relations = package.relations(main)
        folder = main.rpartition("/")[0]
        self.parts = {}
        for kind in ("styles", "numbering", "footnotes", "endnotes"):
            self.parts[kind] = self.relations.of(kind, posixpath.join(folder, kind + ".xml"))
        self._read_styles()
        self._read_numbering()
        # The paragraph being written.
        self.pieces: list[tuple] = []
        self.carry: list[tuple] = []                # text whose paragraph mark was deleted: it joins the next paragraph
        self.boxes: list = []
        self.fields: list[_Field] = []
        self.unclosed: set = set()
        self.notes: list[tuple[str, str, str]] = []
        self.note_labels: dict[tuple[str, str], str] = {}
        self.note_counts: Counter = Counter()

    # -- styles and numbering ----------------------------------------------------

    def _child(self, node, *path):
        for name in path:
            if node is None:
                return None
            node = next(node.iterchildren(self.w + name), None)
        return node

    def _value(self, node, *path) -> str | None:
        found = self._child(node, *path)
        return None if found is None else found.get(self.val)

    def _on(self, node, *path) -> bool | None:
        """A toggle property: None when it is absent, True without a value."""
        found = self._child(node, *path)
        return None if found is None else found.get(self.val, "1") not in {"0", "false", "off"}

    def _run_style(self, rpr) -> _Style:
        strike, double = self._on(rpr, "strike"), self._on(rpr, "dstrike")
        return _Style(vanish=self._on(rpr, "vanish"), vertical=self._value(rpr, "vertAlign"),
                      strike=None if strike is None and double is None else bool(strike or double))

    def _read_styles(self) -> None:
        self.styles: dict[str, _Style] = {}
        self.default_style = _Style()
        root = self.package.xml(self.parts["styles"])
        own, based = {}, {}
        default = None
        for node in root.iterchildren(self.w + "style") if root is not None else ():
            identifier = node.get(self.w + "styleId") or ""
            name = (self._value(node, "name") or "").strip()
            style = self._run_style(self._child(node, "rPr"))
            ppr = self._child(node, "pPr")
            outline = _int(self._value(ppr, "outlineLvl"), -1, -1, 9)
            if match := _HEADING_NAME.fullmatch(name):
                style.heading = int(match[1])
            elif name.lower() in _TITLE_NAMES:
                style.heading = _TITLE_NAMES[name.lower()]
            elif outline >= 0:
                style.heading = (outline + 1) % 10
            style.num_id = self._value(ppr, "numPr", "numId")
            level = self._value(ppr, "numPr", "ilvl")
            style.ilvl = None if level is None else _int(level, 0, 0, 8)
            own[identifier], based[identifier] = style, self._value(node, "basedOn")
            if node.get(self.w + "default") in {"1", "true", "on"} and node.get(self.w + "type") == "paragraph":
                default = default or identifier
        for identifier in own:
            chain, seen = [], set()
            at = identifier
            while at in own and at not in self.styles and at not in seen:      # a cycle ends where it closes
                seen.add(at)
                chain.append(at)
                at = based[at]
            base = self.styles.get(at) or _Style()
            for name in reversed(chain):
                base = self.styles[name] = own[name].over(base)
        if default:
            self.default_style = self.styles[default]

    def _read_numbering(self) -> None:
        self.nums: dict[str, tuple[str, dict[int, Level], dict[int, int]]] = {}
        self.counters: dict[str, dict[int, int]] = {}
        self.started: set[tuple[str, int]] = set()
        root = self.package.xml(self.parts["numbering"])
        if root is None:
            return
        abstract, linked, defines = {}, {}, {}
        for node in root.iterchildren(self.w + "abstractNum"):
            identifier = node.get(self.w + "abstractNumId") or ""
            abstract[identifier] = self._levels(node)
            linked[identifier] = self._value(node, "numStyleLink")
            if style := self._value(node, "styleLink"):
                defines[style] = identifier
        for node in root.iterchildren(self.w + "num"):
            identifier = self._value(node, "abstractNumId") or ""
            target = defines.get(linked.get(identifier))      # a list that only names the style which defines it
            if not abstract.get(identifier) and target:
                identifier = target
            levels, starts = abstract.get(identifier, {}), {}
            overrides = list(node.iterchildren(self.w + "lvlOverride"))
            if overrides:
                levels = dict(levels)
            for override in overrides:
                ilvl = _int(override.get(self.w + "ilvl"), 0, 0, 8)
                levels.update({ilvl: level for level in self._levels(override).values()})
                if (start := self._value(override, "startOverride")) is not None:
                    starts[ilvl] = _int(start, 1)
            self.nums[node.get(self.w + "numId") or ""] = identifier, levels, starts

    def _levels(self, node) -> dict[int, Level]:
        levels = {}
        for item in node.iterchildren(self.w + "lvl"):
            # A custom format stands in an alternative: the newer branch comes first.
            formats = list(item.iter(self.w + "numFmt"))
            fonts = self._child(item, "rPr", "rFonts")
            ilvl = _int(item.get(self.w + "ilvl"), 0, 0, 8)
            levels[ilvl] = Level(
                start=_int(self._value(item, "start"), 0),
                format=(formats[0].get(self.val) or "decimal") if formats else "decimal",
                custom=(formats[0].get(self.w + "format") or "") if formats else "",
                text=(self._value(item, "lvlText") or "")[:200],
                glue={"nothing": ""}.get(self._value(item, "suff") or "", " "),
                legal=bool(self._on(item, "isLgl")),
                restart=_int(self._value(item, "lvlRestart"), ilvl, 0, 9),
                style=self._value(item, "pStyle") or "",
                hidden=bool(self._on(item, "rPr", "vanish")),
                font=(fonts.get(self.w + "ascii") or fonts.get(self.w + "hAnsi") or "") if fonts is not None else "")
        return levels

    def _number(self, ppr, style_id: str, style: _Style) -> tuple[int, str, str] | None:
        """Count this paragraph in its list: (level, mark, what separates mark and text)."""
        own = self._child(ppr, "numPr")
        num_id = self._value(own, "numId") or style.num_id
        if num_id not in self.nums:
            return None                  # also numId 0, which takes a paragraph out of the list of its style
        abstract, levels, starts = self.nums[num_id]
        ilvl = self._value(own, "ilvl")
        if ilvl is not None:
            ilvl = _int(ilvl, 0, 0, 8)
        else:
            ilvl = next((number for number, level in levels.items() if style_id and level.style == style_id),
                        style.ilvl or 0)
        level = levels.get(ilvl)
        if level is None:
            return None
        counts = self.counters.setdefault(abstract, {})
        for number, start in starts.items():
            if number <= ilvl and (num_id, number) not in self.started:
                self.started.add((num_id, number))
                counts[number] = start - (number == ilvl)
        for number in range(ilvl):
            if number not in counts:
                counts[number] = levels[number].start if number in levels else 1
        counts[ilvl] = counts[ilvl] + 1 if ilvl in counts else level.start
        for number in [number for number in counts if number > ilvl]:
            if ilvl < (levels[number].restart if number in levels else number):
                del counts[number]
                self.started.discard((num_id, number))
        if level.hidden:
            return ilvl, "", ""
        if level.format == "bullet":
            return ilvl, level.bullet(), " "

        def placed(match):
            number = int(match[1]) - 1
            at = levels.get(number)
            if at is None or number > ilvl:
                return ""
            text, sure = format_number(counts[number], "decimal" if level.legal else at.format, at.custom)
            if not sure:
                self._warn(f"List numbers of the format {at.format} beyond its known signs are not confirmed.")
            return text

        return ilvl, re.sub(r"%([1-9])", placed, level.text).strip(), level.glue

    # -- preparation of a part ----------------------------------------------------

    def _prepare(self, root) -> None:
        """Settle what is not there for a reader: the unused branch of alternatives and tracked deletions."""
        for group in list(root.iter("{http://schemas.openxmlformats.org/markup-compatibility/2006}AlternateContent")):
            branches = list(group)
            keep = next((branch for branch in branches if len(branch)), None)
            for branch in branches:
                if branch is not keep:
                    group.remove(branch)
        for node in list(root.iter(self.w + "del", self.w + "moveFrom")):
            parent = node.getparent()
            if _local(parent) not in {"rPr", "trPr", "ctrlPr"}:
                self.changes += _local(node) == "del"
                parent.remove(node)
        opened = []
        for node in root.iter(self.w + "fldChar"):
            kind = node.get(self.w + "fldCharType")
            if kind == "begin":
                opened.append(node)
            elif kind == "end" and opened:
                opened.pop()
        self.unclosed.update(opened)          # one missing end must not hide the rest of the document
        self.omitted["unclosed_field"] += len(opened)

    def _warn(self, text: str) -> None:
        if text not in self.warnings:
            self.warnings.append(text)

    def _name(self, node) -> str:
        name = self.names.get(node.tag)
        if name is None:
            name = self.names[node.tag] = _local(node)
        return name

    def _inside(self, node, wanted: str):
        """Rows of a table or cells of a row, also inside content controls and tracked insertions."""
        for child in node:
            name = self._name(child)
            if name == wanted:
                yield child
            elif name in _WRAPPERS:
                yield from self._inside(child, wanted)

    # -- blocks -------------------------------------------------------------------

    def _count_block(self) -> None:
        self.seen += 1
        if self.seen > MAX_BLOCKS:
            raise DocumentParseError("docx_too_complex: too many paragraphs or table cells.", code="parser_limit")

    def blocks(self, node) -> list[_Block]:
        """Everything a story, a cell or a text box holds."""
        found: list[_Block] = []
        outer, self.carry = self.carry, []
        self._blocks(node, found)
        if self.carry:
            carried, self.carry = self.carry, []
            if text := self._assembled(carried):
                found.append(_Block("p", text))
        self.carry = outer
        return found

    def _blocks(self, node, found: list[_Block]) -> None:
        for child in node:
            name = self._name(child)
            if name == "p":
                self._paragraph(child, found)
            elif name == "tbl":
                self._table(child, found)
            elif name in {"oMath", "oMathPara"}:
                self.pieces = []
                self._math(child)
                found.append(_Block("p", self._assembled(self.pieces)))
            elif name == "altChunk":
                self.omitted["embedded_document"] += 1
            elif name not in _SILENT:
                self._blocks(child, found)

    def _paragraph(self, node, found: list[_Block]) -> None:
        self._count_block()
        ppr = self._child(node, "pPr")
        style_id = self._value(ppr, "pStyle") or ""
        style = self.styles.get(style_id, self.default_style)
        self.pieces, self.boxes = self.carry, []
        self.carry = []
        self.pieces += [(_LINK, entry.link) for entry in self.fields if entry.link]
        self._inline(node, style)
        mark = self._child(ppr, "rPr")
        frame = self._child(ppr, "framePr")
        pieces, boxes = self.pieces, self.boxes
        joins = (self._child(mark, "del") is not None or self._child(mark, "moveFrom") is not None
                 or frame is not None and frame.get(self.w + "dropCap") in {"drop", "margin"})
        hidden = self._on(mark, "vanish")
        if joins:
            pieces += [(_LINK_END, "")] * sum(bool(entry.link) for entry in self.fields)
            self.carry = pieces
        elif pieces or not (style.vanish if hidden is None else hidden):      # Word does not count hidden paragraphs
            text = self._assembled(pieces)
            number = self._number(ppr, style_id, style)
            outline = _int(self._value(ppr, "outlineLvl"), -1, -1, 9)
            heading = (outline + 1) % 10 if outline >= 0 else style.heading or 0
            if text and heading:
                prefix = number[1] + number[2] if number and number[1] and number[1] != "-" else ""
                found.append(_Block("h", prefix + " ".join(text.split()), min(heading, 6)))
            elif text and number and number[1]:
                found.append(_Block("li", text, number[0], number[1] + number[2]))
            elif text:
                found.append(_Block("p", text))
        for box in boxes:
            # A box is a story of its own: fields around it do not reach into it.
            fields, self.fields = self.fields, []
            found += self.blocks(box)
            self.fields = fields

    # -- text ---------------------------------------------------------------------

    def _emit(self, text: str, form=("", False)) -> None:
        if not text or self.fields and any(not entry.shown for entry in self.fields):
            return
        self.size += len(text)
        if self.size > MAX_OUTPUT_CHARS:
            raise DocumentParseError(f"docx_output_limit: Extracted text exceeds the {MAX_OUTPUT_CHARS:,}-character limit.",
                                     code="parser_limit")
        self.pieces.append((form, text))

    def _inline(self, node, style: _Style) -> None:
        for child in node:
            name = self._name(child)
            if name == "r":
                self._run(child, style)
            elif name == "hyperlink":
                self._linked(self._target(child), child, style)
            elif name == "fldSimple":
                self._linked(self._hyperlink(child.get(self.w + "instr") or ""), child, style)
            elif name in {"oMath", "oMathPara"}:
                self._math(child)
            elif name == "subDoc":
                self.omitted["embedded_document"] += 1
            elif name not in _SILENT:
                self._inline(child, style)

    def _linked(self, url: str, node, style: _Style) -> None:
        if url:
            self.pieces.append((_LINK, url))
        self._inline(node, style)
        if url:
            self.pieces.append((_LINK_END, ""))

    def _target(self, node) -> str:
        _, target, external = self.relations[node.get(_LINKED)]
        anchor = node.get(self.w + "anchor")
        return self._address(target, anchor) if external else ""

    @staticmethod
    def _address(target: str, anchor: str | None) -> str:
        """A web or mail address that can stand in Markdown; every other target is no link."""
        target = target.strip()
        if not re.match(r"(?:https?://|mailto:)\S", target, re.I):
            return ""
        if anchor and "#" not in target:
            target += "#" + anchor
        target = _URI_UNSAFE.sub(lambda match: "".join(f"%{byte:02X}" for byte in match[0].encode()), target)
        if target.count("(") != target.count(")"):
            target = target.replace("(", "%28").replace(")", "%29")
        return target

    def _hyperlink(self, instruction: str) -> str:
        words = [quoted.replace("\\\\", "\\") if quoted else plain
                 for quoted, plain in re.findall(r'"((?:[^"\\]|\\.)*)"|([^\s"]+)', instruction[:10_000])]
        if not words or words[0].upper() != "HYPERLINK":
            return ""
        target = anchor = ""
        at = 1
        while at < len(words):
            word = words[at].lower()
            if word in {"\\l", "\\o", "\\t"}:
                if word == "\\l" and at + 1 < len(words):
                    anchor = words[at + 1]
                at += 1
            elif not word.startswith("\\") and not target:
                target = words[at]
            at += 1
        return self._address(target, anchor)

    def _run(self, node, style: _Style) -> None:
        form, font, hidden = ("", False), "", bool(style.vanish)
        rpr = self._child(node, "rPr")
        if rpr is not None:
            own = self._run_style(rpr)
            named = self.styles.get(self._value(rpr, "rStyle") or "")
            look = own.over(named.over(style) if named else style)
            fonts = self._child(rpr, "rFonts")
            if fonts is not None:
                font = fonts.get(self.w + "ascii") or fonts.get(self.w + "hAnsi") or ""
            hidden = bool(look.vanish)
            form = look.vertical if look.vertical in {"superscript", "subscript"} else "", bool(look.strike)
        elif style.strike or style.vertical:
            form = style.vertical if style.vertical in {"superscript", "subscript"} else "", bool(style.strike)
        if hidden and any(self._name(child) not in _SILENT and self._name(child) != "fldChar" for child in node):
            self.omitted["hidden_text"] += 1
        self._run_content(node, form, font, hidden, style)

    def _run_content(self, node, form, font: str, hidden: bool, style: _Style) -> None:
        for child in node:
            name = self._name(child)
            if name == "fldChar":
                self._field_mark(child, form)
            elif name == "instrText":
                if self.fields and not self.fields[-1].shown:
                    self.fields[-1].instruction.append(child.text or "")
            elif hidden or name in _SILENT:
                continue
            elif name == "t":
                text = (child.text or "").replace("\r", "").replace("\n", " ")
                self._emit(symbol_text(text, font) if font else text, form)
            elif name in {"tab", "ptab"}:
                self._emit("\t", form)
            elif name in {"br", "cr"}:
                self._emit("\n", form)
            elif name == "noBreakHyphen":
                self._emit("\u2011", form)
            elif name == "sym":
                self._symbol(child.get(self.w + "char") or "", child.get(self.w + "font") or font, form)
            elif name in {"footnoteReference", "endnoteReference"}:
                self._note(name[:-9], child.get(self.w + "id") or "")
            elif name == "commentReference":
                self.omitted["comment"] += 1
            elif name in {"drawing", "pict", "object"}:
                self._drawing(child, name)
            elif name == "ruby":
                self._inline(self._child(child, "rubyBase"), style)
                self._emit("(")
                self._inline(self._child(child, "rt"), replace(style, vertical=None))
                self._emit(")")
            elif name == "contentPart":
                self.omitted["ink"] += 1
            elif name in _WRAPPERS:
                self._run_content(child, form, font, hidden, style)

    def _symbol(self, code: str, font: str, form=("", False)) -> None:
        number = int(code, 16) if re.fullmatch(r"[0-9A-Fa-f]{1,5}", code) else 0
        text = symbol_text(chr(number), font) if number >= 32 and not 0xD800 <= number < 0xE000 else ""
        if not text or 0xE000 <= ord(text) < 0xF900:        # a private code says nothing without its font
            self.omitted["symbol"] += 1
            return
        self._emit(text, form)

    def _note(self, kind: str, identifier: str) -> None:
        if any(not entry.shown for entry in self.fields):
            return
        label = self.note_labels.get((kind, identifier))
        if label is None:
            self.note_counts[kind] += 1
            label = ("e" if kind == "endnote" and self.both_notes else "") + str(self.note_counts[kind])
            self.note_labels[kind, identifier] = label
            self.notes.append((kind, identifier, label))
        self._emit(f"[^{label}]")

    # -- fields ---------------------------------------------------------------------

    def _field_mark(self, node, form) -> None:
        kind = node.get(self.w + "fldCharType")
        if kind == "begin":
            if node not in self.unclosed:
                self.fields.append(_Field(form=self._child(node, "ffData")))
            return
        if not self.fields:
            return
        entry = self.fields[-1]
        if kind == "separate" and not entry.shown:
            entry.shown = True
            entry.link = self._hyperlink("".join(entry.instruction))
            if entry.link:
                self.pieces.append((_LINK, entry.link))
            entry.mark = self.size
        elif kind == "end":
            if entry.link:
                self.pieces.append((_LINK_END, ""))
            self.fields.pop()
            if not entry.shown or entry.form is not None and entry.mark == self.size:
                self._bare_field("".join(entry.instruction).strip(), entry, form)

    def _bare_field(self, instruction: str, entry: _Field, form) -> None:
        """A field that stores no result but shows something."""
        name, _, rest = instruction.partition(" ")
        name = name.upper()
        if name == "FORMCHECKBOX":
            box = self._child(entry.form, "checkBox")
            checked = self._on(box, "checked")
            self._emit("☒" if (self._on(box, "default") if checked is None else checked) else "☐", form)
        elif name == "FORMDROPDOWN":
            box = self._child(entry.form, "ddList")
            choices = list(box.iterchildren(self.w + "listEntry")) if box is not None else []
            at = _int(self._value(box, "result") or self._value(box, "default"), 0)
            if at < len(choices):
                self._emit(choices[at].get(self.val) or "", form)
        elif name in {"MACROBUTTON", "GOTOBUTTON"}:
            self._emit(rest.strip().partition(" ")[2].strip(), form)
        elif name == "SYMBOL":
            words = re.findall(r'"([^"]*)"|(\S+)', rest[:500])
            words = [quoted or plain for quoted, plain in words]
            code = words[0] if words else ""
            number = int(code, 16) if re.fullmatch(r"0[xX][0-9A-Fa-f]{1,4}", code) else _int(code, 0, 0, 0xFFFF)
            font = words[words.index("\\f") + 1] if "\\f" in words[:-1] else ""
            self._symbol(f"{number:X}", font, form)
        elif name == "EQ" and (found := re.search(r"\\o\s*\\ac\(\s*[○◯]\s*,([^()\\]{1,20})\)", rest[:2000])):
            self._emit(_enclosed(found), form)          # "enclose characters": 1 in a circle
        elif name == "EQ":
            self.omitted["equation"] += 1
        elif name in {"AUTONUM", "AUTONUMLGL", "AUTONUMOUT"}:      # an older way to number paragraphs
            self.paragraph_numbers += 1
            separator = re.search(r"\\s\s*\"?([^\s\"])", rest[:200])
            self._emit(f"{self.paragraph_numbers}{separator[1] if separator else '.'} ", form)
            self._warn("Paragraph numbers of AUTONUM fields are counted here; the document does not store them.")
        elif name not in _INVISIBLE_FIELDS and not (name == "SEQ" and "\\h" in rest):
            self.omitted["field"] += 1

    # -- formulas, pictures and boxes -----------------------------------------------

    def _math(self, node) -> None:
        display = self._name(node) == "oMathPara"
        for formula in node.iterchildren("{*}oMath") if display else (node,):
            self.equations += 1
            try:
                text = latex(formula).strip().replace("\\", _BACKSLASH)
                if text:
                    self._emit(f"$${text}$$" if display else f"{_BACKSLASH}({text}{_BACKSLASH})")
            except Uncertain:
                self.omitted["equation"] += 1
                self._emit("".join(part.text or "" for part in formula.iter("{*}t")))
            if display:
                self._emit("\n")

    def _drawing(self, node, kind: str) -> None:
        if any(not entry.shown for entry in self.fields):
            return
        described, found = "", False
        waiting = [node]
        while waiting:
            item = waiting.pop()
            name = self._name(item)
            if name == "txbxContent":
                self.boxes.append(item)
                found = True
                continue
            if name == "docPr" or name == "cNvPr" and not described:
                described = item.get("descr") or item.get("title") or described
            elif name in {"pic", "imagedata"} and kind != "object":
                parent = item.getparent()
                if name == "imagedata" and parent is not None:
                    described = described or parent.get("alt") or ""
                if name == "pic":
                    properties = item.find("{*}nvPicPr/{*}cNvPr")
                    if properties is not None:
                        described = described or properties.get("descr") or ""
                self.omitted["image"] += 1
                self._described(described)
                described, found = "", True
                continue
            elif name in {"chart", "relIds"}:
                self.omitted["chart" if name == "chart" else "diagram"] += 1
                self._described(described)
                described, found = "", True
            elif name == "textpath" and item.get("string"):
                self._emit(" ".join(item.get("string").split()))
                found = True
            elif name == "OLEObject":
                equation = (item.get("ProgID") or "").startswith("Equation")
                self.omitted["equation" if equation else "embedded_object"] += 1
                found = True
            waiting.extend(reversed(item))
        if not found:
            self.omitted["embedded_object" if kind == "object" else "shape"] += 1

    def _described(self, text: str) -> None:
        if text := " ".join(text.split()):
            self._emit("![" + text.replace("[", "(").replace("]", ")") + "]()")

    # -- a finished paragraph ---------------------------------------------------------

    def _assembled(self, pieces: list[tuple]) -> str:
        out: list[str] = []
        opened: list[tuple[str, int]] = []

        def close():
            url, start = opened.pop()
            label = "".join(out[start:])
            del out[start:]
            if opened or not label.strip():       # inside another link: only the outer one can be written
                out.append(label)
                return
            core = " ".join(label.split())
            if core.count("[") != core.count("]"):
                core = core.replace("[", _ESCAPE + "[").replace("]", _ESCAPE + "]")
            if len(self.links) < MAX_LINKS:
                self.links[url, _MARKS.sub("", core)] = None
            out.append(label[:len(label) - len(label.lstrip())] + f"[{core}]({url})" + label[len(label.rstrip()):])

        for form, group in groupby(pieces, key=lambda piece: piece[0]):
            if form == _LINK:
                opened.extend((url, len(out)) for _, url in group)
            elif form == _LINK_END:
                for _ in group:
                    if opened:
                        close()
            else:
                out.append(self._formed("".join(text for _, text in group), form, out[-1] if out else ""))
        while opened:
            close()
        text = re.sub(r"[ \t]*\n[ \t]*", "\n", "".join(out)).strip()
        return _BLOCK_LIKE.sub(_ESCAPE, MARKUP.sub(_ESCAPE + r"\g<0>", text))

    @staticmethod
    def _formed(text: str, form: tuple[str, bool], before: str) -> str:
        """Raised, lowered and struck out text, where that changes what it says."""
        vertical, strike = form
        core = text.strip()
        if not core or not (vertical or strike):
            return text
        lead, tail = text[:len(text) - len(text.lstrip())], text[len(text.rstrip()):]
        if vertical and any(char.isalnum() for char in core):
            known, table, start, end = (
                (_HAS_SUPERSCRIPT, _SUPERSCRIPT, _SUP, _SUP_END) if vertical == "superscript" else
                (_HAS_SUBSCRIPT, _SUBSCRIPT, _SUB, _SUB_END))
            if known.issuperset(core):
                core = core.translate(table)
            elif not (core in {"st", "nd", "rd", "th"} and _ORDINAL.search(before)):
                core = start + core + end
        return lead + (f"~~{core}~~" if strike else core) + tail

    # -- tables -------------------------------------------------------------------------

    def _table(self, node, found: list[_Block]) -> None:
        rows: list[list[_TableCell]] = []
        above: dict[int, _TableCell] = {}          # merged cells that reach the row before this one, by first column
        header = False
        for row in self._inside(node, "tr"):
            properties = self._child(row, "trPr")
            if self._child(properties, "del") is not None:
                self.changes += 1
                continue
            if self._on(properties, "hidden"):
                self.omitted["hidden_text"] += 1
                continue
            header = header or not rows and bool(self._on(properties, "tblHeader"))
            cells: list[_TableCell] = []
            at = _int(self._value(properties, "gridBefore"), 0, 0, MAX_SPAN)
            if at:
                cells.append(_TableCell([], 0, at))
            merged = {}
            for cell in self._inside(row, "tc"):
                self._count_block()
                look = self._child(cell, "tcPr")
                if self._child(look, "cellDel") is not None:
                    self.changes += 1
                    continue
                width = _int(self._value(look, "gridSpan"), 1, 1, MAX_SPAN)
                start, at = at, at + width
                blocks = self.blocks(cell)
                down, across = self._child(look, "vMerge"), self._child(look, "hMerge")
                if across is not None and across.get(self.val) != "restart" and cells:
                    cells[-1].end = at
                    cells[-1].blocks += blocks
                    continue
                if down is not None and down.get(self.val) != "restart":
                    if (upper := above.get(start)) is not None and upper.rowspan < MAX_SPAN:
                        upper.rowspan += 1
                        merged[start] = upper
                        self.omitted["merged_cell_text"] += bool(blocks)     # Word keeps it but does not show it
                        continue
                cells.append(_TableCell(blocks, start, at))
                if down is not None:
                    merged[start] = cells[-1]
            above = merged
            if cells or merged:
                rows.append(cells)
        # Word's grid has a line for every cell edge anywhere; only edges where a cell starts make a column.
        edges = sorted({cell.start for row in rows for cell in row})
        if len(rows) == 1 and len(rows[0]) == 1:
            found += rows[0][0].blocks             # a frame around text, not a table
            return
        if len(rows) * len(edges) * 3 > MAX_OUTPUT_CHARS:
            raise DocumentParseError("docx_table_limit: a table has too many cells.", code="parser_limit")
        found.append(_Block("t", header=header, rows=[[
            Cell(_lines(cell.blocks), cell.rowspan,
                 min(max(bisect_left(edges, cell.end) - bisect_left(edges, cell.start), 1), MAX_SPAN))
            for cell in row] for row in rows]))

    # -- the whole document ----------------------------------------------------------------

    def read(self) -> dict:
        self._prepare(self.root)
        self.both_notes = (next(self.root.iter(self.w + "footnoteReference"), None) is not None
                           and next(self.root.iter(self.w + "endnoteReference"), None) is not None)
        story = self.blocks(self.root)
        output = Output(MAX_OUTPUT_CHARS)
        for block in _markdown(story):
            output.add(block)
        for block in self._note_texts():
            output.add(block)
        self._count_margins()
        markdown = _MARKS.sub(lambda match: _WRITTEN[match[0]], output.text())
        if not markdown.strip():
            raise DocumentParseError("docx_no_text: DOCX has no extractable body text or tables.", code="empty")
        if self.changes:
            self._warn(f"Tracked changes are shown as accepted; {self.changes} tracked deletion(s) are not shown.")
        heading = next((block.text for block in story if block.kind == "h"), "")
        return document_page(markdown, engine="docx", links=[{"url": url, "text": text} for url, text in self.links],
                             warnings=self.warnings, omitted=self.omitted, equations=self.equations,
                             **self._properties(re.sub(r"\[\^e?[0-9]+\]", "", _MARKS.sub("", heading)).strip()))

    def _note_texts(self):
        """The notes in the order of their marks; a note may refer to further ones."""
        texts = {}
        at = 0
        while at < len(self.notes):
            kind, identifier, label = self.notes[at]
            at += 1
            if kind not in texts:
                name = self.parts[kind + "s"]
                root = self.package.xml(name)
                if root is not None:
                    self._prepare(root)
                texts[kind] = ({note.get(self.w + "id"): note for note in root} if root is not None else {},
                               self.package.relations(name))
            stories, self.relations = texts[kind]
            self.fields = []
            text = "\n\n".join(_markdown(self.blocks(stories[identifier]))) if identifier in stories else ""
            self.relations = self.main_relations
            if not text:
                self.omitted["empty_note"] += 1
            yield f"[^{label}]: " + re.sub(r"\n(?=[^\n])", "\n    ", text)

    def _count_margins(self) -> None:
        """Headers and footers repeat on every page: they are left out, but a reader should know they exist."""
        for kind, name, external in dict.fromkeys(self.main_relations.values()):
            if kind in {"header", "footer"} and not external:
                try:
                    root = self.package.xml(name)
                except DocumentParseError as exc:
                    self._warn(f"A {kind} could not be read ({exc.code}).")
                    continue
                texts = root.iter(self.w + "t") if root is not None else ()
                self.omitted[kind] += any(char.isalpha() for text in texts for char in text.text or "")

    def _properties(self, heading: str) -> dict:
        name = self.package.relations("").of("core-properties", "docProps/core.xml")
        try:
            root = self.package.xml(name)
        except DocumentParseError:
            root = None
            self._warn("The document properties could not be read.")
        values: dict[str, str] = {}
        for item in root if root is not None else ():
            values.setdefault(_local(item), (item.text or "").strip())
        stored = values.get("title", "")
        title, source = (stored, "DOCX core properties dc:title") if stored else (heading, "DOCX styled body heading")
        if heading and _WORD_FILE_TITLE.fullmatch(stored):
            title, source = heading, "DOCX leading display title"
            self._warn("The embedded title is a Microsoft Word filename. The displayed title comes from the body.")
        authors = [author.strip() for author in values.get("creator", "").split(";") if author.strip()]
        return {"title": title, "title_provenance": source, "authors": authors[:200], "docx_core_title": stored,
                "created_at": values.get("created") or None, "modified_at": values.get("modified") or None}


def _lines(blocks: list[_Block]) -> str:
    """The content of a cell: one line for each paragraph, list item and row of a nested table."""
    lines = []
    for block in blocks:
        if block.kind == "t":
            for row in block.rows:
                if any(cell.text for cell in row):
                    lines.append(" | ".join(" ".join(cell.text.split("\n")) for cell in row))
        else:
            # The bullet of a lone item says nothing, and before a number it reads as a minus.
            shown = block.kind == "li" and (len(blocks) > 1 or block.mark.strip() != "-")
            lines.append((block.mark if shown else "") + block.text)
    return "\n".join(lines)


def _markdown(blocks: list[_Block]):
    """Markdown blocks. List items that follow each other are one block, indented under the item they belong to."""
    for is_list, group in groupby(blocks, key=lambda block: block.kind == "li"):
        if is_list:
            lines, above = [], []
            for block in group:
                mark = block.mark.rstrip()
                if mark == "-":
                    mark = "- "
                elif _NATIVE_NUMBER.fullmatch(mark):
                    mark += " "
                else:
                    mark = "- " + block.mark
                while above and above[-1][0] >= block.level:
                    above.pop()
                indent = " " * sum(width for _, width in above)
                width = 2 if mark.startswith("- ") else len(mark)
                above.append((block.level, width))
                lines.append(indent + mark + block.text.replace("\n", "  \n" + indent + " " * width))
            yield "\n".join(lines)
            continue
        for block in group:
            if block.kind == "t":
                table = table_markdown(block.rows, header=block.header)
                # Inside HTML the text is escaped as HTML already.
                yield table.replace(_ESCAPE, "") if table.startswith("<table>") else table
            else:
                yield "#" * block.level + " " * (block.kind == "h") + block.text.replace("\n", "  \n")


@bounded("docx")
def parse_docx(content: bytes) -> dict:
    """Read the body of a Word document with its lists, tables, links and notes."""
    package = Package(content, "docx", legacy="docx_legacy_word")
    return _Reader(package, package.relations("").of("officeDocument", "word/document.xml")).read()
