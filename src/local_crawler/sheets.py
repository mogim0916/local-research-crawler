"""Bounded spreadsheet and CSV reader. It writes what a person sees in a cell; nothing is run or fetched.

xlsx/xlsm and ods are read from their XML. xlsb records [MS-XLSB] and xls records [MS-XLS] are walked here for numbers,
number formats and hidden rows; python-calamine (MIT) supplies only the strings of xls. Formats: ECMA-376 part 1, 18.8.
"""

from __future__ import annotations

import codecs
import csv
import io
import math
import re
import struct
from bisect import bisect_left, bisect_right
from collections import Counter
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext
from fractions import Fraction
from functools import lru_cache

from .document_base import Cell, DocumentParseError, Output, document_page, table_markdown
from .ole_file import MAGIC, OleFile
from .xml_package import Package

MAX_INPUT_BYTES = 64 * 1024 * 1024
MAX_SHEETS = 1000
MAX_OUTPUT_CHARS = 3_000_000        # a statistical workbook of 200 sheets takes nearly as many
MAX_CELLS = 500_000                 # filled cells of a workbook; six characters each fill the output
MAX_GRID = 17_000_000               # rows x columns calamine may be asked to allocate (a full legacy sheet)
MAX_HIDDEN = 3_000_000              # rows and columns that hiding ranges may name
MAX_RECORDS = 3_000_000
MAX_STRING_CHARS = 20_000_000
MAX_CELL_TEXT = 20_000_000          # characters of all kept cells
MAX_CELL_CHARS = 32_767             # Excel's own limit
MAX_MERGES = 20_000
MAX_COMMENTS, MAX_COMMENT_CHARS = 20, 300
MAX_ROW, MAX_COLUMN = 1_048_576, 16_384
_ERRORS = {0: "#NULL!", 7: "#DIV/0!", 15: "#VALUE!", 23: "#REF!", 29: "#NAME?",
           36: "#NUM!", 42: "#N/A", 43: "#GETTING_DATA"}


def _fail(message: str, code: str = "unsupported_format") -> DocumentParseError:
    return DocumentParseError(message, code=code)


class _Sheet:
    def __init__(self, name: str, hidden: bool = False):
        self.name, self.hidden = name, hidden
        self.cells: dict[tuple[int, int], str] = {}
        self.merges: list[tuple[int, int, int, int]] = []          # first row, first column, last row, last column
        self.hidden_rows: set[int] = set()
        self.hidden_columns: set[int] = set()
        self.comments: list[tuple[int, int, str]] = []
        self.boxes: list[tuple[int, str]] = []                     # row and text of the text boxes


class _Book:
    def __init__(self):
        self.sheets: list[_Sheet] = []
        self.omitted: Counter = Counter()
        self.warnings: list[str] = []
        self.cells = self.chars = self.dropped = self.hidden_named = 0
        self.date1904 = False

    def sheet(self, name: str, hidden: bool = False) -> _Sheet:
        if len(self.sheets) >= MAX_SHEETS:
            raise _fail(f"sheet_limit: more than {MAX_SHEETS} sheets.", "parser_limit")
        self.sheets.append(_Sheet(name, hidden))
        return self.sheets[-1]

    @property
    def full(self) -> bool:
        """Further cells are only counted."""
        return self.cells >= MAX_CELLS or self.chars >= MAX_CELL_TEXT

    def box(self, sheet: _Sheet, row: int, text: str) -> None:
        text = text.strip()[:MAX_CELL_CHARS]
        if text and self.chars < MAX_CELL_TEXT and len(sheet.boxes) < MAX_COMMENTS:
            self.chars += len(text)
            sheet.boxes.append((row, text))
        elif text:
            self.omitted["text_box"] += 1

    def put(self, sheet: _Sheet, row: int, column: int, text: str) -> None:
        if not text or sheet.hidden or not (0 <= row < MAX_ROW and 0 <= column < MAX_COLUMN):
            return
        if self.full:
            self.dropped += 1
            return
        text = text[:MAX_CELL_CHARS]
        self.cells += 1
        self.chars += len(text)
        sheet.cells[row, column] = text

    def hide(self, target: set, first: int, end: int) -> None:
        """Add the rows or columns [first, end) to a sheet's hidden ones; hostile ranges must not cost time."""
        self.hidden_named += max(0, end - first)
        if self.hidden_named > MAX_HIDDEN:
            raise _fail("sheet_hidden_limit: too many hidden rows and columns.", "parser_limit")
        target.update(range(first, end))

    def merge(self, sheet: _Sheet, first_row: int, first_column: int, last_row: int, last_column: int) -> None:
        if (len(sheet.merges) < MAX_MERGES and 0 <= first_row <= last_row < MAX_ROW
                and 0 <= first_column <= last_column < MAX_COLUMN):
            sheet.merges.append((first_row, first_column, last_row, last_column))


# ---------------------------------------------------------------------------------------------- number formats

_BUILTIN = {
    0: "General", 1: "0", 2: "0.00", 3: "#,##0", 4: "#,##0.00", 5: "#,##0", 6: "#,##0", 7: "#,##0.00", 8: "#,##0.00",
    9: "0%", 10: "0.00%", 11: "0.00E+00", 12: "# ?/?", 13: "# ??/??", 14: "yyyy-mm-dd", 15: "d-mmm-yy", 16: "d-mmm",
    17: "mmm-yy", 18: "h:mm AM/PM", 19: "h:mm:ss AM/PM", 20: "h:mm", 21: "h:mm:ss", 22: "yyyy-mm-dd h:mm",
    37: "#,##0;(#,##0)", 38: "#,##0;(#,##0)", 39: "#,##0.00;(#,##0.00)", 40: "#,##0.00;(#,##0.00)", 41: "#,##0",
    42: "#,##0", 43: "#,##0.00", 44: "#,##0.00", 45: "mm:ss", 46: "[h]:mm:ss", 47: "mm:ss.0", 48: "##0.0E+0", 49: "@",
    # Ids 27-36 and 50-58 are locale formats; these are the ko-KR ones.
    27: 'yyyy"年" mm"月" dd"日"', 28: "mm-dd", 29: "mm-dd", 30: "mm-dd-yy", 31: 'yyyy"년" mm"월" dd"일"',
    32: 'h"시" mm"분"', 33: 'h"시" mm"분" ss"초"', 34: "yyyy-mm-dd", 35: "yyyy-mm-dd", 36: 'yyyy"年" mm"月" dd"日"',
    50: 'yyyy"年" mm"月" dd"日"', 51: "mm-dd", 52: "yyyy-mm-dd", 53: "mm-dd", 54: "mm-dd", 55: "yyyy-mm-dd",
    56: "yyyy-mm-dd", 57: 'yyyy"年" mm"月" dd"日"', 58: "mm-dd",
}
_TOKEN = re.compile(
    r'(?P<quote>"[^"]*"?)|\\(?P<escape>.)|_(?P<pad>.)|\*(?P<fill>.)|\[(?P<bracket>[^\]]*)\]'
    r"|(?P<general>General|G/표준)|(?P<ampm>AM/PM|A/P|오전/오후)|(?P<sci>E[+-])|(?P<date>y+|m+|d+|h+|s+|a{3,}|g+|e+)"
    r"|(?P<digit>[0#?])|(?P<char>.)", re.IGNORECASE | re.DOTALL)
_WEEKDAYS = "월화수목금토일"


