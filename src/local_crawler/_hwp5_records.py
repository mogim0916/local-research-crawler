"""The containers of an HWP 5.0 file: the OLE storage, deflated record streams, DocInfo and the summary information.

Written from Hancom's public "한글문서파일형식 5.0 revision 1.3". Every length in the file is checked against the bytes
that really exist, and everything that can grow has a limit.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import struct
import zlib

from .document_base import DocumentParseError
from .ole_file import OleFile

MAX_STREAM_BYTES = 48 * 1024 * 1024
MAX_TOTAL_BYTES = 96 * 1024 * 1024
MAX_RECORDS = 1_200_000
MAX_DEPTH = 64
MAX_SECTIONS = 300
MAX_DEFINITIONS = 20_000

# Record tags (HWPTAG_BEGIN = 16).
DOCUMENT_PROPERTIES, NUMBERING, BULLET, PARA_SHAPE, STYLE = 16, 23, 24, 25, 26
TRACK_CHANGE, TRACK_CHANGE_AUTHOR = 96, 97
PARA_HEADER, PARA_TEXT, CTRL_HEADER, LIST_HEADER = 66, 67, 71, 72
TABLE, OLE, PICTURE = 77, 84, 85
EQEDIT, TEXTART, FORM, MEMO_LIST, CHART, VIDEO = 88, 90, 91, 93, 95, 98


def damaged(detail: str) -> DocumentParseError:
    return DocumentParseError(f"hwp_damaged: {detail}", code="unsupported_format")


def too_big(detail: str) -> DocumentParseError:
    return DocumentParseError(f"hwp_limit: {detail}", code="parser_limit")


class Record:
    __slots__ = ("tag", "data", "children")

    def __init__(self, tag: int, data: memoryview):
        self.tag, self.data, self.children = tag, data, []

    def child(self, tag: int) -> "Record | None":
        return next((item for item in self.children if item.tag == tag), None)


_U16, _U32 = struct.Struct("<H"), struct.Struct("<I")


def _field(shape: struct.Struct, data, offset: int) -> int:
    try:
        return shape.unpack_from(data, offset)[0]
    except struct.error as exc:
        raise damaged("a record is shorter than its fields.") from exc


def u16(data, offset: int) -> int:
    return _field(_U16, data, offset)


def u32(data, offset: int) -> int:
    return _field(_U32, data, offset)


def utf16(data) -> str:
    return bytes(data).decode("utf-16-le", errors="replace")


def string(data, offset: int) -> tuple[str, int]:
    """A WORD length followed by that many WCHARs; returns the text and the offset behind it."""
    end = offset + 2 + 2 * u16(data, offset)
    if end > len(data):
        raise damaged("a string is longer than its record.")
    return utf16(data[offset + 2:end]), end


class Streams:
    """Reads streams of the container, inflating them under one budget for the whole document."""

    def __init__(self, ole: OleFile, compressed: bool):
        self.ole, self.compressed, self.used = ole, compressed, 0

    def read(self, name: str) -> bytes:
        data = self.ole.read(name)
        if data is None:
            raise damaged(f"the stream {name} is missing.")
        if len(data) < self.ole.size(name):
            raise damaged(f"the stream {name} is cut off.")
        if self.compressed:
            limit = min(MAX_STREAM_BYTES, MAX_TOTAL_BYTES - self.used)
            inflater = zlib.decompressobj(-15)
            try:
                data = inflater.decompress(data, limit + 1)
            except zlib.error as exc:
                raise damaged(f"the stream {name} is not valid DEFLATE data.") from exc
            if len(data) > limit:
                raise too_big("the document expands beyond the size limit.")
            if not inflater.eof:
                raise damaged(f"the stream {name} is truncated.")
        self.used += len(data)
        if self.used > MAX_TOTAL_BYTES:
            raise too_big("the document expands beyond the size limit.")
        return data


class RecordReader:
    """Turns a record stream into trees by level; counts records over the whole document."""

    def __init__(self):
        self.count = 0

    def tree(self, data: bytes) -> list[Record]:
        view, position, size = memoryview(data), 0, len(data)
        roots: list[Record] = []
        path: list[Record] = []
        while position < size:
            if position + 4 > size:
                raise damaged("a record header is truncated.")
            header = _U32.unpack_from(view, position)[0]
            position += 4
            tag, level, length = header & 0x3FF, header >> 10 & 0x3FF, header >> 20
            if length == 0xFFF:
                if position + 4 > size:
                    raise damaged("a record header is truncated.")
                length = u32(view, position)
                position += 4
            if length > size - position:
                raise damaged("a record is longer than its stream.")
            self.count += 1
            if self.count > MAX_RECORDS:
                raise too_big("too many records.")
            record = Record(tag, view[position:position + length])
            position += length
            del path[level:]
            (path[-1].children if path else roots).append(record)
            path.append(record)
            if len(path) > MAX_DEPTH:
                raise too_big("records are nested too deeply.")
        return roots


@dataclass(slots=True)
class Numbering:
    formats: list[str]
    shapes: list[int]
    starts: list[int]


@dataclass(slots=True)
class DocInfo:
    sections: int = 0
    # By identifier. The documents count numberings and bullets from 1, the others from 0.
    numberings: dict[int, Numbering] = field(default_factory=dict)
    bullets: dict[int, str] = field(default_factory=dict)
    para_shapes: dict[int, tuple[int, int, int]] = field(default_factory=dict)      # head type, level from 0, numbering id
    styles: dict[int, str] = field(default_factory=dict)
    tracked_changes: bool = False


def _numbering(data) -> Numbering:
    # Seven levels of: 12 bytes paragraph head (attributes first), then the format string.
    position, formats, shapes = 0, [], []
    for _ in range(7):
        shapes.append(u32(data, position) >> 5 & 0x1F)
        text, position = string(data, position + 12)
        formats.append(text)
    common = u16(data, position) if position + 2 <= len(data) else 1
    position += 2
    starts = [u32(data, position + 4 * level) if position + 28 <= len(data) else common for level in range(7)]
    return Numbering(formats, shapes, [min(value, 1_000_000) or 1 for value in starts])


def read_docinfo(records: list[Record]) -> DocInfo:
    info, stack, seen = DocInfo(), list(reversed(records)), 0
    while stack:
        record = stack.pop()
        stack.extend(reversed(record.children))
        data, tag = record.data, record.tag
        if tag in (NUMBERING, BULLET, PARA_SHAPE, STYLE):
            seen += 1
            if seen > 4 * MAX_DEFINITIONS:
                raise too_big("too many definitions in DocInfo.")
        if tag == DOCUMENT_PROPERTIES:
            info.sections = u16(data, 0)
        elif tag == NUMBERING:
            info.numberings[len(info.numberings) + 1] = _numbering(data)
        elif tag == BULLET:
            info.bullets[len(info.bullets) + 1] = utf16(data[12:14])
        elif tag == PARA_SHAPE:
            attributes = u32(data, 0)
            info.para_shapes[len(info.para_shapes)] = attributes >> 23 & 3, min(attributes >> 25 & 7, 6), u16(data, 30)
        elif tag == STYLE:
            info.styles[len(info.styles)] = string(data, 0)[0]
        elif tag in (TRACK_CHANGE, TRACK_CHANGE_AUTHOR):
            info.tracked_changes = True
    return info


def summary_information(data: bytes) -> dict:
    """Title, author and the times of creation and last saving; own reader, as the counts in it are not to be trusted."""
    found: dict = {}
    if len(data) < 48 or data[:2] != b"\xfe\xff":
        return found
    base = struct.unpack_from("<I", data, 44)[0]
    if base + 8 > len(data):
        return found
    count = struct.unpack_from("<I", data, base + 4)[0]
    for index in range(min(count, 64, (len(data) - base - 8) // 8)):
        identity, offset = struct.unpack_from("<II", data, base + 8 + 8 * index)
        position = base + offset
        if position + 8 > len(data):
            continue
        kind, value = struct.unpack_from("<II", data, position)
        if identity in (2, 4) and kind in (30, 31):
            raw = data[position + 8:position + 8 + min(value, 1000) * (2 if kind == 31 else 1)]
            text = raw.decode("utf-16-le" if kind == 31 else "cp949", errors="replace").split("\0")[0].strip()
            if identity == 4 and text:
                found["author"] = text
            elif any(char.isalpha() for char in text):      # templates leave titles like "3"
                found["title"] = text
        elif identity in (12, 13) and kind == 64 and position + 12 <= len(data):
            ticks = struct.unpack_from("<Q", data, position + 4)[0]
            try:
                when = datetime(1601, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=ticks // 10)
            except OverflowError:
                continue
            if 1990 <= when.year <= 2200:
                found["created" if identity == 12 else "saved"] = when.strftime("%Y-%m-%dT%H:%M:%SZ")
    return found


_HANGUL = "가나다라마바사아자차카타파하"
_JAMO = "ㄱㄴㄷㄹㅁㅂㅅㅇㅈㅊㅋㅌㅍㅎ"
_DIGITS_KO, _DIGITS_HAN = "일이삼사오육칠팔구", "一二三四五六七八九"
_GLYPHS = {
    1: "".join(map(chr, [*range(0x2460, 0x2474), *range(0x3251, 0x3260), *range(0x32B1, 0x32C0)])),
    6: "".join(map(chr, range(0x24B6, 0x24D0))), 7: "".join(map(chr, range(0x24D0, 0x24EA))),
    8: _HANGUL, 9: "".join(map(chr, range(0x326E, 0x327C))),
    10: _JAMO, 11: "".join(map(chr, range(0x3260, 0x326E))),
    14: "".join(map(chr, range(0x3280, 0x328A))),
    15: "갑을병정무기경신임계", 16: "甲乙丙丁戊己庚辛壬癸",
}


def _roman(value: int) -> str:
    text = ""
    for size, letters in ((1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"), (90, "XC"), (50, "L"),
                          (40, "XL"), (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")):
        times, value = divmod(value, size)
        text += letters * times
    return text


def _spoken(value: int, digits: str, units: str) -> str:
    """12 as 십이 / 十二 (below 1000)."""
    hundreds, rest = divmod(value, 100)
    tens, ones = divmod(rest, 10)
    text = ""
    for amount, unit in ((hundreds, units[1]), (tens, units[0])):
        if amount:
            text += (digits[amount - 1] if amount > 1 else "") + unit
    return text + (digits[ones - 1] if ones else "")


def format_number(value: int, shape: int) -> tuple[str, bool]:
    """The number in one of the shapes of table 41 (and 134). False means: written in digits instead."""
    if shape == 0:
        return str(value), True
    if value >= 1:
        if shape in (2, 3) and value < 4000:
            return (_roman(value) if shape == 2 else _roman(value).lower()), True
        if shape in (4, 5) and value <= 26:
            return chr((64 if shape == 4 else 96) + value), True
        if shape in (12, 13) and value < 1000:
            return _spoken(value, *((_DIGITS_KO, "십백") if shape == 12 else (_DIGITS_HAN, "十百"))), True
        glyphs = _GLYPHS.get(shape, "")
        if value <= len(glyphs):
            return glyphs[value - 1], True
    return str(value), False
