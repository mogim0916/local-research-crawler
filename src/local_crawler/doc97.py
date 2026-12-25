"""Bounded reader of binary Word documents (Word 97-2003), written from Microsoft's open specification [MS-DOC].

The text is a list of 16-bit units ("character positions"); property runs lie over it. Hidden text, deleted revisions and
field instructions are left out, everything else that has no text form is counted. Macros, objects and links are never
opened.
"""

from __future__ import annotations

import re
import struct
from bisect import bisect_left, bisect_right
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from typing import NamedTuple

from ._office_text import table_text
from .document_base import MAX_SPAN, Cell, DocumentParseError, Output, document_page
from .office97 import (DRAWING, GROUP_FLAGS, PICTURE_ID, SHAPE, TEXT_ID, Blocks, Container, Records, Shape,
                       Work, drawing_shapes, guarded, is_link, join_surrogates, link, number_text, symbol)

MAX_TEXT_UNITS = 8_000_000
MAX_TABLE_DEPTH = 16
MAX_FIELD_DEPTH = 32
MAX_MODIFIERS = 10_000_000
MAX_HEADING_CHARS = 500
_PAGE = 512

# Positions in FibRgFcLcb97
_STYLES, _NOTE_REFS, _NOTE_TEXTS, _COMMENT_REFS, _HEADERS = 1, 2, 3, 4, 11
_CHAR_PAGES, _PARA_PAGES, _FONTS, _PIECES = 12, 13, 15, 33
_ANCHORS, _ENDNOTE_REFS, _ENDNOTE_TEXTS, _DRAWINGS, _BOX_TEXTS, _LISTS, _LIST_OVERRIDES = 40, 46, 47, 50, 56, 73, 74

# The single-property modifiers that decide what a reader sees
_P_STYLE, _P_LEVEL_SHIFT, _P_LIST_LEVEL, _P_LIST, _P_IN_TABLE, _P_ROW_END, _P_OUTLINE = (
    0x4600, 0x2602, 0x260A, 0x460B, 0x2416, 0x2417, 0x2640)
_P_DEPTH, _P_DEPTH_SHIFT, _P_INNER_CELL, _P_INNER_ROW_END, _P_HUGE, _P_TABLE_PROPS = (
    0x6649, 0x664A, 0x244B, 0x244C, 0x6646, 0x646B)
_C_DELETED, _C_FIELD_HIDDEN, _C_PICTURE, _C_DATA, _C_SYMBOL, _C_STYLE_SEPARATOR, _C_STYLE, _C_PLAIN, _C_HIDDEN, _C_SPECIAL = (
    0x0800, 0x0802, 0x6A03, 0x0806, 0x6A09, 0x0818, 0x4A30, 0x2A33, 0x083C, 0x0855)
_C_FONT, _C_FONT_OTHER = 0x4A4F, 0x4A51
_T_DEFINE, _T_INSERT, _T_DELETE, _T_WIDTH, _T_MERGE, _T_SPLIT, _T_VERTICAL, _T_HEADER = (
    0xD608, 0x7621, 0x5622, 0x7623, 0x5624, 0x5625, 0xD62B, 0x3404)
# Prm0 names a modifier by a short number
_SHORT = {0x04: _P_LEVEL_SHIFT, 0x0C: _P_LIST_LEVEL, 0x18: _P_IN_TABLE, 0x19: _P_ROW_END, 0x41: _C_DELETED,
          0x43: _C_FIELD_HIDDEN, 0x47: _C_DATA, 0x51: _C_STYLE_SEPARATOR, 0x53: _C_PLAIN, 0x5C: _C_HIDDEN,
          0x75: _C_SPECIAL, 0x78: _P_OUTLINE}
_OPERAND_SIZES = (1, 1, 2, 4, 2, 2, 0, 3)
_NO_STYLE = 0x0FFF
_TITLE = 62        # the built-in style identifier of "Title" in every language

_CONTROL = re.compile("[\x00-\x08\x0b-\x1f(<>\ue000-\uf8ff]")
_ADDRESS = re.compile(r'"([^"]*)"|(\\\S)|(\S+)')


def _bad(message: str) -> DocumentParseError:
    return DocumentParseError(message, code="unsupported_format")


def _modifiers(data: bytes) -> Iterator[tuple[int, bytes]]:
    """(modifier, operand) pairs; a cut-off pair ends the list."""
    at, end = 0, len(data)
    while at + 3 <= end:
        code = data[at] | data[at + 1] << 8
        at += 2
        size = _OPERAND_SIZES[code >> 13]
        if not size:
            size = data[at] + 1
            if code == _T_DEFINE and at + 2 <= end:
                size = max(2, (data[at] | data[at + 1] << 8) + 1)
            elif code == 0xC615 and data[at] == 255:       # tab stops: the size follows from the two counts
                deleted = at + 2 + 4 * data[at + 1] if at + 1 < end else end
                size = deleted + 1 + 3 * data[deleted] - at if deleted < end else end - at
        if at + size > end:
            return
        yield code, data[at:at + size]
        at += size


class _Para(NamedTuple):
    style: int = 0
    outline: int = 9
    list: int = 0
    level: int = 0
    depth: int = 0
    cell_end: bool = False        # of a nested table; on depth 1 the character itself says so
    row_end: bool = False
    row: bytes = b""              # the table modifiers of a row end


class _Look(NamedTuple):
    """What the character properties say about a run."""

    hidden: bool = False
    deleted: bool = False
    field_hidden: bool = False
    special: bool = False
    data: bool = False
    separator: bool = False
    picture: int = -1
    symbol: tuple[int, int] | None = None      # font, code
    font: int = -1
    font_other: int = -1

    @property
    def shown(self) -> bool:
        return not (self.hidden or self.deleted or self.field_hidden)


class _Style(NamedTuple):
    id: int = _NO_STYLE
    kind: int = 0
    base: int = _NO_STYLE
    para: bytes = b""
    char: bytes = b""


class _Runs:
    """Property runs by file position, sorted and without overlaps."""

    def __init__(self, runs: list[tuple[int, int, bytes]]):
        self.starts, self.ends, self.values = [], [], []
        last = 0
        for start, end, value in sorted(runs, key=lambda run: run[:2]):
            start = max(start, last)
            if start < end:
                self.starts.append(start)
                self.ends.append(end)
                self.values.append(value)
                last = end

    def find(self, position: int) -> int:
        index = bisect_right(self.starts, position) - 1
        return index if index >= 0 and position < self.ends[index] else -1


