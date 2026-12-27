"""Read measurement labels, units and cell grids at their original source positions."""

from decimal import Decimal
import re
from typing import NamedTuple

from ._section_notes import pipe_caption
from ._table_source import Slot
from .scrape_fields import _parsed_tables, _pipe_tables


INDEX_LABEL = re.compile(r"(?:자료|참고|관리|고유|등록)? *(?:일련 *번호|번호|순번|코드)")

# Unit symbols are case sensitive. Never convert the number or its scale.
_UNIT_NAMES = {
    "초": "s", "분": "min", "시간": "h", "밀리초": "ms",
    "미터": "m", "센티미터": "cm", "밀리미터": "mm", "킬로미터": "km",
    "그램": "g", "킬로그램": "kg", "리터": "L", "밀리리터": "mL",
    "퍼센트": "%", "원": "원", "명": "명", "개": "개", "건": "건",
    "회": "회", "일": "일", "개월": "개월", "년": "년",
}
# Never infer a row key from position alone.
_KEY = re.compile(
    r"구분|(?:[가-힣]+\s*)?대상|지원자|신청자|분류|항목|유형|종류|"
    r"(?:대학|기관|지역|지점|부서|품목|팀|도시|국가|부문|제품|회사|학교)(?:명)?|"
    r"category|group|item|type|name|team|region|country|city|product|location",
    re.I,
)
_TABLE = re.compile(r"(?<!\w)표(?:의|를|에|에서|에는|에서는|로|상)?(?!\w)")
_YEAR_HEADER = re.compile(r"(?:(?:등록|집계|조사|기준|보고|수집|발생|회계|통계|측정|관측|실적) *)?(?:연도|년도)")
_YEAR_CELL = re.compile(r"([0-9]{4})(?: *년도?)?")
_STATUS = re.compile(r"(?:(?:처리|집계|검토|확정|자료|검증) *)?상태|(?:확정|유효) *여부")
_ITEM = re.compile(r"(?:항목|구분|지표|대상|강좌|과목|강의|행사|프로그램)(?:명)?")
_ROW = re.compile(r"(?<!\w)(?:행|줄|(?:실적|집계|통계)표)(?:을|를|의|에|에서|이|은|만)?(?!\w)")
_DECLARED_STATUS = re.compile(
    r"(?<!\w)(확정|잠정|최종)(?:된|한| *(?:치|값|수치)(?:[은는이가의]|으?로)?)?(?!\w)"
)
_DISPUTE = re.compile(
    r"틀리|틀린|틀렸|다르|반대|잘못|아닐|반박|반증|반론|부정|거짓|검증|검토|의혹|의문|대비|맞[는을]"
)
# Compare the written scale for the same count unit. A different measure,
# an implied unit or a value with more than one spelling is inconclusive.
_UNIT = (
    r"(?:(?P<scale>(?:십|백|천)?(?:만|억|조)|십|백|천) *)?"
    r"(?P<unit>명|원|건|개|회|장|매|권|부|점|대|톤|가구|세대|마리|그루)"
)
_MEASURE = r"(?:[십백천만억조]{1,2} +)?[가-힣A-Za-z%㎡㎥²³]{1,10}"
_FIELD = re.compile(rf"([가-힣 ·]{{2,60}}?)(?: *\( *(?:단위 *[:：] *)?({_MEASURE}) *\))?")
_NUMBER = r"[+−-]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?"
_VALUE = re.compile(rf"(?P<number>{_NUMBER})(?: *(?P<unit>{_MEASURE}))?")
_WIDE_BASE_UNITS = {
    "원": "money", "명": "people", "건": "count", "개": "count", "회": "freq",
    "장": "sheet", "매": "sheet", "권": "vol", "부": "copy", "점": "point",
    "대": "unit", "톤": "weight", "가구": "house", "세대": "house",
    "마리": "animal", "그루": "tree", "세": "age", "층": "floor",
    "분": "time", "시간": "time", "일": "day", "개월": "month", "년": "year",
    "%": "pct", "%p": "pct", "km": "len", "m": "len", "cm": "len", "mm": "len",
    "kg": "weight", "g": "weight", "L": "vol_liq", "mL": "vol_liq",
    "곳": "place", "개소": "place", "석": "seat",
}
_WIDE_UNITS = (
    r"(?:(?:십|백|천)?(?:만|억|조)\s*|십\s*|백\s*|천\s*)?"
    rf"(?:{'|'.join(map(re.escape, _WIDE_BASE_UNITS))})"
)
_WIDE_SUMMARY_HEAD_RE = re.compile(
    r"최다|최대|최소|순위|상위|대표|우승|수상|1위|선정|(?:합계|소계|총계)(?![가-힣])"
)
_CONDITIONAL = re.compile(r"(?:승인|허가) *시|(?:승인|허가|선정) *조건|조건부|승인된 *경우")
_WIDE_ALT_VAL_RE = re.compile(rf"(?<![0-9.])(?P<num>{_NUMBER})\s*(?P<unit>{_WIDE_UNITS})(?![0-9A-Za-z])")
_WIDE_ALT_DEC_RE = re.compile(r"(?<![0-9.~∼～–\-])(?:\d{1,3}(?:,\d{3})+|\d+\.\d+)(?![0-9.~∼～–\-년쪽)\]])")


