"""Keep explicitly delimited table values and their qualifying notes at source offsets."""

from dataclasses import replace
import re
from unicodedata import normalize

from ._section_scope import source_labels
from ._table_source import Caption, Cell, Row, Table

_ACADEMIC_HEADER = re.compile(r"학년도|[学學]年度?|academic[ \t]+year", re.I)

_NOTE_TITLE = re.compile(
    r" {0,3}#{1,6}[ \t]+(?:(?:제출|서류)[ \t]*)?"
    r"(?:유의[ \t]*사항|주의[ \t]*사항|예외(?:[ \t]*조건)?|참고[ \t]*사항|각주|exceptions?|notes?)"
    r"[ \t#]*\r?\n",
    re.I,
)
_NOTE = re.compile(
    r"(?P<mark>※|†|‡|\*{1,2}(?=\s))?[ \t]*(?:단[ ,，]|다만[ ,，]|예외|"
    r"(?i:except\b|unless\b|however[, ]))"
)
_DIVIDER = re.compile(r"(?m)^ *\|? *:?-{3,}:? *(?:\| *:?-{3,}:? *)+\|? *\r?$")
_NOTE_END = re.compile(r"\r?\n(?:[ \t]*\r?\n| {0,3}#)")
_CONDITION = re.compile(
    r"않|미동의|제외|필수|반드시|해야|하여야|제출|면제|예외|불가|"
    r"\b(?:not|must|except|unless|required)\b",
    re.I,
)
_MEASUREMENT_NOTE = re.compile(
    r"정정|바로잡|수정|무효|철회|미확정|잠정|아니|아닌|아님|아닙|"
    r"이상|이하|미만|초과|기준|한정|한함|대상만|포함"
)
_BASIS = re.compile(
    r"단위(?: *[:：]|는|로|입|이|$)|배율|(?:상|하)반기|[1-4] *분기|"
    r"(?<!\d)(?:1[012]|0?[1-9]) *월(?: *\d{1,2} *일| *[초중말])? *(?:부터|까지|만|[~∼–])|"
    r"집계 *기간|잠정치|추정치"
)
_GENERAL_MEASURE = re.compile(
    r"(?:(?:위|이|해당) *)?(?:표|통계|수치|자료|수량|값|집계|합계|실적|결과|금액)(?=[은는이가의를로]|\W|$)"
)
# Only remove a release date from the scope comparison. A date followed
# by 기준, 측정 or 집계 still identifies the observation being discussed.
_PUBLICATION_DATE = re.compile(
    r"(?<!\d)(?:19|20)\d{2} *년(?: *\d{1,2} *월(?: *\d{1,2} *일)?)?(?:에는?)? *"
    r"(?=(?:공표|발표|공개|게시|발간)(?:된|한|했|됐|되었|하였|일|\W|$))"
)
_UNIT_LINE = re.compile(
    r"^ {0,3}((?P<open>[(\[【]?)(?:단위|units?)[ \t]*[:：][ \t]*"
    r"[가-힣A-Za-z%‰°℃₩€$㎜㎝㎞㎡㎥㎏·/²³ -]{1,40}(?P<close>[)\]】]?))"
    r"[ \t]*\r?\n(?:[ \t]*\r?\n)? {0,3}\Z", re.I | re.M,
)
_CAPTION_TAG = re.compile(r"<caption(?=[\s/>])", re.I)
_LINK_LABEL = re.compile(r"\[([^\[\]<>*\x60\\\n]{1,180})\]\(https?://[^\s<>\"()@]{1,1024}\)", re.I)
_BRACKET_LABEL = re.compile(r"(?:\*[^*<>\[\]]{1,32}\* *)?\[[가-힣A-Za-z0-9 ]{1,24}\]")
_AXES = {"institution", "academic_year", "admission_round", "program", "version", "edition_year"}


def mentions_label(text, label):
    name = normalize("NFC", label.strip())
    return len(name) >= 2 and name in text and bool(re.search(r"(?<!\w)" + re.escape(name), text))


def table_unit_span(text, position, lower=0):
    """Only one complete unit line immediately before this table can qualify it."""
    line = _UNIT_LINE.search(text, max(lower, position - 96), position)
    if line and line["open"] + line["close"] in {"", "()", "[]", "【】"}:
        return line.span(1)


def ambiguous_table_context(text, start, end, caption, unit):
    """An unbound caption or competing unit cannot disappear from a local quotation."""
    if not caption and _CAPTION_TAG.search(text, start, end):
        return True
    edge = unit[0] if unit else start
    preceding = text[max(0, edge - 128):edge].rstrip().rpartition("\n")[2]
    return bool(re.fullmatch(r"[^<>|\r\n]{0,40}(?:단위|units?)[ \t]*[:：][^<>|\r\n]*", preceding, re.I))