@lru_cache(maxsize=4096)
def _sections(code: str):
    """Split a format code into sections of (tokens, condition, korean)."""
    sections, tokens, condition, korean = [], [], None, False
    for match in _TOKEN.finditer(code[:512]):
        kind, text = match.lastgroup, match.group(match.lastgroup)
        if kind == "char" and text == ";":
            sections.append((tuple(tokens), condition, korean))
            tokens, condition, korean = [], None, False
        elif kind == "quote":
            tokens.append(("lit", text.strip('"')))
        elif kind in ("escape", "char"):
            tokens.append(("lit" if kind == "escape" or text not in ".,%/@" else text, text))
        elif kind == "pad":
            tokens.append(("lit", " "))
        elif kind == "bracket":
            lower = text.lower()
            if re.fullmatch(r"h+|m+|s+", lower):
                tokens.append(("elapsed", lower))
            elif text.startswith("$"):
                symbol, _, locale = text[1:].partition("-")
                korean = korean or locale.upper().endswith(("412", "F800", "KR"))
                if locale.upper() == "F800":
                    return (_sections('yyyy"년" m"월" d"일" aaaa')[0],)
                if locale.upper() == "F400":
                    return (_sections("[$-412]AM/PM h:mm:ss")[0],)
                tokens.append(("lit", symbol))
            elif found := re.fullmatch(r"(<=|>=|<>|<|>|=)\s*(-?\d+(?:\.\d+)?)", text):
                condition = found[1], float(found[2])
        elif kind == "date":
            tokens.append(("date", text.lower()))
        elif kind != "fill":
            tokens.append((kind, text))
    sections.append((tuple(tokens), condition, korean))
    return tuple(sections)


def _general(number: float) -> str:
    """Excel keeps 15 significant digits; no exponent for identifiers and ordinary sizes."""
    if -1e15 < number < 1e15 and number == int(number):
        return str(int(number))
    if not math.isfinite(number):
        return "#NUM!"
    if number == 0:
        return "0"
    decimal = Decimal(format(number, ".15g"))
    if -10 <= decimal.adjusted() < 21:
        text = format(decimal, "f")
        return text.rstrip("0").rstrip(".") if "." in text else text
    mantissa, exponent = format(number, ".14E").split("E")
    return f"{mantissa.rstrip('0').rstrip('.')}E{int(exponent):+03d}"


def _moment(serial: float, date1904: bool):
    days = math.floor(serial)
    if date1904:
        return date(1904, 1, 1) + timedelta(days=days), None
    if days == 60:
        return date(1900, 2, 28), (1900, 2, 29)         # Excel's calendar has a day that never was
    if days == 0:
        return date(1899, 12, 31), (1900, 1, 0)
    return date(1899, 12, 31 if days < 60 else 30) + timedelta(days=days), None


def _date_text(serial: float, tokens, korean: bool, date1904: bool) -> str | None:
    if not 0 <= serial < 2_958_466:
        return None
    kinds = [kind for kind, _ in tokens]
    fraction_digits = 0
    for index, kind in enumerate(kinds):
        if kind == "." and index + 1 < len(tokens) and tokens[index + 1] == ("digit", "0"):
            fraction_digits = min(3, sum(1 for t in tokens[index + 1:index + 4] if t == ("digit", "0")))
    scale = 10 ** fraction_digits
    ticks = math.floor(Decimal(repr(serial)) * 86400 * scale + Decimal("0.5"))
    seconds, sub = divmod(ticks, scale)
    days, clock = divmod(seconds, 86400)
    day, fake = _moment(days, date1904)
    year, month, number = fake or (day.year, day.month, day.day)
    hour, minute, second = clock // 3600, clock // 60 % 60, clock % 60
    twelve = "ampm" in kinds
    units = [(i, value[0]) for i, (kind, value) in enumerate(tokens) if kind in ("date", "elapsed")]
    minutes = set()
    for position, (index, letter) in enumerate(units):
        if letter == "m" and len(tokens[index][1]) <= 2 and (
                (position and units[position - 1][1] == "h")
                or (position + 1 < len(units) and units[position + 1][1] == "s")):
            minutes.add(index)
    out, skip = [], 0
    for index, (kind, value) in enumerate(tokens):
        if skip:
            skip -= 1
            continue
        width = len(value)
        if kind == "elapsed":
            total = seconds // {"h": 3600, "m": 60, "s": 1}[value[0]]
            out.append(str(total).zfill(width))
        elif kind == "ampm":
            morning = hour < 12
            if korean or value == "오전/오후":
                out.append("오전" if morning else "오후")
            else:
                out.append(value.split("/")[0 if morning else 1])
        elif kind == "date":
            letter = value[0]
            if letter == "y":
                out.append(f"{year % 100:02d}" if width <= 2 else str(year))
            elif letter == "m" and index in minutes:
                out.append(str(minute).zfill(width))
            elif letter == "m":
                if width <= 2:
                    out.append(str(month).zfill(width))
                elif korean:
                    out.append(f"{month}월")
                else:
                    name = date(2000, month, 1).strftime("%B")
                    out.append(name if width == 4 else name[0] if width == 5 else name[:3])
            elif letter in "da" and (letter == "a" or width > 2):
                if letter == "a" or korean:
                    weekday = _WEEKDAYS[day.weekday()]
                    out.append(weekday + "요일" if width >= 4 else weekday)
                else:
                    out.append(day.strftime("%A" if width >= 4 else "%a"))
            elif letter == "d":
                out.append(str(number).zfill(width))
            elif letter == "h":
                out.append(str((hour % 12 or 12) if twelve else hour).zfill(min(width, 2)))
            elif letter == "s":
                out.append(str(second).zfill(min(width, 2)))
            else:
                return None                                   # era years are not rendered
        elif kind == "." and fraction_digits and index + 1 < len(tokens) and tokens[index + 1][0] == "digit":
            out.append("." + str(sub).zfill(fraction_digits))
            skip = fraction_digits
        else:
            out.append(value)
    return "".join(out)


def _fill(tokens, digits: str, group: bool) -> str:
    """Put integer digits into their placeholders from the right; the leftmost takes all that remain."""
    places = [i for i, (kind, _) in enumerate(tokens) if kind == "digit"]
    pieces = [value if kind != "digit" else "" for kind, value in tokens]
    remaining, written = digits, 0

    def take(count: int) -> str:
        nonlocal remaining, written
        part = ""
        for _ in range(count):
            if group and written and written % 3 == 0:
                part = "," + part
            part, remaining, written = remaining[-1] + part, remaining[:-1], written + 1
        return part

    for order, index in enumerate(reversed(places)):
        last = order == len(places) - 1
        if remaining:
            pieces[index] = take(len(remaining) if last else 1)
        elif tokens[index][1] == "0":
            remaining = "0"
            pieces[index] = take(1)
        elif tokens[index][1] == "?":
            pieces[index] = " "
    return "".join(pieces)


def _number_text(value: Decimal, tokens) -> str:
    """Format a non-negative number by the placeholder tokens of one section."""
    kinds = [kind for kind, _ in tokens]
    places = [i for i, kind in enumerate(kinds) if kind == "digit"]
    value *= Decimal(100) ** kinds.count("%")
    if "general" in kinds:
        return "".join(_general(float(value)) if kind == "general" else text for kind, text in tokens)
    if not places:
        return "".join(text for _, text in tokens)
    if "/" in kinds:
        return _fraction_text(value, tokens)
    tokens = list(tokens)
    group, last = False, places[-1]
    index = last + 1
    while index < len(tokens) and tokens[index][0] == ",":      # each trailing comma divides by a thousand
        value /= 1000
        tokens[index] = ("lit", "")
        index += 1
    for index in range(places[0], last):
        if tokens[index][0] == ",":
            group, tokens[index] = True, ("lit", "")
    exponent_text = ""
    if "sci" in kinds:
        split = kinds.index("sci")
        tokens, tail = tokens[:split], tokens[split:]
        point = next((i for i, (kind, _) in enumerate(tokens) if kind == "."), len(tokens))
        whole = max(1, sum(1 for kind, _ in tokens[:point] if kind == "digit"))
        decimals = sum(1 for kind, _ in tokens[point:] if kind == "digit")
        exponent = value.adjusted() // whole * whole if value else 0
        if value and (value.scaleb(-exponent)).quantize(Decimal(1).scaleb(-decimals), ROUND_HALF_UP) >= 10 ** whole:
            exponent += whole
        value = value.scaleb(-exponent)
        width = sum(1 for kind, _ in tail if kind == "digit")
        sign = "-" if exponent < 0 else "+" if tail[0][1].endswith("+") else ""
        exponent_text = "E" + sign + str(abs(exponent)).zfill(width)
    point = next((i for i, (kind, _) in enumerate(tokens) if kind == "."), len(tokens))
    fraction_tokens = tokens[point + 1:]
    decimals = min(30, sum(1 for kind, _ in fraction_tokens if kind == "digit"))
    rounded = value.quantize(Decimal(1).scaleb(-decimals), ROUND_HALF_UP)
    whole_digits, _, fraction_digits = format(rounded, "f").partition(".")
    text = _fill(tokens[:point], whole_digits.lstrip("0"), group)
    if point < len(tokens):
        out, position = [], 0
        for kind, piece in fraction_tokens:
            if kind != "digit":
                out.append(piece)
                continue
            digit = fraction_digits[position] if position < len(fraction_digits) else "0"
            if piece != "0" and not fraction_digits[position:].strip("0"):
                digit = "" if piece == "#" else " "
            out.append(digit)
            position += 1
        text += "." + "".join(out)
    return text + exponent_text


