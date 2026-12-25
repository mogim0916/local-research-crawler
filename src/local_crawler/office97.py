"""What the binary Word and PowerPoint readers share: the OLE container, document properties, OfficeArt records, numbers.

Written from Microsoft's open specifications [MS-CFB], [MS-OLEPS], [MS-ODRAW] and [MS-OSHARED]. Every length and offset
comes from the file and is checked against the bytes that are really there.
"""

from __future__ import annotations

import codecs
import re
import struct
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone
from functools import wraps
from typing import NamedTuple

from ._office_text import literal
from .document_base import DocumentParseError, Output
from .ole_file import MAGIC, OleFile

MAX_INPUT_BYTES = 64 * 1024 * 1024
MAX_PROPERTIES = 200
MAX_RECORDS = 400_000
MAX_SHAPE_DEPTH = 40

_HTML = re.compile(r"<(?:!doctype\s+html|html|head|body|meta|title|table|div|p|style|script)\b", re.I)


def _unsupported(message: str) -> DocumentParseError:
    return DocumentParseError(message, code="unsupported_format")


def _content_kind(content: bytes) -> str:
    """What a file is that carries the wrong suffix, or "" when its first bytes do not tell."""
    head = content[:4096]
    if head.startswith(b"PK\x03\x04"):
        return next((name for part, name in ((b"word/", "docx"), (b"ppt/", "pptx"), (b"xl/", "xlsx"),
                                             (b"Contents/content.hpf", "hwpx")) if part in content), "zip")
    if head.startswith(b"%PDF-"):
        return "pdf"
    encoding = next((name for mark, name in ((codecs.BOM_UTF16_LE, "utf-16-le"), (codecs.BOM_UTF16_BE, "utf-16-be"))
                     if head.startswith(mark)), "latin-1")
    text = head.decode(encoding, "replace").lstrip("\ufeff\xef\xbb\xbf \t\r\n")
    if text.startswith("{\\rt"):
        return "rtf"
    if text[:13].lower() == "mime-version:":
        return "mhtml"
    if "schemas.microsoft.com/office/word/2003/wordml" in text:
        return "word_xml"
    return "html" if text.startswith("<") and _HTML.search(text) else ""


class Container(OleFile):
    """An OLE file that has been checked for the wanted kind ("doc" or "ppt")."""

    def __init__(self, content: bytes, kind: str):
        if not isinstance(content, bytes) or not content:
            raise _unsupported(f"{kind}_invalid_input: expected nonempty bytes.")
        if len(content) > MAX_INPUT_BYTES:
            raise DocumentParseError(f"{kind}_input_limit: the file exceeds {MAX_INPUT_BYTES:,} bytes.", code="parser_limit")
        if not content.startswith(MAGIC):
            found = _content_kind(content)
            raise _unsupported(f"{kind}_is_{found}: the file is {found.upper()}, not a binary Office document." if found
                               else f"{kind}_not_ole: the file is not a binary Office document.")
        super().__init__(content, kind)
        if self.kind == "encrypted":
            raise DocumentParseError(f"{kind}_encrypted: the document needs a password.", code="encrypted_document")
        if self.kind != kind:
            raise _unsupported(f"{kind}_is_{self.kind}: the file is another kind of OLE document ({self.kind}).")

    def properties(self) -> dict:
        """Title, author and dates from the summary; damaged properties are left out, never guessed."""
        try:
            values = _property_set(self.read("\x05SummaryInformation") or b"")
        except (DocumentParseError, struct.error, LookupError, ValueError, OverflowError):
            values = {}
        text = {key: " ".join(value.split()) for key, value in values.items() if isinstance(value, str)}
        author = text.get(4, "")
        return {"title": text.get(2, ""), "authors": [author] if author else [],
                "created_at": values.get(12), "modified_at": values.get(13)}


