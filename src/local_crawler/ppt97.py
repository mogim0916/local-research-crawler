"""Bounded reader of binary PowerPoint presentations (PowerPoint 97-2003), written from Microsoft's open specification
[MS-PPT].

A presentation is a stream of records; a directory, amended by every save, says where its slides lie. Slides are written in
the order of the show, each with its title, text, tables and speaker notes. Macros and objects are never opened.
"""

from __future__ import annotations

import re
import struct
from bisect import bisect_right
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from typing import NamedTuple

from ._office_text import table_text
from .document_base import MAX_SPAN, Cell, DocumentParseError, Output, document_page
from .office97 import (CHILD_ANCHOR, CLIENT_ANCHOR, CLIENT_DATA, CLIENT_TEXT, DRAWING, PICTURE_ID, TABLE_FLAGS, Blocks,
                       Container, Record, Records, Shape, Work, drawing_shapes, guarded, is_link, join_surrogates, link,
                       number_text, symbol)

MAX_PRESENTATION_RECORDS = 2_000_000
MAX_EDITS = 1000
MAX_SLIDES = 5000
MAX_TABLE_CELLS = 20_000
MAX_TEXT_WORK = 50_000_000
_BAND = 90                 # master units (1/576 inch): shapes whose tops differ less stand side by side

_DOCUMENT, _DOCUMENT_ATOM, _SLIDE, _SLIDE_ATOM, _NOTES, _ENVIRONMENT, _SLIDE_PERSIST, _MASTER, _SHOW_INFO = (
    0x03E8, 0x03E9, 0x03EE, 0x03EF, 0x03F0, 0x03F2, 0x03F3, 0x03F8, 0x03F9)
_OBJECTS, _ART, _LIST, _FONTS, _FONT, _OBJECT_REF, _PLACEHOLDER = 0x0409, 0x040C, 0x07D0, 0x07D5, 0x0FB7, 0x0BC1, 0x0BC3
_OUTLINE_REF, _TEXT_HEADER, _TEXT_WIDE, _TEXT_STYLE, _TEXT_LEVELS, _MASTER_STYLE, _TEXT_BYTES = (
    0x0F9E, 0x0F9F, 0x0FA0, 0x0FA1, 0x0FA2, 0x0FA3, 0x0FA8)
_NUMBERING, _OUTLINE_NUMBERING, _OUTLINE_NUMBERING_HEAD, _STRING = 0x0FAC, 0x0FAE, 0x0FAF, 0x0FBA
_OLE_ATOM, _LINK_ATOM, _LINK, _SLIDE_NUMBER, _LINK_RANGE, _SLIDE_LIST, _ACTION, _ACTION_ATOM, _EDIT, _DIRECTORY = (
    0x0FC3, 0x0FD3, 0x0FD7, 0x0FD8, 0x0FDF, 0x0FF0, 0x0FF2, 0x0FF3, 0x0FF5, 0x1772)
_OLE_KINDS, _MEDIA_KINDS = {0x0FCC, 0x0FCE, 0x0FEE}, set(range(0x1004, 0x1011))
_VARIABLE_TEXT = {0x0FF7, 0x0FF8, 0x0FF9, 0x0FFA, 0x1015}        # dates, header and footer inside a text
_TAGS, _TAG, _TAG_DATA, _COMMENT = 0x1388, 0x138A, 0x138B, 0x2EE0

_TITLES, _RUNNING, _NOTES_BODY = {13, 15, 17}, {7, 8, 9, 10}, 12       # placeholder kinds
_TITLE_TYPES, _BODY_TYPES = {0, 6}, {1, 5, 7, 8}
_GENERIC_TITLE = re.compile(
    r"(?:Microsoft )?PowerPoint.{0,20}|(?:Slide|슬라이드)\s*\d+|No Slide Title|(?:슬라이드 )?제목 없음", re.I)

# The automatic numbers: format (MSONFC) and what stands around it
_SCHEMES = {0: (4, "{}."), 1: (3, "{}."), 2: (0, "{})"), 3: (0, "{}."), 4: (2, "({})"), 5: (2, "{})"), 6: (2, "{}."),
            7: (1, "{}."), 8: (4, "({})"), 9: (4, "{})"), 10: (3, "({})"), 11: (3, "{})"), 12: (0, "({})"), 13: (0, "{}"),
            14: (1, "({})"), 15: (1, "{})"), 16: (37, "{}"), 17: (37, "{}."), 18: (18, "{}"), 19: (18, "{}"), 20: (18, "{}"),
            21: (33, "{}"), 22: (33, "{}."), 26: (11, "{}"), 27: (11, "{}."), 28: (14, "{}"), 29: (14, "{}．"),
            38: (11, "{}．")}