def _note_start(text, position, limit):
    start = position
    while start < limit and text[start].isspace() and start - position < 32:
        start += 1
    title = _NOTE_TITLE.match(text, start, limit)
    if title:
        start = title.end()
        while start < limit and text[start].isspace() and start - title.end() < 32:
            start += 1
    return start, title


def adjacent_measurement_text(text, position, *, before=False):
    """Read one bounded plain continuation, keeping contiguous marked paragraphs intact."""
    if before:
        edge = max(0, position - 1032)
        prior = text[edge:position].rstrip()
        raw = prior.rpartition("\n")[2]
        line = raw.strip()
        if (not line or raw.startswith(("    ", "\t")) or line.startswith("#") or any(c in line for c in "<>[]|\x60")
                or edge and "\n" not in prior):
            return None
        end = edge + len(prior)
        return (end - len(line), end), True
    limit = len(text)
    start, _ = _note_start(text, position, limit)
    if start >= limit or text[start] in "#<>\x60|" or text.endswith(("    ", "\t"), 0, start):
        return None
    stop = min(limit, start + 1000)
    for boundary in _NOTE_END.finditer(text, start, stop):
        # A second marked paragraph can change the meaning of the first.
        if text[start] in "※†‡" and re.match(r"\s{1,32}[※†‡]", text[boundary.start():stop]):
            continue
        end = boundary.start()
        break
    else:
        end = stop
    raw = text[start:end].rstrip()
    if raw and not any(c in raw for c in "<>[]|\x60"):
        return (start, start + len(raw)), end < stop or stop == limit


def adjacent_note(text, position, limit, *, measurement=""):
    """Read at most one plain paragraph, optionally after an explicit note heading."""
    start, title = _note_start(text, position, limit)
    stop = min(limit, start + 1000)
    boundary = _NOTE_END.search(text, start, stop)
    if not boundary and stop < limit:
        return None
    body = text[start : boundary.start() if boundary else stop].rstrip()
    visible = normalize("NFC", body)
    quantity = measurement and (
        _BASIS.search(visible) or re.search(r"폐기|취소|오류|(?<![가-힣])오기", visible)
        or mentions_label(visible, measurement) and re.search(r"\d(?!\d| *년)", visible))
    marked = re.match(r"[※†‡]", visible) and (_MEASUREMENT_NOTE.search(visible) or quantity)
    if (not body or any(char in body for char in "<>[]|\x60")
            or not (_CONDITION.search(visible) or marked)):
        return None
    if (visible.startswith(("※", "†", "‡"))
            and (re.search(r"[※†‡]", visible[1:])
                 or re.match(r"\s{1,32}[※†‡]", text[start + len(body):min(limit, start + len(body) + 33)]))):
        # A second note can amend the first. Never quote just the first one.
        return None
    match = _NOTE.match(visible)
    if match:
        mark = match["mark"]
    elif body.startswith(("※", "†", "‡")):
        mark = body[0]
    elif title and "제출" in visible and re.search(r"미동의|않은|않으면|아닌|제외", visible):
        mark = None
    else:
        return None
    return (start, start + len(body)), mark


def compatible_note(text, span, scope, labels=()):
    """A new school, round or edition makes attachment unsafe."""
    required = list(source_labels(text[slice(*span)], _AXES))
    if not required:
        return True
    observed = {}
    for label in labels:
        if label and label.plain_span:
            for kind, value, _ in source_labels(label.text, _AXES):
                observed.setdefault(kind, set()).add(value)
    return all(
        set(scope.get(kind, observed.get(kind, ()))) == {value} for kind, value, _ in required
    )


def _unmatched_marked_note(text, table):
    """Reserve a marked trailing paragraph when cells in the table carry that mark.

    A footnote starting with ※/†/‡ can qualify a marked value even without a
    fixed keyword or when longer than adjacent_note's 1000-char limit. Never
    attach a truncated, multi-note, markup-containing, or ambiguous footnote.
    """
    limit = len(text)
    start, _ = _note_start(text, table.span[1], limit)
    if start >= limit or text[start] not in "※†‡":
        return None
    mark = text[start]
    cells = [
        cell
        for row in table.rows
        if not row.header
        for cell in row.cells
        if not cell.header and mark in cell.text
    ]
    if not cells:
        return None
    stop = min(limit, start + 1000)
    boundary = _NOTE_END.search(text, start, stop)
    end = boundary.start() if boundary else stop
    body = text[start:end].rstrip()
    if not body:
        return None
    span = (start, start + len(body))
    visible = normalize("NFC", body)
    complete = bool(boundary or stop == limit)
    if not complete:
        return None
    single_note = not (
        re.search(r"[※†‡]", visible[1:])
        or re.match(r"\s{1,32}[※†‡]", text[span[1]:min(limit, span[1] + 33)])
    )
    plain = not any(char in body for char in "<>[]|\x60")
    if single_note and plain and len(cells) == 1 and cells[0].available:
        return span, cells[0].span
    return span, table.span


