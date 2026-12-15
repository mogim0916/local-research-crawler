"""Derived PDF page layout: ruled tables and reading-order text for selected pages.

This view is recomputed on request from a preserved original PDF. It never
changes the archived Markdown, its offsets or hashes. Tables are detected only
from drawn ruling lines (stroked lines/rectangles and thin filled rectangles,
as HWP/Word exports draw borders). Cell text is placed by glyph origin; no
characters are added, corrected or re-ordered within a text run. Merged cells
are reported as spans; covered cells are marked, never filled with guessed values.
Tables without ruling lines, rotated text and scanned pages are not reconstructed.
"""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from io import BytesIO
import unicodedata

MAX_LAYOUT_PAGES = 10
MAX_TABLES_PER_PAGE = 20
MAX_GRID_CELLS = 4000
MAX_FRAGMENTS_PER_PAGE = 20000
MAX_SEGMENTS_PER_PAGE = 20000
TOL = 2.0
THIN = 2.5
_STROKE = {b"S", b"s", b"B", b"B*", b"b", b"b*"}
_FILL = {b"f", b"F", b"f*"}
_CLOSE_STROKE = {b"s", b"b", b"b*"}


@dataclass
class _Fragment:
    x: float
    y: float
    size: float
    text: str


def _mul(m, n):
    return (m[0] * n[0] + m[1] * n[2], m[0] * n[1] + m[1] * n[3],
            m[2] * n[0] + m[3] * n[2], m[2] * n[1] + m[3] * n[3],
            m[4] * n[0] + m[5] * n[2] + n[4], m[4] * n[1] + m[5] * n[3] + n[5])


def _point(cm, x, y):
    return (cm[0] * x + cm[2] * y + cm[4], cm[1] * x + cm[3] * y + cm[5])


def _char_width(char: str) -> float:
    if char.isspace():
        return 0.3
    return 1.0 if unicodedata.east_asian_width(char) in {"W", "F"} else 0.55


def _estimated_end(fragment: _Fragment) -> float:
    return fragment.x + fragment.size * sum(_char_width(char) for char in fragment.text)


def _join_line(fragments: list[_Fragment]) -> str:
    """Concatenate one baseline's runs; a space only where a visible gap appears."""
    text, previous = "", None
    for fragment in sorted(fragments, key=lambda item: item.x):
        if previous is not None:
            gap = fragment.x - _estimated_end(previous)
            if gap > 3 * max(previous.size, fragment.size):
                text += "\t"
            elif gap > 0.25 * max(previous.size, fragment.size) and not text.endswith(" "):
                text += " "
        text += fragment.text
        previous = fragment
    return text


def _lines(fragments: list[_Fragment]) -> list[tuple[float, list[_Fragment]]]:
    rows: list[tuple[float, list[_Fragment]]] = []
    for fragment in sorted(fragments, key=lambda item: (-item.y, item.x)):
        if rows and abs(rows[-1][0] - fragment.y) <= 0.5 * max(fragment.size, 1):
            rows[-1][1].append(fragment)
        else:
            rows.append((fragment.y, [fragment]))
    return rows