def _bad(message: str) -> DocumentParseError:
    return DocumentParseError(message, code="unsupported_format")


class _Line(NamedTuple):
    """One paragraph: its level, its bullet ("" for none, "-", or a number scheme) and its text."""

    level: int
    mark: str
    text: str


class _Para(NamedTuple):
    end: int                      # character behind the run
    level: int
    bullet: bool | None           # None: as the master says


class _Char(NamedTuple):
    end: int
    extension: int                # which entry of the PowerPoint 2000 extension belongs to the run
    fonts: tuple[int, ...]


@dataclass(slots=True)
class _Text:
    """One text with the records that describe it, still unread."""

    type: int
    parts: list[Record]
    numbering: bytes = b""


class _Reader16:
    """Reads the optional fields of a property exception one after another."""

    def __init__(self, data: bytes, at: int = 0):
        self.data, self.at = data, at

    def number(self, form: str) -> int:
        value, = struct.unpack_from("<" + form, self.data, self.at)
        self.at += struct.calcsize(form)
        return value

    def skip(self, mask: int, sizes: dict[int, int]) -> None:
        self.at += sum(size for bit, size in sizes.items() if mask >> bit & 1)

    def paragraph(self) -> bool | None:
        """A TextPFException; only whether the paragraph has a bullet is kept."""
        mask, bullet = self.number("I"), None
        if mask & 0xF:
            flags = self.number("H")
            bullet = bool(flags & 1) if mask & 1 else None
        self.skip(mask, {7: 2, 4: 2, 6: 2, 5: 4, 11: 2, 12: 2, 13: 2, 14: 2, 8: 2, 10: 2, 15: 2})
        if mask >> 20 & 1:
            count = self.number("H")
            self.at += 4 * count
        self.at += 2 * (mask >> 16 & 1) + 2 * bool(mask & 0xE0000) + 2 * (mask >> 21 & 1)
        return bullet

    def character(self) -> tuple[int, tuple[int, ...]]:
        """A TextCFException: the extension number and the fonts (symbol font first)."""
        mask = self.number("I")
        style = self.number("H") if mask & 0x3EB7 else 0
        fonts = {bit: self.number("H") for bit in (16, 21, 22, 23) if mask >> bit & 1}
        self.skip(mask, {17: 2, 18: 4, 19: 2})
        return style >> 10 & 15, tuple(fonts[bit] for bit in (23, 16, 22, 21) if bit in fonts)


def _numbering(data: bytes) -> list[tuple[int, int] | None]:
    """(scheme, first number) of every entry of a StyleTextProp9Atom; None where nothing is numbered."""
    reader, found = _Reader16(data), []
    try:
        while reader.at + 4 <= len(data) and len(found) < 4096:
            mask = reader.number("I")
            reader.at += 2 * (mask >> 23 & 1)
            on = reader.number("H") if mask >> 25 & 1 else 0
            scheme = (reader.number("H"), reader.number("H")) if mask >> 24 & 1 else (3, 1)
            found.append(scheme if on else None)
            mask = reader.number("I")
            reader.at += 4 * (mask >> 20 & 1)
            mask = reader.number("I")
            reader.skip(mask, {0: 2, 1: 2, 2: 2, 6: 2, 5: 4})
            if mask >> 9 & 1:
                count = reader.number("I")
                reader.at += 4 * count
    except struct.error:
        pass            # the entries before the damage stay usable
    return found


