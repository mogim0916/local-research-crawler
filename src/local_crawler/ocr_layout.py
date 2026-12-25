"""From recognised lines with their boxes to Markdown in reading order. Pure geometry: no picture, no OCR library.

Nothing is joined, dropped or corrected here. Printed line ends stay as single newlines inside a paragraph, because
Korean print breaks in the middle of a word and nobody can tell afterwards whether a space belonged there.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from statistics import median

from .document_base import Cell, Output, table_markdown

_GUTTERS = 96             # places looked at when a column gap is searched
_COLUMN_LINES = 3         # a column has at least so many lines on both sides of the gap ...
_COLUMN_WIDTH = 8         # ... and lines about so many characters wide; narrower ones are a table without rules
_HEADING = 1.3            # so much larger than the body text
_BULLET = re.compile(r"[•·∙⋅▪◦\-–—*](?=\s)\s*|[○◎●□■◇◆△▲▽▼▶▷☞※❍◯](?=\s?\S)\s*")
_NUMBERED = re.compile(r"\d{1,2}[.)](?=\s)|[(（]?(?:\d{1,2}|[가-하])[.)）](?=\s?\D)|[①-⑳㉠-㉻]|제\s?\d+\s?[조장절관항](?=[\s(（의])")
_VALUE = re.compile(r"[(△▲-]?\d[\d.,%)]*|[-–—]")


@dataclass(frozen=True, slots=True)
class Item:
    """A line of text, or a whole table as one item. `block` is the finished Markdown of a table."""

    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    block: str = ""
    size: float = 0.0       # height of the print; the box around it is a little higher

    @property
    def height(self) -> float:
        return self.y1 - self.y0

    @property
    def middle(self) -> float:
        return (self.y0 + self.y1) / 2


def rows(items: list[Item]) -> list[list[Item]]:
    """Items side by side form a row; rows from top to bottom, each from left to right."""
    found: list[list[Item]] = []
    for item in sorted(items, key=lambda i: i.middle):
        # Compared with the last item, so that a slightly bent line still holds together.
        last = found[-1][-1] if found else None
        if last and not last.block and not item.block and item.middle - last.middle < 0.5 * min(item.height, last.height):
            found[-1].append(item)
        else:
            found.append([item])
    return [sorted(row, key=lambda i: i.x0) for row in found]


def _bands(items: list[Item], x: float, size: float) -> list[tuple[bool, list[Item]]]:
    """Cut from top to bottom at the items that cross `x`: (stands in two columns, items) for every band."""
    bands: list[tuple[bool, list[Item]]] = []
    band: list[Item] = []

    def close():
        sides = [i for i in band if i.x1 <= x], [i for i in band if i.x0 >= x]
        columns = all(len(side) >= _COLUMN_LINES and median(i.x1 - i.x0 for i in side) >= _COLUMN_WIDTH * size
                      for side in sides)
        if columns:
            bands.extend((True, side) for side in sides)
        elif band:
            bands.append((False, band.copy()))
        band.clear()

    for item in sorted(items, key=lambda i: i.y0):
        if item.x0 < x < item.x1:
            close()
            if bands and not bands[-1][0]:
                bands[-1][1].append(item)
            else:
                bands.append((False, [item]))
        else:
            band.append(item)
    close()
    return bands


def reading_order(items: list[Item], size: float, depth: int = 0) -> list[list[Item]]:
    """Blocks of items that are read one after the other: a column is read to its end before the next one."""
    if depth < 4 and len(items) >= 2 * _COLUMN_LINES:
        left, right = min(i.x0 for i in items), max(i.x1 for i in items)
        best, bands = 0, []
        for step in range(1, _GUTTERS):
            candidate = _bands(items, left + (right - left) * step / _GUTTERS, size)
            covered = sum(len(band) for columns, band in candidate if columns)
            if covered > best:
                best, bands = covered, candidate
        if best >= 0.3 * len(items):
            return [block for columns, band in bands
                    for block in (reading_order(band, size, depth + 1) if columns else [band])]
    return [items]


def _starts_block(text: str) -> bool:
    return bool(_BULLET.match(text) or _NUMBERED.match(text))


def _escaped(text: str) -> str:
    """Keep print from turning into markup: `<b>`, `# 3` and `2024. 3. 1.` at the start of a line."""
    text = re.sub(r"<(?=[A-Za-z/!?])", r"\\<", text)
    text = re.sub(r"^(#{1,6}\s|>|\+\s|={3,}$|-{3,}$|\|)", r"\\\1", text)
    return re.sub(r"^(\d{3,9})([.)]\s)", r"\1\\\2", text)


Block = tuple[str, tuple[float, float, float, float], str]       # kind, box, Markdown


def _around(items: list[Item]) -> tuple[float, float, float, float]:
    return min(i.x0 for i in items), min(i.y0 for i in items), max(i.x1 for i in items), max(i.y1 for i in items)


def _blocks(items: list[Item], size: float) -> list[Block]:
    """One column: rows into headings, list entries and paragraphs."""
    blocks: list[Block] = []
    paragraph: list[str] = []
    inside: list[Item] = []
    previous: Item | None = None
    right = max(i.x1 for i in items)
    lines = rows(items)
    middles = [median(i.middle for i in row) for row in lines]
    steps = sorted(b - a for a, b in zip(middles, middles[1:]))
    step = steps[len(steps) // 4] if steps else 0.0          # the usual one inside a paragraph
    level = 0

    def close():
        nonlocal level
        if paragraph:
            kind = "heading" if level else "list" if _starts_block(paragraph[0]) else "paragraph"
            text = "#" * level + " " + " ".join(paragraph) if level else "\n".join(paragraph)
            blocks.append((kind, _around(inside), text))
        paragraph.clear()
        inside.clear()
        level = 0

    for row in lines:
        if row[0].block:
            close()
            blocks.append(("table", _around(row), row[0].block))
            previous = None
            continue
        whole = Item(" ".join(i.text for i in row), *_around(row))
        print_size = median(i.size for i in row)
        # A heading is larger and short; large print over a whole paragraph is only large print.
        large = 0 if print_size < _HEADING * size or len(whole.text) > 60 else 1 if print_size >= 1.7 * size else 2
        continues = (previous is not None and large == level and not _starts_block(whole.text)
                     and whole.middle - previous.middle < 1.25 * step
                     and (bool(large) or previous.x1 > right - 6 * size and whole.x0 < previous.x0 + 2 * size))
        if not continues:
            close()
            level = large
        text = _escaped(whole.text)
        bullet = None if continues or large else _BULLET.match(text)
        if bullet:
            # "-" and "•" only say "list"; ○, □ and ※ say which level, so they stay in the text.
            text = "- " + (text[bullet.end():] if bullet[0][0] in "•·∙⋅▪◦-–—*" else text)
        paragraph.append(text)
        inside += row
        previous = whole
    close()
    return blocks


def cell_text(items: list[Item]) -> str:
    return "\n".join(" ".join(i.text for i in row) for row in rows(items))


def _inner_rows(texts: list[list[Item]]) -> list[list[list[Item]]]:
    """Rows that were printed without rules between them: for each cell its lines row by row, or all of them as one part if
    the cell belongs to all rows. Certain only where a column of numbers and one more column agree line by line."""
    lines = [rows(items) for items in texts]
    counted = [cell for cell in lines if len(cell) > 2 and all(_VALUE.fullmatch(cell_text(row)) for row in cell)]
    if not counted:
        return []
    levels = [median(item.middle for item in row) for row in max(counted, key=len)]
    split = []
    for items, cell in zip(texts, lines):
        parts: list[list[Item]] = [[] for _ in levels]
        for row in cell:
            at = min(range(len(levels)), key=lambda i: abs(levels[i] - row[0].middle))
            if parts[at] or abs(levels[at] - row[0].middle) > 0.5 * row[0].height:
                parts = [items]
                break
            parts[at] = row
        # A single name in front of the rows is the name of all of them, wherever it stands.
        split.append(parts if len(cell) > 1 or cell and split else [items])
    return split if sum(sum(map(bool, parts)) > 0.6 * len(levels) for parts in split) > 1 else []


def table_block(cells: list[tuple[int, int, int, int]], texts: list[list[Item]]) -> str:
    """`cells`: (row, column, rowspan, colspan) in reading order, with the lines that stand in each."""
    table: list[list[Cell]] = []
    start = 0
    for end in range(1, max(row + span for row, _, span, _ in cells) + 1):
        if any(row < end < row + span for row, _, span, _ in cells):
            continue
        band = [(cell, items) for cell, items in zip(cells, texts) if start <= cell[0] < end]
        split = _inner_rows([items for _, items in band]) if all(cell[2] == end - start for cell, _ in band) else []
        height = max(map(len, split), default=0)
        for number in range(height):
            table.append([Cell(cell_text(parts[number]), 1 if len(parts) > 1 else height, cell[3])
                          for (cell, _), parts in zip(band, split) if number < len(parts)])
        for row in range(start, end) if not split else ():
            table.append([Cell(cell_text(items), cell[2], cell[3]) for cell, items in band if cell[0] == row])
        start = end
    return table_markdown(table)


def page_blocks(items: list[Item]) -> list[Block]:
    """The page in reading order."""
    if not items:
        return []
    lines = [i for i in items if not i.block]
    # Weighted by length: a page of many short labels and one long text has the size of the text.
    size = median([i.size for i in lines for _ in range(min(len(i.text), 100))]) if lines else 1.0
    return [block for band in reading_order(items, size) for block in _blocks(band, size)]


def page_markdown(blocks: list[Block]) -> str:
    out = Output()
    for _, _, text in blocks:
        out.add(text)
    return out.text()