class _Piece(NamedTuple):
    start: int
    end: int
    offset: int
    width: int                    # bytes per character
    changes: tuple[tuple[int, bytes], ...]


class _File:
    """The document's streams and tables, with every offset checked."""

    def __init__(self, content: bytes):
        box = Container(content, "doc")
        self.properties = box.properties()
        self.main = box.read("WordDocument") or b""
        if len(self.main) < 154:
            raise _bad("doc_damaged: the file header is truncated.")
        magic, version, _, _, _, flags = struct.unpack_from("<6H", self.main)
        if magic != 0xA5EC or version < 0x00C0:
            if magic in {0xA5DC, 0xA5EC, 0xA699, 0xA697, 0xA5DB}:
                raise _bad("doc_word95: Word 6 and Word 95 documents are not supported; save the file as DOCX or PDF.")
            raise _bad("doc_damaged: the Word file header is invalid.")
        if flags & 0x0100:
            raise DocumentParseError("doc_encrypted: the document needs a password.", code="encrypted_document")
        words, = struct.unpack_from("<H", self.main, 32)
        at = 34 + 2 * words
        longs, = struct.unpack_from("<H", self.main, at)
        if longs < 11:
            raise _bad("doc_damaged: the file header has no text lengths.")
        lengths = struct.unpack_from("<11i", self.main, at + 2)
        at += 2 + 4 * longs
        self._pairs, = struct.unpack_from("<H", self.main, at)
        self._table_at = at + 2
        parts = [lengths[index] for index in (3, 4, 5, 7, 8, 9, 10)]
        if min(parts) < 0:
            raise _bad("doc_damaged: a text length is negative.")
        if sum(parts) > MAX_TEXT_UNITS:
            raise DocumentParseError("doc_text_limit: the document has too much text.", code="parser_limit")
        starts = [sum(parts[:index]) for index in range(8)]
        self.body, self.notes, self.headers, _, self.endnotes, self.boxes, _ = zip(starts, starts[1:])
        self.table = box.read("1Table" if flags & 0x0200 else "0Table") or b""
        if not self.table:
            raise _bad("doc_damaged: the table stream is missing.")
        self.data = box.read("Data") or b""
        self._read_pieces(starts[-1])
        self.chars = _Runs(self._pages(_CHAR_PAGES, self._char_page))
        self.paras = _Runs(self._pages(_PARA_PAGES, self._para_page))
        self.styles = self._read_styles()
        self.fonts = self._read_fonts()

    def block(self, index: int) -> tuple[int, int]:
        """Where a table of the file header lies in the table stream."""
        if index >= self._pairs:
            return 0, 0
        start, size = struct.unpack_from("<2I", self.main, self._table_at + 8 * index)
        return start, min(size, max(0, len(self.table) - start))

    def plc(self, index: int, width: int) -> tuple[tuple[int, ...], int, int]:
        """The positions of a PLC, and where its data elements start in the table stream."""
        start, size = self.block(index)
        count = max(0, (size - 4) // (4 + width))
        positions = struct.unpack_from(f"<{count + 1}I", self.table, start) if count else ()
        return positions, start + 4 * (count + 1), count

    # -- text --------------------------------------------------------------------------------------

    def _read_pieces(self, total: int) -> None:
        at, size = self.block(_PIECES)
        end = at + size
        changes = []
        while at + 3 <= end and self.table[at] == 1:
            length, = struct.unpack_from("<H", self.table, at + 1)
            changes.append(tuple(_modifiers(self.table[at + 3:min(at + 3 + length, end)])))
            at += 3 + length
        if at + 5 > end or self.table[at] != 2:
            raise _bad("doc_damaged: the piece table is missing.")
        length, = struct.unpack_from("<I", self.table, at + 1)
        count = (min(length, end - at - 5) - 4) // 12
        if count < 1:
            raise _bad("doc_damaged: the piece table is empty.")
        starts = struct.unpack_from(f"<{count + 1}I", self.table, at + 5)
        texts: list[str] = []
        self.pieces: list[_Piece] = []
        last = 0
        for index in range(count):
            if last >= total:
                break
            start, stop = starts[index], min(starts[index + 1], total)
            _, where, change = struct.unpack_from("<HIH", self.table, at + 5 + 4 * (count + 1) + 8 * index)
            compressed = where >> 30 & 1
            offset, width = (where & 0x3FFFFFFF) // (1 + compressed), 2 - compressed
            if start != last or stop <= start or offset + (stop - start) * width > len(self.main):
                raise _bad("doc_damaged: the piece table points outside the text.")
            raw = self.main[offset:offset + (stop - start) * width]
            texts.append("".join(map(chr, struct.unpack(f"<{stop - start}H", raw))) if width == 2
                         else raw.decode("cp1252", "replace") if not _UNDEFINED.search(raw)
                         else "".join(bytes([byte]).decode("cp1252", "ignore") or chr(byte) for byte in raw))
            if change & 1:
                applied = changes[change >> 1] if change >> 1 < len(changes) else ()
            else:
                code = _SHORT.get(change >> 1 & 0x7F)
                applied = ((code, bytes([change >> 8])),) if code else ()
            self.pieces.append(_Piece(start, stop, offset, width, applied))
            last = stop
        if last < total and last < self.body[1]:
            raise _bad("doc_damaged: the piece table does not cover the text.")
        self.text = "".join(texts)
        self._piece_starts = [piece.start for piece in self.pieces]

    def piece(self, position: int) -> _Piece:
        return self.pieces[max(0, bisect_right(self._piece_starts, position) - 1)]

    # -- properties --------------------------------------------------------------------------------

    def _pages(self, index: int, read) -> list[tuple[int, int, bytes]]:
        positions, at, count = self.plc(index, 4)
        runs, seen = [], set()
        for number in range(count):
            page = (struct.unpack_from("<I", self.table, at + 4 * number)[0] & 0x3FFFFF) * _PAGE
            if page not in seen and page + _PAGE <= len(self.main):
                seen.add(page)
                runs += read(self.main[page:page + _PAGE])
        return runs

    @staticmethod
    def _char_page(page: bytes) -> list[tuple[int, int, bytes]]:
        count = min(page[511], 101)
        edges = struct.unpack_from(f"<{count + 1}I", page)
        runs = []
        for index in range(count):
            at = page[4 * (count + 1) + index] * 2
            runs.append((edges[index], edges[index + 1], page[at + 1:min(at + 1 + page[at], 511)] if at else b""))
        return runs

    @staticmethod
    def _para_page(page: bytes) -> list[tuple[int, int, bytes]]:
        count = min(page[511], 29)
        edges = struct.unpack_from(f"<{count + 1}I", page)
        runs = []
        for index in range(count):
            at = page[4 * (count + 1) + 13 * index] * 2
            value = b""
            if at and page[at]:
                value = page[at + 1:min(at + 2 * page[at], 511)]
            elif at and at + 1 < 511:
                value = page[at + 2:min(at + 2 + 2 * page[at + 1], 511)]
            runs.append((edges[index], edges[index + 1], value))
        return runs

    def _read_styles(self) -> list[_Style]:
        start, size = self.block(_STYLES)
        end = start + size
        if size < 6:
            return []
        header, count, base_size = struct.unpack_from("<3H", self.table, start)
        at, styles = start + 2 + header, []
        while len(styles) < min(count, 4096) and at + 2 <= end:
            length, = struct.unpack_from("<H", self.table, at)
            styles.append(self._style(self.table[at + 2:min(at + 2 + length, end)], base_size))
            at += 2 + length + (length & 1)
        return styles

    @staticmethod
    def _style(data: bytes, base_size: int) -> _Style:
        if len(data) < base_size + 2 or base_size < 6:
            return _Style()
        first, second, third = struct.unpack_from("<3H", data)
        at = base_size + 4 + 2 * struct.unpack_from("<H", data, base_size)[0]
        sets = []
        for _ in range(min(third & 15, 3)):
            at += at & 1
            if at + 2 > len(data):
                break
            length, = struct.unpack_from("<H", data, at)
            sets.append(data[at + 2:at + 2 + length])
            at += 2 + length
        kind = second & 15
        para = sets[0][2:] if kind == 1 and sets else b""
        char = sets[1] if kind == 1 and len(sets) > 1 else sets[0] if kind == 2 and sets else b""
        return _Style(first & 0x0FFF, kind, second >> 4, para, char)

    def lineage(self, index: int) -> list[_Style]:
        """A style after the styles it is based on; a cycle ends the search."""
        found, seen = [], set()
        while index < len(self.styles) and index not in seen and len(found) < 50:
            seen.add(index)
            found.append(self.styles[index])
            index = self.styles[index].base
        return found[::-1]

    def _read_fonts(self) -> list[str]:
        at, size = self.block(_FONTS)
        end, names = at + size, []
        count = struct.unpack_from("<H", self.table, at)[0] if size >= 4 else 0
        at += 4
        while len(names) < count and at < end:
            length = self.table[at]
            name = self.table[at + 40:min(at + 1 + length, end)].decode("utf-16-le", "replace")
            names.append(name.split("\0", 1)[0])
            at += 1 + length
        return names

    def font(self, index: int) -> str:
        return self.fonts[index] if 0 <= index < len(self.fonts) else ""


_UNDEFINED = re.compile(rb"[\x81\x8d\x8f\x90\x9d]")


# -- properties of a paragraph and of a run ------------------------------------------------------------------------------

class _Properties:
    def __init__(self, file: _File):
        self.file, self.work = file, Work("doc", MAX_MODIFIERS)
        self._styled: dict[int, _Para] = {}
        self._char_base: dict[tuple[int, int], _Look] = {}
        self._looks: dict[tuple, _Look] = {}

    def _apply(self, para: _Para, changes, direct: bool, hops: int = 0) -> _Para:
        row = bytearray(para.row)
        for code, value in changes:
            self.work.spend(1)
            if code in {_P_HUGE, _P_TABLE_PROPS} and direct:
                at, = struct.unpack("<I", value)
                if at + 2 <= len(self.file.data) and hops < 4:
                    size, = struct.unpack_from("<H", self.file.data, at)
                    more = _modifiers(self.file.data[at + 2:at + 2 + size])
                    return self._apply(para._replace(row=bytes(row)), more, True, hops + 1)
            elif code >> 10 & 7 == 5:
                row += struct.pack("<H", code) + value
            elif code == _P_STYLE and direct:
                para = self._restyle(para, value[0] | value[1] << 8)
            elif code == _P_LIST_LEVEL:
                para = para._replace(level=value[0])
            elif code == _P_LIST:
                number = value[0] | value[1] << 8
                para = para._replace(list=number if number < 0x0800 else 0 if number <= 0xF801 else 0x10000 - number)
            elif code == _P_OUTLINE:
                para = para._replace(outline=value[0])
            elif code == _P_LEVEL_SHIFT:
                shift = value[0] - 256 * (value[0] > 127)
                if 1 <= para.style <= 9:
                    para = self._restyle(para, max(1, min(9, para.style + shift)))
                elif para.outline < 9:
                    para = para._replace(outline=max(0, min(9, para.outline + shift)))
            elif code == _P_IN_TABLE:
                para = para._replace(depth=max(para.depth, 1) if value[0] else 0)
            elif code == _P_DEPTH:
                para = para._replace(depth=max(0, struct.unpack("<i", value)[0]))
            elif code == _P_DEPTH_SHIFT:
                para = para._replace(depth=max(0, para.depth + struct.unpack("<i", value)[0]))
            elif code in {_P_ROW_END, _P_INNER_ROW_END}:
                para = para._replace(row_end=bool(value[0]))
            elif code == _P_INNER_CELL:
                para = para._replace(cell_end=bool(value[0]))
        return para._replace(row=bytes(row))

    def _restyle(self, para: _Para, index: int) -> _Para:
        return self._style(index)._replace(depth=para.depth, cell_end=para.cell_end, row_end=para.row_end)

    def _style(self, index: int) -> _Para:
        if index not in self._styled:
            para = _Para(style=index)
            for style in self.file.lineage(index):
                if 1 <= style.id <= 9:             # a built-in heading, whatever its name
                    para = para._replace(outline=style.id - 1)
                if style.kind == 1:
                    para = self._apply(para, _modifiers(style.para), False)
            self._styled[index] = para
        return self._styled[index]

    def paragraph(self, position: int) -> tuple[_Para, int]:
        """The properties of the paragraph whose last character stands here, and where its run ends."""
        piece = self.file.piece(position)
        where = piece.offset + (position - piece.start) * piece.width
        index = self.file.paras.find(where)
        value = self.file.paras.values[index] if index >= 0 else b""
        end = piece.start + (self.file.paras.ends[index] - piece.offset) // piece.width if index >= 0 else -1
        para = self._style(value[0] | value[1] << 8 if len(value) >= 2 else 0)
        para = self._apply(para, _modifiers(value[2:]), True)
        return self._apply(para, piece.changes, True), end

    def _toggle(self, value: int, styled: bool) -> bool:
        return styled ^ bool(value & 1) if value & 0x80 else bool(value)

    def _change(self, look: _Look, changes, styled: _Look, para_style: int) -> _Look:
        plain = self._base(para_style, _NO_STYLE)
        for code, value in changes:
            self.work.spend(1)
            if code == _C_HIDDEN:
                look = look._replace(hidden=self._toggle(value[0], styled.hidden))
            elif code == _C_DELETED:
                look = look._replace(deleted=self._toggle(value[0], False))
            elif code == _C_FIELD_HIDDEN:
                look = look._replace(field_hidden=self._toggle(value[0], False))
            elif code == _C_SPECIAL:
                look = look._replace(special=self._toggle(value[0], False))
            elif code == _C_STYLE_SEPARATOR:
                look = look._replace(separator=self._toggle(value[0], False))
            elif code == _C_DATA:
                look = look._replace(data=bool(value[0]))
            elif code == _C_PICTURE:
                look = look._replace(picture=struct.unpack("<I", value)[0], special=True)
            elif code == _C_SYMBOL:
                look = look._replace(symbol=struct.unpack("<2H", value))
            elif code == _C_FONT:
                look = look._replace(font=value[0] | value[1] << 8)
            elif code == _C_FONT_OTHER:
                look = look._replace(font_other=value[0] | value[1] << 8)
            elif code in {_C_STYLE, _C_PLAIN}:
                styled = self._base(para_style, value[0] | value[1] << 8) if code == _C_STYLE else plain
                look = look._replace(hidden=styled.hidden, font=styled.font, font_other=styled.font_other)
        return look

    def _base(self, para_style: int, char_style: int) -> _Look:
        key = para_style, char_style
        if key not in self._char_base:
            look = self._char_base[key] = _Look()
            wanted = [(para_style, 1)] + [(char_style, 2)] * (char_style != _NO_STYLE)
            for index, kind in wanted:
                for style in self.file.lineage(index):
                    if style.kind == kind:
                        look = self._change(look, _modifiers(style.char), look, para_style)
            self._char_base[key] = look
        return self._char_base[key]

    def runs(self, start: int, end: int, para_style: int) -> Iterator[tuple[int, int, _Look]]:
        """The runs of equal look between two character positions."""
        file = self.file
        while start < end:
            piece = file.piece(start)
            where = piece.offset + (start - piece.start) * piece.width
            index = file.chars.find(where)
            stop = min(end, piece.end)
            if index >= 0:
                value = file.chars.values[index]
                stop = min(stop, start + max(1, (file.chars.ends[index] - where) // piece.width))
            else:
                value, following = b"", bisect_right(file.chars.starts, where)
                if following < len(file.chars.starts):
                    stop = min(stop, start + max(1, (file.chars.starts[following] - where) // piece.width))
            key = para_style, value, piece.changes
            look = self._looks.get(key)
            if look is None:
                base = self._base(para_style, _NO_STYLE)
                look = self._change(base, _modifiers(value), base, para_style)
                if piece.changes:
                    look = self._change(look, piece.changes, base, para_style)
                self._looks[key] = look
            yield start, stop, look
            start = stop


# -- lists ---------------------------------------------------------------------------------------------------------------

@dataclass(slots=True)
class _Level:
    start: int = 1
    style: int = 0
    legal: bool = False
    restart: int = -1             # -1: after every higher level
    marks: tuple[int, ...] = ()   # one-based places of the level numbers in the text
    text: str = ""


@dataclass(slots=True)
class _Override:
    list: int
    starts: dict[int, int] = field(default_factory=dict)
    levels: dict[int, _Level] = field(default_factory=dict)


class _Lists:
    """The list definitions and the running numbers."""

    def __init__(self, file: _File):
        self.table = file.table
        self.levels: dict[int, list[_Level]] = {}
        self.overrides: list[_Override] = []
        self.numbers: dict[int, dict[int, int]] = {}
        self.started: set[tuple[int, int]] = set()
        self.unknown = 0          # numbers in a format or list we have no definition for
        start, size = file.block(_LISTS)
        if size >= 2:
            self._read_lists(start, size)
        start, size = file.block(_LIST_OVERRIDES)
        if size >= 4:
            self._read_overrides(start, start + size)

    def _level(self, at: int) -> tuple[_Level, int]:
        start, style, flags = struct.unpack_from("<i2B", self.table, at)
        marks = self.table[at + 6:at + 15].split(b"\0", 1)[0]
        chars, paras, limit = self.table[at + 24:at + 27]
        at += 28 + chars + paras
        count, = struct.unpack_from("<H", self.table, at)
        end = at + 2 + 2 * count
        if end > len(self.table):
            raise struct.error("level text")
        text = "".join(map(chr, struct.unpack_from(f"<{count}H", self.table, at + 2)))
        return _Level(start, style, bool(flags & 4), limit if flags & 8 else -1, tuple(marks), text), end

    def _read_lists(self, start: int, size: int) -> None:
        count = min(struct.unpack_from("<H", self.table, start)[0], (size - 2) // 28)
        at = start + 2 + 28 * count        # the levels of all lists stand behind the list headers
        try:
            for index in range(count):
                header = start + 2 + 28 * index
                name, = struct.unpack_from("<i", self.table, header)
                levels = self.levels.setdefault(name, [])
                for _ in range(1 if self.table[header + 26] & 1 else 9):
                    level, at = self._level(at)
                    levels.append(level)
        except struct.error:
            pass       # the lists read so far stay usable; numbers of the others are counted as unknown

    def _read_overrides(self, start: int, end: int) -> None:
        count = min(struct.unpack_from("<I", self.table, start)[0], (end - start - 4) // 16)
        at = start + 4 + 16 * count
        for index in range(count):
            self.overrides.append(_Override(struct.unpack_from("<i", self.table, start + 4 + 16 * index)[0]))
        try:
            for index, override in enumerate(self.overrides):
                at += 4
                for _ in range(min(self.table[start + 4 + 16 * index + 12], 9)):
                    first, flags = struct.unpack_from("<iI", self.table, at)
                    at += 8
                    if flags & 0x20:
                        override.levels[flags & 15], at = self._level(at)
                        override.starts[flags & 15] = override.levels[flags & 15].start
                    if flags & 0x10 and not flags & 0x20:
                        override.starts[flags & 15] = first
        except struct.error:
            pass

    def mark(self, number: int, level: int) -> str:
        """Count one paragraph and give the mark the page shows: "-" for a bullet, "" for none."""
        if level > 8:
            return ""
        override = self.overrides[number - 1] if number <= len(self.overrides) else None
        levels = self.levels.get(override.list, []) if override else []
        definition = override and (override.levels.get(level) or (levels[level] if level < len(levels) else None))
        if not definition:
            self.unknown += 1
            return ""
        numbers = self.numbers.setdefault(override.list, {})
        if (number, level) not in self.started and level in override.starts:
            numbers[level] = override.starts[level]
        else:
            numbers[level] = numbers[level] + 1 if level in numbers else definition.start
        self.started.add((number, level))

        def at(index: int) -> _Level:
            return override.levels.get(index) or (levels[index] if index < len(levels) else _Level())

        for deeper in [index for index in numbers if index > level]:
            if at(deeper).restart < 0 or level < at(deeper).restart:
                del numbers[deeper]
        if definition.style == 0x17:
            return "-"
        text = list(definition.text)
        for place in definition.marks:
            if place > len(text) or ord(text[place - 1]) > level:
                continue
            index = ord(text[place - 1])
            source = at(index)
            if source.style in {0x17, 0xFF}:
                text[place - 1] = ""
                continue
            style = (source.style if source.style == 22 else 0) if definition.legal else source.style
            value = numbers.get(index, source.start)
            written = number_text(value, style)
            if written is None:
                self.unknown += 1
                written = str(value)
            text[place - 1] = written
        return " ".join(join_surrogates(re.sub("[\x00-\x1f]", " ", "".join(text))).split())


# -- tables --------------------------------------------------------------------------------------------------------------

@dataclass(slots=True)
class _RowCell:
    width: int = 0
    joined: bool = False          # part of the cell on its left
    vertical: int = 0             # 1: goes on from above, 3: first of a vertical group


@dataclass(slots=True)
class _Row:
    texts: list[str]
    cells: list[_RowCell]
    left: int = 0
    header: bool = False


def _row(texts: list[str], modifiers: bytes) -> _Row:
    cells: list[_RowCell] = []
    left, header = 0, False
    for code, value in _modifiers(modifiers):
        if code == _T_DEFINE and len(value) >= 3:
            count = min(value[2], 63)
            if len(value) < 3 + 2 * (count + 1):
                continue
            edges = struct.unpack_from(f"<{count + 1}h", value, 3)
            left, cells, at = edges[0], [], 3 + 2 * (count + 1)
            for index in range(count):
                flags = struct.unpack_from("<H", value, at)[0] if at + 2 <= len(value) else 0
                cells.append(_RowCell(max(0, edges[index + 1] - edges[index]), flags & 3 == 1, flags >> 5 & 3))
                at += 20
        elif code == _T_INSERT:
            first, count, width = struct.unpack("<2BH", value)
            count = min(count, 63 - len(cells))
            cells += [_RowCell() for _ in range(min(first, 63) - len(cells) - count)]
            cells[first:first] = [_RowCell(width) for _ in range(count)]
        elif code == _T_DELETE:
            del cells[value[0]:value[1]]
        elif code == _T_WIDTH:
            for cell in cells[value[0]:value[1]]:
                cell.width = value[2] | value[3] << 8
        elif code in {_T_MERGE, _T_SPLIT}:
            for cell in cells[value[0] + (code == _T_MERGE):value[1]]:
                cell.joined = code == _T_MERGE
        elif code == _T_VERTICAL and len(value) >= 3 and value[1] < len(cells):
            cells[value[1]].vertical = value[2] & 3
        elif code == _T_HEADER:
            header = bool(value[0])
    return _Row(texts, cells, left, header)


_EDGE_SLACK = 30       # twips; Word's own column edges of one table differ by a few


def _grid(rows: list[_Row]) -> list[list[Cell]]:
    """Cells with their spans. The column edges of all rows together make the grid."""
    exact = all(len(row.cells) == len(row.texts) and all(cell.width or cell.joined for cell in row.cells) for row in rows)
    plain = not any(cell.joined or cell.vertical for row in rows for cell in row.cells)
    if not exact or plain and len({len(row.texts) for row in rows}) == 1:
        return [[Cell(text) for text in row.texts] for row in rows]
    edges: list[int] = []
    for edge in sorted({edge for row in rows for edge in _edges(row)}):
        if not edges or edge - edges[-1] > _EDGE_SLACK:
            edges.append(edge)
    table: list[list[Cell]] = []
    above: dict[tuple[int, int], tuple[int, int]] = {}      # columns of an open vertical group: its row and place
    for number, row in enumerate(rows):
        places = [max(0, bisect_right(edges, edge) - 1) for edge in _edges(row)]
        line: list[Cell] = []
        groups: dict[tuple[int, int], tuple[int, int]] = {}
        if places[0] > 0:
            line.append(Cell(colspan=places[0]))
        index = 0
        while index < len(row.texts):
            last = index + 1
            while last < len(row.texts) and row.cells[last].joined:
                last += 1
            columns, vertical = (places[index], max(places[last], places[index] + 1)), row.cells[index].vertical
            origin = above.get(columns) if vertical == 1 else None
            if origin and table[origin[0]][origin[1]].rowspan < MAX_SPAN:
                cell = table[origin[0]][origin[1]]
                table[origin[0]][origin[1]] = replace(cell, rowspan=cell.rowspan + 1)
                groups[columns] = origin
            else:
                if vertical:
                    groups[columns] = number, len(line)
                line.append(Cell(row.texts[index], colspan=columns[1] - columns[0]))
            index = last
        table.append(line)
        above = groups
    return table


def _edges(row: _Row) -> list[int]:
    edges = [row.left]
    for cell in row.cells:
        edges.append(edges[-1] + cell.width)
    return edges


def _unseen(rows: list[_Row]) -> int:
    """Texts in cells that a merge covers: Word does not show them."""
    return sum(bool(text.strip()) and (cell.joined or cell.vertical == 1)
               for row in rows for text, cell in zip(row.texts, row.cells))


@dataclass(slots=True)
class _Table:
    rows: list[_Row] = field(default_factory=list)
    texts: list[str] = field(default_factory=list)       # finished cells of the open row
    parts: list[str] = field(default_factory=list)       # paragraphs of the open cell


# -- the story -----------------------------------------------------------------------------------------------------------

@dataclass(slots=True)
class _Field:
    shown: bool                   # its place is visible at all
    instruction: list[str] = field(default_factory=list)
    result: bool = False
    address: str = ""
    kind: str = ""
    object: str = ""              # what an embedded object is
    data: int = -1
    start: int = 0                # where its link text begins in the open paragraph


_NO_RESULT = {"XE", "TC", "TA", "RD", "PRIVATE", "SET", "ASK", "NEXT", "NEXTIF", "SKIPIF", "COMMENTS", "ADVANCE"}


class _Reader:
    def __init__(self, file: _File):
        self.file, self.properties, self.lists = file, _Properties(file), _Lists(file)
        self.omitted: Counter = Counter()
        self.links: dict[str, None] = {}
        self.heading = ""
        self.nested = False
        self.shown_anchors: set[int] = set()
        self.outline = 9                                  # the outline level of the open paragraph
        self.automatic: dict[int, int] = {}
        self.notes: list[tuple[str, int, int]] = []       # label, place of the text, first position behind it
        self.references: dict[int, tuple[str, int, int]] = {}
        self._read_references(_NOTE_REFS, _NOTE_TEXTS, file.notes, "")
        self._read_references(_ENDNOTE_REFS, _ENDNOTE_TEXTS, file.endnotes, "e")
        self.own_marks = sorted(place for place in self.references if file.text[place] != "\x02")      # typed by the author
        self.work = Work("doc", 4 * MAX_TEXT_UNITS)       # notes and boxes may claim the same text again and again
        self.records = Records(file.table)
        self.data_records = Records(file.data)

    def _read_references(self, refs: int, texts: int, story: tuple[int, int], prefix: str) -> None:
        positions, at, count = self.file.plc(refs, 2)
        starts, _, _ = self.file.plc(texts, 0)
        automatic = own = 0
        for index in range(min(count, len(starts) - 1)):
            if struct.unpack_from("<H", self.file.table, at + 2 * index)[0]:
                automatic += 1
                label = f"{prefix}{automatic}"
            else:
                own += 1
                label = f"{prefix}*{own}"
            start, end = story[0] + starts[index], min(story[0] + starts[index + 1], story[1])
            if positions[index] < self.file.body[1] and story[0] <= start <= end:
                self.references[positions[index]] = label, start, end

    # -- one paragraph -----------------------------------------------------------------------------

    def _paragraphs(self, start: int, end: int) -> Iterator[tuple[int, int, _Para, str]]:
        """(first position, position of the end mark, properties, end mark)"""
        text = self.file.text
        end = min(end, len(text))
        first = at = start
        for match in _ENDS.finditer(text, start, end):
            at = match.start()
            para, run_end = self.properties.paragraph(at)
            if match[0] == "\x0c" and run_end != at + 1:
                continue        # a page break inside a paragraph
            yield first, at, para, match[0]
            first = at + 1
        if first < end:
            yield first, end, self.properties.paragraph(end - 1)[0], ""

    def _content(self, start: int, end: int, style: int, out: list[str], fields: list[_Field]) -> _Look:
        """Append the visible text of a range; returns the look of the end mark behind it."""
        text = self.file.text
        stop = min(end + 1, len(text))
        look = _Look()
        for first, last, look in self.properties.runs(start, stop, style):
            last = min(last, end)
            if first >= last:
                break
            at = first
            places = [match.start() for match in _CONTROL.finditer(text, first, last)]
            own = self.own_marks[bisect_left(self.own_marks, first):bisect_left(self.own_marks, last)]
            if own:
                places = sorted({*places, *own})
            for place in places:
                if place > at:
                    self._put(text[at:place], look, out, fields)
                at = place + 1
                self._special(text[place], place, look, out, fields)
            if at < last:
                self._put(text[at:last], look, out, fields)
        return look

    @staticmethod
    def _put(text: str, look: _Look, out: list[str], fields: list[_Field]) -> None:
        if look.deleted:
            return
        for item in reversed(fields):
            if not item.result:             # inside an instruction, hidden or not
                item.instruction.append(text)
                return
            if not item.shown:
                return
        if look.shown:
            out.append(text)

    def _special(self, char: str, position: int, look: _Look, out: list[str], fields: list[_Field]) -> None:
        visible = look.shown and all(item.result and item.shown for item in fields)
        if char == "\x13":
            if len(fields) >= MAX_FIELD_DEPTH:
                raise DocumentParseError("doc_field_depth: fields are nested too deeply.", code="parser_limit")
            fields.append(_Field(not look.deleted and not look.hidden))
        elif char == "\x14":
            if fields and not fields[-1].result:
                self._separate(fields[-1], out)
        elif char == "\x15":
            if fields:
                self._finish(fields.pop(), out, fields)
        elif position in self.references and visible:
            if not (char == "\x02" and look.special):
                self._put(char, look, out, fields)
            note = self.references[position]
            self.notes.append(note)
            out.append(f"[^{note[0]}]")
        elif char == "\x01" and look.special:
            if look.data:
                if fields:
                    fields[-1].data = look.picture
            elif visible:
                kind = next((item.object for item in reversed(fields) if item.object), "") or self._picture(look.picture)
                if kind:
                    self.omitted[kind] += 1
        elif char == "\x08" and look.special:
            if visible:
                self.shown_anchors.add(position)
        elif char == "(" and look.special and look.symbol:
            font, code = look.symbol
            self._symbol(code, self.file.font(font), look, out, fields)
        elif char in "(<>":
            if not look.special:
                self._put(char, look, out, fields)
        elif "\ue000" <= char <= "\uf8ff":
            fonts = [self.file.font(look.font), self.file.font(look.font_other)]
            self._symbol(ord(char), next((name for name in fonts if symbol(ord(char), name)), ""), look, out, fields)
        elif char in "\x0b\x0c\x0e":
            self._put("\n", look, out, fields)
        elif char == "\x1e":
            self._put("-", look, out, fields)
        # What is left is an optional hyphen, a comment mark (counted from its table) or a separator line.

    def _symbol(self, code: int, font: str, look: _Look, out: list[str], fields: list[_Field]) -> None:
        char = symbol(code, font)
        if char is None:
            char = chr(0xF000 | code & 0xFF)          # a glyph we cannot name stays in the private area
            if look.shown and all(item.result and item.shown for item in fields):
                self.omitted["symbol"] += 1
        self._put(char, look, out, fields)

    def _picture(self, at: int) -> str:
        """What stands at an inline picture mark; a horizontal rule is only decoration."""
        data = self.file.data
        if 0 <= at <= len(data) - 6:
            size, header = struct.unpack_from("<IH", data, at)
            for record in self.data_records.children(at + header, at + size) if header >= 0x44 else ():
                if record.kind == SHAPE:
                    flags = Shape(self.data_records, record).options.get(GROUP_FLAGS, 0)
                    if isinstance(flags, int) and flags & 0x08000800 == 0x08000800:
                        return ""
                    break
        return "image"

    def _separate(self, item: _Field, out: list[str]) -> None:
        item.result, item.start = True, len(out)
        words = [next(filter(None, groups), "") for groups in _ADDRESS.findall(join_surrogates("".join(item.instruction)))]
        item.kind = words[0].upper() if words else ""
        if item.kind == "HYPERLINK":
            rest = iter(words[1:])
            for word in rest:
                if word.lower() in {"\\l", "\\o", "\\t"}:
                    next(rest, "")
                elif not word.startswith("\\"):
                    item.address = word
                    break
        elif item.kind in {"EMBED", "LINK", "OBJECT", "CONTROL"}:
            name = words[1].casefold() if len(words) > 1 else ""
            item.object = ("equation" if name.startswith("equation") else
                           "chart" if "chart" in name or name.startswith("msgraph") else "embedded_object")

    def _finish(self, item: _Field, out: list[str], fields: list[_Field]) -> None:
        if not item.result:
            self._separate(item, out)
            text = ""
            if item.kind == "SYMBOL":
                text = self._symbol_field("".join(item.instruction))
            elif item.kind in {"FORMCHECKBOX", "FORMDROPDOWN"}:
                text = self._form_value(item)
            elif item.kind in {"AUTONUM", "AUTONUMLGL"}:
                text = self._automatic_number(item) if item.shown else ""
            elif item.kind in {"EQ", "AUTONUMOUT"}:
                self.omitted["equation" if item.kind == "EQ" else "list_number"] += item.shown
            elif item.kind not in _NO_RESULT and item.kind:
                self.omitted["field_without_result"] += item.shown
            if text and item.shown:
                self._put(text, _Look(), out, fields)
        elif item.kind in {"FORMCHECKBOX", "FORMDROPDOWN"} and item.shown and not "".join(out[item.start:]).strip():
            self._put(self._form_value(item), _Look(), out, fields)
        self._close_link(item, out)

    def _close_link(self, item: _Field, out: list[str]) -> None:
        if item.address and is_link(item.address) and len(out) > item.start:
            text = "".join(out[item.start:])
            written = link(text, item.address)
            if written != text:
                self.links[item.address] = None
                out[item.start:] = [written]

    def _automatic_number(self, item: _Field) -> str:
        """These fields count the paragraphs of one outline level; a higher level starts the lower ones again."""
        level = min(self.outline, 9)
        self.automatic = {at: count for at, count in self.automatic.items() if at <= level}
        self.automatic[level] = self.automatic.get(level, 0) + 1
        instruction = "".join(item.instruction)
        separator = re.search(r'\\s\s*"?([^\s"])', instruction)
        if item.kind == "AUTONUM":
            return f"{self.automatic[level]}{separator[1] if separator else '.'}"
        numbers = ".".join(map(str, self.automatic.values()))
        return numbers if "\\e" in instruction else numbers + "."

    def _symbol_field(self, instruction: str) -> str:
        match = re.match(r'\s*SYMBOL\s+(0x[0-9a-f]{1,5}|\d{1,6})(?:.*\\f\s*"?([^"\\]+))?', instruction, re.I | re.S)
        if not match:
            return ""
        code = int(match[1], 16 if match[1][:2].lower() == "0x" else 10)
        if code < 0x20 or code > 0xFFFF:
            return ""
        found = symbol(code, (match[2] or "").strip())
        self.omitted["symbol"] += found is None
        return found or ""

    def _form_value(self, item: _Field) -> str:
        """The state of a check box, or the chosen entry of a drop-down list."""
        data, at = self.file.data, item.data
        if at < 0 or at + 6 > len(data):
            self.omitted["form_field"] += item.shown
            return ""
        size, header = struct.unpack_from("<IH", data, at)
        form = data[at + header:min(at + size, at + 65536)]
        try:
            _, bits, _, _ = struct.unpack_from("<I3H", form)
            chosen, at = bits >> 2 & 31, _after_string(form, 10)
            if bits & 3 == 0:
                return ""
            default, = struct.unpack_from("<H", form, at)
            chosen = default if chosen == 25 else chosen
            if bits & 3 == 1:
                return "☒" if chosen == 1 else "☐"
            at += 2
            for _ in range(5):
                at = _after_string(form, at)
            _, count, extra = struct.unpack_from("<3H", form, at)
            at += 6
            for index in range(min(count, 25)):
                length, = struct.unpack_from("<H", form, at)
                if index == chosen:
                    return form[at + 2:at + 2 + 2 * length].decode("utf-16-le", "replace")
                at += 2 + 2 * length + extra
        except struct.error:
            self.omitted["form_field"] += item.shown
        return ""

    # -- a story: body, note, text box -------------------------------------------------------------

    def story(self, start: int, end: int, blocks: Blocks) -> None:
        self.work.spend(end - start)
        fields: list[_Field] = []
        tables: list[_Table] = []
        out: list[str] = []
        for first, last, para, mark in self._paragraphs(start, end):
            self.outline = para.outline
            look = self._content(first, last, para.style, out, fields)
            for item in fields:                      # a link that goes on is closed here and opened again
                if item.result:
                    self._close_link(item, out)
                    item.start = 0
            depth = min(para.depth, MAX_TABLE_DEPTH)
            row_end = para.row_end and depth > 0
            cell_end = depth > 0 and not row_end and (mark == "\x07" or para.cell_end and depth > 1)
            if mark == "\r" and not (row_end or cell_end) and not look.separator and not look.shown and last + 1 < end:
                continue          # a hidden or deleted end mark joins this paragraph with the next one
            text = join_surrogates("".join(out)).strip(" \t\n\u3000")
            out = []
            self._leave_tables(tables, depth, blocks)
            if not depth:
                self._paragraph(text, para, blocks)
                continue
            while len(tables) < depth:
                if not tables:
                    blocks.close()
                tables.append(_Table())
            table = tables[-1]
            if row_end:
                if table.texts and not look.deleted:
                    table.rows.append(_row(table.texts, para.row))
                table.texts, table.parts = [], []
                continue
            if para.list:
                number = self.lists.mark(para.list, para.level)
                # The bullet of a lone item says nothing, and before a number it reads as a minus.
                if number != "-" or text and (table.parts or not cell_end):
                    text = f"{number} {text}".rstrip()
            if text:
                table.parts.append(text)
            if cell_end:
                table.texts.append("\n".join(table.parts))
                table.parts = []
        self._leave_tables(tables, 0, blocks)
        blocks.close()

    def _leave_tables(self, tables: list[_Table], depth: int, blocks: Blocks) -> None:
        while len(tables) > depth:
            table = tables.pop()
            if table.parts:
                table.texts.append("\n".join(table.parts))
            if any(table.texts):                      # the row mark is missing: keep the text
                table.rows.append(_Row(table.texts, []))
            self.omitted["covered_cell_text"] += _unseen(table.rows)
            grid = _grid(table.rows)
            if tables:
                self.nested = True
                text = "\n".join(" | ".join(cell.text.replace("\n", " ") for cell in row) for row in grid)
                if text.strip(" |\n"):
                    tables[-1].parts.append(text)
            else:
                blocks.block(table_text(grid, header=bool(table.rows) and table.rows[0].header))

    def _paragraph(self, text: str, para: _Para, blocks: Blocks) -> None:
        mark = self.lists.mark(para.list, para.level) if para.list else ""
        style = self.file.styles[para.style].id if para.style < len(self.file.styles) else _NO_STYLE
        level = 1 if style == _TITLE else para.outline + 1
        if not text and mark in {"", "-"}:
            return
        if text and level <= 9 and len(text) <= MAX_HEADING_CHARS:
            title = " ".join((f"{mark} " if mark not in {"", "-"} else "").split() + text.split())
            self.heading = self.heading or re.sub(r"\[\^[^\]]*\]", "", title)
            blocks.heading(level, title)
        elif mark:
            blocks.item(para.level, mark, text)
        else:
            blocks.paragraph(text)

    # -- the whole document ------------------------------------------------------------------------

    def read(self) -> str:
        output = Output()
        blocks = Blocks(output)
        self.story(*self.file.body, blocks)
        boxes = self._drawings()
        for start, end in boxes:
            self.story(start, end, blocks)
        for text in self.word_art:
            blocks.paragraph(text)
        done = 0
        while done < len(self.notes):          # a note may hold a reference itself
            label, start, end = self.notes[done]
            done += 1
            note = Output(output.limit - output.size)
            self.story(start, end, Blocks(note))
            output.add(f"[^{label}]: " + re.sub(r"\n(?=[^\n])", "\n    ", note.text()))
        self._count_rest()
        return output.text()

    def _drawings(self) -> list[tuple[int, int]]:
        """The text boxes in the order of their anchors; pictures and drawings without text are counted."""
        self.word_art: list[str] = []
        start, size = self.file.block(_DRAWINGS)
        end = start + size
        shapes: dict[int, Shape] = {}
        for record in self.records.children(start, end):          # the drawing group; the drawings follow it
            at = record.end
            while at < end:
                where = self.file.table[at]
                drawing = next(self.records.children(at + 1, end), None)
                if drawing is None or drawing.kind != DRAWING:
                    break
                if where == 0:
                    shapes.update((shape.id, shape) for shape in drawing_shapes(self.records, drawing))
                at = drawing.end
            break
        places: dict[int, int] = {}
        positions, at, count = self.file.plc(_ANCHORS, 26)
        for index in range(count):
            shape = shapes.get(struct.unpack_from("<I", self.file.table, at + 26 * index)[0])
            if positions[index] not in self.shown_anchors or shape is None:
                continue
            self.shown_anchors.discard(positions[index])
            parts = list(shape.tree())
            texts = [part.id for part in parts if TEXT_ID in part.options]
            art = [part.word_art.strip() for part in parts if part.word_art.strip()]
            pictures = sum(PICTURE_ID in part.options for part in parts)
            places.update((name, positions[index]) for name in texts)
            self.word_art += art
            self.omitted["image"] += pictures
            self.omitted["drawing"] += bool(parts) and not (texts or art or pictures)
        self.omitted["drawing"] += len(self.shown_anchors)          # anchors whose drawing is missing
        positions, at, count = self.file.plc(_BOX_TEXTS, 22)
        found, first = [], self.file.boxes[0]
        for index in range(count - 1):                             # the last entry is always a spare one
            free, _, owner = struct.unpack_from("<HiI", self.file.table, at + 22 * index + 8)
            begin, stop = first + positions[index], min(first + positions[index + 1], self.file.boxes[1])
            if not free & 1 and owner in places and first <= begin < stop:
                found.append((places[owner], begin, stop))
        self.boxes = len(found)
        return [(begin, stop) for _, begin, stop in sorted(found)]

    def _count_rest(self) -> None:
        self.omitted["comment"] = self.file.plc(_COMMENT_REFS, 30)[2]
        positions, _, count = self.file.plc(_HEADERS, 0)
        first, last = self.file.headers
        for index in range(6, count - 1):                          # the first six are separators of notes
            begin, stop = first + positions[index], min(first + positions[index + 1], last)
            self.work.spend(max(0, stop - begin))
            if first <= begin < stop and re.search(r"[^\s\x00-\x1f]", self.file.text[begin:stop]):
                self.omitted["header" if index % 6 in {0, 1, 4} else "footer"] += 1
        self.omitted["list_number"] += self.lists.unknown


_ENDS = re.compile("[\r\x07\x0c]")


def _after_string(data: bytes, at: int) -> int:
    return at + 4 + 2 * struct.unpack_from("<H", data, at)[0]


@guarded("doc")
def parse_doc(content: bytes) -> dict:
    """Read a binary Word document: body, then text boxes, then notes."""
    file = _File(content)
    reader = _Reader(file)
    markdown = reader.read()
    properties = file.properties
    title = properties.pop("title")
    warnings = []
    if reader.boxes or reader.word_art:
        warnings.append("Text boxes stand after the body, in the order of their anchors.")
    if reader.nested:
        warnings.append("Nested tables are written as lines inside their cell.")
    return document_page(markdown, engine="doc97", title=title or reader.heading,
                         title_provenance="Word summary information" if title else "Word heading",
                         links=list(reader.links), warnings=warnings, omitted=reader.omitted, **properties)
