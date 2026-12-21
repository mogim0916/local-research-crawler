"""Resolve simple multi-level measurement headers without modifying a source table."""

import re
from typing import NamedTuple

from ._korean_year_table import _FIELD, _YEAR_CELL, _YEAR_HEADER, _norm_ws, _plain_grid
from ._table_source import Slot


INDEX_LABEL = re.compile(r"(?:자료|참고|관리|고유|등록)? *(?:일련 *번호|번호|순번|코드)")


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