def _fraction_text(value: Decimal, tokens) -> str:
    slash = next(i for i, (kind, _) in enumerate(tokens) if kind == "/")
    start = slash
    while start and tokens[start - 1][0] == "digit":
        start -= 1
    end = slash + 1
    while end < len(tokens) and (tokens[end][0] == "digit" or tokens[end][1].isdigit()):
        end += 1
    fixed = "".join(text for _, text in tokens[slash + 1:end])
    has_whole = any(kind == "digit" for kind, _ in tokens[:start])
    whole = int(value) if has_whole else 0
    rest = Fraction(value) - whole
    if fixed.isdigit() and int(fixed):
        numerator, denominator = math.floor(rest * int(fixed) + Fraction(1, 2)), int(fixed)
    else:
        found = rest.limit_denominator(10 ** min(5, max(1, len(fixed))) - 1)
        numerator, denominator = found.numerator, found.denominator
    if has_whole and numerator == denominator:
        whole, numerator = whole + 1, 0
    prefix = "".join(text for kind, text in tokens[:start] if kind == "lit").strip()
    suffix = "".join(text for kind, text in tokens[end:] if kind == "lit")
    part = f"{numerator}/{denominator}" if numerator or not has_whole else ""
    return prefix + " ".join(x for x in (str(whole) if whole or (has_whole and not part) else "", part) if x) + suffix


def display(value: float | str, code: str, date1904: bool = False) -> str:
    """The text a cell shows for a stored number or string under an Excel number format."""
    if not isinstance(value, str):
        return _display_number(value, code or "General", date1904)
    sections = _sections(code or "General")
    chosen = sections[3] if len(sections) > 3 else sections[0] if len(sections) == 1 else None
    places = sum(kind == "@" for kind, _ in chosen[0]) if chosen else 0
    if not places or places * len(value) > MAX_CELL_CHARS:       # a format must not multiply a long text
        return value
    return "".join(value if kind == "@" else text for kind, text in chosen[0])


@lru_cache(maxsize=65_536)
def _display_number(value: float, code: str, date1904: bool) -> str:
    sections = _sections(code)
    if not math.isfinite(value) or code == "General":
        return _general(value)
    numeric = sections[:3]
    signed = True                   # whether a minus sign still has to be written
    chosen = numeric[0]
    if any(condition for _, condition, _ in numeric):
        tests = {"<": value.__lt__, "<=": value.__le__, ">": value.__gt__, ">=": value.__ge__,
                 "=": value.__eq__, "<>": value.__ne__}
        chosen = next((s for s in numeric if s[1] is None or tests[s[1][0]](s[1][1])), numeric[-1])
    elif value < 0 and len(numeric) > 1:
        chosen, signed = numeric[1], False
    elif value == 0 and len(numeric) > 2:
        chosen = numeric[2]
    tokens, _, korean = chosen
    if any(kind in ("date", "elapsed", "ampm") for kind, _ in tokens):
        text = _date_text(value, tokens, korean, date1904)
        return _general(value) if text is None else text
    if any(kind == "@" for kind, _ in tokens):
        return _general(value)
    try:
        with localcontext() as context:
            context.prec = 400
            text = _number_text(abs(Decimal(format(value, ".15g"))), tokens)
    except (InvalidOperation, ArithmeticError, ValueError):
        return _general(value)
    return "-" + text if signed and value < 0 and any(c in "123456789" for c in text) else text


# ---------------------------------------------------------------------------------------------- what packages share

@lru_cache(maxsize=1024)
def _local(tag) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _attr(node, name: str, default: str = "") -> str:
    """An attribute by local name, whatever its namespace."""
    for key, value in node.attrib.items():
        if _local(key) == name:
            return value
    return default


def _integer(value: str, default: int = 0) -> int:
    try:
        return min(int(value), 2**31)
    except (TypeError, ValueError):
        return default


@lru_cache(maxsize=MAX_COLUMN)
def _column(letters: str) -> int:
    column = 0
    for letter in letters:
        column = column * 26 + ord(letter) - 64
    return column - 1


_REFERENCE = re.compile(r"([A-Z]{1,3})([0-9]{1,7})")


def _reference(value: str) -> tuple[int, int] | None:
    found = _REFERENCE.fullmatch(value)
    return (int(found[2]) - 1, _column(found[1])) if found else None


def _count_objects(package: Package, book: _Book) -> None:
    for name in package.names:
        lower = name.lower()
        if re.search(r"/media/[^/]+$|^pictures/[^/]+$", lower):
            book.omitted["image"] += 1
        elif re.search(r"/charts/chart\d*\.(xml|bin)$|^object \d+/content\.xml$", lower):
            book.omitted["chart"] += 1
        elif lower.endswith("vbaproject.bin") or re.match(r"basic/.+/.+\.xml$", lower):
            book.omitted["macro"] += 1
        elif re.search(r"/comments\d*\.bin$", lower):              # xlsb: counted by part, not read
            book.omitted["comment"] += 1


# ---------------------------------------------------------------------------------------------- xlsx / xlsm

def _rich_text(node) -> str:
    """Text of a shared or inline string; phonetic readings (rPh) are not part of what the cell shows."""
    parts = []
    for child in node:
        name = _local(child.tag)
        if name == "t":
            parts.append(child.text or "")
        elif name == "r":
            parts.extend(t.text or "" for t in child if _local(t.tag) == "t")
    return re.sub(r"_x([0-9A-Fa-f]{4})_", lambda m: chr(int(m[1], 16)) if m[1].upper() < "D800" else "", "".join(parts))