class TableEvidence(NamedTuple):
    """A quotation mismatch, an unresolved condition, or one bound source row."""

    conflict: str | None = None
    unresolved: str | None = None
    row_key: str | None = None
    location: dict | None = None


def _axis_label(name):
    # Permit spaces within Korean fields and particles after a complete name.
    return re.compile(r"(?<!\w)" + r" *".join(map(re.escape, name.replace(" ", "")))
                      + r"(?:의|은|는|이|가|을|를|도|만|에서|와|과)?(?!\w)")


def _measure(token):
    if count := re.fullmatch(_UNIT, token):
        return count["unit"], count["scale"]
    symbol = _UNIT_NAMES.get(token, token)
    symbol = {"㎡": "m²", "제곱미터": "m²", "㎥": "m³", "세제곱미터": "m³"}.get(symbol, symbol)
    for family in (("mm", "cm", "m", "km"), ("mm²", "cm²", "m²", "km²"), ("mm³", "cm³", "m³", "km³"),
                   ("g", "kg"), ("mL", "L"), ("ms", "s", "min", "h")):
        if symbol in family:
            return family, symbol
    return (symbol, None) if symbol in _UNIT_NAMES.values() else None


def _unit_key(unit):
    """Canonical comparison key treating 장 and 매 as synonymous without changing display text."""
    return ("장" if unit[0] == "매" else unit[0], unit[1])


def _decimal(text):
    return Decimal(text.replace(",", "").replace("−", "-"))


def _num_token_regex(decimal_val):
    """Match the same numeric value in prose across comma/sign spelling variants."""
    plain = format(abs(decimal_val), "f")
    if "." in plain:
        plain = plain.rstrip("0").rstrip(".") or "0"
    int_part, _, frac_part = plain.partition(".")
    if len(int_part) >= 4:
        # Allow either ungrouped digits (1000) or comma-grouped (1,000).
        rev = int_part[::-1]
        grouped = ",".join(rev[i : i + 3] for i in range(0, len(rev), 3))[::-1]
        int_pat = rf"(?:{re.escape(int_part)}|{re.escape(grouped)})"
    else:
        int_pat = re.escape(int_part)
    frac_pat = rf"\.{re.escape(frac_part)}0*" if frac_part else r"(?:\.0+)?"
    return rf"(?<![0-9.])[+−-]?{int_pat}{frac_pat}(?![0-9.])"


def _norm_ws(text):
    return " ".join((text or "").split())


def _plain_grid(table, *, compact=True):
    """Require ordinary, visible one-to-one column associations."""
    if table.withheld or table.quoted or len(table.rows) < 2:
        return None
    width = len(table.rows[0].cells)
    if width < 2:
        return None
    grid = []
    for i, row in enumerate(table.rows):
        if (not row.available or len(row.cells) != width or row.header != (i == 0)
                or row.group[0] == "tfoot"):
            return None
        for j, c in enumerate(row.cells):
            if (not c.quote_span or c.rowspan != 1 or c.colspan != 1 or c.headers is not None
                    or (i and j and c.header and c.scope != "row")
                    or c.scope not in ("", "row" if i else "col")):
                return None
        grid.append([_norm_ws(c.text) if compact else c.text for c in row.cells])
    return grid


def _measurement_pipes(body, omitted, *, limit):
    if "|" not in body or body.count("|") > limit or re.search(r"\r(?!\n)", body):
        return ()
    # The HTML adapter escapes range tildes. Keep offsets and read actual
    # values from the unmodified body in both grid and cell lookups.
    return _pipe_tables(body.replace(r"\~", " ~"), omitted)


def _iter_plain_tables(prose_body, tables=None):
    out = []
    html_tables = (_parsed_tables(prose_body) if tables is None else tables) or []
    for t in html_tables:
        if grid := _plain_grid(t):
            out.append((t.span[0], t.span[1], t.caption.text if t.caption else "", grid))
    omitted = []
    for pt in _measurement_pipes(prose_body, omitted, limit=4096):
        if len(pt["rows"]) < 2:
            continue
        width = len(pt["rows"][0]["cells"])
        if width < 2:
            continue
        grid = [[_norm_ws(prose_body[slice(*cell["span"])]) for cell in row["cells"]] for row in pt["rows"]]
        if all(len(row) == width for row in grid):
            span = (pt["start"], pt["end"])
            if not any(s <= span[0] and span[1] <= e for s, e, _, _ in out):
                caption = ""
                if pipe_caption(pt["source"].splitlines()):
                    caption = grid[0][0]
                    grid = [grid[1], *grid[3:]]
                out.append((span[0], span[1], caption, grid))
    return out, bool(omitted)


def long_reference(text):
    return bool(re.fullmatch(r"[0-9 ,.-]{400,}", text) and re.search(r"\d", text))