def _page_geometry(page):
    fragments, segments, skipped = [], [], {"rotated_text_runs": 0}
    subpaths, current = [], None

    def visit_text(text, cm, tm, _font, size):
        clean = text.replace("\n", " ").strip()
        if not clean or len(fragments) >= MAX_FRAGMENTS_PER_PAGE:
            return
        m = _mul(tm, cm)
        if abs(m[1]) > 1e-3 or abs(m[2]) > 1e-3 or m[0] <= 0 or m[3] <= 0:
            skipped["rotated_text_runs"] += 1
            return
        fragments.append(_Fragment(m[4], m[5], max(1.0, float(size or 0) * abs(m[3])), clean))

    def visit_op(op, args, cm, _tm):
        nonlocal current
        try:
            values = [float(value) for value in args] if op in {b"re", b"m", b"l", b"c", b"v", b"y"} else []
        except (TypeError, ValueError):
            return
        if op == b"re" and len(values) == 4:
            x, y, w, h = values
            corners = [_point(cm, x, y), _point(cm, x + w, y), _point(cm, x + w, y + h), _point(cm, x, y + h)]
            subpaths.append((corners, True))
            current = None
        elif op == b"m" and len(values) == 2:
            current = _point(cm, *values)
            subpaths.append(([current], False))
        elif op in {b"l", b"c", b"v", b"y"} and len(values) >= 2 and subpaths and current is not None:
            current = _point(cm, *values[-2:])
            if op == b"l":
                subpaths[-1][0].append(current)
            else:  # curves are not table borders; break the polyline here
                subpaths.append(([current], False))
        elif op == b"h" and subpaths:
            subpaths[-1] = (subpaths[-1][0], True)
        elif op in _STROKE or op in _FILL or op == b"n":
            if op != b"n" and len(segments) < MAX_SEGMENTS_PER_PAGE:
                for points, closed in subpaths:
                    closed = closed or op in _CLOSE_STROKE
                    if op in _STROKE:
                        pairs = list(zip(points, points[1:])) + ([(points[-1], points[0])] if closed and len(points) > 2 else [])
                        segments.extend(pairs)
                    if op in _FILL or op in {b"B", b"B*", b"b", b"b*"}:
                        xs, ys = [p[0] for p in points], [p[1] for p in points]
                        width, height = max(xs) - min(xs), max(ys) - min(ys)
                        if len(points) >= 3 and min(width, height) <= THIN and max(width, height) >= 3:
                            if width >= height:
                                middle = (min(ys) + max(ys)) / 2
                                segments.append(((min(xs), middle), (max(xs), middle)))
                            else:
                                middle = (min(xs) + max(xs)) / 2
                                segments.append(((middle, min(ys)), (middle, max(ys))))
            subpaths.clear()
            current = None

    page.extract_text(visitor_text=visit_text, visitor_operand_before=visit_op)
    return fragments, segments, skipped


def _axis_lines(segments):
    horizontal, vertical = [], []
    for (x1, y1), (x2, y2) in segments:
        if abs(y1 - y2) <= 0.8 and abs(x2 - x1) >= 2:
            horizontal.append([(y1 + y2) / 2, min(x1, x2), max(x1, x2)])
        elif abs(x1 - x2) <= 0.8 and abs(y2 - y1) >= 2:
            vertical.append([(x1 + x2) / 2, min(y1, y2), max(y1, y2)])

    def merge(lines):
        merged = []
        for line in sorted(lines):
            last = merged[-1] if merged else None
            if last and abs(last[0] - line[0]) <= 1.0 and line[1] <= last[2] + 1.5:
                last[2] = max(last[2], line[2])
            else:
                merged.append(list(line))
        return merged
    return merge(horizontal), merge(vertical)


def _components(horizontal, vertical):
    lines = [("h", *line) for line in horizontal] + [("v", *line) for line in vertical]
    parent = list(range(len(lines)))

    def find(item):
        while parent[item] != item:
            parent[item] = parent[parent[item]]
            item = parent[item]
        return item
    for i, (kind, coord, low, high) in enumerate(lines):
        if kind != "h":
            continue
        for j, (other, x, bottom, top) in enumerate(lines):
            if other == "v" and low - TOL <= x <= high + TOL and bottom - TOL <= coord <= top + TOL:
                parent[find(i)] = find(j)
    groups = {}
    for index, line in enumerate(lines):
        groups.setdefault(find(index), []).append(line)
    found = []
    for members in groups.values():
        hs = [line[1:] for line in members if line[0] == "h"]
        vs = [line[1:] for line in members if line[0] == "v"]
        if len(hs) >= 2 and len(vs) >= 2:
            found.append((hs, vs))
    return found


def _cluster(values, reverse=False):
    result = []
    for value in sorted(values, reverse=reverse):
        if not result or abs(result[-1] - value) > TOL:
            result.append(value)
    return result