class _File:
    """The record stream, the directory of its slides and what they share: fonts, bullets, links and objects."""

    def __init__(self, content: bytes):
        box = Container(content, "ppt")
        folder = "PP97_DUALSTORAGE/" if box.exists("PP97_DUALSTORAGE/PowerPoint Document") else ""
        self.properties = box.properties()
        self.data = box.read(folder + "PowerPoint Document") or b""
        self.records = Records(self.data, MAX_PRESENTATION_RECORDS)
        self.persist: dict[int, int] = {}
        document = self._read_edits(box.read(folder + "Current User") or b"")
        self.document = self.at(document, {_DOCUMENT})
        if self.document is None:
            raise _bad("ppt_damaged: the document record is missing.")
        self.first_number = 1
        self.fonts: dict[int, str] = {}
        self.links: dict[int, str] = {}
        self.objects: dict[int, str] = {}
        self.bullets: dict[tuple[int, int], bool] = {}            # (text type, level) of the whole presentation
        self.lists: dict[int, list[tuple[int, int, list[_Text]]]] = {0: [], 1: [], 2: []}
        self.outline_numbering: dict[tuple[int, int], bytes] = {}
        self._master_bullets: dict[int, dict[tuple[int, int], bool]] = {}
        self._read_document()

    # -- where things are --------------------------------------------------------------------------

    def _read_edits(self, user: bytes) -> int:
        """Fill the directory, newest entries first, and return the number of the document record."""
        at = -1
        if len(user) >= 20:
            token, at = struct.unpack_from("<2I", user, 12)
            if token == 0xF3D1C4DF:
                raise DocumentParseError("ppt_encrypted: the presentation needs a password.", code="encrypted_document")
        if self._edit(at) is None:
            at = max(self.data.rfind(b"\xf5\x0f\x1c\0\0\0"), self.data.rfind(b"\xf5\x0f\x20\0\0\0")) - 2
        document, seen = 0, set()
        while (edit := self._edit(at)) is not None and at not in seen and len(seen) < MAX_EDITS:
            seen.add(at)
            _, _, before, directory, number = struct.unpack_from("<5I", self.data, edit.start)
            if edit.end - edit.start >= 32 and struct.unpack_from("<I", self.data, edit.start + 28)[0]:
                raise DocumentParseError("ppt_encrypted: the presentation needs a password.", code="encrypted_document")
            document = document or number
            self._read_directory(directory)
            at = before or -1
        if not self.persist:
            raise _bad("ppt_damaged: the directory of the slides is missing.")
        return document

    def _edit(self, at: int) -> Record | None:
        record = self.at_offset(at, {_EDIT})
        return record if record and record.end - record.start >= 28 else None

    def _read_directory(self, at: int) -> None:
        record = self.at_offset(at, {_DIRECTORY})
        if record is None:
            return
        at = record.start
        while at + 4 <= record.end:
            head, = struct.unpack_from("<I", self.data, at)
            first, count = head & 0xFFFFF, min(head >> 20, (record.end - at - 4) // 4)
            for index, offset in enumerate(struct.unpack_from(f"<{count}I", self.data, at + 4)):
                self.persist.setdefault(first + index, offset)
            at += 4 + 4 * count if count else 4

    def at_offset(self, at: int, kinds: set[int]) -> Record | None:
        record = next(self.records.children(at, len(self.data)), None) if 0 <= at < len(self.data) else None
        return record if record and record.kind in kinds else None

    def at(self, number: int, kinds: set[int]) -> Record | None:
        return self.at_offset(self.persist.get(number, -1), kinds)

    # -- what the document record holds ------------------------------------------------------------

    def _read_document(self) -> None:
        records = self.records
        for part in records.inside(self.document):
            if part.kind == _DOCUMENT_ATOM and part.end - part.start >= 34:
                self.first_number, = struct.unpack_from("<H", self.data, part.start + 32)
            elif part.kind == _ENVIRONMENT:
                self.bullets.update(self._read_bullets(part))
                for block in records.inside(part):
                    if block.kind == _FONTS:
                        for font in records.inside(block):
                            if font.kind == _FONT:
                                name = records.bytes(font)[:64].decode("utf-16-le", "replace")
                                self.fonts[font.instance] = name.split("\0", 1)[0]
            elif part.kind == _OBJECTS:
                for block in records.inside(part):
                    self._read_object(block)
            elif part.kind == _LIST:
                for data in self.tag_data(part):
                    self._read_outline_numbering(data)
            elif part.kind == _SLIDE_LIST and part.instance in self.lists:
                self._read_slide_list(part, self.lists[part.instance])

    def _read_object(self, block: Record) -> None:
        parts = {(part.kind, part.instance): part for part in self.records.inside(block)}
        texts = {instance: self.string(part) for (kind, instance), part in parts.items() if kind == _STRING}
        head = parts.get((_LINK_ATOM, 0)) if block.kind == _LINK else parts.get((_OLE_ATOM, 0))
        if head is None or head.end - head.start < 4:
            return
        if block.kind == _LINK:
            place = texts.get(3, "")
            self.links[struct.unpack_from("<I", self.data, head.start)[0]] = texts.get(1, "") + (
                f"#{place}" if place and "#" not in texts.get(1, "") else "")
        elif block.kind in _OLE_KINDS and head.end - head.start >= 12:
            name = f"{texts.get(2, '')} {texts.get(1, '')}".casefold()
            self.objects[struct.unpack_from("<I", self.data, head.start + 8)[0]] = (
                "equation" if "equation" in name else "chart" if "chart" in name or "msgraph" in name else "embedded_object")

    def string(self, record: Record) -> str:
        return self.records.bytes(record)[:8192].decode("utf-16-le", "replace").split("\0", 1)[0]

    def _read_slide_list(self, block: Record, slides: list[tuple[int, int, list[_Text]]]) -> None:
        for part in self.records.inside(block):
            if part.kind == _SLIDE_PERSIST and part.end - part.start >= 16:
                if len(slides) >= MAX_SLIDES:
                    raise DocumentParseError("ppt_slide_limit: the presentation has too many slides.", code="parser_limit")
                number, _, _, name = struct.unpack_from("<4I", self.data, part.start)
                slides.append((number, name, []))
            elif part.kind == _TEXT_HEADER and slides:
                slides[-1][2].append(self._text(part))
            elif slides and slides[-1][2]:
                slides[-1][2][-1].parts.append(part)

    def _text(self, header: Record) -> _Text:
        return _Text(struct.unpack_from("<I", self.data, header.start)[0] if header.end - header.start >= 4 else 4, [])

    def tag_data(self, block: Record) -> Iterator[Record]:
        """The data that later versions of PowerPoint attached to the document, a slide or a shape."""
        for tags in self.records.inside(block):
            if tags.kind == _TAGS:
                for tag in self.records.inside(tags):
                    if tag.kind == _TAG:
                        yield from (part for part in self.records.inside(tag) if part.kind == _TAG_DATA)

    def _read_outline_numbering(self, data: Record) -> None:
        for block in self.records.inside(data):
            if block.kind == _OUTLINE_NUMBERING:
                key = None
                for part in self.records.inside(block):
                    if part.kind == _OUTLINE_NUMBERING_HEAD and part.end - part.start >= 4:
                        key = struct.unpack_from("<I", self.data, part.start)[0], part.instance
                    elif part.kind == _NUMBERING and key:
                        self.outline_numbering[key] = self.records.bytes(part)

    # -- bullets that come from the master ---------------------------------------------------------

    def _read_bullets(self, block: Record) -> dict[tuple[int, int], bool]:
        found = {}
        for part in self.records.inside(block):
            if part.kind != _MASTER_STYLE:
                continue
            reader = _Reader16(self.records.bytes(part))
            try:
                for level in range(min(reader.number("H"), 5)):
                    if part.instance >= 5:
                        level = reader.number("H")
                    bullet = reader.paragraph()
                    if bullet is not None:
                        found[part.instance, level] = bullet
                    reader.character()
            except struct.error:
                pass          # the levels before the damage stay usable
        return found

    def master_bullets(self, name: int) -> dict[tuple[int, int], bool]:
        """The bullets of a slide's master; a title master refers to a main master."""
        if name not in self._master_bullets:
            numbers = {master: number for number, master, _ in self.lists[1]}
            record = self.at(numbers.get(name, -1), {_MASTER, _SLIDE})
            if record and record.kind == _SLIDE:
                main = next((struct.unpack_from("<I", self.data, part.start + 12)[0] for part in self.records.inside(record)
                             if part.kind == _SLIDE_ATOM and part.end - part.start >= 16), -1)
                record = self.at(numbers.get(main, -1), {_MASTER})
            self._master_bullets[name] = self.bullets | (self._read_bullets(record) if record else {})
        return self._master_bullets[name]


# -- texts ---------------------------------------------------------------------------------------------------------------

class _Texts:
    def __init__(self, file: _File, omitted: Counter, links: dict[str, None]):
        self.file, self.omitted, self.links = file, omitted, links
        self.work = Work("ppt", MAX_TEXT_WORK)       # many shapes may show the same text

    def lines(self, text: _Text, bullets: dict[tuple[int, int], bool], slide_number: int, address: str = "") -> list[_Line]:
        """The paragraphs with their marks. `address` is the link of the whole shape."""
        records, data = self.file.records, self.file.data
        content, style, levels, links, target = "", b"", b"", [], ""
        fields: dict[int, str | None] = {}
        for part in text.parts:
            if part.kind == _TEXT_WIDE:
                raw = records.bytes(part)
                content = "".join(map(chr, struct.unpack_from(f"<{len(raw) // 2}H", raw)))
            elif part.kind == _TEXT_BYTES:
                content = records.bytes(part).decode("latin-1")
            elif part.kind == _TEXT_STYLE:
                style = records.bytes(part)
            elif part.kind == _TEXT_LEVELS:
                levels = records.bytes(part)
            elif part.kind == _ACTION and part.instance == 0:
                target = self.target(part)
            elif part.kind == _LINK_RANGE and part.instance == 0 and part.end - part.start >= 8:
                if target:
                    links.append((*struct.unpack_from("<2i", data, part.start), target))
                target = ""
            elif part.end - part.start >= 4 and (part.kind == _SLIDE_NUMBER or part.kind in _VARIABLE_TEXT):
                position, = struct.unpack_from("<I", data, part.start)
                fields[position] = str(slide_number) if part.kind == _SLIDE_NUMBER else None
        if not content:
            return []
        if fields and not "".join(char for at, char in enumerate(content) if at not in fields).strip():
            self.omitted["footer"] += 1              # a page number or date that stands alone
            return []
        self.work.spend(len(content) + len(style) + len(levels) + len(text.numbering))
        paras, chars = self._runs(style, len(content))
        if not paras and levels:
            paras = self._levels(levels)
        numbers = self._numbers(chars, text.numbering)
        para_ends, char_ends = [para.end for para in paras], [run.end for run in chars]
        lines, counters, start = [], {}, 0
        for piece in content.split("\r"):
            self.work.spend(len(links) + len(fields))
            index = bisect_right(para_ends, start)
            para = paras[index] if index < len(paras) else _Para(0, 0, None)
            level = min(para.level, 8)
            shown = self._shown(content, start, start + len(piece), (char_ends, chars), fields, links)
            if not links and address and shown.strip():
                shown = self._link(shown.strip(), address)
            bullet = para.bullet if para.bullet is not None else self._inherited(bullets, text.type, level)
            scheme = numbers[bisect_right(char_ends, start)] if numbers and start < char_ends[-1] else None
            start += len(piece) + 1
            if not shown.strip():
                continue
            for deeper in [other for other in counters if other > level]:
                del counters[deeper]
            mark = "-" if bullet and text.type not in _TITLE_TYPES else ""
            if mark and scheme:
                known, count = counters.get(level, (None, 0))
                count = count + 1 if known == scheme else max(1, scheme[1])
                counters[level] = scheme, count
                mark = self._number(count, scheme[0])
            else:
                counters.pop(level, None)
            lines.append(_Line(level, mark, shown.strip()))
        return lines

    def target(self, action: Record) -> str:
        """The address an action opens, when it is one we show."""
        for part in self.file.records.inside(action):
            if part.kind == _ACTION_ATOM and part.end - part.start >= 8:
                address = self.file.links.get(struct.unpack_from("<I", self.file.data, part.start + 4)[0], "")
                return address if is_link(address) else ""
        return ""

    def _link(self, text: str, address: str) -> str:
        self.links[address] = None
        return link(text, address)

    @staticmethod
    def _runs(style: bytes, length: int) -> tuple[list[_Para], list[_Char]]:
        """The paragraph and character runs. Both cover one character more than the text has."""
        reader, paras, chars, end = _Reader16(style), [], [], 0
        try:
            while end <= length and reader.at < len(style):
                end += max(1, reader.number("I"))
                level = reader.number("H")
                paras.append(_Para(end, level, reader.paragraph()))
            end = 0
            while end <= length and reader.at < len(style):
                end += max(1, reader.number("I"))
                chars.append(_Char(end, *reader.character()))
        except struct.error:
            pass            # the runs before the damage stay usable
        return paras, chars

    @staticmethod
    def _levels(data: bytes) -> list[_Para]:
        paras, end = [], 0
        for count, level in struct.iter_unpack("<IH", data[:len(data) // 6 * 6]):
            end += max(1, count)
            paras.append(_Para(end, level, None))
        return paras

    @staticmethod
    def _numbers(chars: list[_Char], numbering: bytes) -> list[tuple[int, int] | None]:
        """The numbering of every character run: neighbouring runs of one extension number share an entry."""
        if not numbering or not chars:
            return []
        entries = _numbering(numbering)
        found, at, last = [], -1, None
        for run in chars:
            if run.extension != last:
                last = run.extension
                at += 1
                while at < len(entries) and at % 16 != last:
                    at += 1
            found.append(entries[at] if at < len(entries) else None)
        return found

    @staticmethod
    def _inherited(bullets: dict[tuple[int, int], bool], kind: int, level: int) -> bool:
        kinds = (kind, 1) if kind in _BODY_TYPES else (kind,)
        return next((bullets[key, level] for key in kinds if (key, level) in bullets), False)

    def _number(self, count: int, scheme: int) -> str:
        style, form = _SCHEMES.get(scheme, (0, "{}."))
        self.omitted["list_number"] += scheme not in _SCHEMES
        return form.format(number_text(count, style))

    def _shown(self, content: str, start: int, end: int, chars: tuple[list[int], list[_Char]],
               fields: dict[int, str | None], links: list[tuple[int, int, str]]) -> str:
        """The text of one paragraph with its fields, symbols and links."""
        cuts = {start, end}
        ranges = [(max(first, start), min(last, end), address) for first, last, address in links
                  if first < end and last > start]
        cuts.update(edge for first, last, _ in ranges for edge in (first, last))
        edges, out = sorted(cuts), []
        for first, last in zip(edges, edges[1:]):
            text = content[first:last]
            if any(first <= at < last for at in fields) or _SPECIAL.search(text):
                text = "".join(self._char(content[at], at, chars, fields) for at in range(first, last))
            text = join_surrogates(text)
            address = next((address for begin, stop, address in ranges if begin <= first < stop), "")
            out.append(self._link(text, address) if address and text.strip() else text)
        return "".join(out)

    def _char(self, char: str, at: int, chars: tuple[list[int], list[_Char]], fields: dict[int, str | None]) -> str:
        if at in fields:
            self.omitted["field_without_result"] += fields[at] is None
            return fields[at] or ""
        if char == "\x0b":
            return "\n"
        if not "\ue000" <= char <= "\uf8ff":
            return char if char >= " " or char == "\t" else ""
        ends, runs = chars
        index = bisect_right(ends, at)
        fonts = [self.file.fonts.get(font, "") for font in (runs[index].fonts if index < len(runs) else ())]
        found = next(filter(None, (symbol(ord(char), font) for font in fonts if font)), None)
        self.omitted["symbol"] += found is None
        return found or char


_SPECIAL = re.compile("[\x00-\x08\x0a-\x1f\ue000-\uf8ff]")


# -- slides --------------------------------------------------------------------------------------------------------------

class _Slide:
    """The shapes of one slide, sorted into title, contents and speaker notes."""

    def __init__(self, reader: _Presentation, record: Record, texts: list[_Text], bullets, name: int, number: int):
        self.reader, self.file, self.texts, self.bullets = reader, reader.file, texts, bullets
        self.name, self.number = name, number
        self.used: set[int] = set()
        self.title: list[str] = []
        self.shapes: list[Shape] = []
        self.title_shape: Shape | None = None
        records = self.file.records
        for part in records.inside(record):
            if part.kind == _ART:
                for drawing in records.inside(part):
                    if drawing.kind == DRAWING:
                        self.shapes += [shape for shape in drawing_shapes(records, drawing) if shape.shown]
        for data in self.file.tag_data(record):
            reader.omitted["comment"] += sum(part.kind == _COMMENT for part in records.inside(data))

    def place(self, shape: Shape) -> tuple[int, int, int, int]:
        """(top, left, right, bottom)"""
        data = self.file.data
        if anchor := shape.parts.get(CHILD_ANCHOR):
            if anchor.end - anchor.start >= 16:
                left, top, right, bottom = struct.unpack_from("<4i", data, anchor.start)
                return top, left, right, bottom
        if anchor := shape.parts.get(CLIENT_ANCHOR):
            size = anchor.end - anchor.start
            if size >= 8:
                return struct.unpack_from("<4i" if size >= 16 else "<4h", data, anchor.start)
        return 0, 0, 0, 0

    def ordered(self, shapes: list[Shape]) -> list[Shape]:
        """Top to bottom; what stands side by side goes from left to right."""
        rows: list[tuple[int, list[tuple[int, int, Shape]]]] = []
        for index, shape in enumerate(sorted(shapes, key=lambda shape: self.place(shape)[:2])):
            top, left, _, _ = self.place(shape)
            if not rows or top - rows[-1][0] > _BAND:
                rows.append((top, []))
            rows[-1][1].append((left, index, shape))
        return [shape for _, row in rows for _, _, shape in sorted(row, key=lambda item: item[:2])]

    def placeholder(self, shape: Shape) -> int:
        if data := shape.parts.get(CLIENT_DATA):
            for part in self.file.records.inside(data):
                if part.kind == _PLACEHOLDER and part.end - part.start >= 5:
                    return self.file.data[part.start + 4]
        return 0

    def text(self, shape: Shape) -> _Text | None:
        """The text of a shape: its own, or one kept in the outline of the presentation."""
        box = shape.parts.get(CLIENT_TEXT)
        if box is None:
            return None
        found = None
        for part in self.file.records.inside(box):
            if part.kind == _OUTLINE_REF and part.end - part.start >= 4:
                index, = struct.unpack_from("<I", self.file.data, part.start)
                if index >= len(self.texts):
                    return None
                self.used.add(index)
                found = self.texts[index]
                found.numbering = self.file.outline_numbering.get((self.name, index), b"")
                return found
            if part.kind == _TEXT_HEADER:
                found = self.file._text(part)
            elif found:
                found.parts.append(part)
        if found and (data := shape.parts.get(CLIENT_DATA)):
            for extra in self.file.tag_data(data):
                for part in self.file.records.inside(extra):
                    if part.kind == _NUMBERING:
                        found.numbering = self.file.records.bytes(part)
        return found

    def lines(self, shape: Shape) -> list[_Line]:
        text = self.text(shape)
        if text is None:
            return []
        address = ""
        if data := shape.parts.get(CLIENT_DATA):
            address = next((self.reader.texts.target(part) for part in self.file.records.inside(data)
                            if part.kind == _ACTION and part.instance == 0), "")
        return self.reader.texts.lines(text, self.bullets, self.number, address)

    def find_title(self) -> str:
        for shape in self.ordered(self.shapes):
            if self.placeholder(shape) in _TITLES or not shape.children and (text := self.text(shape)) and (
                    text.type in _TITLE_TYPES):
                lines = self.lines(shape)
                if lines:
                    self.title_shape = shape
                    return " ".join(" ".join(line.text for line in lines).split())
        return ""

    def write(self, shapes: list[Shape], blocks: Blocks) -> None:
        for shape in self.ordered(shapes):
            if shape is self.title_shape or not shape.shown:
                continue
            blocks.close()
            if shape.children:
                if not self._table(shape, blocks):
                    self.write(shape.children, blocks)
            else:
                self._shape(shape, blocks)

    def _shape(self, shape: Shape, blocks: Blocks) -> None:
        kind, omitted = self.placeholder(shape), self.reader.omitted
        lines = self.lines(shape)
        if kind in _RUNNING:
            omitted["footer"] += bool(lines)
            return
        for line in lines:
            if line.mark:
                blocks.item(line.level, line.mark, line.text)
            else:
                blocks.paragraph(line.text)
        art = " ".join(shape.word_art.split())
        if art:
            blocks.paragraph(art)
        found = self._object(shape)
        if found:
            omitted[found] += 1
        elif not lines and not art and not kind and shape.type != 20 and CLIENT_TEXT not in shape.parts:
            omitted["drawing"] += 1            # lines and empty text boxes say nothing

    def _object(self, shape: Shape) -> str:
        if data := shape.parts.get(CLIENT_DATA):
            for part in self.file.records.inside(data):
                if part.kind == _OBJECT_REF and part.end - part.start >= 4:
                    return self.file.objects.get(struct.unpack_from("<I", self.file.data, part.start)[0], "media")
        return "image" if PICTURE_ID in shape.options else ""

    def _table(self, group: Shape, blocks: Blocks) -> bool:
        """A table is a group of text shapes; the lines among them are its borders. Newer files mark such a group,
        in older ones it is a table when its shapes fill a grid without a gap."""
        shapes = [shape for shape in group.children if shape.shown and shape.type != 20]
        flags = group.options.get(TABLE_FLAGS, 0)
        marked = isinstance(flags, int) and flags & 1
        if not marked and (len(shapes) < 4 or any(shape.children or CLIENT_TEXT not in shape.parts for shape in shapes)):
            return False
        cells = [(place, shape) for shape in shapes for place in [self.place(shape)]
                 if place[2] > place[1] and place[3] > place[0]]
        if not cells or len(cells) > MAX_TABLE_CELLS:
            return False
        tops = _edges([edge for place, _ in cells for edge in (place[0], place[3])])
        lefts = _edges([edge for place, _ in cells for edge in (place[1], place[2])])
        size = (len(tops) - 1) * (len(lefts) - 1)
        if size > 4 * MAX_TABLE_CELLS or len(tops) < 2 or len(lefts) < 2:
            return False
        taken: set[tuple[int, int]] = set()
        areas = []
        for (top, left, right, bottom), shape in cells:
            row, column = _index(tops, top), _index(lefts, left)
            height, width = max(1, _index(tops, bottom) - row), max(1, _index(lefts, right) - column)
            area = {(line, place) for line in range(row, row + height) for place in range(column, column + width)}
            if row >= len(tops) - 1 or max(height, width) > MAX_SPAN or area & taken:
                return False                               # shapes that overlap are no table
            taken |= area
            areas.append((row, column, height, width, shape))
        if not marked and (len(taken) < size or len(tops) < 3 or len(lefts) < 3):
            return False
        rows: list[dict[int, Cell]] = [{} for _ in tops[1:]]
        for row, column, height, width, shape in areas:
            found = self._object(shape)
            if found:
                self.reader.omitted[found] += 1
            lines = self.lines(shape)
            text = lines[0].text if len(lines) == 1 and lines[0].mark == "-" else "\n".join(
                f"{line.mark} {line.text}".strip() for line in lines)
            rows[row][column] = Cell(text, height, width)
        for row, line in enumerate(rows):
            line.update((column, Cell()) for column in range(len(lefts) - 1) if (row, column) not in taken)
        blocks.block(table_text([[line[column] for column in sorted(line)] for line in rows]))
        return True


def _edges(values: list[int]) -> list[int]:
    """The grid lines; edges of one line may differ by a rounding error."""
    edges: list[int] = []
    for value in sorted(set(values)):
        if not edges or value - edges[-1] > 8:
            edges.append(value)
    return edges


def _index(edges: list[int], value: int) -> int:
    return max(0, bisect_right(edges, value) - 1)


class _Presentation:
    def __init__(self, file: _File):
        self.file = file
        self.omitted: Counter = Counter()
        self.links: dict[str, None] = {}
        self.texts = _Texts(file, self.omitted, self.links)
        self.title = ""
        self.hidden = self.missing = self.slides = 0

    def read(self) -> str:
        output, file = Output(), self.file
        blocks = Blocks(output)
        notes = {name: number for number, name, _ in file.lists[2]}
        for number, (persist, name, texts) in enumerate(file.lists[0], file.first_number):
            record = file.at(persist, {_SLIDE})
            if record is None:
                self.missing += 1
                continue
            master, speaker, hidden = self._facts(record)
            if hidden:
                self.hidden += 1
                continue
            self.slides += 1
            slide = _Slide(self, record, texts, file.master_bullets(master), name, number)
            title = slide.find_title()
            plain = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", title[:1000])
            self.title = self.title or plain
            blocks.heading(2, f"Slide {number}" + (f": {title}" if title else ""))
            slide.write(slide.shapes, blocks)
            blocks.close()
            self.omitted["outline_text"] += sum(
                1 for index, text in enumerate(texts) if index not in slide.used
                and self.texts.lines(text, slide.bullets, number))
            page = file.at(notes.get(speaker, -1), {_NOTES}) if speaker else None
            if page:
                self._notes(page, number, blocks)
        return output.text()

    def _facts(self, record: Record) -> tuple[int, int, bool]:
        """Master, notes page, and whether the show leaves the slide out."""
        master = notes = 0
        hidden = False
        for part in self.file.records.inside(record):
            if part.kind == _SLIDE_ATOM and part.end - part.start >= 20:
                master, notes = struct.unpack_from("<2I", self.file.data, part.start + 12)
            elif part.kind == _SHOW_INFO and part.end - part.start >= 12:
                hidden = bool(struct.unpack_from("<H", self.file.data, part.start + 10)[0] & 4)
        return master, notes, hidden

    def _notes(self, page: Record, number: int, blocks: Blocks) -> None:
        notes = _Slide(self, page, [], self.file.bullets, 0, number)
        shapes = [shape for shape in notes.shapes if notes.placeholder(shape) not in _RUNNING | {5, 11}]
        if any(notes.lines(part) for shape in shapes for part in shape.tree()):
            blocks.block("Notes:")
            notes.write(shapes, blocks)
            blocks.close()


@guarded("ppt")
def parse_ppt(content: bytes) -> dict:
    """Read a binary PowerPoint presentation, one section per shown slide."""
    file = _File(content)
    reader = _Presentation(file)
    markdown = reader.read()
    properties = file.properties
    title = properties.pop("title")
    title = "" if _GENERIC_TITLE.fullmatch(title) else title
    if not reader.slides:
        raise DocumentParseError("ppt_no_slides: the presentation shows no slide.", code="empty")
    warnings = []
    if reader.hidden:
        warnings.append(f"{reader.hidden} hidden slide(s) were left out.")
        reader.omitted["hidden_slide"] = reader.hidden
    if reader.missing:
        warnings.append(f"{reader.missing} slide(s) are damaged or missing in the file.")
        reader.omitted["damaged_slide"] = reader.missing
    return document_page(markdown, engine="ppt97", title=title or reader.title,
                         title_provenance="PowerPoint summary information" if title else "PowerPoint slide title",
                         links=list(reader.links), warnings=warnings, omitted=reader.omitted, slide_count=reader.slides,
                         **properties)