def _xlsx(package: Package, book: _Book) -> None:
    relations = package.relations("xl/workbook.xml")
    listed = []
    for _, node in package.walk("xl/workbook.xml", ("sheet", "workbookPr")):
        if _local(node.tag) == "workbookPr":
            book.date1904 = node.get("date1904") in ("1", "true")
        else:
            listed.append((node.get("name", ""), node.get("state", "visible"), _attr(node, "id")))
    strings, size = [], 0
    if (part := relations.of("sharedStrings")) in package:
        for _, node in package.walk(part, ("si",)):
            text = _rich_text(node)[:MAX_CELL_CHARS]
            size += len(text)
            if size > MAX_STRING_CHARS or len(strings) >= 1_000_000:
                raise _fail("sheet_string_limit: too many shared strings.", "parser_limit")
            strings.append(text)
    codes, styles = dict(_BUILTIN), []
    if (part := relations.of("styles")) in package:
        for _, node in package.walk(part, ("numFmts", "cellXfs")):
            if _local(node.tag) == "numFmts":
                codes.update({_integer(f.get("numFmtId")): f.get("formatCode", "General") for f in node})
            else:
                styles = [_integer(x.get("numFmtId")) for x in node if _local(x.tag) == "xf"]
    formats = [codes.get(number, "General") for number in styles[:100_000]]
    for name, state, identity in listed:
        kind, part, _ = relations[identity]
        hidden = state != "visible"
        if kind == "chartsheet":
            book.omitted["hidden_sheet" if hidden else "chart_sheet"] += 1
            continue
        sheet = book.sheet(name, hidden)
        if hidden:
            book.omitted["hidden_sheet"] += 1
            continue
        if part not in package:
            raise _fail("sheet_invalid_package: a worksheet part is missing.")
        _xlsx_sheet(package, book, sheet, part, strings, formats)
        beside = package.relations(part)
        if (drawing := beside.of("drawing")) in package:
            _xlsx_boxes(package, book, sheet, drawing)
        if (comments := beside.of("comments")) in package:
            for _, node in package.walk(comments, ("comment",)):
                where = _reference(node.get("ref", ""))
                text = next((c for c in node if _local(c.tag) == "text"), None)
                if where and text is not None:
                    _comment(book, sheet, *where, _rich_text(text))


def _xlsx_boxes(package: Package, book: _Book, sheet: _Sheet, part: str) -> None:
    for _, anchor in package.walk(part, ("twoCellAnchor", "oneCellAnchor", "absoluteAnchor")):
        row = _integer(next((node.text for node in anchor.iter("{*}row")), None))
        for shape in anchor.iter("{*}sp"):
            if any(node.get("hidden") in ("1", "true") for node in shape.iter("{*}cNvPr")):
                continue
            lines = ["".join("\n" if _local(node.tag) == "br" else node.text or "" for node in line.iter("{*}t", "{*}br"))
                     for body in shape.iterchildren("{*}txBody") for line in body.iterchildren("{*}p")]
            book.box(sheet, row, "\n".join(lines))


def _comment(book: _Book, sheet: _Sheet, row: int, column: int, text: str) -> None:
    text = text.strip()
    if row in sheet.hidden_rows or column in sheet.hidden_columns or not text:
        return
    if len(text) <= MAX_COMMENT_CHARS and len(sheet.comments) < MAX_COMMENTS:
        sheet.comments.append((row, column, text))
    else:
        book.omitted["comment"] += 1


def _xlsx_sheet(package, book, sheet, part, strings, formats) -> None:
    row, column = -1, -1
    for _, node in package.walk(part, ("row", "col", "mergeCell")):
        name = _local(node.tag)
        if name == "col":
            if node.get("hidden") in ("1", "true") or node.get("width") == "0":
                first = max(1, _integer(node.get("min"), 1))
                book.hide(sheet.hidden_columns, first - 1, min(MAX_COLUMN, _integer(node.get("max"))))
        elif name == "mergeCell":
            first, _, last = node.get("ref", "").partition(":")
            if (a := _reference(first)) and (b := _reference(last)):
                book.merge(sheet, *a, *b)
        else:
            row, column = _integer(node.get("r"), row + 2) - 1, -1
            if node.get("hidden") in ("1", "true") or node.get("ht") == "0":
                sheet.hidden_rows.add(row)
            if book.full:
                book.dropped += sum(len(cell) > 0 for cell in node)
                continue
            for cell in node:
                if _local(cell.tag) != "c":
                    continue
                where = _reference(cell.get("r", ""))
                column = where[1] if where else column + 1
                value = formula = inline = None
                for child in cell:
                    tag = _local(child.tag)
                    if tag == "v":
                        value = child.text or ""
                    elif tag == "f":
                        formula = True
                    elif tag == "is":
                        inline = _rich_text(child)
                kind = cell.get("t", "n")
                style = _integer(cell.get("s"))
                code = formats[style] if 0 <= style < len(formats) else "General"
                if kind == "inlineStr":
                    text = display(inline or "", code)
                elif value is None or (value == "" and kind != "str"):
                    if formula:
                        book.omitted["formula_without_value"] += 1
                    continue
                elif kind == "s":
                    index = _integer(value, -1)
                    if not 0 <= index < len(strings):
                        raise _fail("sheet_invalid_package: shared string index out of range.")
                    text = display(strings[index], code)
                elif kind == "b":
                    text = "TRUE" if value.strip() in ("1", "true") else "FALSE"
                elif kind in ("e", "str", "d"):
                    text = display(value, code) if kind == "str" else value
                else:
                    try:
                        text = display(float(value), code, book.date1904)
                    except ValueError:
                        text = value
                book.put(sheet, row, column, text)


# ---------------------------------------------------------------------------------------------- ods

_TABLE = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}"
_OFFICE = "{urn:oasis:names:tc:opendocument:xmlns:office:1.0}"


def _ods_text(node) -> str:
    out, length = [], 0

    def walk(element):
        nonlocal length
        name = _local(element.tag)
        if name == "annotation":
            return
        if name == "s":
            piece = " " * min(1000, max(1, _integer(_attr(element, "c"), 1)))
        else:
            piece = {"tab": "\t", "line-break": "\n"}.get(name, element.text or "")
        out.append(piece)
        length += len(piece)
        for child in element:
            if length > MAX_CELL_CHARS:
                return
            walk(child)
            out.append(child.tail or "")

    paragraphs = []
    for child in node:
        if _local(child.tag) == "p":
            out.clear()
            walk(child)
            paragraphs.append("".join(out))
    return "\n".join(paragraphs)


def _ods_boxes(book: _Book, sheet: _Sheet, row: int, node) -> None:
    for box in node.iter("{*}text-box", "{*}custom-shape"):
        if not sheet.hidden:
            book.box(sheet, row, _ods_text(box))


def _ods(package: Package, book: _Book) -> None:
    if "META-INF/manifest.xml" in package and b"encryption-data" in package.read("META-INF/manifest.xml"):
        raise _fail("sheet_encrypted: the document is password protected.", "encrypted_document")
    hidden_styles, sheet, current = set(), None, None
    row = columns = 0

    def table_of(node):
        while node is not None and _local(node.tag) != "table":
            node = node.getparent()
        return node

    tags = ("style", "table", "table-column", "table-row", "shapes")
    for event, node in package.walk("content.xml", tags, ("start", "end")):
        name = _local(node.tag)
        if event == "start":
            if name == "table" and current is None:
                current = node
                hidden = _attr(node, "style-name") in hidden_styles
                sheet = book.sheet(_attr(node, "name"), hidden)
                book.omitted["hidden_sheet"] += hidden
                row = columns = 0
        elif name == "style":
            if any(_attr(child, "display") == "false" for child in node):
                hidden_styles.add(_attr(node, "name"))
        elif sheet is None or name.startswith("table") and table_of(node) is not current:
            continue                                     # a table nested in a cell stays with that cell
        elif name == "table":
            current = sheet = None
        elif name == "shapes":
            _ods_boxes(book, sheet, 0, node)
        elif name == "table-column":
            repeat = max(1, _integer(node.get(_TABLE + "number-columns-repeated"), 1))
            if node.get(_TABLE + "visibility") in ("collapse", "filter"):
                book.hide(sheet.hidden_columns, columns, min(MAX_COLUMN, columns + repeat))
            columns += repeat
        elif name == "table-row":
            column, cells = 0, []
            for item in node.iterchildren("{*}table-cell", "{*}covered-table-cell"):
                repeat = max(1, _integer(item.get(_TABLE + "number-columns-repeated"), 1))
                if book.full and not sheet.hidden:
                    book.dropped += min(repeat, MAX_COLUMN) if len(item) else 0
                elif _local(item.tag) == "table-cell" and column < MAX_COLUMN and not sheet.hidden:
                    text = _ods_text(item) if len(item) else ""
                    kind = item.get(_OFFICE + "value-type")
                    if not text and kind:
                        text = item.get(f"{_OFFICE}{kind}-value") or item.get(_OFFICE + "value", "")
                    if not text and item.get(_TABLE + "formula") and not kind:
                        book.omitted["formula_without_value"] += repeat if repeat < 1000 else 1
                    notes = [_ods_text(c) for c in item if _local(c.tag) == "annotation"]
                    if len(item):
                        _ods_boxes(book, sheet, row, item)
                    spans = (max(1, _integer(item.get(_TABLE + "number-rows-spanned"), 1)),
                             max(1, _integer(item.get(_TABLE + "number-columns-spanned"), 1)))
                    if text or notes or spans != (1, 1):
                        cells.append((column, min(repeat, MAX_COLUMN - column), text, spans, notes))
                column += repeat
            repeat = max(1, _integer(node.get(_TABLE + "number-rows-repeated"), 1))
            if node.get(_TABLE + "visibility") in ("collapse", "filter"):
                book.hide(sheet.hidden_rows, row, min(MAX_ROW, row + min(repeat, 100_000)))
            if not any(cell[2] for cell in cells):
                repeat_cells = 1                         # merges and comments alone are not repeated
            else:
                repeat_cells = min(repeat, MAX_ROW - row)
            for offset in range(repeat_cells if cells else 0):
                before = book.dropped
                for first, times, text, spans, notes in cells:
                    for at in range(first, first + times):
                        book.put(sheet, row + offset, at, text)
                        if not text:
                            break
                    if spans != (1, 1):
                        book.merge(sheet, row + offset, first, row + offset + spans[0] - 1, first + spans[1] - 1)
                    for note in notes:
                        _comment(book, sheet, row + offset, first, note)
                if book.dropped > before or offset >= MAX_CELLS:
                    break
            row += repeat