def _covered(lines, coordinate, low, high):
    span = high - low
    need_low, need_high = low + 0.25 * span, high - 0.25 * span
    return any(abs(line[0] - coordinate) <= TOL and line[1] <= need_low + TOL and line[2] >= need_high - TOL
               for line in lines)


def _table(hs, vs, fragments, page_number, index):
    xs = _cluster([line[0] for line in vs])
    ys = _cluster([line[0] for line in hs], reverse=True)
    rows, cols = len(ys) - 1, len(xs) - 1
    if rows < 1 or cols < 1 or rows * cols > MAX_GRID_CELLS or rows * cols == 1:
        return None
    if xs[-1] - xs[0] < 15 or ys[0] - ys[-1] < 8:
        return None
    parent = {(r, c): (r, c) for r in range(rows) for c in range(cols)}

    def find(cell):
        while parent[cell] != cell:
            parent[cell] = parent[parent[cell]]
            cell = parent[cell]
        return cell
    for r in range(rows):
        for c in range(cols):
            if c + 1 < cols and not _covered(vs, xs[c + 1], ys[r + 1], ys[r]):
                parent[find((r, c + 1))] = find((r, c))
            if r + 1 < rows and not _covered(hs, ys[r + 1], xs[c], xs[c + 1]):
                parent[find((r + 1, c))] = find((r, c))
    regions = {}
    for cell in parent:
        regions.setdefault(find(cell), []).append(cell)
    anchor_of, spans = {}, {}
    for cells in regions.values():
        r0, c0 = min(r for r, _ in cells), min(c for _, c in cells)
        r1, c1 = max(r for r, _ in cells), max(c for _, c in cells)
        spans[(r0, c0)] = (r1 - r0 + 1, c1 - c0 + 1, len(cells) != (r1 - r0 + 1) * (c1 - c0 + 1))
        for cell in cells:
            anchor_of[cell] = (r0, c0)
    texts, inside = {}, []
    for fragment in fragments:
        px, py = fragment.x + 0.5, fragment.y + 0.3 * fragment.size
        if not (xs[0] - TOL <= px <= xs[-1] + TOL and ys[-1] - TOL <= py <= ys[0] + TOL):
            continue
        c = min(cols - 1, max(0, bisect_right(xs, px) - 1))
        r = min(rows - 1, max(0, bisect_right([-y for y in ys], -py) - 1))
        texts.setdefault(anchor_of[(r, c)], []).append(fragment)
        inside.append(fragment)
    cell_text = {anchor: "\n".join(_join_line(line) for _, line in _lines(items)) for anchor, items in texts.items()}
    header_rows = max((spans[(0, c)][0] for c in range(cols) if (0, c) in spans), default=1)
    header_rows = min(header_rows, max(1, rows - 1))
    columns = []
    for c in range(cols):
        labels = []
        for r in range(header_rows):
            value = cell_text.get(anchor_of[(r, c)], "")
            if value and value not in labels:
                labels.append(value)
        columns.append(" / ".join(labels))
    data = []
    for r in range(header_rows, rows):
        row = []
        for c in range(cols):
            anchor = anchor_of[(r, c)]
            value = cell_text.get(anchor, "")
            if anchor == (r, c):
                row.append(value)
            elif anchor[0] < r and anchor[1] == c:
                row.append("↑ " + value if value else "↑")
            elif anchor[1] < c and anchor[0] == r:
                row.append("←")
            else:
                row.append("↖ " + value if value and anchor[1] == c else "↖")
        data.append(row)
    merged = [{"row": r, "col": c, "rowspan": rs, "colspan": cs, "text": cell_text.get((r, c), ""),
               **({"irregular": True} if irregular else {})}
              for (r, c), (rs, cs, irregular) in sorted(spans.items()) if rs > 1 or cs > 1]
    return {"table_id": f"p{page_number}-t{index}", "page": page_number,
            "bbox": [round(xs[0], 1), round(ys[-1], 1), round(xs[-1], 1), round(ys[0], 1)],
            "grid": {"rows": rows, "cols": cols}, "header_rows_guess": header_rows,
            "columns": columns, "rows": data, "merged_cells": merged,
            "empty_cells": sum(1 for anchor in spans if not cell_text.get(anchor)),
            "structure_basis": "ruling_lines", "verified": False}, inside


