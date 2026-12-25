"""Tables of a PDF page: from ruling lines, between horizontal rules, or from the alignment of the words alone.

A number in the wrong cell is worse than no table. Every finder therefore gives up as soon as words stand across the
grid, and the caller then keeps the text in reading order.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from statistics import median

from ._pdf_text import Line, Word, is_han_kana, is_hangul, make_lines, segments
from .document_base import MAX_SPAN, Cell, table_markdown

MAX_RULES = 1500
MAX_GRID = 20_000
_LEVEL = 0.45             # em between the baselines of cells in one row, at most
_DOTS = frozenset(".…·․‥")
_NUMBER = re.compile(r"^[^\w]*(?:(?:US|A|C)?[$€£¥₩])?[^\w]*\d[\d.,:/%°()+\-−–~∼△▲▽▼ *†‡a-z]{0,24}$|^[-−–—….·*xX()△▲▼▽/%]{1,4}$|^(?:n/?a|NA|NM)$", re.I)

CAPTION = re.compile(r"^[<\[【(〈]?\s*(?:(?:figure|fig|table|chart|exhibit|scheme|plate|algorithm|box)\.?\s*(?:[A-Z][-.]?)?[\dIVX]+"
                     r"|(?:그림|표|도표|사진|图|圖|図|表)\s*[\dⅠ-Ⅻ<-]+)", re.I)

CONTENTS = re.compile(r"(?:(?:[.·‧․]\s*){2,}|[…⋯]\s*)\d{1,4}$")      # a line of a table of contents: dots, then a page number

@dataclass(slots=True)
class Slot:
    """A cell before its text is written."""

    words: Sequence[Word] = ()
    width: float = 0.0
    rowspan: int = 1
    colspan: int = 1

    @property
    def text(self) -> str:
        return "\n".join(line.text for line in make_lines(self.words))


@dataclass(slots=True)
class Table:
    box: tuple[float, float, float, float]
    rows: list[list[Slot]]
    columns: list[float]             # left edges, to recognise the same table on the next page
    header: bool
    words: list[Word]

    def markdown(self, cell_text: Callable[[Sequence[Word], float], str]) -> str:
        """`cell_text` writes the words of a cell of the given width."""
        return table_markdown([[Cell(cell_text(slot.words, slot.width) if slot.words else "", slot.rowspan, slot.colspan)
                                for slot in row] for row in self.rows], header=self.header)

    def head(self) -> list[str]:
        return ["".join(cell.text.split()) for cell in self.rows[0]]


def is_number(text: str) -> bool:
    return _NUMBER.match(text.strip()) is not None


# ---------------------------------------------------------------- ruling lines

def straight(lines: list[tuple]) -> tuple[list[tuple], list[tuple]]:
    """Horizontal rules (v, u0, u1) and vertical ones (u, v0, v1); pieces and dashes of one line are one rule."""
    level, upright = defaultdict(list), defaultdict(list)
    for u0, v0, u1, v1 in lines:
        if abs(v1 - v0) <= 1:
            level[round((v0 + v1) / 2)].append(((v0 + v1) / 2, min(u0, u1), max(u0, u1)))
        elif abs(u1 - u0) <= 1:
            upright[round((u0 + u1) / 2)].append(((u0 + u1) / 2, min(v0, v1), max(v0, v1)))
    return _merge(level), _merge(upright)


def _merge(by_place: dict[int, list[tuple]]) -> list[tuple]:
    rules, taken = [], set()
    for place in sorted(by_place):
        if place in taken:
            continue
        near = list(by_place[place])
        if place + 1 in by_place and min(p for p, _, _ in by_place[place + 1]) - median(p for p, _, _ in near) < 1.5:
            near += by_place[place + 1]
            taken.add(place + 1)
        near.sort(key=lambda rule: rule[1])
        at, start, end = near[0]
        for position, a, b in near[1:]:
            if a - end > 3.5:
                rules.append((at, start, end))
                at, start, end = position, a, b
            else:
                end = max(end, b)
        rules.append((at, start, end))
    return [rule for rule in rules if rule[2] - rule[1] >= 5]


def _groups(level: list[tuple], upright: list[tuple]) -> list[tuple[list[tuple], list[tuple]]]:
    """Rules that touch each other, over any number of steps."""
    parent = list(range(len(level) + len(upright)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    order = sorted(range(len(level)), key=lambda i: level[i][0])
    places = [level[i][0] for i in order]
    for j, (u, v0, v1) in enumerate(upright, len(level)):
        for i in order[bisect_right(places, v0 - 3):bisect_right(places, v1 + 3)]:
            if level[i][1] - 3 <= u <= level[i][2] + 3:
                parent[find(i)] = find(j)
    found: dict[int, tuple[list, list]] = defaultdict(lambda: ([], []))
    for i in range(len(parent)):
        found[find(i)][i >= len(level)].append(level[i] if i < len(level) else upright[i - len(level)])
    return list(found.values())


def _table_rules(level: list[tuple], upright: list[tuple]) -> list[tuple[list[tuple], list[tuple]]]:
    """The rules of each table. A table without a frame at its sides can have rows over the whole width, which interrupt its
    inner rules: three pieces or more under each other with the same rules are one table, and a last row may end it."""
    groups, tables, pieces, single = _groups(level, upright), [], defaultdict(list), defaultdict(list)
    for rows, columns in groups:
        if not rows:
            continue
        left, right = min(a for _, a, _ in rows), max(b for _, _, b in rows)
        ends, inner = (round(left), round(right)), sorted({round(u) for u, _, _ in columns})
        if not columns:
            single[ends].append(rows[0])
        elif all(a - left <= 3 and right - b <= 3 for _, a, b in rows) and all(left + 3 < u < right - 3 for u in inner):
            pieces[ends, *inner].append((rows, columns))
        elif len(rows) >= 2:
            tables.append((rows, columns))
    for (ends, *_), alike in pieces.items():
        if len(alike) < 3:
            tables += [piece for piece in alike if len(piece[0]) >= 2]
            continue
        rows = sorted(rule for piece, _ in alike for rule in piece)
        highest = max(below[0] - above[0] for above, below in zip(rows, rows[1:]))
        after = min((rule for rule in single[ends] if 0 < rule[0] - rows[-1][0] <= highest), default=None)
        tables.append((rows + [after] * (after is not None), [rule for _, columns in alike for rule in columns]))
    return tables


def _edges(places: list[float], first: float, last: float) -> list[float]:
    """The distinct places of rules, with the open sides of the table added."""
    edges: list[float] = []
    for place in sorted([*places, first, last]):
        if not edges or place - edges[-1] > 3:
            edges.append(place)
    return edges


def ruled_tables(level: list[tuple], upright: list[tuple], words: list[Word], facts: Counter) -> list[Table]:
    if len(level) + len(upright) > MAX_RULES:
        facts["rules_left_out"] += len(level) + len(upright)
        return []
    tables: list[Table] = []
    # The largest first: a table inside the cell of another one is text of that cell.
    for rows, columns in sorted(_table_rules(level, upright), key=lambda group: -_area(group)):
        us = _edges([u for u, _, _ in columns], min(a for _, a, _ in rows), max(b for _, _, b in rows))
        vs = _edges([v for v, _, _ in rows], min(a for _, a, _ in columns), max(b for _, _, b in columns))
        box = (us[0], vs[0], us[-1], vs[-1])
        if any(_inside(box, table.box) for table in tables) or not 1 < (len(us) - 1) * (len(vs) - 1) <= MAX_GRID:
            continue
        inside = [word for word in words if _holds(box, word)]
        table = _ruled(us, vs, rows, columns, inside)
        if table is not None:
            tables.append(table)
            words = _others(words, inside)
        elif len(us) > 2 and len(vs) > 2 and len(inside) > 5:
            facts["uncertain_tables"] += 1
    return tables


def _others(words: list[Word], taken: list[Word]) -> list[Word]:
    known = set(map(id, taken))
    return [word for word in words if id(word) not in known]


def _leaders(words: list[Word]) -> set[int]:
    """The single dots that lead the eye from a name to its value."""
    dots = Counter(round(word.base) for word in words if word.text in _DOTS)
    return {id(word) for word in words if word.text in _DOTS and dots[round(word.base)] >= 3}


def _area(group) -> float:
    rows, columns = group
    return ((max(b for _, _, b in rows) - min(a for _, a, _ in rows))
            * (max(b for _, _, b in columns) - min(a for _, a, _ in columns)))


def _inside(inner: tuple, outer: tuple) -> bool:
    return (inner[0] >= outer[0] - 3 and inner[1] >= outer[1] - 3 and inner[2] <= outer[2] + 3
            and inner[3] <= outer[3] + 3)


def _holds(box: tuple, word: Word) -> bool:
    return box[0] - 1 <= word.middle <= box[2] + 1 and box[1] - 1 <= word.own - 0.3 * word.size <= box[3] + 1


def _drawn(rules: list[tuple], place: float) -> list[tuple[float, float]]:
    """From where to where the rules at this place reach together, in order."""
    pieces: list[tuple[float, float]] = []
    for a, b in sorted((a, b) for at, a, b in rules if abs(at - place) <= 3):
        if pieces and a <= pieces[-1][1]:
            pieces[-1] = pieces[-1][0], max(b, pieces[-1][1])
        else:
            pieces.append((a, b))
    return pieces


def _covers(drawn: list[tuple[float, float]], start: float, end: float) -> bool:
    length = 0.0
    for a, b in drawn[max(0, bisect_right(drawn, (start, start)) - 1):]:
        if a >= end:
            break
        length += max(0.0, min(end, b) - max(start, a))
    return length >= 0.6 * (end - start)


def _parts(rules: list[tuple], place: float, across: list[float]) -> bool:
    """Whether the rules at this place divide at least one pair of cells."""
    drawn = _drawn(rules, place)
    return any(_covers(drawn, a, b) for a, b in zip(across, across[1:]))


def _ruled(us: list[float], vs: list[float], level: list[tuple], upright: list[tuple], words: list[Word],
           hidden: dict[float, set[int]] | None = None) -> Table | None:
    vs = [vs[0], *(v for v in vs[1:-1] if _parts(level, v, us)), vs[-1]]
    us = [us[0], *(u for u in us[1:-1] if _parts(upright, u, vs)), us[-1]]
    us = sorted({*us, *(hidden or ())})
    if hidden is None:
        us = sorted({*us, *(cut for a, b in zip(us, us[1:]) for cut in _number_cuts([
            word for word in words if a <= word.middle < b]))})
    height, width = len(vs) - 1, len(us) - 1
    if not 2 <= height <= MAX_SPAN or not 2 <= width <= MAX_SPAN or not words:
        return None
    owner = [[(r, c) for c in range(width)] for r in range(height)]

    def find(cell):
        while owner[cell[0]][cell[1]] != cell:
            cell = owner[cell[0]][cell[1]]
        return cell

    walls = defaultdict(list)
    for rule in upright:
        walls[min(range(len(us)), key=lambda i: abs(us[i] - rule[0]))].append(rule)
    floors = defaultdict(list)
    for rule in level:
        floors[min(range(len(vs)), key=lambda i: abs(vs[i] - rule[0]))].append(rule)
    walls = [_drawn(walls[c], u) for c, u in enumerate(us)]
    floors = [_drawn(floors[r], v) for r, v in enumerate(vs)]
    for r in range(height):
        for c in range(width):
            for near, drawn, start, end in (
                    ((r, c + 1), walls[c + 1], vs[r], vs[r + 1]) if c + 1 < width else (None,) * 4,
                    ((r + 1, c), floors[r + 1], us[c], us[c + 1]) if r + 1 < height else (None,) * 4):
                if near is not None and not _covers(drawn, start, end):
                    a, b = sorted((find((r, c)), find(near)))
                    owner[b[0]][b[1]] = a
    areas = defaultdict(list)
    for r in range(height):
        for c in range(width):
            areas[find((r, c))].append((r, c))
    spans, owned, uneven = {}, {}, 0
    for members in areas.values():
        shapes = _rectangles(members, us, vs)
        uneven += len(shapes) > 1
        if not shapes or uneven > max(2, 0.2 * len(areas)):
            return None                                    # the grid is not what it seems
        for r, c, down, right in shapes:
            spans[r, c] = (r, c, down, right)
            owned.update(((r + i, c + j), (r, c)) for i in range(down) for j in range(right))
    content, across, leaders = defaultdict(list), 0, _leaders(words)
    for word in words:
        if id(word) in leaders:
            continue
        r = min(height - 1, max(0, bisect_right(vs, word.own - 0.3 * word.size) - 1))
        c = min(width - 1, max(0, bisect_right(us, word.middle) - 1))
        cell = owned[r, c]
        _, first, _, count = spans[cell]
        outside = max(us[first] - word.x0, word.x1 - us[first + count])
        across += outside > max(0.35 * (word.x1 - word.x0), 0.6 * word.size)
        content[cell].append(word)
    if across > max(1, 0.03 * len(words)):
        return None
    filled = {spans[cell][1] for cell in content}
    if len(filled) < 2 or len({spans[cell][0] for cell in content}) < 2 or len(content) < 3:
        return None
    depths = {cell: len(make_lines(part)) for cell, part in content.items()}
    head = [depth for (r, _), depth in depths.items() if r == 0]
    deepest = max(depths, key=depths.get)
    if depths[deepest] > 12 and (len(content) <= 4 and (len(head) < 2 or max(head) > 1)
                                 or spans[deepest][2] == height and 2 * len(content[deepest]) > sum(map(len, content.values()))):
        return None                                        # frames around running text
    used = {spans[cell][0] + k for cell in content for k in range(spans[cell][2])}
    if len(content) < 0.12 * len(spans) and len(spans) > 20 or height > 3 and len(used) < 0.5 * height:
        return None                                        # the grid of a chart
    if hidden is None and (hidden := _hidden_cuts(spans, content, us)):
        return _ruled(us, vs, level, upright, words, hidden)
    _split_hidden(spans, content, us, hidden)
    _split_spans(spans, content, vs)
    _split_columns(spans, content, us)
    rows = _split_rows(spans, content, height, us)
    if len(rows) < 2:
        return None
    return Table((us[0], vs[0], us[-1], vs[-1]), rows, us[:-1], _first_is_header(rows), words)


def _hidden_cuts(spans: dict, content: dict, us: list[float]) -> dict[float, set[int]]:
    """Column edges without a line that cells under each other show by one wide gap at the same place, with the grid rows
    that show them."""
    alike = defaultdict(dict)
    for cell, (r, c, rowspan, colspan) in spans.items():
        if content.get(cell):
            alike[c, colspan][r] = (r + rowspan, make_lines(content[cell]))
    found: dict[float, set[int]] = defaultdict(set)
    for cells in alike.values():
        run: list[int] = []
        free: list[tuple[float, float]] = []
        for r in [*sorted(cells), None]:
            lines = cells[r][1] if r is not None else []
            if run and lines and cells[run[-1]][0] == r and (shared := _free(lines, free)):
                run.append(r)
                free = shared
                continue
            if len(run) > 1:
                for cut in _cuts_shown(free, [line for k in run for line in cells[k][1]]):
                    found[next((u for u in us if abs(u - cut) <= 3), cut)].update(run)
            free = _free(lines) if lines else []
            run = [r] if free else []
    return dict(found)


def _free(lines: list[Line], gaps: list[tuple[float, float]] | None = None) -> list[tuple[float, float]]:
    """The gaps between words that these lines share, with those of the lines before; none if no gap is wide."""
    for line in lines:
        own = [(left.x1, right.x0) for left, right in zip(line.words, line.words[1:]) if right.x0 > left.x1]
        gaps = own if gaps is None else [(max(a, c), min(b, d)) for a, b in gaps for c, d in own if min(b, d) > max(a, c)]
        if not any(b - a >= line.size for a, b in gaps):
            return []
    return gaps


def _cuts_shown(gaps: list[tuple[float, float]], lines: list[Line]) -> list[float]:
    """The middles of those shared gaps that part columns and not only words."""
    size = max(line.size for line in lines)
    cuts = []
    for a, b in gaps:
        sides = [([word for word in line.words if word.x1 <= a + 0.1], [word for word in line.words if word.x0 >= b - 0.1])
                 for line in lines]
        if b - a >= size:                                       # single letters far apart are one spaced word
            if all(any(len("".join(word.text for word in side[k])) > 1 for side in sides) for k in (0, 1)):
                cuts.append((a, b))
        elif (all(len(right) == 1 and is_number(right[0].text) and not is_number(left[-1].text) for left, right in sides)
              and max(right[0].x0 for _, right in sides) - b < 0.1 * size):
            cuts.append((a, b))                                 # numbers that all begin at one place, close to the names
    return [(a + b) / 2 for a, b in cuts] if any(b - a >= size for a, b in cuts) else []


def _split_hidden(spans: dict, content: dict, us: list[float], hidden: dict[float, set[int]]) -> None:
    """Cut the cells of the rows that show a hidden column edge."""
    for cell, (r, c, rowspan, colspan) in list(spans.items()):
        inner = [k for k in range(c + 1, c + colspan) if r in hidden.get(us[k], ())]
        if not inner or cell not in content:
            continue
        words = content.pop(cell)
        del spans[cell]
        for a, b in zip([c, *inner], [*inner, c + colspan]):
            spans[r, a] = (r, a, rowspan, b - a)
            if part := [word for word in words if (a == c or word.middle >= us[a]) and (b == c + colspan or word.middle < us[b])]:
                content[r, a] = part


def _number_cuts(words: list[Word]) -> list[float]:
    """Column edges that columns of numbers show inside one column of the grid, where the author drew no line."""
    leaders = _leaders(words)
    lines = make_lines([word for word in words if id(word) not in leaders])
    if len(lines) < 4:
        return []
    size = median(line.size for line in lines)
    rows = [parts for line in lines if len(parts := segments(line, 0.6 * size)) > 1]
    pieces = [" ".join(word.text for word in part) for parts in rows for part in parts]
    if len(rows) < max(3, 0.4 * len(lines)) or sum(map(is_number, pieces)) < 0.6 * len(pieces):
        return []
    return [(a + b) / 2 for a, b in _cuts(rows, size)]


def _rectangles(members: list[tuple[int, int]], us: list[float], vs: list[float]) -> list[tuple[int, int, int, int]]:
    """An area of the grid as rectangles: row, column, rows, columns. Most are one.

    A head that reaches down beside its parts leaves an open strip above them: an L, whose text stands in one leg.
    """
    rows, columns = {r for r, _ in members}, {c for _, c in members}
    if len(members) == len(rows) * len(columns):
        return [(min(rows), min(columns), len(rows), len(columns))]
    left, shapes = set(members), []            # the tallest legs first: a head stands in the leg, not in the strip
    while left:
        if len(left) > 200 or len(shapes) == 3:
            return []
        best, most = None, (0, 0.0)
        for r, c in left:
            right = len(us)
            down = r
            while (down, c) in left:
                end = c
                while (down, end) in left and end < right:
                    end += 1
                right = end
                down += 1
                size = down - r, us[right] - us[c]
                if size > most:
                    best, most = (r, c, down - r, right - c), size
        r, c, down, right = best
        left -= {(r + i, c + j) for i in range(down) for j in range(right)}
        shapes.append(best)
    return shapes


def _split_spans(spans: dict, content: dict, vs: list[float]) -> None:
    """Cut a column of numbers at the rows that its neighbours show, if it has a number in every one of them, and
    a column of names that has as many lines in each."""
    parted, shown = {}, set()
    for cell, (r, c, rowspan, colspan) in list(spans.items()):
        if rowspan < 2 or cell not in content:
            continue
        rows: list[list[Line]] = [[] for _ in range(rowspan)]
        lines = make_lines(content[cell])
        for line in lines:
            rows[min(rowspan - 1, max(0, bisect_right(vs, line.base - 0.3 * line.size) - 1 - r))].append(line)
        if all(rows):
            parted[cell] = rows, (r, *map(len, rows))
            if _mostly_numbers(lines):
                shown.add(parted[cell][1])
    for (r, c), (rows, shape) in parted.items():
        if shape in shown and (max(shape[1:]) > 1 or _mostly_numbers([line for lines in rows for line in lines])):
            for k, lines in enumerate(rows):
                spans[r + k, c] = (r + k, c, 1, spans[r, c][3])
                content[r + k, c] = [word for line in lines for word in line.words]


def _all_numbers(line: Line) -> bool:
    return all(is_number(word.text) for word in line.words)


def _mostly_numbers(lines: list[Line]) -> bool:
    return len(lines) > 1 and sum(map(_all_numbers, lines)) >= 0.8 * len(lines)


def _edges_above(spans: dict, owned: dict, cell: tuple[int, int]) -> tuple[int, ...]:
    """The column edges inside a wide cell that the head above it shows: one grid can hold tables with other columns."""
    _, c, _, colspan = spans[cell]
    edges = set()
    for k in range(c, c + colspan):
        r, own = cell[0] - 1, set()
        while (r, k) in owned:
            r, first, _, count = spans[owned[r, k]]
            if (first, count) != (c, colspan):
                own.update((first, first + count))
            elif own:
                break                                     # the rows of another table, above the head of this one
            r -= 1
        edges |= own
    return (c, *sorted(edge for edge in edges if c < edge < c + colspan), c + colspan)


def _split_columns(spans: dict, content: dict, us: list[float]) -> None:
    """Cut cells at the column edges of other rows where the author drew no line, if the words respect those edges.

    One row of numbers shows it. Words show it in three lines that leave the same places free. A title that stands across
    the columns, between rows of numbers, stays whole.
    """
    owned = {(r + i, c + j): cell for cell, (r, c, down, right) in spans.items() for i in range(down) for j in range(right)}
    alike = defaultdict(list)
    for cell, (_, c, _, colspan) in spans.items():
        if colspan > 1 and content.get(cell):
            edges = _edges_above(spans, owned, cell)
            alike[edges if len(edges) > 2 else tuple(range(c, c + colspan + 1))].append(cell)
    for edges, cells in alike.items():
        places = [us[k] for k in edges]
        parted = {}
        for cell in cells:
            lines = make_lines(content[cell])
            own = _number_places(lines, places)
            parted[cell] = [(line, _parted(line, own)) for line in lines]
        rows = [slots for lines in parted.values() for line, slots in lines if slots and not _all_numbers(line)]
        crossed = sum(any(not slots for _, slots in lines) for lines in parted.values())
        together = (len(rows) >= 3 and crossed <= 0.25 * len(rows)
                    and sum(sum(map(bool, line)) > 1 for line in rows) >= 0.7 * len(rows))
        for cell in cells:
            whole = [line for line, slots in parted[cell] if not slots]
            figures = [slots for line, slots in parted[cell] if slots and _all_numbers(line)]
            if not (together and not whole or len(figures) >= 0.8 * len(parted[cell])
                    and max(sum(map(bool, slots)) for slots in figures) > 1
                    and not any(is_number(word.text) for line in whole for word in line.words)):
                continue
            r, _, rowspan, _ = spans.pop(cell)
            del content[cell]
            last = len(edges) - 2
            for k, (a, b) in enumerate(zip(edges, edges[1:])):
                spans[r, a] = (r, a, rowspan, b - a)
                if part := [word for line, slots in parted[cell] for word in (
                        slots[k] if slots else line.words if min(last, max(0, bisect_right(places, line.x0) - 1)) == k else ())]:
                    content[r, a] = part


def _number_places(lines: list[Line], places: list[float]) -> list[float]:
    """The column edges as the numbers show them: a line with one number for each column says which is whose, also if they
    stand beside the names above them."""
    full = [words for line in lines if _all_numbers(line)
            and len(words := [word for word in line.words if not word.script]) == len(places) - 1]
    if len(full) < 0.5 * len(lines):
        return places
    gaps = [(max(row[k].x1 for row in full), min(row[k + 1].x0 for row in full)) for k in range(len(places) - 2)]
    return [places[0], *((a + b) / 2 for a, b in gaps), places[-1]] if all(a < b for a, b in gaps) else places


def _parted(line: Line, edges: list[float]) -> list[list[Word]] | None:
    """The words of a line by column, or None if one runs across an edge."""
    if len(line.words) > 1 and all(len(word.text) == 1 and (is_hangul(word.text) or is_han_kana(word.text)) for word in line.words):
        return None                                             # one word with its letters far apart
    slots: list[list[Word]] = [[] for _ in edges[1:]]
    numbers, before, doubled = _all_numbers(line), None, 0      # long ones reach over the edge of their column
    for word in line.words:
        k = min(len(slots) - 1, max(0, bisect_right(edges, word.middle) - 1))
        if word.script and k and slots[k - 1] and slots[k - 1][-1] is before:
            k -= 1                                                  # the mark of a note stays with its number
        before = word
        outside = max(edges[k] - word.x0, word.x1 - edges[k + 1])
        if outside > (0.4 * (word.x1 - word.x0) if numbers else 0.3 * word.size):
            return None
        doubled += bool(numbers and slots[k] and not word.script)
        slots[k].append(word)
    filled = [slot for slot in slots if slot]
    if doubled > len(slots) // 8 or not numbers and any(b[0].x0 - a[-1].x1 < 0.4 * line.size for a, b in zip(filled, filled[1:])):
        return None
    return slots


def _split_rows(spans: dict, content: dict, height: int, us: list[float]) -> list[list[Slot]]:
    """The rows of the grid, and the rows inside a grid row that the author left without rules between them."""
    by_row = defaultdict(list)
    for cell, (r, c, rowspan, colspan) in sorted(spans.items(), key=lambda item: item[1][:2]):
        by_row[r].append((cell, c, rowspan, colspan))
    lines = {cell: make_lines(content[cell]) for cell, span in spans.items() if span[2] == 1 and content.get(cell)}
    bases = [_common_bases([lines[cell] for cell, *_ in by_row[r] if cell in lines]) or [None] for r in range(height)]
    rows, crossed = [], any(rowspan > 1 for _, _, rowspan, _ in spans.values())
    for r in range(height):
        apart = {} if bases[r] == [None] else {cell: _between(lines.get(cell, ()), bases[r]) for cell, *_ in by_row[r]}
        placed = {cell: [(_row_at(line, bases[r]), line) for line in lines.get(cell, ())] for cell in apart}
        whole = {cell for cell in apart if any(row is None for row, _ in placed[cell])}
        for number, base in enumerate(bases[r]):
            row = []
            for cell, c, rowspan, colspan in by_row[r]:
                width = us[c + colspan] - us[c]
                if apart.get(cell):
                    row += [Slot(line.words, width, count, colspan) for line, first, count in apart[cell] if first == number]
                    crossed = True
                    continue
                # A cell over several rows, or a name that stands between them, belongs to all of them.
                if rowspan > 1 or base is None or cell in whole:
                    if not number:
                        row.append(Slot(content.get(cell, ()), width, sum(map(len, bases[r:r + rowspan])), colspan))
                    crossed |= rowspan > 1 or base is not None
                    continue
                part = [word for at, line in placed[cell] if at == number for word in line.words]
                row.append(Slot(part, width, 1, colspan))
            rows.append(row)
    return rows if crossed else _without_empty(rows)


def _between(lines: Sequence[Line], bases: list[float]) -> list[tuple[Line, int, int]]:
    """Names that stand in the middle of the rows they belong to, with their first row and how many there are."""
    if not 1 < len(lines) < len(bases) or all(_row_at(line, bases) is not None for line in lines):
        return []
    nearest = [min(range(len(lines)), key=lambda k: abs(lines[k].base - base)) for base in bases]
    groups = [(line, nearest.index(k), nearest.count(k)) for k, line in enumerate(lines) if k in nearest]
    centred = all(abs(line.base - (bases[first] + bases[first + count - 1]) / 2) <= 0.3 * line.size for line, first, count in groups)
    return groups if centred and len(groups) == len(lines) else []


def _without_empty(rows: list[list[Slot]]) -> list[list[Slot]]:
    return [row for row in rows if any(cell.words for cell in row)]


def _common_bases(cells: list[list[Line]]) -> list[float]:
    """Baselines shared by the cells of a grid row when one of them is a column of numbers, else nothing."""
    columns = [cell for cell in cells if _mostly_numbers(cell)
               and not re.search(r"\d[-\u2013]$", cell[0].text)]       # 2025- and 26 are one span of years
    if not columns or len(cells) < 2:
        return []
    bases = sorted(line.base for line in max(columns, key=len))
    size = columns[0][0].size
    more: list[float] = []                                           # one column can lack what the others have
    for line in sorted((line for cell in columns for line in cell), key=lambda line: line.base):
        if not more or line.base - more[-1] > _LEVEL * size:
            more.append(line.base)
    if all(b - a > 0.8 * size for a, b in zip(more, more[1:])):
        bases = more
    extra = [sum(_row_at(line, bases) is None for line in cell) for cell in cells]
    return bases if sum(extra) <= 0.5 * len(bases) or 3 * sum(map(bool, extra)) <= len(cells) else []


def _row_at(line: Line, bases: list[float]) -> int | None:
    """The row that the line stands in, or None if it stands between rows."""
    after = bisect_right(bases, line.base)
    (away, row), *other = sorted((abs(line.base - bases[k]), k) for k in (after - 1, after) if 0 <= k < len(bases))
    return row if away <= _LEVEL * line.size and (not other or away <= 0.5 * other[0][0]) else None


def _first_is_header(rows: list[list[Slot]]) -> bool:
    """Whether the first row can be nothing but the head: words above columns that hold numbers."""
    first = [cell.text for cell in rows[0] if cell.text]
    if len(rows) < 2 or len(first) < 2 or any(is_number(text) for text in first[1:]):
        return False
    later = [cell.text for row in rows[1:] for cell in row[1:] if cell.text]
    return sum(map(is_number, later)) >= 0.4 * len(later) > 0


# ---------------------------------------------------------------- alignment

def banded_tables(level: list[tuple], upright: list[tuple], words: list[Word], taken: list[tuple],
                  facts: Counter) -> list[Table]:
    """Tables that have horizontal rules only: a rule above, one below, columns between them by alignment."""
    free = [rule for rule in level if rule[2] - rule[1] > 60
            and not any(box[1] - 3 <= rule[0] <= box[3] + 3 and rule[1] < box[2] and rule[2] > box[0] for box in taken)]
    bands: list[list[tuple]] = []
    for rule in sorted(free):
        for band in bands:
            if abs(band[0][1] - rule[1]) <= 5 and abs(band[0][2] - rule[2]) <= 5:
                band.append(rule)
                break
        else:
            bands.append([rule])
    tables = []
    for band in sorted(bands, key=lambda band: band[0][1] - band[0][2]):          # the widest first
        i, tries = 0, 60
        while i < len(band) - 1:
            for j in range(min(len(band) - 1, i + 80), i, -1):
                tries -= 1
                box = (band[i][1], band[i][0], band[i][2], band[j][0])
                if tries < 0 or box[3] - box[1] < 12 or _leaves_frame(upright, box):
                    continue
                inside = [word for word in words if _holds(box, word)]
                rules = band[i:j + 1]
                table = (aligned_table(make_lines(inside), ruled=[rule[0] for rule in rules])
                         or _row_per_band(rules, inside))
                if table is not None:
                    table.box = (min(box[0], table.box[0]), box[1], max(box[2], table.box[2]), box[3])
                    tables.append(table)
                    words = _others(words, inside)
                    i = j
                    break
            i += 1
    return tables


def _leaves_frame(upright: list[tuple], box: tuple) -> bool:
    """Whether a frame at the left side does not go from the top of the box to its bottom: its text is no table with the rest."""
    walls = [(a, b) for u, a, b in upright if abs(u - box[0]) <= 3 and min(b, box[3]) - max(a, box[1]) > 5]
    return bool(walls) and (min(a for a, _ in walls) > box[1] + 4 or max(b for _, b in walls) < box[3] - 4
                            or max(b - a for a, b in walls) < 0.6 * (box[3] - box[1]))


def _row_per_band(rules: list[tuple], words: list[Word]) -> Table | None:
    """A table with a rule under each row, whose names have more lines than its values: the lines of a row are not level."""
    vs = _edges([rule[0] for rule in rules], rules[0][0], rules[-1][0])
    if len(vs) < 4 or not words:
        return None
    size = median(word.size for word in words)
    left, right = min(rule[1] for rule in rules), max(rule[2] for rule in rules)
    bands: list[list[Word]] = [[] for _ in vs[1:]]
    for word in words:
        bands[min(len(bands) - 1, max(0, bisect_right(vs, word.own - 0.3 * word.size) - 1))].append(word)
    rows = [segments(Line(sorted(band, key=lambda word: word.x0), 0, size, left, right), 0.6 * size) for band in bands if band]
    several = [row for row in rows if len(row) > 1]
    cuts = _cuts(several, size) if len(several) >= 3 else []
    if not cuts:
        return None
    us = [left, *((a + b) / 2 for a, b in cuts), right]
    slots = [[[word for word in band if a <= word.middle < b] for a, b in zip(us, us[1:])] for band in bands if band]
    values = [cell for row in slots for cell in row[1:] if cell]
    if (sum(bool(row[0]) for row in slots) < 0.7 * len(slots) or len(values) < 0.6 * len(slots) * len(cuts)
            or sum(len(cell) == 1 or is_number(" ".join(word.text for word in cell)) for cell in values) < 0.6 * len(values)):
        return None                                            # the grid of a chart, or text between rules
    walls = [(cut, top, bottom) for cut in us for band, top, bottom in zip(bands, vs, vs[1:])
             if not any(word.x0 < cut < word.x1 for word in band)]
    return _ruled(us, vs, [(v, left, right) for v in vs], walls, words)


def aligned_table(lines: list[Line], *, ruled: list[float] = ()) -> Table | None:
    """A table from lines whose words stand in the same columns, or None if that is not certain."""
    if len(lines) < (2 if ruled else 3) or len(lines) > 400:
        return None
    contents = sum(CONTENTS.search(line.text) is not None for line in lines)
    if contents > 0.3 * len(lines) or any(CAPTION.match(line.text) for line in lines):
        return None
    words = [word for line in lines for word in line.words]
    if leaders := _leaders(words):
        lines = make_lines([word for word in words if id(word) not in leaders])
        if len(lines) < 2:
            return None
    size = median(line.size for line in lines)
    parts = [segments(line, 0.6 * max(size, line.size)) for line in lines]
    several = [row for row in parts if len(row) > 1]
    if len(several) < (2 if ruled else 3) or len(several) < 0.5 * len(lines):
        return None
    cuts = _cuts(several, size, [row[0][-1].x1 for row in parts if len(row) == 1])
    if not cuts:
        return None
    edges = [min(line.x0 for line in lines), *((a + b) / 2 for a, b in cuts), max(line.x1 for line in lines)]
    width = min(len(edges) - 1, MAX_SPAN)
    table: list[list[tuple[int, int, list[Word]]]] = []
    for row in parts:
        cells: list[tuple[int, int, list[Word]]] = []
        for part in row:
            x0, x1 = part[0].x0, max(word.x1 for word in part)
            first = min(width - 1, max(0, bisect_right(edges, x0 + 0.3 * size) - 1))
            last = min(width - 1, max(first, bisect_right(edges, x1 - 0.3 * size) - 1))
            if last > first and len(row) > 1 and all(is_number(word.text) for word in part):
                return None                                # a number across two columns
            if cells and cells[-1][1] >= first:
                if cells[-1][1] > cells[-1][0] or last > first:
                    return None
                cells[-1] = (first, last, cells[-1][2] + part)
            else:
                cells.append((first, last, part))
        if len(cells) == 1 and cells[0][0] == 0:
            cells = [(0, 0, cells[0][2])]                  # a line between the rows, such as a section name
        table.append(cells)
    if not _is_table(table, width, ruled) or not _lined_up(table, width, size) or _is_scale(table, width):
        return None
    rows, header = _aligned_rows(table, lines, width, edges, ruled)
    box = (edges[0], min(line.top for line in lines), edges[-1], max(line.bottom for line in lines))
    return Table(box, rows, edges[:-1], header or _first_is_header(rows), words)


def _cuts(rows: list[list[list[Word]]], size: float, alone: list[float] = ()) -> list[tuple[float, float]]:
    """The gaps between columns: strips that (nearly) no row crosses and that have words on both sides in most rows. In a
    table of two rows the name of the first column may stand on a line of its own, which ends at one of the given places."""
    events = []
    for row in rows:
        for part in row:
            events += [(part[0].x0, 1), (max(word.x1 for word in part), -1)]
    events.sort()
    allowed = len(rows) // 8
    cuts, depth, strips = [], 0, []
    for (place, step), (end, _) in zip(events, events[1:]):
        depth += step
        if depth <= allowed:
            strips.append((-depth, end - place, place, end))
        elif strips:
            if place - strips[0][2] >= 0.5 * size:          # where the fewest rows cross, and there the widest place
                cuts.append(max(strips)[2:])
            strips = []
    need = max(2, 0.4 * len(rows)) if len(rows) > 2 else len(rows)
    ends = [[(part[0].x0, max(word.x1 for word in part)) for part in row] for row in rows]
    return [cut for cut in cuts if sum(row[0][1] <= cut[0] + size and row[-1][0] >= cut[1] - size for row in ends)
            + (len(rows) == 2 and cut == cuts[0] and any(end < cut[1] for end in alone)) >= need]


def _is_table(table: list, width: int, ruled: list[float]) -> bool:
    cells = [(first, part) for row in table if len(row) > 1 for first, _, part in row]
    texts = [" ".join(word.text for word in part) for _, part in cells]
    numbers = sum(map(is_number, texts)) / len(texts)
    filled = len(cells) / (width * sum(len(row) > 1 for row in table))
    if filled < (0.35 if ruled else 0.5):
        return False
    alone = Counter(row[0][0] for row in table if len(row) == 1 and len(row[0][2]) > 1)
    if width == 2 and min(alone[0], alone[1]) > 0.15 * len(table):
        return False                                           # each side goes on by itself: two columns of text or of a form
    lengths = [len(part) for first, part in cells if first > 0] or [0]
    if ruled and len(ruled) <= 2 and sum(len(part) > 6 for _, part in cells) > 0.3 * len(cells):
        return False                                           # columns of text in one frame
    if ruled:
        return numbers >= 0.25 or median(lengths) <= 6
    if width == 2:
        right = [text for (first, _), text in zip(cells, texts) if first == 1]
        return bool(right) and sum(map(is_number, right)) >= 0.7 * len(right)
    return numbers >= 0.3 or (median(lengths) <= 3 and filled >= 0.7 and len(table) >= 4)


def _lined_up(table: list, width: int, size: float) -> bool:
    """Whether the cells of most columns share a left edge, a right edge or a middle. The gaps of justified text do not."""
    good = checked = 0
    for column in range(1, width):
        spans = [(part[0].x0, max(word.x1 for word in part)) for row in table for first, last, part in row
                 if first == last == column]
        if len(spans) < 3:
            continue
        checked += 1
        good += max(sum(abs(place - median(places)) <= 0.5 * size for place in places) for places in (
            [a for a, _ in spans], [b for _, b in spans], [(a + b) / 2 for a, b in spans])) >= 0.6 * len(spans)
    return good >= 0.6 * checked


def _is_scale(table: list, width: int) -> bool:
    """Whether the columns only count up or down in equal steps, as the axes of charts that stand side by side do."""
    columns: dict[int, list[float]] = defaultdict(list)
    for row in table:
        for first, _, part in row:
            text = " ".join(word.text for word in part).replace(",", "").replace("\u2212", "-")
            if re.fullmatch(r"-?\d+(?:\.\d+)?%?", text):
                columns[first].append(float(text.rstrip("%")))
    long = [values for values in columns.values() if len(values) >= 4]
    return len(long) >= max(1, width - 1) / 2 and all(     # charts under each other begin again
        sum(abs((b - a) - (values[1] - values[0])) < 1e-6 and a != b for a, b in zip(values, values[1:])) >= 0.8 * (len(values) - 1)
        for values in long)


def _aligned_rows(table: list, lines: list[Line], width: int, edges: list[float],
                  ruled: list[float]) -> tuple[list[list[Slot]], bool]:
    """Rows of cells. A line that only goes on with the text of the row above becomes part of that row."""
    pitches = [b.base - a.base for a, b in zip(lines, lines[1:])]
    close = min(pitches, default=0) * 1.15
    loose = max(pitches, default=0) > 1.35 * min(pitches, default=0)
    merged: list[list[list]] = []
    ends: list[float] = []
    for i, row in enumerate(table):
        apart = any(lines[i - 1].base < rule < lines[i].base for rule in ruled) if i else True
        goes_on = (i and loose and not apart and pitches[i - 1] <= close and len(row) < max(2, len(merged[-1]))
                   and not any(is_number(" ".join(word.text for word in part)) for _, _, part in row)
                   and all(any(first == cell[0] and last == cell[1] for cell in merged[-1]) for first, last, _ in row))
        if goes_on:
            for first, _, part in row:
                next(cell for cell in merged[-1] if cell[0] == first)[2].extend(part)
        else:
            merged.append([[first, last, list(part)] for first, last, part in row])
            ends.append(lines[i].base)
    rows = []
    for row in merged:
        cells, at = [], 0
        for first, last, part in row:
            cells += [Slot()] * (first - at)
            cells.append(Slot(part, edges[last + 1] - edges[first], 1, last - first + 1))
            at = last + 1
        rows.append(cells + [Slot()] * (width - at))
    inner = [rule for rule in ruled if lines[0].base < rule < lines[-1].base]
    header = 0 < len(inner) < len(rows) - 1 and ends[0] < inner[0] < ends[1]
    return rows, header
