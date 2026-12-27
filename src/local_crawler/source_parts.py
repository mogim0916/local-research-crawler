"""Number the page once. Keep source coordinates across chunk boundaries and retries."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .structured_extract import Source

PART_SIZE, MAX_PARTS = 48_000, 12
FACTS_FIRST = 12_000         # characters of the page's own data that go before its text
_EOL = "\r\n\v\f\x1c\x1d\x1e\x85\u2028\u2029"
_BREAKS = str.maketrans({c: " " for c in _EOL})
_MARK = re.compile(r"\[\s*[sS]?\d+\s*\]")
_SEPARATOR = re.compile(r" *+\|?+ *+:?-++:? *+(?:\| *+:?-++:? *+)*+\|? *+")
_TABLE_EDGE = re.compile(r"\s*</?table\b")
_ROWSPAN = re.compile(r'rowspan="?(\d{1,4})')
_FIRST_CELL = re.compile(r"[^<]*(?:<(?!t[dh]\b)[^<]*)*<t[dh]\b[^>]*>(.*?)(?:</t[dh]>|<t[dh]\b|$)", re.S)
_CELL = re.compile(r"\s*(?:<tr[^>]*>\s*)?<t[dh]\b")


def _escape(text: str) -> str:
    return _MARK.sub(lambda m: r"\u005b" + m[0][1:], text) if "[" in text else text


@dataclass(slots=True)
class Line:
    number: int
    text: str
    start: int | None
    where: str = "text"
    name: str = ""

    @property
    def mark(self) -> str:
        return str(self.number) if self.start is not None else f"S{self.number}"

    @property
    def content(self) -> str:
        return self.text if self.start is not None else f"{self.name} = {self.text}"

    def render(self) -> str:
        return f"[{self.mark}] {_escape(self.content)}"


def render(lines: list[Line], source: Source) -> str:
    context = (f"URL {_escape(source.url[:2048].translate(_BREAKS))}\n"
               f"Title {_escape(source.title[:500].translate(_BREAKS))}\n") if source.url or source.title else ""
    return context + "\n".join(line.render() for line in lines)


def _table_head(lines: list[Line], split: int) -> list[Line]:
    if split >= len(lines) or "|" not in lines[split].text:
        return []
    for i in range(split - 1, 0, -1):
        row = lines[i].text
        if "|" not in row:
            break
        if _SEPARATOR.fullmatch(row) and "|" in lines[i - 1].text:
            return lines[i - 1:i + 1]
    return []


def halves(lines: list[Line]) -> list[list[Line]]:
    """Split near the middle by character count. A repeated header must leave room for progress."""
    if len(lines) < 2:
        return []
    rest = sum(len(s.text) + 5 for s in lines) // 2
    mid = 1
    for i, line in enumerate(lines[:-1], 1):
        rest -= len(line.text) + 5
        mid = i
        if rest <= 0:
            break
    head = _table_head(lines, mid)
    return [lines[:mid], (head if len(head) < mid else []) + lines[mid:]]


def _table_rows(lines: list[Line], at: int) -> list[list[Line]]:
    """The rows of a table down to the one that holds a line. In HTML, a cell often has a line of its own."""
    top = next((i for i in range(at, max(-1, at - 3000), -1) if _TABLE_EDGE.match(lines[i].text)), None)
    if top is None or top < at and "</" in lines[top].text.lstrip()[:2]:
        top = at
        while "|" in lines[top].text and top and "|" in lines[top - 1].text and lines[top].number - lines[top - 1].number == 1:
            top -= 1
        return [[line] for line in lines[top:at + 1]] if top < at else []
    rows = [[]]
    for i in range(top, len(lines)):
        if "<tr" in lines[i].text:
            if i > at:
                break
            rows.append([])
        rows[-1].append(lines[i])
        if i >= at and ("</tr" in lines[i].text or i - at > 200):
            break
    return rows


def _without_tags(text: str) -> str:
    return re.sub(r"<[^>]*>", "", text).strip()


def _unnamed(row: list[Line]) -> bool:
    text = "\n".join(line.text for line in row)
    if match := _FIRST_CELL.match(text):
        return not _without_tags(match[1])
    return text.strip().startswith("|") and not text.strip()[1:].split("|")[0].strip()


def _cell(row: list[Line], at: int) -> list[Line]:
    """The line where a cell begins, and the next one if the text of the cell only starts there."""
    return row[at:at + (1 if _without_tags(row[at].text) else 2)]


def table_context(lines: list[Line], at: int) -> tuple[list[Line], list[Line]]:
    """The table row that a line belongs to, and what the row takes for granted: the head of the table and the cells
    above that name a group of rows. Outside of a table, the line alone."""
    rows = _table_rows(lines, at)
    if not rows:
        return [lines[at]], []
    row = rows.pop()
    head = 2 if "<" not in row[0].text else next(
        (i for i, r in enumerate(rows) if i > 1 and not any("<th" in line.text for line in r)), len(rows))
    frame = [line for r in rows[:head] for line in r][:60]
    unnamed = _unnamed(row)
    for distance, above in enumerate(reversed(rows[head:]), 1):
        for i, line in enumerate(above):
            if (span := _ROWSPAN.search(line.text)) and int(span[1]) > distance:
                frame += _cell(above, i)
        if unnamed and not _unnamed(above):
            frame += _cell(above, next((i for i, line in enumerate(above) if _CELL.match(line.text)), 0))
            unnamed = False
        if distance > 60:
            break
    return row, frame


def prepare(source: Source, warnings: list[str]) -> list[list[Line]]:
    """Prefer whole blocks. Never send a partial line or number text beyond the input budget.
    What the page says of itself comes first, for the first part of a long page may answer everything."""
    text = source.markdown
    cap = PART_SIZE * MAX_PARTS
    lines, costs, before = [], [], set()
    facts = [Line(n, fact.value[:300].translate(_BREAKS), None, fact.where, fact.name[:300].translate(_BREAKS))
             for n, fact in enumerate(source.facts[:500], 1)]
    if source.title.strip():
        facts.insert(0, Line(0, source.title[:300].translate(_BREAKS), None, "title", "Page title"))
    size = first = 0
    while first < len(facts) and (size := size + len(facts[first].render()) + 1) <= FACTS_FIRST:
        first += 1

    def add_facts(some):
        for line in some:
            before.add(len(lines))
            lines.append(line)
            costs.append(len(line.render()) + 1)

    add_facts(facts[:first])
    offset = 0
    block = True
    skipped = 0
    for n, raw in enumerate(text[:cap].splitlines(keepends=True), 1):
        start = offset
        offset += len(raw)
        value = raw.rstrip(_EOL)
        if offset == cap and len(text) > cap and value == raw:
            skipped += len(raw)
            break
        if not value.strip() or value.startswith("<!--") and value.endswith("-->"):
            block = True
            continue
        line = Line(n, value, start)
        cost = len(line.render()) + 1
        if cost > PART_SIZE:
            skipped += len(raw)
            continue
        if block or value.startswith("#") or "|" in value:
            before.add(len(lines))
        block = False
        lines.append(line)
        costs.append(cost)
        if len(lines) >= cap // 5:
            break
    skipped += len(text) - offset
    add_facts(facts[first:])
    if len(source.facts) > 500:
        warnings.append(f"구조화 자료 {len(source.facts) - 500:,}개가 한도를 넘어 제외됐습니다.")

    parts = []
    pos = 0
    while pos < len(lines) and len(parts) < MAX_PARTS:
        head = _table_head(lines, pos)
        size = sum(len(s.render()) + 1 for s in head)
        if size + costs[pos] > PART_SIZE:
            head, size = [], 0
        boundary = end = pos
        while end < len(lines) and size + costs[end] <= PART_SIZE:
            if end in before and size >= PART_SIZE // 2:
                boundary = end
            size += costs[end]
            end += 1
        if end < len(lines) and boundary > pos and end not in before:
            end = boundary
        parts.append(head + lines[pos:end])
        pos = end
    skipped += sum(len(s.content) for s in lines[pos:])
    if skipped:
        warnings.append(f"분량 한도나 긴 줄 때문에 자료 {skipped:,}자를 읽지 못했습니다.")
    return parts