def page_layout(page, page_number: int) -> dict:
    fragments, segments, skipped = _page_geometry(page)
    horizontal, vertical = _axis_lines(segments)
    tables, used = [], set()
    components = sorted(_components(horizontal, vertical), key=lambda item: -max(line[0] for line in item[0]))
    for hs, vs in components:
        if len(tables) >= MAX_TABLES_PER_PAGE:
            break
        built = _table(hs, vs, fragments, page_number, len(tables) + 1)
        if built is None:
            continue
        table, inside = built
        if any(id(fragment) in used for fragment in inside):  # nested/overlapping grids: keep the first
            continue
        used.update(id(fragment) for fragment in inside)
        tables.append(table)
    outside = [fragment for fragment in fragments if id(fragment) not in used]
    lines = [(y, _join_line(items), items) for y, items in _lines(outside)]
    for table in tables:
        left, bottom, right, top = table["bbox"]
        above = []
        for y, text, items in lines:
            line_left, line_right = min(i.x for i in items), max(_estimated_end(i) for i in items)
            distance = y - top
            size = max(i.size for i in items)
            if 0 <= distance <= max(40.0, 3.5 * size) and line_left < right and line_right > left:
                above.append({"text": text, "distance_pt": round(distance, 1)})
        table["caption_candidates"] = sorted(above, key=lambda row: row["distance_pt"])[:2]
    blocks = [(y, text) for y, text, _ in lines] + [(table["bbox"][3], f"[table {table['table_id']}]")
                                                   for table in tables]
    reading_order = "\n".join(text for _, text in sorted(blocks, key=lambda item: -item[0]))
    notes = []
    if skipped["rotated_text_runs"]:
        notes.append(f"{skipped['rotated_text_runs']} rotated text runs were not placed.")
    if not tables:
        notes.append("No ruled table was detected; tables drawn without lines are not reconstructed.")
    if not fragments:
        notes.append("No positioned text was found; the page may be scanned and need OCR.")
    width = float(page.mediabox.width)
    height = float(page.mediabox.height)
    return {"page": page_number, "size_pt": [round(width, 1), round(height, 1)],
            "rotation": int(page.get("/Rotate", 0) or 0), "reading_order": reading_order,
            "tables": tables, "notes": notes}


def pdf_layout(content: bytes, first: int, last: int, *, max_input_bytes: int) -> dict:
    """Layout for pages first..last (1-based, at most MAX_LAYOUT_PAGES)."""
    from pypdf import PdfReader
    from pypdf.errors import LimitReachedError

    from .documents import (DocumentParseError, MAX_PDF_PAGE_STREAM_BYTES, _open_encrypted_pdf,
                            pdf_parse_limits)

    if last - first + 1 > MAX_LAYOUT_PAGES:
        raise ValueError(f"view='tables' reads at most {MAX_LAYOUT_PAGES} pages per call.")
    if b"%PDF-" not in content[:1024]:
        raise DocumentParseError("Input is not a PDF document.")
    with pdf_parse_limits(max_input_bytes):
        reader = PdfReader(BytesIO(content), strict=False)
        encryption = _open_encrypted_pdf(reader) if reader.is_encrypted else None
        total = len(reader.pages)
        if not 1 <= first <= last <= total:
            raise ValueError(f"pages must be within 1-{total}.")
        pages = []
        for number in range(first, last + 1):
            page = reader.pages[number - 1]
            stream = page.get_contents()
            if stream is not None and len(stream.get_data()) > MAX_PDF_PAGE_STREAM_BYTES:
                raise DocumentParseError(f"PDF page {number} content exceeds the layout parsing limit.")
            try:
                pages.append(page_layout(page, number))
            except LimitReachedError as exc:
                raise DocumentParseError(f"PDF parser_limit_reached on page {number}: {str(exc)[:200]}") from exc
    return {"page_count": total, "pages": pages, **({"pdf_encryption": encryption} if encryption else {})}