def table_note(text, table, *, reserve_marked=False):
    """Ambiguous marks cannot establish which value the condition qualifies."""
    note = adjacent_note(text, table.span[1], len(text))
    if not note:
        return _unmatched_marked_note(text, table)
    span, mark = note
    cells = [
        cell
        for row in table.rows
        if not row.header
        for cell in row.cells
        if not cell.header and (not mark or mark in cell.text)
    ]
    if not mark and len(cells) > 1:
        rows = [row for row in table.rows if not row.header]
        # An unmarked condition can apply to a single complete row. It does
        # not establish applicability to an isolated cell from that row.
        if len(rows) == 1 and rows[0].available:
            return span, rows[0].span
    if mark and len(cells) > 1:
        return span, table.span
    if not cells or not mark and len(cells) > 1:
        body = normalize("NFC", text[slice(*span)])
        # Reserve this paragraph while the layout checks for a unique
        # applicable label. A table-wide span is never a cell quotation.
        if (reserve_marked and mark) or any(
            (cell.header or cell is row.cells[0])
            and cell.plain_span
            and cell.available
            and mentions_label(body, cell.text)
            for row in table.rows
            for cell in row.cells
        ):
            return span, table.span
    if len(cells) != 1 or not cells[0].available:
        return None
    return span, cells[0].span


def _pipe_note(text, start, end, limit):
    lines = text[start:end].rstrip().splitlines()
    if len(lines) < 3 or not _DIVIDER.fullmatch(lines[1]):
        return None
    note = adjacent_note(text, end, limit)
    if note is None:
        return None
    span, mark = note
    if (mark and sum(mark in line for line in lines[2:]) != 1) or (not mark and len(lines) != 3):
        return None
    return span


def _last_table_start(text, start, end):
    """Walk backward from the boundary. Intervening prose breaks adjacency."""
    cursor = end
    trailing = True
    while cursor > start:
        left = text.rfind("\n", start, cursor - 1) + 1
        left = max(left, start)
        line = text[left:cursor].strip()
        if line.startswith("|") and line.endswith("|"):
            trailing = False
        elif line or not trailing:
            break
        cursor = left
    return cursor


def bind_note_headings(text, rows, scopes):
    """Extend a pipe table across a direct child heading, only for its exact note."""
    result = []
    for row, scope in zip(rows, scopes, strict=True):
        if result and _NOTE_TITLE.match(text, row.start, row.end):
            previous = result[-1]
            if (
                len(row.heading_path) == len(previous.heading_path) + 1
                and previous.table_count
                and previous.end == row.start
            ):
                begin = _last_table_start(text, previous.start, previous.end)
                span = _pipe_note(text, begin, previous.end, row.end)
                if (
                    span
                    and not text[span[1] : row.end].strip()
                    and compatible_note(text, span, scope)
                ):
                    result[-1] = replace(
                        previous, end=row.end, index_text=previous.index_text + row.index_text
                    )
                    continue
        result.append(row)
    return result


def pipe_atoms(text, blocks, limit):
    """A short pipe table and its note remain indivisible under a length cap."""
    if not blocks or text.find("|", blocks[0][0], limit) < 0:
        return blocks
    result, covered = [], 0
    for start, end in blocks:
        if end <= covered:
            continue
        start = max(start, covered)
        if text[start:end].lstrip(" ").startswith("|") and (
            span := _pipe_note(text, start, end, limit)
        ):
            covered = span[1]
            while covered < limit and text[covered].isspace():
                covered += 1
            end = covered
        result.append((start, end))
    return result


def academic_pipe_tables(text, tokens, plan):
    """Recognize top-level plain year tables before the document can be rejected."""
    # CommonMark treats a pipe table as a paragraph. Its token map excludes
    # fenced examples, quotes, indented code and nested list items.
    offsets = [0]
    offsets.extend(mark.end() for mark in re.finditer(r"\r\n?|\n", text))
    offsets.append(len(text))
    for token in tokens:
        if token.type != "paragraph_open" or token.level or not token.map:
            continue
        first, last = token.map
        if last - first < 3 or last >= len(offsets):
            continue
        start, end = offsets[first], offsets[last]
        header = text[start:offsets[first + 1]].lstrip(" ")
        if not header.startswith("|") or not _ACADEMIC_HEADER.fullmatch(
            normalize("NFC", header[1:].partition("|")[0].strip())
        ):
            continue
        table = scoped_pipe_table(text, start, end, plan.scope_request.wanted, set(plan.core_terms), plan)
        if table and table.rows and not table.withheld:
            yield table