def _property_set(data: bytes) -> dict[int, str]:
    """The strings and dates of the first property set in a stream."""
    if len(data) < 48:
        return {}
    start, = struct.unpack_from("<I", data, 44)
    count, = struct.unpack_from("<I", data, start + 4)
    offsets = dict(struct.unpack_from("<2I", data, start + 8 + 8 * i) for i in range(min(count, MAX_PROPERTIES)))
    encoding = "cp1252"
    if 1 in offsets:
        page, = struct.unpack_from("<H", data, start + offsets[1] + 4)
        encoding = {1200: "utf-16-le", 65001: "utf-8", 10000: "mac-roman", 10003: "johab"}.get(page, f"cp{page}")
        codecs.lookup(encoding)
    values = {}
    for key in (2, 4, 12, 13):
        if key not in offsets:
            continue
        at = start + offsets[key]
        if at + 8 > len(data):
            continue
        kind, size = struct.unpack_from("<2I", data, at)
        if kind in {0x1E, 0x1F}:
            raw = data[at + 8:at + 8 + min(size * (1 + (kind == 0x1F)), 4096)]
            wide = kind == 0x1F or encoding == "utf-16-le"
            values[key] = raw.decode("utf-16-le" if wide else encoding, "replace").split("\0", 1)[0]
        elif kind == 0x40 and at + 12 <= len(data):
            ticks, = struct.unpack_from("<Q", data, at + 4)
            moment = datetime(1601, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=ticks // 10)
            if 1980 <= moment.year <= 2200:       # zero and other placeholders are no dates
                values[key] = moment.strftime("%Y-%m-%dT%H:%M:%SZ")
    return values


class Work:
    """A budget for steps that a small hostile file could ask for again and again."""

    def __init__(self, kind: str, limit: int):
        self.kind, self.left = kind, limit

    def spend(self, steps: int) -> None:
        self.left -= steps
        if self.left < 0:
            raise DocumentParseError(f"{self.kind}_work_limit: the document asks for too much work.", code="parser_limit")


def guarded(kind: str) -> Callable:
    """A parser whose reads past the end of a damaged file become its own error."""
    def wrap(parse):
        @wraps(parse)
        def run(content: bytes) -> dict:
            try:
                return parse(content)
            except (struct.error, IndexError, RecursionError, OverflowError) as exc:
                raise _unsupported(f"{kind}_damaged: a structure of the document is incomplete.") from exc
        return run
    return wrap


# -- records of OfficeArt drawings and of PowerPoint ---------------------------------------------------------------------

class Record(NamedTuple):
    kind: int
    instance: int
    start: int       # of its data
    end: int


class Records:
    """Walks the records of one stream. All walks together have one budget."""

    def __init__(self, data: bytes, budget: int = MAX_RECORDS):
        self.data, self.budget = data, budget

    def children(self, start: int, end: int) -> Iterator[Record]:
        end = min(end, len(self.data))
        while start + 8 <= end:
            self.budget -= 1
            if self.budget < 0:
                raise DocumentParseError("office_record_limit: the document has too many records.", code="parser_limit")
            head, kind, size = struct.unpack_from("<2HI", self.data, start)
            start += 8
            yield Record(kind, head >> 4, start, min(start + size, end))
            start += size

    def inside(self, record: Record) -> Iterator[Record]:
        return self.children(record.start, record.end)

    def bytes(self, record: Record) -> bytes:
        return self.data[record.start:record.end]


DRAWING, GROUP, SHAPE = 0xF002, 0xF003, 0xF004
SHAPE_HEADER, SHAPE_ID, CHILD_ANCHOR, CLIENT_ANCHOR = 0xF009, 0xF00A, 0xF00F, 0xF010
CLIENT_DATA, CLIENT_TEXT = 0xF011, 0xF00D
_OPTIONS = {0xF00B, 0xF121, 0xF122}
TEXT_ID, PICTURE_ID, WORD_ART, TABLE_FLAGS, GROUP_FLAGS = 0x80, 0x104, 0xC0, 0x39F, 0x3BF


def shape_options(data: bytes, count: int) -> dict[int, int | bytes]:
    """The property table of a shape: numbers, or bytes for the properties that carry data behind the table."""
    count = min(count, len(data) // 6)
    found, behind = {}, count * 6
    for number in range(count):
        key, value = struct.unpack_from("<HI", data, number * 6)
        if key & 0x8000:
            found[key & 0x3FFF] = data[behind:behind + value]
            behind += value
        else:
            found[key & 0x3FFF] = value
    return found


class Shape:
    """One shape or group: its own records, its properties and the shapes in it."""

    __slots__ = ("art", "options", "id", "type", "flags", "children", "parts")

    def __init__(self, records: Records, record: Record, depth: int = 0):
        if depth > MAX_SHAPE_DEPTH:
            raise DocumentParseError("office_shape_depth: shapes are nested too deeply.", code="parser_limit")
        self.options, self.id, self.type, self.flags = {}, 0, 0, 0
        self.children: list[Shape] = []
        self.parts: dict[int, Record] = {}
        blocks = list(records.inside(record))
        if record.kind == GROUP:       # its first shape describes the group itself
            self.children = [Shape(records, block, depth + 1) for block in blocks[1:] if block.kind in {GROUP, SHAPE}]
            blocks = list(records.inside(blocks[0])) if blocks and blocks[0].kind == SHAPE else []
        for part in blocks:
            if part.kind in _OPTIONS:
                self.options.update(shape_options(records.bytes(part), part.instance))
            elif part.kind == SHAPE_ID and part.end - part.start >= 8:
                self.id, self.flags = struct.unpack_from("<2I", records.data, part.start)
                self.type = part.instance
            else:
                self.parts.setdefault(part.kind, part)

    @property
    def shown(self) -> bool:
        """Not deleted, and not switched off in the selection pane."""
        flags = self.options.get(GROUP_FLAGS, 0)
        return not self.flags & 8 and not (isinstance(flags, int) and flags & 0x20002 == 0x20002)

    @property
    def word_art(self) -> str:
        value = self.options.get(WORD_ART)
        return value.decode("utf-16-le", "replace").split("\0", 1)[0] if isinstance(value, bytes) else ""

    def tree(self) -> Iterator[Shape]:
        """This shape and all shown shapes in it."""
        if self.shown:
            yield self
            for child in self.children:
                yield from child.tree()


def drawing_shapes(records: Records, drawing: Record) -> list[Shape]:
    """The shapes on the top level of one drawing (OfficeArtDgContainer)."""
    return [shape for part in records.inside(drawing) if part.kind == GROUP for shape in Shape(records, part).children]


# -- text ----------------------------------------------------------------------------------------------------------------

# The Symbol font from 0x20 on, and the Wingdings marks that carry meaning in forms and lists.
_SYMBOL = dict(enumerate(
    " !∀#∃%&∋()∗+,−./0123456789:;<=>?≅ΑΒΧΔΕΦΓΗΙϑΚΛΜΝΟΠΘΡΣΤΥςΩΞΨΖ[∴]⊥_\u203eαβχδεφγηιϕκλμνοπθρστυϖωξψζ{|}∼", 0x20))
_SYMBOL.update(enumerate(
    "€ϒ′≤⁄∞ƒ♣♦♥♠↔←↑→↓°±″≥×∝∂•÷≠≡≈…⏐⎯↵ℵℑℜ℘⊗⊕∅∩∪⊃⊇⊄⊂⊆∈∉∠∇®©™∏√⋅¬∧∨⇔⇐⇑⇒⇓◊〈®©™∑⎛⎜⎝⎡⎢⎣⎧⎨⎩⎪", 0xA0))
_SYMBOL.update(enumerate("〉∫⌠⎮⌡⎞⎟⎠⎤⎥⎦⎫⎬⎭", 0xF1))
_WINGDINGS = {0x28: "☎", 0x2A: "✉", 0x46: "☞", 0x45: "☜", 0x6C: "●", 0x6D: "❍", 0x6E: "■", 0x6F: "□", 0x71: "❑", 0x72: "❒",
              0x74: "⧫", 0x75: "◆", 0x76: "❖", 0x9E: "·", 0x9F: "•", 0xA1: "○", 0xA7: "▪", 0xA8: "◻", 0xD8: "➢", 0xDF: "←",
              0xE0: "→", 0xE1: "↑", 0xE2: "↓", 0xE8: "➔", 0xEF: "⇦", 0xF0: "⇨", 0xF1: "⇧", 0xF2: "⇩", 0xFB: "✗", 0xFC: "✓",
              0xFD: "☒", 0xFE: "☑", 0x80: "⓪", 0x8B: "⓿"}
_WINGDINGS.update({0x81 + i: chr(0x2460 + i) for i in range(10)} | {0x8C + i: chr(0x2776 + i) for i in range(10)})


def symbol(code: int, font: str) -> str | None:
    """The Unicode character of a symbol-font glyph, or None when this font has no known table."""
    name, low = font.casefold(), code & 0xFF if 0xF000 <= code <= 0xF0FF else code
    if name.startswith("symbol"):
        return _SYMBOL.get(low)
    if name == "wingdings":
        return _WINGDINGS.get(low, " " if low == 0x20 else None)
    return None if 0xE000 <= code <= 0xF8FF else chr(code)


def join_surrogates(text: str) -> str:
    """Text that was cut into UTF-16 units, as real characters."""
    return text if text.isascii() else text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


def _lines(text: str, indent: int = 0) -> str:
    """Line breaks inside a paragraph, without empty lines: those would end it."""
    return ("  \n" + " " * indent).join(filter(None, map(str.strip, literal(text.strip()).split("\n"))))


def link(text: str, address: str) -> str:
    """A Markdown link, or the plain text when the address is not one we show."""
    if not text.strip() or not is_link(address):
        return text
    lead, tail = text[:len(text) - len(text.lstrip())], text[len(text.rstrip()):]
    address = re.sub(r"[\s<>()]", lambda match: "".join(f"%{byte:02X}" for byte in match[0].encode()), address)
    return f"{lead}[{text.strip()}]({address}){tail}"


def is_link(address: str) -> bool:
    return re.match(r"(?:https?://|mailto:)[^\s]", address, re.I) is not None and len(address) <= 4096


class Blocks:
    """Paragraphs, headings and list items in Markdown; items of one list stand on neighbouring lines."""

    def __init__(self, output: Output):
        self.output = output
        self.items: list[str] = []
        self.open: list[tuple[int, int]] = []       # (level, indent of what stands inside it)

    def close(self) -> None:
        if self.items:
            self.output.add("\n".join(self.items))
        self.items, self.open = [], []

    def block(self, text: str) -> None:
        self.close()
        self.output.add(text)

    def paragraph(self, text: str) -> None:
        self.block(_lines(text))

    def heading(self, level: int, text: str) -> None:
        self.block("#" * min(level, 6) + " " + literal(" ".join(text.split()), lines=False))

    def item(self, level: int, mark: str, text: str) -> None:
        """`mark` is what the page shows; Markdown knows only "-" and "1.", so any other one stays part of the text."""
        while self.open and self.open[-1][0] >= level:
            self.open.pop()
        indent = self.open[-1][1] if self.open else 0
        if mark != "-" and not re.fullmatch(r"\d{1,9}[.)]", mark):
            mark, text = "-", f"{mark} {text}"
        if self.items and not self.open and (mark == "-") != self.items[0].startswith("-"):
            self.close()        # another kind of list on the top level begins a new list
        self.open.append((level, indent + len(mark) + 1))
        text = _lines(text, indent + len(mark) + 1)
        self.items.append(f"{' ' * indent}{mark} {text}".rstrip())


# -- numbers -------------------------------------------------------------------------------------------------------------

_GANADA = "가나다라마바사아자차카타파하"
_CHOSUNG = "ㄱㄴㄷㄹㅁㅂㅅㅇㅈㅊㅋㅌㅍㅎ"
_AIUEO = "アイウエオカキクケコサシスセソタチツテトナニヌネノハヒフヘホマミムメモヤユヨラリルレロワヲン"
_IROHA = "イロハニホヘトチリヌルヲワカヨタレソツネナラムウヰノオクヤマケフコエテアサキユメミシヱヒモセスン"
_STEMS, _BRANCHES = "甲乙丙丁戊己庚辛壬癸", "子丑寅卯辰巳午未申酉戌亥"
_RUSSIAN = "абвгдежзиклмнопрстуфхцчшщыэюя"
_UNITS = ("One Two Three Four Five Six Seven Eight Nine Ten Eleven Twelve Thirteen Fourteen Fifteen Sixteen Seventeen "
          "Eighteen Nineteen").split()
_TENS = "Twenty Thirty Forty Fifty Sixty Seventy Eighty Ninety".split()
_ORDINALS = {"One": "First", "Two": "Second", "Three": "Third", "Five": "Fifth", "Eight": "Eighth", "Nine": "Ninth",
             "Twelve": "Twelfth"}
_NATIVE_TENS = ("", "열", "스물", "서른", "마흔", "쉰", "예순", "일흔", "여든", "아흔")
_NATIVE_UNITS = ("", "하나", "둘", "셋", "넷", "다섯", "여섯", "일곱", "여덟", "아홉")


def roman(number: int) -> str:
    text = ""
    for value, mark in ((1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"), (90, "XC"), (50, "L"), (40, "XL"),
                        (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")):
        text += mark * (number // value)
        number %= value
    return text


def repeated(number: int, letters: str) -> str:
    """a … z, aa, bb …: after the last letter the letters are doubled."""
    return letters[(number - 1) % len(letters)] * ((number - 1) // len(letters) + 1)


def counted(number: int, digits: str, units: str, *, ones: bool) -> str:
    """East Asian counting, 1-9999; `ones` writes the one before ten, hundred and thousand."""
    text = ""
    for place in range(3, -1, -1):
        digit = number // 10 ** place % 10
        if digit:
            text += ("" if digit == 1 and place and not ones else digits[digit]) + (units[place - 1] if place else "")
    return text


def _words(number: int) -> str:
    parts = []
    for value, name in ((1000, "Thousand"), (100, "Hundred")):
        if number >= value:
            parts += [_words(number // value), name]
            number %= value
    if number >= 20:
        parts.append(_TENS[number // 10 - 2] + (f"-{_UNITS[number % 10 - 1]}" if number % 10 else ""))
    elif number:
        parts.append(_UNITS[number - 1])
    return " ".join(parts)


def _ordinal_words(number: int) -> str:
    head, last = re.fullmatch(r"(.*?)([A-Za-z]+)", _words(number)).groups()
    return head + (_ORDINALS.get(last) or (last[:-1] + "ieth" if last.endswith("y") else last + "th"))


def _circled(number: int) -> str:
    return chr(0x245F + number) if number <= 20 else str(number)


_HAN, _HANGUL, _FORMAL = "〇一二三四五六七八九", "영일이삼사오육칠팔구", "零壹貳參四五六七八九"
_NUMBERS: dict[int, Callable[[int], str]] = {
    1: roman, 2: lambda n: roman(n).lower(),
    3: lambda n: repeated(n, "ABCDEFGHIJKLMNOPQRSTUVWXYZ"), 4: lambda n: repeated(n, "abcdefghijklmnopqrstuvwxyz"),
    5: lambda n: str(n) + ("th" if n % 100 in {11, 12, 13} else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")),
    6: _words, 7: _ordinal_words, 8: lambda n: f"{n:X}", 9: lambda n: repeated(n, "*†‡§"),
    10: lambda n: "".join(_HAN[int(digit)] for digit in str(n)), 11: lambda n: counted(n, _HAN, "十百千", ones=False),
    12: lambda n: repeated(n, _AIUEO), 13: lambda n: repeated(n, _IROHA),
    14: lambda n: "".join(chr(0xFF10 + int(digit)) for digit in str(n)),
    16: lambda n: counted(n, "零壱弐参四伍六七八九", "拾百阡", ones=True),
    18: _circled, 20: lambda n: repeated(n, _AIUEO), 21: lambda n: repeated(n, _IROHA), 22: lambda n: f"{n:02d}",
    24: lambda n: repeated(n, _GANADA), 25: lambda n: repeated(n, _CHOSUNG),
    26: lambda n: chr(0x2487 + n) if n <= 20 else f"{n}.", 27: lambda n: chr(0x2473 + n) if n <= 20 else f"({n})",
    28: _circled, 29: lambda n: chr(0x327F + n) if n <= 10 else str(n),
    30: lambda n: _STEMS[(n - 1) % 10], 31: lambda n: _BRANCHES[(n - 1) % 12],
    32: lambda n: _STEMS[(n - 1) % 10] + _BRANCHES[(n - 1) % 12],
    33: lambda n: counted(n, _HAN, "十百千", ones=False), 35: lambda n: counted(n, _HAN, "十百千", ones=False),
    37: lambda n: counted(n, _HAN, "十百千", ones=False), 39: lambda n: counted(n, _HAN, "十百千", ones=False),
    41: lambda n: "".join(_HANGUL[int(digit)] for digit in str(n)),
    42: lambda n: counted(n, _HANGUL, "십백천", ones=False),
    43: lambda n: _NATIVE_TENS[n // 10] + _NATIVE_UNITS[n % 10] if n < 100 else str(n),
    44: lambda n: "".join(_HAN[int(digit)] for digit in str(n)).replace("〇", "零"),
    57: lambda n: f"- {n} -", 58: lambda n: repeated(n, _RUSSIAN), 59: lambda n: repeated(n, _RUSSIAN).upper(),
}
_PLAIN = {0, 15, 19, 40}


def number_text(number: int, style: int) -> str | None:
    """A list number in one of the MSONFC formats; None when we have no table for the format."""
    if style in _PLAIN or number < 1 or number > 9999:
        return f"{number:02d}" if style == 22 else str(number)
    write = _NUMBERS.get(style)
    return write(number) if write else None