# ---------------------------------------------------------------------------------------------- xlsb

def _records12(data: bytes, budget: list):
    """[MS-XLSB] 2.1.4: a type of one or two bytes and a size of one to four, seven bits each."""
    position, length = 0, len(data)
    while position < length:
        budget[0] -= 1
        if budget[0] < 0:
            raise _fail("sheet_record_limit: too many records.", "parser_limit")
        kind = data[position]
        position += 1
        if kind & 0x80:
            kind = (kind & 0x7F) | (data[position] & 0x7F) << 7
            position += 1
        size = 0
        for shift in range(0, 28, 7):
            byte = data[position]
            position += 1
            size |= (byte & 0x7F) << shift
            if not byte & 0x80:
                break
        if position + size > length:
            raise _fail("sheet_corrupt: a record exceeds its part.")
        yield kind, data[position:position + size]
        position += size


def _wide(data: bytes, at: int) -> tuple[str, int]:
    count = struct.unpack_from("<I", data, at)[0]
    if count == 0xFFFFFFFF:
        return "", at + 4
    end = at + 4 + 2 * count
    if end > len(data):
        raise _fail("sheet_corrupt: a string exceeds its record.")
    return data[at + 4:end].decode("utf-16-le", "replace"), end


def _rk(raw: int) -> float:
    if raw & 2:
        number = float((raw >> 2) - ((raw >> 31) << 30))
    else:
        number = struct.unpack("<d", struct.pack("<Q", (raw & 0xFFFFFFFC) << 32))[0]
    return number / 100 if raw & 1 else number


def _xlsb(package: Package, book: _Book) -> None:
    budget = [MAX_RECORDS]

    def records(name: str):
        return _records12(package.read(name), budget)

    relations = package.relations("xl/workbook.bin")
    listed, strings, codes, formats, in_xfs, size = [], [], dict(_BUILTIN), [], False, 0
    for kind, data in records("xl/workbook.bin"):
        if kind == 153 and data:
            book.date1904 = bool(data[0] & 1)
        elif kind == 156:
            state = struct.unpack_from("<I", data)[0]
            identity, at = _wide(data, 8)
            listed.append((_wide(data, at)[0], state, identity))
    if (part := relations.of("sharedStrings")) in package:
        for kind, data in records(part):
            if kind == 19:
                strings.append(_wide(data, 1)[0][:MAX_CELL_CHARS])
                size += len(strings[-1])
                if size > MAX_STRING_CHARS:
                    raise _fail("sheet_string_limit: too many shared strings.", "parser_limit")
    if (part := relations.of("styles")) in package:
        for kind, data in records(part):
            if kind == 44:
                codes[struct.unpack_from("<H", data)[0]] = _wide(data, 2)[0]
            elif kind in (617, 618):
                in_xfs = kind == 617
            elif kind == 47 and in_xfs and len(formats) < 100_000:
                formats.append(struct.unpack_from("<H", data, 2)[0])
    formats = [codes.get(number, "General") for number in formats]
    for name, state, identity in listed:
        relation, part, _ = relations[identity]
        if relation == "chartsheet":
            book.omitted["hidden_sheet" if state else "chart_sheet"] += 1
            continue
        sheet = book.sheet(name, bool(state))
        if state:
            book.omitted["hidden_sheet"] += 1
            continue
        if part not in package:
            raise _fail("sheet_invalid_package: a worksheet part is missing.")
        row = 0
        for kind, data in records(part):
            if kind == 0:
                row = struct.unpack_from("<I", data)[0]
                if len(data) > 11 and data[11] & 0x10:
                    sheet.hidden_rows.add(row)
            elif kind == 60:
                first, last = struct.unpack_from("<II", data)
                if data[16] & 1:
                    book.hide(sheet.hidden_columns, first, min(MAX_COLUMN, last + 1))
            elif kind == 176:
                r1, r2, c1, c2 = struct.unpack_from("<4I", data)
                book.merge(sheet, r1, c1, r2, c2)
            elif 2 <= kind <= 11:
                column, style = struct.unpack_from("<II", data)
                style &= 0xFFFFFF
                code = formats[style] if style < len(formats) else "General"
                if kind == 2:
                    text = display(_rk(struct.unpack_from("<I", data, 8)[0]), code, book.date1904)
                elif kind in (3, 11):
                    text = _ERRORS.get(data[8], "#ERROR!")
                elif kind in (4, 10):
                    text = "TRUE" if data[8] else "FALSE"
                elif kind in (5, 9):
                    text = display(struct.unpack_from("<d", data, 8)[0], code, book.date1904)
                elif kind in (6, 8):
                    text = display(_wide(data, 8)[0], code)
                else:
                    index = struct.unpack_from("<I", data, 8)[0]
                    if index >= len(strings):
                        raise _fail("sheet_corrupt: shared string index out of range.")
                    text = display(strings[index], code)
                book.put(sheet, row, column, text)


# ---------------------------------------------------------------------------------------------- xls

def _records8(data: bytes, position: int, budget: list):
    while position + 4 <= len(data):
        budget[0] -= 1
        if budget[0] < 0:
            raise _fail("sheet_record_limit: too many records.", "parser_limit")
        kind, size = struct.unpack_from("<HH", data, position)
        position += 4
        yield kind, data[position:position + size]
        position += size