def pipe_caption(lines):
    """A padded title cell and divider may precede the actual header.

    Preserve the two positions separately. A second populated cell or an
    incomplete column heading is not an unambiguous captioned grid.
    """
    if len(lines) < 5:
        return None
    caption, border, heading, divider = (s.rstrip("\r\n") for s in lines[:4])
    if (not _DIVIDER.fullmatch(border) or not _DIVIDER.fullmatch(divider)
            or any(line.count("|") != border.count("|") for line in (caption, heading, divider))
            or not re.fullmatch(r" {0,3}\|[^|]+\|(?: *\|)+ *", caption)
            or any(_DIVIDER.fullmatch(s.rstrip("\r\n")) for s in lines[4:])):
        return None
    value = caption.split("|", 2)[1].strip()
    names = [name.strip() for name in heading.strip()[1:-1].split("|")]
    if (not value or not re.search(r"[가-힣A-Za-z]", normalize("NFC", value))
            or not all(names) or len({normalize("NFC", n) for n in names}) != len(names)):
        return None
    left = caption.index(value)
    return left, left + len(value)


def scoped_pipe_table(text, start, end, requested, terms, plan, *, bound=False, lookup=False):
    """Adapt explicit, plain Markdown rows to the same source layout as HTML.

    Bind only tables that carry scope labels or named fields. A simple table and
    a note underneath a single scoped heading can remain one literal span.
    """
    body = text[start:end]
    if not body.lstrip(" ").startswith("|") or not _DIVIDER.search(body):
        return None
    span = start, end
    if len(body) > 2 * 1024 * 1024 or body.count("|") > 8192:
        return Table(span, withheld=(span,))
    lines = body.splitlines(keepends=True)
    title = pipe_caption(lines)
    if (not bound and not next(source_labels(body, requested), None) and not plan._names_pipe_fields(lines, terms)
            and not (title and plan._names_pipe_fields(lines[2:], terms))):
        return None
    return _pipe_source(text, span, lines, title, lookup=lookup)


def _pipe_source(text, span, lines, title, *, lookup=False):
    """Locate actual cell spans for both document and excerpt validation."""
    start, end = span
    body = text[start:end]
    # The HTML adapter escapes range tildes. Only mask for this syntax check.
    simple = body.replace(r"\~", "  ")
    if (re.search(r"[\x60\\<>$]", simple)
            or not lookup and re.search(r"[\[\]]|https?://", simple, re.I)
            or lookup and "[" in body and re.search(r"(?m)^ {0,3}\[[^\n\]]+\]:", text)):
        return Table(span, withheld=(span,))
    if len(lines) < 3 or not _DIVIDER.fullmatch(lines[1].rstrip("\r\n")):
        return Table(span, withheld=(span,))
    width = lines[1].count("|")
    rows, cursor, caption = [], start, None
    if title:
        pos = start + title[0], start + title[1]
        if lookup and re.search(r"[\[\]]|https?://", text[slice(*pos)], re.I):
            return Table(span, withheld=(span,))
        caption = Caption(pos, pos, text[slice(*pos)])
        cursor += len(lines[0]) + len(lines[1])
        lines = lines[2:]
    for number, line in enumerate(lines):
        left = cursor
        cursor += len(line)
        if number == 1:
            continue
        raw = line.rstrip("\r\n")
        if (
            width > 129
            or raw.count("|") != width
            or not re.fullmatch(r" {0,3}\|.*\| *", raw)
            or _DIVIDER.fullmatch(raw)
        ):
            return Table(span, withheld=(span,))
        header = number == 0
        cells = []
        for match in re.finditer(r"(?<=\|)[^|]*(?=\|)", raw):
            value = match[0].strip()
            begin = left + match.start() + len(match[0]) - len(match[0].lstrip())
            cell = begin, begin + len(value)
            plain = cell
            if lookup and re.search(r"[\[\]]|https?://", value, re.I):
                # Only an exact plain label may identify a row. Never emit
                # the destination, use its tokens, or quote this row whole.
                if header:
                    return Table(span, withheld=(span,))
                if link := _LINK_LABEL.fullmatch(value):
                    plain = begin + link.start(1), begin + link.end(1)
                    value = link[1]
                elif not _BRACKET_LABEL.fullmatch(value):
                    return Table(span, withheld=(span,))
            cells.append(
                Cell(
                    span=cell,
                    plain_span=plain,
                    text=value,
                    id="",
                    header=header,
                    headers=None,
                    scope="col" if header else "",
                    rowspan=1,
                    colspan=1,
                    available=True,
                )
            )
        rows.append(Row((left, left + len(raw)), ("table", start), tuple(cells), header, True))
    return Table(span, tuple(rows), caption=caption)