def _heading(columns):
    """Use a leaf and its unique parent only when the parent supplies the measure."""
    if len(columns) == 1:
        return columns[0].cell.text
    if len(columns) != 2:
        return None
    parent, leaf = columns
    if (parent.cell.colspan < 2 or leaf.cell.colspan != 1 or parent.bottom > leaf.top
            or not re.fullmatch(r"[가-힣][가-힣 ]{0,39}", leaf.cell.text)):
        return None
    field = _FIELD.fullmatch(parent.cell.text)
    if not field or not field[2]:
        return None
    return f"{leaf.cell.text} {parent.cell.text}"


def record_grid(table):
    """Use the reader's occupied columns, keeping explicit and ambiguous layouts out.

    An inherited year may identify a competing observation. A record selected
    for display must additionally pass physical_record() on its original row.
    """
    if grid := _plain_grid(table):
        return grid
    if (table.quoted or table.withheld or not table.rows or len(table.rows) > 1024
            or not (layout := table.layout())):
        return None
    width = sum(c.colspan for c in table.rows[0].cells)
    if not 2 <= width <= 32 or not 1 <= len(layout.leading_headers) <= 2:
        return None
    columns = [[] for _ in range(width)]
    data = []
    for row, cells, owners in layout.rows:
        if not row.available or any(not s.cell.quote_span or s.cell.headers is not None for s in cells):
            return None
        if row.group[0] == "tfoot":
            # Do not discard totals, revisions or conditions in a footer.
            if (len(cells) != 1 or cells[0].cell.colspan != width
                    or not re.fullmatch(r"(?:자료 )?출처[ :：는]+[가-힣 ]{2,80}[.]?", cells[0].cell.text)
                    or re.search(r"정정|수정|제외|무효|조건|단위|오류", cells[0].cell.text)):
                return None
            continue
        line = sorted((*owners, *cells), key=lambda s: s.left)
        if not line or line[-1].right != width:
            return None
        if row.header:
            if data or any(s not in layout.columns or s.cell.scope not in {"", "col"} for s in cells):
                return None
            for slot in cells:
                for col in range(slot.left, slot.right):
                    columns[col].append(slot)
            continue
        if not data:
            names = [_heading(labels) for labels in columns]
            if not all(names):
                return None
            data.append([_norm_ws(h) for h in names])
        for s in line:
            if s.cell.colspan != 1:
                return None
            if s.cell.header:
                if s.left != 0 or s.cell.scope not in {"", "row"}:
                    return None
                if s.cell.rowspan > 1 and not (_YEAR_HEADER.fullmatch(data[0][0])
                                                and _YEAR_CELL.fullmatch(s.cell.text)):
                    return None
            elif (s.cell.rowspan != 1 or s.cell.scope or not (attached := layout.applicable(s))
                  or any(h not in attached for h in columns[s.left])):
                return None
        data.append([_norm_ws(s.cell.text) for s in line])
    return data if len(data) >= 2 else None


def physical_record(table, row):
    """No row may borrow a key absent from its own excerpt."""
    return next((r for r in table.rows if not r.header and len(r.cells) == len(row)
                 and all(_norm_ws(c.text) == value for c, value in zip(r.cells, row, strict=True))), None)


class Measurement(NamedTuple):
    value: Slot
    keys: tuple[Slot, ...]
    headers: tuple[Slot, ...]
    columns: tuple[Slot, ...]
    unit: Slot | None

    @property
    def labels(self):
        return tuple(s.cell.text for s in (self.value, *self.headers, *self.keys, self.unit) if s)


def compact_measurement(table, reading, layout=None):
    """Drop only a long reference number, never a condition or another value."""
    if reading.result not in (None, "footnote") or not any(len(v) > 400 for v in reading.row):
        return None
    layout = layout or table.layout()
    if not layout or layout.leading_headers != {0}:
        return None
    columns = layout.rows[0][1]
    if (len(columns) != len(reading.row)
            or not all(h.cell.header and h.cell.quote_span and h.cell.colspan == h.cell.rowspan == 1
                       for h in columns)):
        return None
    for row, slots, owners in layout.rows:
        if (row.header or owners or len(slots) != len(reading.row)
                or row.span[1] - row.span[0] <= 500
                or [_norm_ws(s.cell.text) for s in slots] != reading.row):
            continue
        value = slots[reading.column]
        headers = layout.applicable(value)
        if not headers or value.cell.header or not all(h.cell.quote_span for h in headers):
            return None
        keys, skipped = [], set()
        unit = None
        for s in slots:
            if s == value:
                continue
            label = columns[s.left].cell.text
            if INDEX_LABEL.fullmatch(label) and long_reference(s.cell.text):
                skipped.add(s)
            elif (not s.cell.quote_span or len(s.cell.text) > 80
                  or re.search(r"\d", s.cell.text) and not _YEAR_HEADER.fullmatch(label)):
                return None
            elif s in headers:
                continue
            elif s.cell.header:
                return None
            elif label == "단위":
                unit = s
            else:
                keys.append(s)
        kept = tuple(h for h in headers if h not in skipped)
        if len(skipped) == 1 and len(keys) + len(kept) + bool(unit) <= 6:
            keep = tuple(columns[s.left] for s in slots if s not in skipped)
            return Measurement(value, tuple(keys), kept, keep, unit)
    return None