def _xls(content: bytes, stream: bytes, book: _Book) -> None:
    budget = [MAX_RECORDS]
    listed, codes, formats, biff8 = [], dict(_BUILTIN), [], True
    for kind, data in _records8(stream, 0, budget):
        if kind == 0x0809:
            biff8 = struct.unpack_from("<H", data)[0] >= 0x600
        elif kind == 0x002F:
            raise _fail("sheet_encrypted: the workbook is password protected.", "encrypted_document")
        elif kind == 0x0022:
            book.date1904 = bool(data[0])
        elif kind == 0x041E:
            number = struct.unpack_from("<H", data)[0]
            if biff8:
                count, wide = struct.unpack_from("<HB", data, 2)
                raw = data[5:5 + count * (2 if wide & 1 else 1)]
                codes[number] = raw.decode("utf-16-le" if wide & 1 else "latin-1", "replace")
            else:
                codes[number] = data[3:3 + data[2]].decode("cp949", "replace")
        elif kind == 0x00E0 and len(formats) < 100_000:
            formats.append(struct.unpack_from("<H", data, 2)[0])
        elif kind == 0x00FC and struct.unpack_from("<I", data, 4)[0] > len(stream) // 3:
            raise _fail("sheet_corrupt: impossible shared string count.")      # calamine would allocate it
        elif kind == 0x00EB:                                  # the workbook's store of pictures and shapes
            book.omitted["image"] += 1
        elif kind == 0x0085:
            offset, state = struct.unpack_from("<IB", data)
            listed.append((offset, state & 3, data[5]))
        elif kind == 0x000A:
            break
    if not listed or len(listed) > MAX_SHEETS:
        raise _fail("sheet_corrupt: no readable list of sheets.")
    formats = [codes.get(number, "General") for number in formats]
    scanned, area = [], 0
    for offset, state, sheet_type in listed:
        sheet = _Sheet("", bool(state))
        values, strings, depth, highest, widest = {}, [], 0, -1, -1
        for kind, data in _records8(stream, offset, budget):
            if kind == 0x0809:
                book.omitted["chart"] += depth > 0
                depth += 1
            elif kind == 0x000A:
                depth -= 1
                if depth <= 0:
                    break
            elif depth != 1:
                continue                                      # records of an embedded chart
            elif kind == 0x0200:
                rows = struct.unpack_from("<II" if biff8 else "<HH", data)
                columns = struct.unpack_from("<HH", data, 8 if biff8 else 4)
                if max(0, rows[1] - rows[0]) * max(0, columns[1] - columns[0]) > MAX_GRID:
                    raise _fail("sheet_corrupt: impossible sheet dimensions.")
            elif kind == 0x0208:
                if struct.unpack_from("<H", data, 12)[0] & 0x20:
                    sheet.hidden_rows.add(struct.unpack_from("<H", data)[0])
            elif kind == 0x007D:
                first, last, _, _, flags = struct.unpack_from("<5H", data)
                if flags & 1:
                    book.hide(sheet.hidden_columns, first, min(MAX_COLUMN, last + 1))
            elif kind == 0x00E5:
                for index in range(min(struct.unpack_from("<H", data)[0], (len(data) - 2) // 8)):
                    r1, r2, c1, c2 = struct.unpack_from("<4H", data, 2 + 8 * index)
                    book.merge(sheet, r1, c1, r2, c2)
            elif kind == 0x001C:
                book.omitted["comment"] += 1
            elif kind == 0x00BD:
                row, column = struct.unpack_from("<HH", data)
                for index in range((len(data) - 6) // 6):
                    style, raw = struct.unpack_from("<HI", data, 4 + 6 * index)
                    values[row, column + index] = style, _rk(raw)
                    highest, widest = max(highest, row), max(widest, column + index)
            elif kind in (0x0203, 0x027E, 0x0205, 0x0006, 0x00FD, 0x0204, 0x00D6):
                row, column, style = struct.unpack_from("<3H", data)
                highest, widest = max(highest, row), max(widest, column)
                if kind == 0x0203:
                    values[row, column] = style, struct.unpack_from("<d", data, 6)[0]
                elif kind == 0x027E:
                    values[row, column] = style, _rk(struct.unpack_from("<I", data, 6)[0])
                elif kind == 0x0205:
                    values[row, column] = None, (_ERRORS.get(data[6], "#ERROR!") if data[7] else
                                                 "TRUE" if data[6] else "FALSE")
                elif kind == 0x0006 and data[12:14] != b"\xff\xff":
                    values[row, column] = style, struct.unpack_from("<d", data, 6)[0]
                elif kind == 0x0006 and data[6] in (1, 2):
                    values[row, column] = None, (_ERRORS.get(data[8], "#ERROR!") if data[6] == 2 else
                                                 "TRUE" if data[8] else "FALSE")
                else:
                    strings.append((row, column, style))
            if len(values) + len(strings) > 2 * MAX_CELLS:
                raise _fail(f"sheet_cell_limit: a legacy sheet has more than {2 * MAX_CELLS:,} cells.", "parser_limit")
        area += (highest + 1) * (widest + 1)
        if area > MAX_GRID:
            raise _fail("sheet_grid_limit: the used ranges are too large.", "parser_limit")
        scanned.append((sheet, sheet_type, values, strings))

    from python_calamine import CalamineWorkbook
    workbook = CalamineWorkbook.from_filelike(io.BytesIO(content))
    names = workbook.sheet_names
    if len(names) != len(scanned):
        raise _fail("sheet_corrupt: sheet lists disagree.")
    for index, (sheet, sheet_type, values, strings) in enumerate(scanned):
        sheet.name = names[index]
        if sheet_type == 2:
            book.omitted["hidden_sheet" if sheet.hidden else "chart_sheet"] += 1
            continue
        book.sheet(sheet.name)                                 # enforces the sheet limit
        book.sheets[-1] = sheet
        if sheet.hidden:
            book.omitted["hidden_sheet"] += 1
            continue
        table = workbook.get_sheet_by_index(index).to_python(skip_empty_area=False) if strings else []
        found = dict(values)
        for row, column, style in strings:
            if row < len(table) and column < len(table[row]) and isinstance(table[row][column], str):
                found[row, column] = style, table[row][column]
        for (row, column), (style, value) in sorted(found.items()):
            code = formats[style] if style is not None and style < len(formats) else "General"
            book.put(sheet, row, column, value if style is None else display(value, code, book.date1904))


# ---------------------------------------------------------------------------------------------- writing

_MARKUP = re.compile(r"<(?=[A-Za-z/!?])|&(?=#[0-9xX]|\w{1,30};)")


def _numberlike(text: str) -> bool:
    return bool(re.fullmatch(r"[\s₩$€¥£(+-]*\d[\d,.\s:/-]*[%)원]?", text))


def _has_header(first: list[str]) -> bool:
    """The first row is a header unless it is clearly data: mostly numbers that are not years."""
    filled = [text for text in first if text]
    data = [t for t in filled if _numberlike(t) and not re.fullmatch(r"(19|20)\d\d", t)]
    return 2 * len(data) <= len(filled)


def _blocks(sheet: _Sheet, keys: list[tuple[int, int]], texts: dict) -> list[list[tuple[int, int]]]:
    """Tables that stand side by side: with other rows, no merged cell between them, and labels of their own."""
    columns = sorted({c for _, c in keys})
    gaps = sum(right - left > 1 for left, right in zip(columns, columns[1:]))    # a comb of gaps is one table
    for left, right in zip(columns, columns[1:]):
        if right - left > 1 and gaps <= 20:
            a, b = [k for k in keys if k[1] <= left], [k for k in keys if k[1] >= right]
            spans = [(min(r for r, _ in part), max(r for r, _ in part)) for part in (a, b)]
            labels = [_numberlike(texts[k]) for k in b if k[1] == right]
            if 2 * sum(labels) > len(labels) or any(c1 <= left and c2 >= right for _, c1, _, c2 in sheet.merges):
                continue
            if spans[0] != spans[1] and all(len({k[axis] for k in part}) > 1 for part in (a, b) for axis in (0, 1)):
                return [a, b]
    return [keys]


def _groups(sheet: _Sheet, keys, texts) -> list[list[tuple[int, int]]]:
    rows: dict[int, list] = {}
    for key in keys:
        rows.setdefault(key[0], []).append(key)
    merged_down: dict[int, int] = {}
    for r1, c1, r2, _ in sheet.merges:
        merged_down[r1] = max(merged_down.get(r1, r1), r2)
    runs, previous = [], None
    for row in sorted(rows):
        if previous is None or row > previous + 1:
            runs.append([])
        runs[-1].append(row)
        previous = max(row, merged_down.get(row, row))
    groups: list[list] = []
    for run in runs:
        head = rows[run[0]]
        titled = len(run) > 1 and len(head) > 1 and not any(_numberlike(texts[k]) for k in head)
        alone = len(run) == 1 and len(head) == 1
        cells = [key for row in run for key in rows[row]]
        if not groups or titled or alone or len(groups[-1]) == 1:
            groups.append(cells)
        else:
            groups[-1].extend(cells)
    return groups


def _split(sheet: _Sheet, texts: dict) -> list[list[tuple[int, int]]]:
    found = []
    pending = [sorted(texts)]
    while pending:
        keys = pending.pop(0)
        parts = _blocks(sheet, keys, texts) if len(found) + len(pending) < 50 else [keys]
        if len(parts) > 1:
            pending[:0] = parts
        else:
            found.extend(_groups(sheet, keys, texts))
    return found


def _literal(text: str) -> str:
    """Text that would be read as a tag, or as an entity, stays what the cell shows."""
    return _MARKUP.sub(lambda mark: "&lt;" if mark[0] == "<" else "&amp;", text)


def _table(sheet: _Sheet, keys, texts, room: int, merged: bool = True) -> tuple[str, int]:
    """One table that fits into `room` characters, and the number of its cells that did not.

    With `merged=False` the text of a merged cell stands in its first cell, which takes far less room.
    """
    rows = sorted({r for r, _ in keys})
    columns = sorted({c for _, c in keys})
    anchors, covered = {}, set()
    wanted = set(keys)
    for r1, c1, r2, c2 in sheet.merges if merged else ():
        if (r1, c1) not in wanted:
            continue
        inside_rows = rows[bisect_left(rows, r1):bisect_right(rows, r2)][:1000]
        inside_columns = columns[bisect_left(columns, c1):bisect_right(columns, c2)][:1000]
        if len(covered) + len(inside_rows) * len(inside_columns) > 4 * MAX_CELLS:
            break
        anchors[r1, c1] = len(inside_rows), len(inside_columns)
        covered.update((r, c) for r in inside_rows for c in inside_columns)
        covered.discard((r1, c1))
    overhead, row_overhead = (9, 10) if anchors else (3, 3)
    table, used, shown = [], 0, 0
    for r in rows:
        row, length = [], row_overhead
        for c in columns:
            if (r, c) in covered:
                continue
            text = texts.get((r, c), "") if (r, c) in wanted else ""
            span = anchors.get((r, c), (1, 1))
            row.append(Cell(text, *span))
            length += len(text) + overhead
            if used + length > room:
                break
        if used + length > room:
            break
        table.append(row)
        used += length
        shown += sum(1 for cell in row if cell.text)
    while table:
        header = len(table) > 1 and _has_header([cell.text for cell in table[0]])
        markdown = table_markdown(table, header=header)
        if not markdown.startswith("<table>"):
            markdown = _literal(markdown).replace("&lt;br>", "<br>")
        if len(markdown) <= room:
            return markdown, len(keys) - shown
        del table[len(table) * room // len(markdown) * 49 // 50:]           # escaped characters made it longer
        shown = sum(1 for row in table for cell in row if cell.text)
    return "", len(keys)


def _visible(book: _Book) -> list[tuple[_Sheet, dict, list]]:
    """The sheets that show something: their cells and the tables these form."""
    found = []
    for sheet in book.sheets:
        texts = {}
        hidden = Counter()
        for key, value in sheet.cells.items():
            value = re.sub(r"[\x00-\x08\x0b-\x1f]", "", value.replace("\r\n", "\n").replace("\r", "\n")).strip()
            if key[0] in sheet.hidden_rows:
                hidden["hidden_row", key[0]] += 1
            elif key[1] in sheet.hidden_columns:
                hidden["hidden_column", key[1]] += 1
            elif value:
                texts[key] = value
        for kind, _ in hidden:
            book.omitted[kind] += 1
        if texts or sheet.boxes:
            found.append((sheet, texts, _split(sheet, texts) if texts else []))
    return found


def _share(sheets, limit: int, overhead: int) -> int:
    """The most characters one sheet may take, so that a large one leaves room for all sheets after it."""
    sizes = sorted(sum(len(text) for text in texts.values()) + overhead * sum(
        len({r for r, _ in keys}) * (len({c for _, c in keys}) + 1) for keys in groups) for _, texts, groups in sheets)
    for number, size in enumerate(sizes):
        if size * (len(sizes) - number) > limit:
            return limit // (len(sizes) - number)
        limit -= size
    return limit + sizes[-1] if sizes else limit


def _write(sheets, merged: bool) -> tuple[Output, int, int]:
    """The text, the cells and the comments and text boxes that had no room."""
    output, left_out, notes_out = Output(MAX_OUTPUT_CHARS), 0, 0
    share = _share(sheets, output.limit, 9 if merged else 3)
    for sheet, texts, groups in sheets:
        heading = "## " + " ".join(sheet.name.split())
        end = min(output.limit, output.size + share)
        top = min(texts, default=(0, 0))[0]
        boxes = [[_literal(text) for row, text in sheet.boxes if (row <= top) == first] for first in (True, False)]
        for item in [*boxes[0], *groups, *boxes[1]]:
            room = end - output.size - len(heading) - 8
            if isinstance(item, str):
                block = item if len(item) <= room else ""
                notes_out += not block
            elif len(item) == 1:
                block = _literal(texts[item[0]])
                if len(block) > room:
                    block, left_out = "", left_out + 1
            else:
                block, missing = _table(sheet, item, texts, room, merged)
                left_out += missing
            if block:
                if heading:
                    output.add(heading)
                    heading = ""
                output.add(block)
        notes = []
        for row, column, text in sheet.comments:
            letters, number = "", column + 1
            while number:
                number, rest = divmod(number - 1, 26)
                letters = chr(65 + rest) + letters
            notes.append(f"- {letters}{row + 1}: " + " ".join(text.split()))
        if notes:
            block = "Comments:\n" + "\n".join(notes)
            if output.size + len(block) + 2 <= output.limit:
                output.add(block)
            else:
                notes_out += len(notes)
    return output, left_out, notes_out


def _render(book: _Book, engine: str) -> dict:
    sheets = _visible(book)
    output, left_out, notes_out = _write(sheets, True)
    if left_out and any(sheet.merges for sheet, _, _ in sheets):
        output, left_out, notes_out = _write(sheets, False)
    left_out += book.dropped
    book.omitted["comment"] += notes_out
    if not output.size:
        raise _fail(f"{engine}_no_text: no visible cell values.", "empty")
    warnings = list(book.warnings)
    if left_out:
        warnings.append(f"Output limit reached: {left_out:,} filled cells are not included "
                        f"(limits: {MAX_CELLS:,} cells, {output.limit:,} characters).")
    return document_page(output.text(), engine=engine, warnings=warnings, omitted=book.omitted,
                         full_text=not left_out, sheets=[s.name for s in book.sheets if not s.hidden])


_LEGACY_NOTE = ("Legacy binary workbook (xls/xlsb): comment text is not read, formulas without a stored result are not "
                "counted, and locale-dependent number formats may differ from the original program.")


def _open(content: bytes, book: _Book) -> str:
    if content.startswith(MAGIC):
        file = OleFile(content, "sheet")
        if file.kind == "encrypted" or file.exists("EncryptionInfo"):
            raise _fail("sheet_encrypted: the workbook is password protected.", "encrypted_document")
        stream = file.read("Workbook") or file.read("Book")
        if stream is None:
            raise _fail("sheet_unsupported: this compound file is no Excel workbook.")
        _xls(content, stream, book)
        book.omitted["macro"] += file.exists("_VBA_PROJECT_CUR")
        book.warnings.append(_LEGACY_NOTE)
        return "xls"
    if not content.startswith(b"PK"):
        raise _fail("sheet_unsupported: not a workbook.")
    package = Package(content, "sheet")
    _count_objects(package, book)
    if "xl/workbook.xml" in package:
        _xlsx(package, book)
        return "xlsx"
    if "xl/workbook.bin" in package:
        _xlsb(package, book)
        book.warnings.append(_LEGACY_NOTE)
        return "xlsb"
    if ("content.xml" in package and "mimetype" in package
            and package.read("mimetype").startswith(b"application/vnd.oasis.opendocument.spreadsheet")):
        _ods(package, book)
        return "ods"
    raise _fail("sheet_unsupported: the package is no spreadsheet.")


def parse_workbook(content: bytes) -> dict:
    """xlsx, xlsm, xlsb, xls or ods, recognised by content."""
    if not isinstance(content, bytes) or not content:
        raise _fail("sheet_empty_input: no bytes.", "empty")
    if len(content) > MAX_INPUT_BYTES:
        raise _fail(f"sheet_input_limit: more than {MAX_INPUT_BYTES:,} bytes.", "parser_limit")
    book = _Book()
    try:
        return _render(book, _open(content, book))
    except DocumentParseError:
        raise
    except Exception as exc:                                   # broken records, and calamine's own errors
        if type(exc).__name__ == "PasswordError":
            raise _fail("sheet_encrypted: the workbook is password protected.", "encrypted_document") from exc
        raise _fail(f"sheet_corrupt: the workbook cannot be read ({type(exc).__name__}).") from exc
    except BaseException as exc:                               # a Rust panic is not an Exception
        if type(exc).__name__ != "PanicException":
            raise
        raise _fail("sheet_corrupt: the workbook cannot be read.") from exc


# ---------------------------------------------------------------------------------------------- CSV / TSV

_CONTROL = re.compile(r"[\x00-\x08\x0e-\x1f]")
_HIGH = re.compile(rb"[\x80-\xff]+")
_FOREIGN = re.compile(rb"[\x80-\xff]{2,}")


def _decode(content: bytes) -> str:
    if content.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        encodings = ["utf-16"]
    elif content.startswith(codecs.BOM_UTF8):
        encodings = ["utf-8-sig"]
    elif content[1:4096:2].count(0) > len(content[:4096]) // 5:
        encodings = ["utf-16-le"]
    elif content[0:4096:2].count(0) > len(content[:4096]) // 5:
        encodings = ["utf-16-be"]
    else:
        encodings = ["utf-8", "cp949", "cp1252"]
    for encoding in encodings:
        try:
            text = content.decode(encoding)
        except UnicodeDecodeError:
            continue
        text = text.removesuffix("\x1a")
        if encoding == "cp1252" and 10 * len(_FOREIGN.findall(content)) > len(_HIGH.findall(content)):
            break                                           # letters of two bytes, not single accents and signs
        if 1000 * len(_CONTROL.findall(text)) > len(text):
            break
        return _CONTROL.sub("", text)
    raise _fail("csv_decode_error: the bytes are not UTF-8, UTF-16, CP949 or Windows-1252 text.", "decode_error")


def _rows(text: str, delimiter: str, limit: int):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, skipinitialspace=False)
    for number, row in enumerate(reader):
        if number >= limit:
            return
        yield row


def _score(text: str, delimiter: str) -> tuple[float, int]:
    """Share of the sampled rows that have the usual number of fields, and that number."""
    try:
        rows = [row for row in _rows(text, delimiter, 200) if any(field.strip() for field in row)]
    except csv.Error:
        return 0.0, 0
    while rows and len(rows[0]) == 1:                       # title lines above the header
        del rows[0]
    if len(rows) < 2:
        return 0.0, 0
    width, count = Counter(len(row) for row in rows if len(row) > 1).most_common(1)[0] if any(
        len(row) > 1 for row in rows) else (0, 0)
    if width < 2:
        return 0.0, 0
    table = [row for row in rows if len(row) == width]
    later = [field for row in table for field in row[1:] if field]
    # Prose also has commas: its parts are long, or they are clauses that start with a space.
    wordy = sum(len(field.split()) > 3 for field in later)
    spaced = sum(field.startswith(" ") for field in later)
    if delimiter == "," and later and spaced > 0.8 * len(later) and wordy > 0.3 * len(later):
        return 0.0, 0
    return count / len(rows), width


def parse_csv(content: bytes, *, tab: bool = False) -> dict:
    """A delimited text table. A text that is no table is refused, so that it can stay plain text."""
    if not isinstance(content, bytes) or not content.strip():
        raise _fail("csv_empty_input: no bytes.", "empty")
    if len(content) > MAX_INPUT_BYTES:
        raise _fail(f"csv_input_limit: more than {MAX_INPUT_BYTES:,} bytes.", "parser_limit")
    if content.startswith((b"PK", MAGIC, b"%PDF")):
        raise _fail("csv_binary: a binary document, not a text table.")
    text = _decode(content)
    start = re.sub(r"\A(?:\s|<!--.*?-->|<\?.*?\?>)+", "", text[:20_000], flags=re.DOTALL)
    if re.match(r"(?i)<(!doctype|html|head|body|meta|script|title|div|form)\b|<!--", start):
        raise _fail("csv_is_html: an HTML page (for example a login or error page) was delivered instead of a table.")
    lines = io.StringIO(text, newline="")
    preamble, offset = [], 0
    for line in lines:
        if line.strip() and not line.startswith("#"):
            break
        offset += len(line)
        if line.strip() and len(preamble) < 100:
            preamble.append(line.strip()[:1000])
    body = text[offset:]
    if tab:
        delimiter = "\t"
        score, width = _score(body, delimiter)
    else:
        (score, width), delimiter = max(((_score(body, d), d) for d in ",;\t|"), key=lambda item: item[0])
    if width < 2 or score < 0.5:
        raise _fail("csv_not_a_table: the text has no consistent delimited columns.", "not_a_table")
    book = _Book()
    sheet = book.sheet("table")
    number = 0
    try:
        titles = True
        for row in _rows(body, delimiter, 2_000_000):
            if not any(field.strip() for field in row):
                continue
            if titles and len(row) == 1 and len(preamble) < 100:      # title lines above the header
                preamble.append(row[0].strip()[:1000])
                continue
            titles = False
            if number >= MAX_ROW or book.full:
                book.dropped += sum(1 for field in row if field)
                continue
            if len(row) > MAX_COLUMN:
                book.dropped += sum(1 for field in row[MAX_COLUMN:] if field)
            for column, field in enumerate(row[:MAX_COLUMN]):
                book.put(sheet, number, column, field)
            number += 1
    except csv.Error as exc:
        raise _fail("csv_corrupt: a field is too long or a quote is not closed.") from exc
    # One file is one table: blank lines and empty columns do not split it.
    keys = sorted(sheet.cells)
    if not keys:
        raise _fail("csv_no_text: no values.", "empty")
    texts = {key: value.replace("\r\n", "\n").replace("\r", "\n").strip() for key, value in sheet.cells.items()}
    output = Output(MAX_OUTPUT_CHARS)
    for line in preamble:
        if output.size + len(line) + 2 <= output.limit // 2:
            output.add(line)
    block, missing = _table(sheet, keys, texts, output.limit - output.size - 8)
    output.add(block)
    missing += book.dropped
    warnings = [f"Output limit reached: {missing:,} filled cells are not included "
                f"(limits: {MAX_CELLS:,} cells, {output.limit:,} characters)."] if missing else []
    return document_page(output.text(), engine="tsv" if delimiter == "\t" else "csv", warnings=warnings,
                         full_text=not missing)


def parse_tsv(content: bytes) -> dict:
    return parse_csv(content, tab=True)
