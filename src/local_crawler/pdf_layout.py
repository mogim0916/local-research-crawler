"""PDF pages as a reader sees them: columns in order, headings, lists, tables, notes; page headers and numbers taken out.

`iter_pages` measures where every glyph stands (`_pdf_objects`), builds words and lines from that (`_pdf_text`), finds
the tables (`_pdf_tables`) and here cuts the page at its column gaps and names each block. Sizes and fonts are judged
against the body text of the document, so a sample of other pages is read too. Text is never corrected.
"""

from __future__ import annotations

import math
import re
import time
from bisect import bisect_left
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterator
from contextlib import closing
from dataclasses import dataclass, field
from functools import partial
from itertools import chain
from statistics import median

import pypdfium2.raw as raw

from ._pdf_access import layer_test, mark_hidden_layers, open_reader
from ._pdf_objects import (
    LOCKED,
    Frame,
    PageObjects,
    WorkEstimate,
    area_share,
    covered,
    is_encrypted,
    is_white,
    open_document,
    outline,
    read_page,
)
from ._pdf_tables import CAPTION, CONTENTS, Table, aligned_table, banded_tables, is_number, ruled_tables, straight
from ._pdf_text import Lexicon, Line, Word, flat, is_han_kana, is_hangul, make_lines, make_words, rich, segments
from .document_base import MAX_DOCUMENT_PAGES, DocumentParseError

MAX_WINDOW = 300
NEIGHBOURS = 2            # pages before and after the window, to recognise what repeats
SAMPLE = 8                # pages spread over the document, to know its body text and heading styles
MAX_PAGE_CHARS = 400_000

_BULLET = re.compile(r"^[•●▪■◦‣⁃∙·⦁➢➤✓✔\uf000-\uf0ff]$")
_OUTLINE_MARK = re.compile(r"^(?:[□○ㅇ◇◆▶▷►☞❍❏❑▣◈◎※]|[①-⑳])$")
_LETTER_MARK = re.compile(r"^(?:[가-하][.)]|\((?:[가-하]|[0-9]{1,2}|[ivxIVX]{1,5}|[a-zA-Z])\)|(?:[ivxIVX]{1,5}|[a-zA-Z])\))$")
_DIVIDED = re.compile(r"\w[-‐\u00ad]$")
_LEADER = re.compile(r"(?:[.·…‧․⋯]{4,}\s*\S{0,8}|\s[.·…‧․⋯]+\s*\d{1,4})$")
_DASH_MARK = re.compile(r"^[-–—*+]$")
_PART_CAPTION = re.compile(r"\([a-z]\)\s+\S+\s")          # below a part of a figure
_NUMBER_MARK = re.compile(r"^\d{1,3}[.)]$")
_WIDE_MARK = re.compile(r"^(?:[（(]?[0-9０-９]{1,2}[)）]|[①-⑳※])[\u3040-\u30ff\u4e00-\u9fff]")      # no space follows it
_NUMBERED = re.compile(r"^(?:(?P<path>\d{1,2}(?:\.\d{1,2}){0,5})\.?\s+(?=[^\W\d]|[“\"'(\[])|(?P<word>(?:chapter|section|part|appendix|"
                       r"article|annex)\s+[\dA-Z]+|제\s?\d+\s?[편장절조관]|[IVX]{1,5}\.\s|[A-Z]\.\s|[Ⅰ-Ⅻ]))", re.I)
_ALONE = re.compile(r"^[-–—|·<\[(]*(\d{1,4})[-–—|·>\])]*$")
_PAGE_NUMBER = re.compile(r"^(?:page\s*|p\.\s*|[-–—|·<\[(]\s*)?(\d{1,4}|[ivxlcdm]{1,8})(?:\s*(?:/|of|-)\s*\d{1,4})?(?:\s*[-–—|·>\])])?$", re.I)
_TABLE_NOTE = re.compile(r"(?:(?:sources?|notes?|자료|출처|주)\s*[:：]|\d{1,2}\)\s*\S)", re.IGNORECASE)
_NOTE_MARK = re.compile(r"^(\d{1,3}|[*†‡§¶]{1,3})\)?$")
_ENDS = re.compile(r"[.!?。！？:;…][\"'”’)\]」』]*$")
_MATH_SIGN = re.compile(r"[=+±×÷∑∏∫√∞∂∇∈∉⊂⊆∪∩≤≥≠≈≡∀∃→⇒↔⟨⟩‖αβγδεζηθικλμνξπρστυφχψωΓΔΘΛΞΠΣΦΨΩ]|[\U0001d400-\U0001d7ff]")
_BLOCK_START = re.compile(r"^(?=#{1,6}\s|>|[-+]\s|\d{1,9}[.)]\s|={3,}|-{3,}|```|~~~|\|)")
_DOTTED = re.compile(r"[.·…‧․⋯・‥]{2,}$")
_SAME_LINK = re.compile(r"\]\(([^()\s]+)\)(\s?)\[(?=(?:[^\]\\]|\\.)*\]\(\1\))")


@dataclass(frozen=True, slots=True)
class Block:
    kind: str             # heading paragraph list table figure caption footnote code formula header footer
    page: int
    box: tuple[float, float, float, float]      # points from the top left of the page as it is shown
    markdown: str


@dataclass(frozen=True, slots=True)
class PageLayout:
    number: int
    width: float
    height: float
    blocks: tuple[Block, ...]
    markdown: str         # without headers and footers
    text_state: str       # "text", "no_text", "scan" or "broken_text"
    facts: dict


@dataclass(slots=True)
class _Part:
    """A block while it is still made of lines."""

    kind: str
    lines: list[Line]
    box: tuple
    table: Table | None = None
    level: int = 0
    items: list[tuple[int, str, list[Line]]] = field(default_factory=list)      # list: depth, mark, lines
    text: str = ""


@dataclass(slots=True)
class _Sheet:
    """One page in reading direction, before its blocks are named."""

    page: PageObjects
    frame: Frame
    view: Frame
    words: list[Word]
    others: list[tuple[Frame, list[Word]]]
    level: list[tuple]
    upright: list[tuple]
    facts: Counter
    state: str
    rows: list[Line] = field(default_factory=list)
    tables: list[Table] = field(default_factory=list)          # those with rules
    margin: dict[int, str] = field(default_factory=dict)       # id of a word -> "header" or "footer"


@dataclass(slots=True)
class _Style:
    """How this document sets its text."""

    size: float
    bold: bool
    mono: bool
    ranks: dict[tuple[float, bool], int]
    depths: dict[tuple[float, bool], int]        # the least depth of a number such as 2.1 in headings of this look
    tagged: bool


def read_pages(content: bytes, first: int, last: int, *, deadline: float, unlocked: bool = False) -> list[PageLayout]:
    return list(iter_pages(content, first, last, deadline=deadline, unlocked=unlocked))


def iter_pages(content: bytes, first: int, last: int, *, deadline: float, skip: Collection[int] = (),
               begin: Callable[[int], None] = lambda number: None, unlocked: bool = False) -> Iterator[PageLayout]:
    """The pages `first` to `last` (from 1). `deadline` is a `time.monotonic()` value.

    A page that cannot be read in time has no blocks and says so in `facts["skipped"]`. PDFium is not asked for the pages
    in `skip`; `begin` is told each page before PDFium opens it, so that the caller knows which one was fatal.
    A protected file is refused unless the caller knows from `_pdf_access` that its text may be copied (`unlocked`).
    """
    reader = hidden = None
    try:
        reader, _ = open_reader(content)
        hidden = layer_test(reader)
        content = mark_hidden_layers(content, reader, hidden) if hidden else content
    except DocumentParseError:
        raise
    except Exception as exc:                     # PDFium reads files that pypdf cannot
        if hidden:
            raise DocumentParseError("pdf_layers: the text on layers that are off cannot be told apart.", code="unsupported") from exc
    with closing(open_document(content)) as document:
        if is_encrypted(document) and not unlocked:
            raise DocumentParseError(LOCKED, code="encrypted_document")
        total = len(document)
        if not 1 <= first <= last or last - first >= MAX_WINDOW or first > min(total, MAX_DOCUMENT_PAGES):
            raise DocumentParseError("invalid_range: the pages are not in the document.", code="unsupported")
        last = min(last, total)
        started = time.monotonic()
        work = WorkEstimate(content, reader)
        sheets: dict[int, _Sheet] = {}

        def fetch(number: int, until: float) -> None:
            if number in skip:
                sheets[number] = _sheet(_blank(document, number, "damaged"))
                return
            left = until - time.monotonic()
            begin(number)
            need = work.seconds(number - 1) if left > 0 else None
            if left <= 0:
                page = _blank(document, number, "deadline")
            elif need is None or need > left:
                page = _blank(document, number, "unchecked" if need is None else
                              "too_complex" if need > 0.7 * (deadline - started) else "deadline")
            else:
                now = time.monotonic()                   # a page of very many letters takes as long to put into lines
                page = read_page(document, number - 1, deadline=now + 0.5 * (until - now))
            sheets[number] = _sheet(page)

        for number in range(first, last + 1):
            fetch(number, deadline - 0.3 * (deadline - started))
        nearby = [n for step in range(1, NEIGHBOURS + 1) for n in (first - step, last + step) if 1 <= n <= total]
        spread = [1 + (total - 1) * i // (SAMPLE - 1) for i in range(SAMPLE)]
        for number in dict.fromkeys([*nearby, *spread]):
            if number not in sheets and time.monotonic() < started + 0.5 * (deadline - started):
                fetch(number, started + 0.7 * (deadline - started))
    sheets = dict(sorted(sheets.items()))
    _mark_margins(sheets)
    lexicon = Lexicon()
    for sheet in sheets.values():
        lexicon.learn(sheet.rows)
    lexicon.close()
    style = _style(list(sheets.values()))
    before = None
    for number in range(first, last + 1):
        if time.monotonic() > deadline:
            sheets[number].page.skipped = "deadline"
        page = _Page(sheets[number], style, lexicon, before, deadline)
        if not page.sheet.page.skipped:
            page.build()
        if before:                              # its last table could get its head from this page
            yield before.layout()
        before = page
    yield before.layout()


def document_facts(content: bytes) -> dict:
    """What the file says about itself. Title, author and dates come from its properties and may be stale."""
    with closing(open_document(content)) as document:
        properties = {key: " ".join(document.get_metadata_value(key).split())[:1000]
                      for key in ("Title", "Author", "CreationDate", "ModDate")}
        size = raw.FPDFCatalog_GetLanguage(document, None, 0)
        language = ""
        if 2 < size <= 200:
            buffer = (raw.FPDF_WCHAR * (size // 2))()
            raw.FPDFCatalog_GetLanguage(document, buffer, size)
            language = bytes(buffer).decode("utf-16-le", "replace").strip("\0")
        return {"pages": len(document), "title": properties["Title"], "author": properties["Author"],
                "created_at": _date(properties["CreationDate"]), "modified_at": _date(properties["ModDate"]),
                "language": language, "outline": outline(document, deadline=time.monotonic() + 2),
                "tagged": bool(raw.FPDFCatalog_IsTagged(document)), "encrypted": is_encrypted(document)}


def _date(value: str) -> str | None:
    match = re.match(r"(?:D:)?(\d{4})(\d\d)(\d\d)(?:(\d\d)(\d\d)(\d\d)?)?(Z|[+-]\d\d)?'?(\d\d)?", value)
    if not match:
        return None
    year, month, day, hour, minute, second, zone, zone_minute = match.groups()
    if not (1 <= int(month) <= 12 and 1 <= int(day) <= 31):
        return None
    clock = f"T{hour}:{minute}:{second or '00'}" if hour else ""
    offset = "Z" if zone == "Z" else f"{zone}:{zone_minute or '00'}" if zone else ""
    return f"{year}-{month}-{day}{clock}{offset if clock else ''}"


def _blank(document, number: int, reason: str) -> PageObjects:
    size = raw.FS_SIZEF()
    known = raw.FPDF_GetPageSizeByIndexF(document, number - 1, size)
    return PageObjects(number, (0, 0, size.width, size.height) if known and size.width > 0 < size.height
                       else (0, 0, 612, 792), 0, skipped=reason)


# ---------------------------------------------------------------- one page on its own

def _sheet(page: PageObjects) -> _Sheet:
    facts = Counter()
    facts.update({key: value for key, value in page.facts.items() if isinstance(value, int)})
    shown = _visible(page, facts)
    page.glyphs = []                          # words take their place; a hundred pages of glyphs only cost memory
    angles = Counter()
    for glyph in shown:
        angles[round(glyph.run.angle) % 360] += 1
    groups: dict[int, list] = {}
    for angle, _ in angles.most_common():
        near = next((main for main in groups if abs((angle - main + 180) % 360 - 180) <= 3), None)
        if near is None:
            groups[angle] = []
    keys = {angle: next(main for main in groups if abs((angle - main + 180) % 360 - 180) <= 3) for angle in angles}
    for glyph in shown:
        groups[keys[round(glyph.run.angle) % 360]].append(glyph)
    view = Frame(90 * page.rotation, page.box)
    frames = []
    for angle, glyphs in groups.items():
        exact = median(((glyph.run.angle - angle + 180) % 360 - 180) for glyph in glyphs) + angle
        quarter = round(exact / 90) * 90
        frame = Frame(quarter if abs(exact - quarter) < 0.3 else exact, page.box)
        walls = [] if frames else [rule for rule in _straight(page, frame)[1] if rule[2] - rule[1] > 8]
        if words := make_words(glyphs, frame, facts, walls):
            frames.append((frame, words))
    frame, words = frames[0] if frames else (view, [])
    unread = sum(char == "\ufffd" or "\ue000" <= char <= "\uefff" or char < " " or "\x7f" <= char <= "\x9f"
                 for _, group in frames for word in group for char in word.text)
    total = sum(len(word.text) for _, group in frames for word in group)
    if unread:
        facts["unreadable_characters"] = unread
    pictures = area_share(page.images, page.box) if page.images else 0.0
    if pictures > 0.75 and total < 60 or (not total and pictures > 0.5):
        state = "scan"
    elif not total:
        state = "no_text"
    elif unread > 0.3 * total or page.facts.get("unmapped_share", 0) > 0.3 and _gibberish(frames):
        state = "broken_text"
    else:
        state = "text"
    if len(frames) > 1:
        facts["turned_characters"] = sum(len(word.text) for _, group in frames[1:] for word in group)
    if frames and abs(view.cos - frame.cos) + abs(view.sin - frame.sin) > 0.1:
        facts["reading_direction_turned"] = 1
    level, upright = _straight(page, frame)
    _assign_links(page, frames)
    return _Sheet(page, frame, view, words, frames[1:], level, upright, facts, state, rows=make_lines(words),
                  tables=ruled_tables(level, upright, words, facts))


def _straight(page: PageObjects, frame: Frame) -> tuple[list[tuple], list[tuple]]:
    return straight([(*frame.point(x0, y0), *frame.point(x1, y1)) for x0, y0, x1, y1 in page.lines])


def _gibberish(frames: list) -> bool:
    """Without a Unicode map the codes themselves come out: few of them are letters."""
    text = "".join(word.text for _, group in frames for word in group)
    return sum(char.isalnum() for char in text) < 0.6 * len(text)


def _visible(page: PageObjects, facts: Counter) -> list:
    """The glyphs a reader sees. Text laid invisibly over a picture is the text layer of a scan and counts as seen."""
    left, bottom, right, top = page.box
    shown, columns, pictured = [], defaultdict(list), None
    hiding: dict[tuple, list] = {}
    for glyph in page.glyphs:
        run = glyph.run
        if run.off:
            facts["hidden_characters"] += glyph.ink
            continue
        x, y = (glyph.box[0] + glyph.box[2]) / 2, (glyph.box[1] + glyph.box[3]) / 2
        if not (left - 2 <= x <= right + 2 and bottom - 2 <= y <= top + 2):
            facts["characters_outside"] += glyph.ink
            continue
        if run.plain is None:
            run.plain = run.mode != 3 and run.size >= 0.5 and not (run.color and (
                run.color[3] == 0 or is_white(run.color) or any(_grounds(run.color, page, hiding))))
        if run.plain:
            pass
        elif run.mode == 3:
            if not covered(page.images, (x, y)):
                facts["hidden_characters"] += glyph.ink
                continue
            facts["ocr_layer_characters"] += glyph.ink
        elif run.color and run.color[3] == 0 and (
                pictured := _pictured_lines(page) if pictured is None else pictured).get(_line_key(glyph), _nowhere)((x, y)):
            facts["pictured_characters"] += glyph.ink
        elif run.color and (run.color[3] == 0 or _same_as_ground(run.color, (x, y), page, hiding)):
            facts["hidden_characters"] += glyph.ink
            continue
        elif run.size < 0.5:
            facts["hidden_characters"] += glyph.ink
            continue
        columns[id(run)].append(glyph)
        shown.append(glyph)
    # Vertical writing: upright letters that follow each other down the page read like text turned by a quarter.
    for glyphs in columns.values():
        if len(glyphs) > 1:
            steps = [(b.x - a.x, a.y - b.y) for a, b in zip(glyphs, glyphs[1:])]
            size = glyphs[0].run.size
            down = sum(abs(dx) < 0.3 * size and 0.5 * size < dy < 3 * size for dx, dy in steps)
            if glyphs[0].run.angle == 0 and down > 0.7 * len(steps):
                glyphs[0].run.angle = 270.0
                facts["vertical_characters"] += len(glyphs)
    return shown


def _line_key(glyph) -> tuple:
    angle = round(glyph.run.angle) % 360
    return angle, round((glyph.x if angle % 180 == 90 else glyph.y) / max(0.25 * glyph.run.size, 0.5))


def _nowhere(_point: tuple) -> bool:
    return False


def _pictured_lines(page: PageObjects) -> dict:
    """Where transparent letters lie on a picture of themselves, by line.

    Exporters draw text as shapes or small pictures if it has a colour gradient or a font they lack, and lay the
    letters over it. A comma or a bracket is too plain to tell from any other shape: it follows the rest of its line.
    """
    lines = defaultdict(list)
    for glyph in page.glyphs:
        run = glyph.run
        if glyph.ink and not run.off and run.color and run.color[3] == 0:
            lines[_line_key(glyph)].append(glyph)
    places = {}
    for key, glyphs in lines.items():
        low, high = min(glyph.box[1] for glyph in glyphs), max(glyph.box[3] for glyph in glyphs)
        boxes = [box for box in chain(page.images, page.drawn)
                 if box[3] - box[1] <= 4 * glyphs[0].run.size and box[1] <= high and low <= box[3]]
        if boxes:
            on = sum(covered(boxes, ((glyph.box[0] + glyph.box[2]) / 2, (glyph.box[1] + glyph.box[3]) / 2)) for glyph in glyphs)
            places[key] = (lambda _point: True) if on > 0.6 * len(glyphs) else partial(covered, boxes)
    return places


def _same_as_ground(color: tuple, point: tuple, page: PageObjects, hiding: dict) -> bool:
    """Text in the colour of what lies behind it."""
    x, y = point
    ground = is_white(color)
    for (left, bottom, right, top, _), near in zip(reversed(page.fills), reversed(_grounds(color, page, hiding))):
        if left <= x <= right and bottom <= y <= top:       # what was painted last lies on top
            ground = near
            break
    return ground and not covered(page.images, point)


def _grounds(color: tuple, page: PageObjects, hiding: dict) -> list[bool]:
    """Which painted areas have this colour."""
    if color not in hiding:
        hiding[color] = [fill[4] is not None and max(abs(a - b) for a, b in zip(fill[4][:3], color[:3])) <= 5
                         for fill in page.fills]
    return hiding[color]


def _assign_links(page: PageObjects, frames: list) -> None:
    for frame, words in frames:
        for box, address in page.links:
            x0, y0, x1, y1 = frame.rect(box)
            for word in words:
                if y0 - 1 <= word.own - 0.3 * word.size <= y1 + 1 and x0 - 1 <= word.middle <= x1 + 1:
                    word.link = address


# ---------------------------------------------------------------- what repeats on the pages

def _mark_margins(sheets: dict[int, _Sheet]) -> None:
    """Find the headers, footers and page numbers: lines at one height that other pages have as well."""
    candidates: dict[int, list[tuple[Line, str, str]]] = {}
    sizes = Counter()
    for sheet in sheets.values():
        for word in sheet.words:
            sizes[round(word.size * 2) / 2] += len(word.text)
    large = 1.25 * sizes.most_common(1)[0][0] if sizes else 0.0
    for number, sheet in sheets.items():
        height, rows = sheet.frame.height, sheet.rows
        in_tables = {id(word) for table in sheet.tables for word in table.words}
        found = []
        for side, edge in (("header", rows[:5]), ("footer", rows[-5:])):
            for line in edge:
                if (line.base > 0.16 * height) if side == "header" else (line.base < 0.84 * height):
                    continue
                # The repeated head of a table belongs to the text, and so do its source and notes.
                if (not any(id(word) in in_tables for word in line.words) and not CAPTION.match(line.text)
                        and not _TABLE_NOTE.match(line.text)):
                    text = "".join(line.text.split()).lower()
                    # Large type is a title: it repeats only if its number does too.
                    found.append((line, side, re.sub(r"\d+", "0", text) if line.size < large else text))
        candidates[number] = found
    for number, found in candidates.items():
        sheet = sheets[number]
        others = [n for n in candidates if n != number and abs(n - number) <= 4]
        zones: dict[str, list[Line]] = {"header": [], "footer": []}
        for line, side, key in found:
            same = 0
            shifts = {count - number for count in _end_numbers(line)}
            for other in others:
                for o, s, k in candidates[other]:
                    if side == s and abs(line.base - o.base) <= 3 and abs(line.size - o.size) <= 1:
                        # A number that counts with the pages says more than equal words.
                        counts = any(count - other in shifts for count in _end_numbers(o))
                        # A short mark at one place is a page number, even if its font does not tell the digits.
                        placed = (len(key) == len(k) <= 7 and abs(line.x0 - o.x0) < 2
                                  and line in (sheet.rows[0], sheet.rows[-1]))
                        if key == k or line.size < large and (_alike(key, k) or placed or counts and len(key) < 80):
                            same += 1 + counts
                            break
            enough = same >= (2 if len(others) > 2 else 1)
            pagination = line.share(lambda word: word.mcid == -2) > 0.9
            if (enough and not _is_table_head(line, sheet)) or pagination or _is_page_number(line, side, sheet, number, sheets):
                zones[side].append(line)
        # What stands beyond a known header on the same page is part of it, for example a name that changes by chapter.
        for line, side, _ in found:
            marked = zones[side]
            if marked and line not in marked and line.size <= max(o.size for o in marked) + 0.5 and (
                    line.base < max(o.base for o in marked) + 1 if side == "header"
                    else line.base > min(o.base for o in marked) - 1):
                marked.append(line)
        numbers = [line for lines in zones.values() for line in lines if _PAGE_NUMBER.match(line.text)]
        for side, lines in zones.items():
            _leave_body(lines, side, sheet.rows)
        if len(set(map(id, chain(*zones.values())))) == len(sheet.rows):      # pages that say nothing else say this
            zones = {side: [line for line in lines if line in numbers] for side, lines in zones.items()}
        for side, lines in zones.items():
            for line in lines:
                for word in line.words:
                    sheet.margin[id(word)] = side


def _end_numbers(line: Line) -> list[int]:
    """The numbers that stand alone at the ends of a line, where page numbers are: not 4.2, "1.", "Annex3" or the small
    mark of a footnote."""
    ends = (_ALONE.match(word.text) for word in (line.words[0], line.words[-1]) if word.size > 0.8 * line.size)
    return [int(match[1]) for match in ends if match]


def _leave_body(lines: list[Line], side: str, rows: list[Line]) -> None:
    """Give back the lines from which the text of the page goes on without a gap: pages can begin alike, as forms do."""
    lines.sort(key=lambda line: line.base, reverse=side == "footer")
    while lines:
        last, marked = lines[-1], set(map(id, lines))
        body = [row for row in rows if id(row) not in marked and (row.base > last.base) == (side == "header")]
        near = min(body, key=lambda row: abs(row.base - last.base), default=None)
        if near is None or _look(near) != _look(last) or abs(near.base - last.base) >= 1.35 * last.size:
            break
        lines.pop()


def _alike(a: str, b: str) -> bool:
    """Equal but for the page number that stands on the other side on the back of a sheet."""
    return len(a) > 3 and a.strip("0|-") == b.strip("0|-") != ""


def _is_table_head(line: Line, sheet: _Sheet) -> bool:
    parts = segments(line, 0.8 * line.size)
    if len(parts) < 3:
        return False
    after = next((row for row in sheet.rows if row.base > line.base + 1), None)
    return (after is not None and after.base - line.base < 2.6 * line.size
            and len(segments(after, 0.8 * line.size)) >= len(parts) - 1)


def _is_page_number(line: Line, side: str, sheet: _Sheet, number: int, sheets: dict) -> bool:
    match = _PAGE_NUMBER.match(line.text)
    if not match or line is not (sheet.rows[0] if side == "header" else sheet.rows[-1]):
        return False
    if not match[1].isdigit():
        return len(match[1]) < 6 and side == "footer"
    shift = int(match[1]) - number
    for other in (number - 1, number + 1, number - 2, number + 2):
        rows = sheets[other].rows if other in sheets else []
        for row in (rows[:1] + rows[-1:]):
            near = _PAGE_NUMBER.match(row.text)
            if near and near[1].isdigit() and int(near[1]) - other == shift:
                return True
    return side == "footer" and (len(sheets) < 3 or shift == 0)


def _style(sheets: list[_Sheet]) -> _Style:
    sizes, others, bolds, mono, tagged = Counter(), Counter(), Counter(), Counter(), False
    for sheet in sheets:
        for line in sheet.rows:                          # running text decides, not the figures of long tables
            words = [word for word in line.words if id(word) not in sheet.margin and not word.script]
            prose = len(words) > 4 and line.share(lambda word: any(map(str.isalpha, word.text))) > 0.7
            for word in words:
                (sizes if prose else others)[round(word.size * 2) / 2] += len(word.text)
        tagged = tagged or any(re.match(r"H[1-6]?$", tag.role) for tag in sheet.page.tags.values())
    if sizes.total() < 0.05 * others.total():
        sizes += others
    size = sizes.most_common(1)[0][0] if sizes else 10.0
    for sheet in sheets:
        for word in sheet.words:
            if abs(word.size - size) <= 0.5:
                bolds[word.font.bold] += len(word.text)
                mono[word.font.mono] += len(word.text)
    style = _Style(size, bolds[True] > bolds[False], mono[True] > mono[False], {}, {}, tagged)
    seen = Counter()
    for sheet in sheets:
        rows = [line for line in sheet.rows if id(line.words[0]) not in sheet.margin]
        for line in rows:
            if _heading_style(line, style) and len(line.text) < 120 and any(char.isalpha() for char in line.text):
                look, numbered = _look(line), _NUMBERED.match(line.text)
                seen[look] += 1
                if numbered and numbered["path"]:
                    style.depths[look] = min(style.depths.get(look, 9), numbered["path"].count("."))
    style.ranks = {look: rank for rank, look in enumerate(sorted(seen, reverse=True), 1)}
    return style


def _look(line: Line) -> tuple[float, bool]:
    return round(line.size), line.share(lambda word: word.font.bold) > 0.7


def _heading_style(line: Line, style: _Style) -> bool:
    size, bold = _look(line)
    return line.size >= 1.14 * style.size or (bold and not style.bold and line.size >= 0.95 * style.size)


# ---------------------------------------------------------------- the blocks of a page

class _Page:
    def __init__(self, sheet: _Sheet, style: _Style, lexicon: Lexicon, before: _Page | None,
                 deadline: float):
        self.sheet, self.style, self.lexicon, self.before, self.deadline = sheet, style, lexicon, before, deadline
        self.facts = sheet.facts
        # Boxes to fill in stand anywhere on a form: only what rules enclose is surely a table there.
        self.form = sheet.page.facts.get("form_fields", 0) >= 20
        self.columns = 1
        self.parts: list[_Part] = []
        self.margins: list[_Part] = []
        self.notes: frozenset = frozenset()

    def layout(self) -> PageLayout:
        sheet = self.sheet
        page = sheet.page
        blocks, markdown, size = [], [], 0
        for part in self.parts:
            text = self._markdown(part)
            size += len(text)
            if size > MAX_PAGE_CHARS:
                self.facts["blocks_left_out"] += 1
                continue
            blocks.append(self._block(part, text, sheet.frame))
            if text:
                markdown.append(text)
        for frame, words in sheet.others:                       # what stands sideways: axis names, stamps
            if not page.skipped:
                lines = make_lines(words)
                text = "\n".join(rich(line.words) for line in lines)[:MAX_PAGE_CHARS]
                box = (min(line.x0 for line in lines), lines[0].top, max(line.x1 for line in lines), lines[-1].bottom)
                blocks.append(self._block(_Part("paragraph", lines, box), text, frame))
                markdown.append(text)
        for part in self.margins:
            blocks.append(self._block(part, " ".join(rich(line.words) for line in part.lines), sheet.frame))
        kinds = Counter(block.kind for block in blocks)
        facts = {"columns": self.columns, "tables": kinds["table"], "figures": kinds["figure"], "formulas": kinds["formula"],
                 "links": len({link for _, link in page.links}), **self.facts}
        if page.skipped:
            facts["skipped"] = page.skipped
        view = sheet.view
        return PageLayout(page.number, round(view.width, 2), round(view.height, 2), tuple(blocks), "\n\n".join(markdown),
                          sheet.state, facts)

    def _block(self, part: _Part, text: str, frame: Frame) -> Block:
        box = part.box if frame is self.sheet.view else self.sheet.view.rect(frame.back(part.box))
        return Block(part.kind, self.sheet.page.number, tuple(round(value, 1) for value in box), text)

    def build(self) -> None:
        sheet = self.sheet
        margin = defaultdict(list)
        words = []
        for word in sheet.words:
            side = sheet.margin.get(id(word))
            (margin[side] if side else words).append(word)
        for side, group in margin.items():
            lines = make_lines(group)
            self.margins.append(_Part(side, lines, _box(lines)))
        if not words:
            self._figures([], [])
        tables = list(sheet.tables)
        if not self.form:
            tables += banded_tables(sheet.level, sheet.upright, words, [table.box for table in tables], self.facts)
        taken = {id(word) for table in tables for word in table.words}
        words = [word for word in words if id(word) not in taken]
        atoms = [_Part("table", [], table.box, table) for table in tables]
        figures, inside = self._figures(words, tables)
        words = [word for word in words if id(word) not in inside]
        atoms += figures
        self.parts = self._order(words, atoms, 0)
        self._use_tags()
        self._name_notes()
        self._join_columns()
        self._continue_page()
        if self.sheet.facts.get("vertical_characters"):
            self.facts["vertical_writing"] = 1

    def _late(self) -> bool:
        """Past the deadline the rest of the page is given line by line, without looking for columns and tables."""
        if time.monotonic() < self.deadline:
            return False
        self.facts["layout_cut_short"] = 1
        return True

    # -- figures

    def _figures(self, words: list[Word], tables: list[Table]) -> tuple[list[_Part], set[int]]:
        """Pictures and drawings with the words that stand in them, such as the names of axes."""
        sheet, step = self.sheet, 12.0
        frame = sheet.frame
        whole = frame.width * frame.height
        boxes = [frame.rect(box) for box in sheet.page.images]
        boxes = [box for box in boxes if box[2] - box[0] >= 24 and box[3] - box[1] >= 24]
        shapes = [frame.rect(box) for box in sheet.page.curves[:20_000]]
        cells: dict[tuple[int, int], int] = {}
        kept: list[tuple] = []
        drawn = len(boxes) + len(shapes)
        words = sorted(words, key=lambda word: word.base)
        bases = [word.base for word in words]
        for fill in sheet.page.fills[:5000]:
            if fill[4] is None or not is_white(fill[4]):
                shapes.append(frame.rect(fill[:4]))
        for i, box in enumerate([*boxes, *shapes]):
            size = (box[2] - box[0]) * (box[3] - box[1])
            if size > 0.6 * whole or any(_overlap(box, table.box) > 0.5 * max(size, 1) for table in tables):
                continue
            if i >= drawn and size > 400 and _holds_text(box, words, bases):
                continue                                            # the ground of a text, not a drawing
            kept.append(box)
        for box in kept:
            for c in range(int(box[0] // step), min(int(box[2] // step), 400) + 1):
                for r in range(int(box[1] // step), min(int(box[3] // step), 400) + 1):
                    cells[(c, r)] = 0
        groups = 0
        for cell in list(cells):
            if cells[cell]:
                continue
            groups += 1
            stack = [cell]
            cells[cell] = groups
            while stack:
                c, r = stack.pop()
                for near in ((c + 1, r), (c - 1, r), (c, r + 1), (c, r - 1), (c + 1, r + 1), (c - 1, r - 1)):
                    if cells.get(near) == 0:
                        cells[near] = groups
                        stack.append(near)
        found: dict[int, list] = {}
        for box in kept:
            group = found.setdefault(cells[(int(box[0] // step), int(box[1] // step))], [box, 0, False]) \
                if (int(box[0] // step), int(box[1] // step)) in cells else None
            if group:
                group[0] = _union(group[0], box)
                group[1] += 1
                group[2] = group[2] or box in boxes
        figures, inside = [], set()
        rows = [segments(line, self.style.size) for line in make_lines(words)] if found else []
        pieces = [part for row in rows for part in row]
        for box, count, picture in found.values():
            width, height = box[2] - box[0], box[3] - box[1]
            if (not picture and count < 4) or min(width, height) < 24 or width * height > 0.7 * whole:
                continue
            rim = 1.6 * self.style.size
            reach = (box[0] - rim, box[1] - rim, box[2] + rim, box[3] + rim)
            table = _table_beside(rows, reach)
            box = box[0], box[1], max(box[0] + 24, min(box[2], table - 2 * self.style.size)), box[3]
            own = []                                                # a line that only begins near the picture is not its text
            for part in pieces:
                near = [word for word in part if id(word) not in inside and word.x0 < table and _within(word, reach)]
                if len(near) == len(part) or 2 * len(near) >= len(part) and all(_within(word, box) for word in near):
                    own += near
            lines = [line for line in make_lines(own) if not CAPTION.match(line.text) and not self._beside_figure(line, box)]
            if len(lines) == 1 and lines[0].size >= 1.5 * self.style.size and len(lines[0].text) > 3:
                lines = []                                          # a title on a banner
            own = [word for line in lines for word in line.words]
            # A drawing round much of the text of a page is its ground, as on slides.
            if lines and (median(len(line.words) for line in lines) > 7 or len(own) > 400 or len(own) > max(20, 0.4 * len(words))):
                if not picture:
                    continue
                own, lines = [], []                                 # text over a picture is text
            inside.update(id(word) for word in own)
            figures.append(_Part("figure", lines, _union(box, _box(lines)) if lines else box))
        return figures, inside

    def _beside_figure(self, line: Line, box: tuple) -> bool:
        """Running text just above or below a picture, where the names of axes may stand as well."""
        middle = line.base - 0.3 * line.size
        return (not box[1] <= middle <= box[3] and len(line.words) > 3 and line.size >= 0.9 * self.style.size
                and line.share(lambda word: any(map(str.isalpha, word.text))) > 0.6)

    # -- reading order

    def _order(self, words: list[Word], atoms: list[_Part], depth: int) -> list[_Part]:
        """Cut the region at its widest-reaching column gap; what stands above and below it is read before and after."""
        if not words and not atoms:
            return []
        lines = make_lines(words)
        if self._late():
            return self._text_blocks(lines) + atoms
        gap = self._gutter(lines, atoms) if depth < 14 and len(lines) + len(atoms) > 3 else None
        if gap is None:
            return self._column(lines, atoms)
        x, top, bottom = gap
        top = _below_last_line(lines, x, top)
        regions = {name: ([], []) for name in ("above", "left", "right", "below")}
        for items, slot, middle, center in ((words, 0, lambda w: w.middle, lambda w: w.base - 0.3 * w.size),
                                            (atoms, 1, lambda a: (a.box[0] + a.box[2]) / 2, lambda a: (a.box[1] + a.box[3]) / 2)):
            for item in items:
                y = center(item)
                name = "above" if y < top else "below" if y > bottom else "left" if middle(item) < x else "right"
                regions[name][slot].append(item)
        if not any(regions["left"]) or not any(regions["right"]):
            return self._column(lines, atoms)
        left, right = (self._order(*regions[name], depth + 1) for name in ("left", "right"))
        sides = [(_width(part), len(part)) for part in (regions["left"][0], regions["right"][0])]
        if not atoms and min(sides)[0] < 0.42 * max(sides)[0] and min(sides)[1] < 0.35 * max(sides)[1]:
            middle = _beside(right, left) if sides[0] < sides[1] else _beside(left, right)
            self.facts["side_notes"] += 1
        else:
            middle = left + right
            self.columns = max(self.columns, self._count_columns(left, right))
        return [*self._order(*regions["above"], depth + 1), *middle, *self._order(*regions["below"], depth + 1)]

    def _count_columns(self, left: list[_Part], right: list[_Part]) -> int:
        """Columns of text side by side, counted at the height where the right ones begin."""
        edges: list[float] = []
        for part in sorted(left + right, key=lambda part: part.box[0]):
            if part.kind in ("paragraph", "list", "footnote") and (
                    not edges or part.box[0] - edges[-1] > 0.15 * self.sheet.frame.width):
                edges.append(part.box[0])
        return min(max(len(edges), 2), 6)

    def _gutter(self, lines: list[Line], atoms: list[_Part]) -> tuple[float, float, float] | None:
        """The free vertical strip between two columns that reaches furthest: its middle, top and bottom."""
        size = median(line.size for line in lines) if lines else self.style.size
        least = max(6.0, 0.75 * size)
        rows = []
        for line in lines:
            pieces = [(part[0].x0, max(word.x1 for word in part)) for part in segments(line, least)]
            rows.append((line.top, line.bottom, pieces, True))
        for atom in atoms:
            rows.append((atom.box[1], atom.box[3], [(atom.box[0], atom.box[2])], True))
        left, right = min(row[2][0][0] for row in rows), max(row[2][-1][1] for row in rows)
        top, bottom = min(row[0] for row in rows), max(row[1] for row in rows)
        for v, u0, u1 in self.sheet.level:
            if top < v < bottom and u1 - u0 > 40:
                rows.append((v, v, [(u0, u1)], False))
        rows.sort(key=lambda row: row[0])
        tall = [row for row in rows if row[1] - row[0] > 3 * size]
        active: list[list] = []                  # low, high, first row
        done: list[tuple] = []
        for i, (y0, y1, taken, _) in enumerate(rows):
            taken = sorted([*taken, *(piece for row in tall if row[0] < y1 and row[1] > y0 for piece in row[2])])
            free, at = [], left - 1
            for a, b in taken:
                if a - at >= least:
                    free.append((at, a))
                at = max(at, b)
            if right + 1 - at >= least:
                free.append((at, right + 1))
            alive: dict[tuple, int] = {}
            for low, high, start in active:
                survived = False
                for a, b in free:
                    a, b = max(a, low), min(b, high)
                    if b - a >= least:
                        alive[(a, b)] = min(start, alive.get((a, b), start))
                        survived = True
                if not survived:
                    done.append((low, high, start, i - 1))
            for a, b in free:
                alive.setdefault((a, b), i)
            active = sorted(([a, b, start] for (a, b), start in alive.items()),
                            key=lambda item: (item[2], item[0] - item[1]))[:48]
        done += [(low, high, start, len(rows) - 1) for low, high, start in active]
        best, score = None, 0.0
        for low, high, start, end in done:
            if low <= left or high >= right:
                continue
            inside = [row for row in rows[start:end + 1] if row[3]]
            on_left = [row for row in inside if row[2][0][0] < low]
            on_right = [row for row in inside if row[2][-1][1] > high]
            weights = _tallness(on_left, size), _tallness(on_right, size)
            enough = 2 if high - low > 2.5 * size and max(weights) >= 8 else 3        # two lines can be a note at the side
            if min(weights) < enough or (value := _tallness(inside, size) + min(high - low, 40) / 100) <= score:
                continue
            if self._reads_across(lines, inside, low, high):
                continue
            best, score = ((low + high) / 2, inside[0][0] - 0.01, inside[-1][1] + 0.01), value
        return best

    def _reads_across(self, lines: list[Line], rows: list, low: float, high: float) -> bool:
        """Whether both sides of the strip belong to the same lines: a table, a form, a contents list."""
        first, last = rows[0][0], rows[-1][1]
        left, right, both = [], [], []
        for line in lines:
            if not first <= line.top <= last:
                continue
            a = [word for word in line.words if word.middle < low]
            b = [word for word in line.words if word.middle > high]
            if a and b:
                both.append(segments(line, line.size))
            if a:
                left.append(a)
            if b:
                right.append(b)
        if not left or not right or len(both) < 0.55 * min(len(left), len(right)):
            return False
        led = sum(_DOTTED.match(part[0].text) is not None for part in right) + sum(
            _DOTTED.match(part[-1].text) is not None for part in left)
        if led >= 0.5 * min(len(left), len(right)):         # dots lead from one side to the other
            return True
        for side in (left, right):
            numbers = sum(all(is_number(word.text) or word.script for word in part) for part in side)
            if numbers >= 0.5 * len(side):
                return True
        if min(len(left), len(right)) < 0.5 * max(len(left), len(right)):
            return False
        # Three columns of which one holds codes and at most one is wide enough for text.
        codes = sum(any(not any(map(str.isalpha, word.text)) for part in row if len(part) == 1 and len(part[0].text) > 4
                        for word in part) for row in both)
        if median(map(len, both)) >= 3 and codes >= 0.5 * len(both):
            return median(sorted(map(_width, row))[-2] if len(row) > 1 else 0 for row in both) < 9 * self.style.size
        letters = min(median(sum(len(word.text) for word in part) for part in side) for side in (left, right))
        return letters < 14

    def _column(self, lines: list[Line], atoms: list[_Part]) -> list[_Part]:
        """The blocks of one column, from the top."""
        parts: list[_Part] = []
        waiting = sorted(atoms, key=lambda atom: atom.box[1])
        run: list[Line] = []
        for line in lines:
            while waiting and (waiting[0].box[1] + waiting[0].box[3]) / 2 < line.base - 0.3 * line.size:
                parts += self._run(run)
                run = []
                parts.append(waiting.pop(0))
            run.append(line)
        return parts + self._run(run) + waiting

    def _run(self, lines: list[Line]) -> list[_Part]:
        """Lines without a rule or picture between them: tables by alignment, then text."""
        parts: list[_Part] = []
        text: list[Line] = []
        i = 0
        while i < len(lines):
            end = self._table_end(lines, i)
            table = None
            for skip in range(3) if end - i >= 3 and not self._late() else ():
                if end - i - skip >= 3 and not self.form and (
                        table := aligned_table(lines[i + skip:end])) is not None:
                    text += lines[i:i + skip]
                    break
            if table is None:
                text += lines[i:max(end, i + 1)]
                i = max(end, i + 1)
                continue
            parts += self._text_blocks(text)
            text = []
            parts.append(_Part("table", [], table.box, table))
            self.facts["tables_by_alignment"] += 1
            i = end
        return parts + self._text_blocks(text)

    @staticmethod
    def _table_end(lines: list[Line], start: int) -> int:
        end = i = start
        third = math.inf                                    # where the third column of the last row begins
        while i < len(lines) and (i == start or lines[i].base - lines[i - 1].base < 3 * lines[i].size):
            row = segments(lines[i], 0.9 * lines[i].size)
            if CAPTION.match(lines[i].text) or _PART_CAPTION.match(lines[i].text) and row[0][-1].x1 > third:
                break
            if len(row) > 1:
                end = i + 1
                third = row[2][0].x0 if len(row) > 2 else math.inf
            elif i + 1 - end > 1 or i == start:
                break
            i += 1
        return end

    # -- lines to blocks

    def _text_blocks(self, lines: list[Line]) -> list[_Part]:
        if not lines:
            return []
        parts: list[_Part] = []
        usual = _usual_pitch(lines)
        rights = _right_edges(lines)
        for line, right in zip(lines, rights):
            line.facts.update(kind=self._line_kind(line, lines[0].x0, right), mark=self._mark(line))
        for i, line in enumerate(lines):
            part = parts[-1] if parts else None
            if part is not None and self._goes_on(part, line, usual, rights[i - 1]):
                part.lines.append(line)
                continue
            parts.append(_Part(line.facts["kind"], [line], ()))
        for part in parts:
            part.box = _box(part.lines)
        for i, part in enumerate(parts):
            if part.kind in ("paragraph", "list"):
                self._name(part, parts[i + 1] if i + 1 < len(parts) else None)
        return _lists(parts)

    def _line_kind(self, line: Line, left: float, right: float) -> str:
        if not self.style.mono and line.share(lambda word: word.font.mono) > 0.8 and len(line.text) > 1:
            return "code"
        prose = sum(len(word.text) > 3 and word.text.isalpha() and not word.font.math for word in line.words)
        signs = line.share(lambda word: word.font.math or _MATH_SIGN.search(word.text) is not None)
        if signs > 0.35 and prose <= 1 and any(char.isalpha() or char in "=<>≤≥∑∫" for char in line.text) and (
                line.x0 > left + line.size or line.x1 < right - 3 * line.size):
            return "formula"
        return "paragraph"

    def _mark(self, line: Line) -> str:
        """The list mark a line begins with: "bullet", "outline", "letter", "dash" or "number"."""
        if len(line.words) < 2:
            return ""
        first = line.words[0]
        if _BULLET.match(first.text) or (len(first.text) == 1 and first.font.dingbat):
            return "bullet"
        for pattern, name in ((_OUTLINE_MARK, "outline"), (_LETTER_MARK, "letter"), (_DASH_MARK, "dash"),
                              (_NUMBER_MARK, "number")):
            if pattern.match(first.text):
                return name
        return ""

    def _goes_on(self, part: _Part, line: Line, usual: float, right: float) -> bool:
        """Whether the line belongs to the block above it."""
        last = part.lines[-1]
        pitch = line.base - last.base
        kind = line.facts["kind"]
        if part.kind == "formula" or kind == "formula":
            return part.kind == kind and pitch < 2.2 * line.size
        if part.kind == "code" or kind == "code":
            return part.kind == kind and pitch < 2.5 * line.size
        if pitch < 0.75 * min(line.size, last.size):                 # a part of a broken line, as in a fraction
            return True
        title = _look(line) == _look(last) and _heading_style(line, self.style)
        if pitch > max(1.3 * usual, usual + 2) and pitch > (1.6 if title else 1.35) * line.size or pitch > 3 * line.size:
            return False
        if abs(line.size - last.size) > max(0.6, 0.08 * last.size) or (_look(line)[1] != _look(last)[1] and (
                len(line.words) > 1 and len(last.words) > 1) and last.words[-1].font.bold != line.words[0].font.bold):
            return False
        if len(segments(line, 1.8 * line.size)) > 1 and len(segments(last, 1.8 * last.size)) > 1:
            return False                                             # rows with wide gaps are no running text
        mark, first = line.facts["mark"], part.lines[0]
        room = right - last.x1 - line.words[0].x1 + line.words[0].x0
        if _WIDE_MARK.match(line.words[0].text) and _WIDE_MARK.match(first.words[0].text):
            return False
        open_end = last.text[-1] in ",，、" or line.text[0].islower() or _DIVIDED.search(plain_raw(last))
        ended = (room > 1.2 * line.size and not open_end) or _LEADER.search(last.text) is not None
        if (mark and CONTENTS.search(line.text)) or (self.form and re.match(r"\d{1,2}[a-z]?$", line.words[0].text)):
            return False
        if mark == "dash" and (first.facts["mark"] or abs(line.x0 - last.x0) > 0.3 * line.size):
            return False
        if mark in ("bullet", "outline") or (mark and (ended or first.facts["mark"] == mark and abs(first.x0 - line.x0) < 3
                                                       or _ENDS.search(last.text))):
            return False
        if _heading_style(line, self.style) and len(part.lines) < 4:
            return not _NUMBERED.match(line.text)
        if _NUMBERED.match(line.text) and _NUMBERED.match(last.text) and len(last.text) < 60:
            return False
        if first.facts["mark"]:
            return line.x0 > first.x0 + 0.3 * line.size or (not ended and line.x0 > first.x0 - 0.3 * line.size)
        centred = abs((line.x0 + line.x1) - (last.x0 + last.x1)) < line.size and abs(line.x0 - last.x0) > line.size
        if ended and not centred:
            return False
        indent = line.x0 - last.x0
        return not (0.8 * line.size < indent < 6 * line.size and not centred
                    and (len(part.lines) > 1 or _ENDS.search(last.text)))

    def _name(self, part: _Part, after: _Part | None) -> None:
        """Heading, caption, list item or paragraph."""
        first, text = part.lines[0], " ".join(line.text for line in part.lines)
        if CAPTION.match(text) and len(text) < 1500 and not re.match(r"^\S+\s*\S+\s+(?:[a-z]+\s|(?:은|는|에)\b)", text):
            part.kind = "caption"
            return
        level = self._tag_level(part)
        if level or self._is_heading(part, text, after):
            part.kind, part.level = "heading", level or self._level(first, text)
        elif first.facts["mark"]:
            part.kind = "list"

    def _tag_level(self, part: _Part) -> int:
        if not self.style.tagged:
            return 0
        tags = self.sheet.page.tags
        roles = Counter(tags[word.mcid].role for line in part.lines for word in line.words if word.mcid in tags)
        if not roles:
            return 0
        role = roles.most_common(1)[0][0]
        if role == "Title":
            return 1
        return int(role[1:] or 1) if re.match(r"H[1-6]?$", role) else 0

    def _is_heading(self, part: _Part, text: str, after: _Part | None) -> bool:
        first = part.lines[0]
        letters = sum(char.isalpha() for char in text)
        if len(part.lines) > 4 or len(text) > 220 or letters < 2 or letters < 0.4 * len(text.replace(" ", "")):
            return False
        if CONTENTS.search(text):
            return False
        below = after.lines[0] if after is not None and after.lines else None
        if below and CONTENTS.search(below.text) and _look(below) == _look(first):
            return False                                   # an entry of two lines in a table of contents
        numbered = _NUMBERED.match(text)
        if first.facts["mark"] and first.facts["mark"] != "number" and not first.words[0].text[0].isalnum():
            return False
        if after is not None and len(after.lines) > 2 and len(text) > 40 and _look(after.lines[-1]) == _look(first):
            return False                                   # the same look goes on as running text
        if first.size >= 1.14 * self.style.size:
            return not (_ENDS.search(text) and len(text) > 80 and not numbered)
        if not _heading_style(first, self.style) or len(part.lines) > 2 or len(text) > 130:
            return False
        if all(line.share(lambda word: word.font.bold) > 0.7 for line in part.lines):
            return bool(numbered) or (not text.rstrip().endswith((".", ",", ";"))
                                      and not (below and _look(below)[1] and below.size >= first.size - 0.5
                                               and len(after.lines) > 2))
        return False

    def _level(self, line: Line, text: str) -> int:
        rank = self.style.ranks.get(_look(line)) or 1 + sum(look > _look(line) for look in self.style.ranks)
        numbered = _NUMBERED.match(text)
        if numbered and numbered["path"]:
            depth = numbered["path"].count(".")
            rank += depth - min(depth, self.style.depths.get(_look(line), 0))
        return min(6, max(1, rank))

    # -- the page as a whole

    def _use_tags(self) -> None:
        """Take the order of the structure tree where it covers the page and agrees with the columns."""
        tags = self.sheet.page.tags
        if len(tags) < 3 or len(self.parts) < 3:
            return
        orders = []
        for part in self.parts:
            words = part.table.words if part.table else [word for line in _all_lines(part) for word in line.words]
            found = [tags[word.mcid].order for word in words if word.mcid in tags]
            if len(found) < 0.9 * len(words) or not found:
                return
            orders.append(median(found))
        ranked = [part for _, part in sorted(zip(orders, self.parts), key=lambda item: item[0])]
        pairs = [(a, b) for a, b in zip(ranked, ranked[1:]) if a.box[0] < b.box[2] and b.box[0] < a.box[2]]
        if ranked != self.parts and pairs and all(a.box[1] <= b.box[1] + 2 for a, b in pairs):
            self.parts = ranked
            self.facts["order_from_tags"] = 1

    def _name_notes(self) -> None:
        """Small text at the foot that begins with a mark is a footnote, and its mark above is the reference to it."""
        labels = set()
        raised = {re.sub(r"\)$", "", word.text) for word in self.sheet.words if word.script == "sup"}
        for part in self.parts:
            if part.kind not in ("paragraph", "list") or part.box[1] < 0.35 * self.sheet.frame.height:
                continue
            notes = []
            for line in _all_lines(part):
                first = line.words[0]
                match = _NOTE_MARK.match(first.text)
                if match and len(line.words) > 1 and line.size < 0.95 * self.style.size and (
                        first.script == "sup" or match[1] in raised):
                    notes.append(match[1])
            if notes and _NOTE_MARK.match(_all_lines(part)[0].words[0].text):
                part.kind, part.lines = "footnote", _all_lines(part)
                labels.update(note for note in notes if note.isdigit())
        for word in self.sheet.words:
            if word.script == "sup" and re.sub(r"\)$", "", word.text) in labels:
                word.text = re.sub(r"\)$", "", word.text)
        self.notes = frozenset(labels)

    def _join_columns(self) -> None:
        """A paragraph that goes on at the top of the next column, past notes and figures at the foot, is one."""
        parts = self.parts
        i = 1
        while i < len(parts):
            part = parts[i]
            back = i - 1
            while back > 0 and i - back < 6 and parts[back].kind in ("footnote", "figure", "caption", "table"):
                back -= 1
            earlier = parts[back]
            if (part.kind == "paragraph" and earlier.kind in ("paragraph", "list") and part.box[1] < earlier.box[3]
                    and part.box[0] > earlier.box[2] - 5 and self._unfinished(earlier, part)):
                if earlier.kind == "list":
                    earlier.items[-1][2].extend(part.lines)
                else:
                    earlier.lines = earlier.lines + part.lines
                del parts[i]
                continue
            i += 1

    def _unfinished(self, part: _Part, after: _Part) -> bool:
        last, first = _all_lines(part)[-1], after.lines[0]
        if abs(last.size - first.size) > 0.6 or _look(last)[1] != _look(first)[1] or _ENDS.search(last.text):
            return False
        start, end = first.text[0], last.text[-1]
        return start.islower() or end in "-,\u00ad" or all(is_hangul(char) or is_han_kana(char) for char in (end, start))

    def _continue_page(self) -> None:
        """Say when this page goes on with the last table or paragraph of the page before."""
        body = [part for part in self.parts if part.kind != "footnote"]
        earlier = [part for part in self.before.parts if part.kind != "footnote"] if self.before else []
        if not body or not earlier:
            return
        first, last = body[0], earlier[-1]
        if first.table and last.table:
            a, b = last.table, first.table
            if len(a.columns) == len(b.columns) and all(
                    abs((x - a.columns[0]) - (y - b.columns[0])) <= 4 for x, y in zip(a.columns, b.columns)):
                self.facts["continues_table"] = 1
                if a.head() == b.head() and any(a.head()) and len(b.rows) > 1:
                    self.facts["repeated_table_head"] = 1
                    a.header = b.header = True                  # nothing but a head is repeated on the next page
        elif first.kind == "paragraph" and last.kind in ("paragraph", "list") and self._unfinished(last, first):
            self.facts["continues_paragraph"] = 1

    # -- blocks to Markdown

    def _cell(self, words: list[Word], width: float) -> str:
        """The text of a table cell; a line that ends early stays a line of its own."""
        lines = make_lines(words)
        text = ""
        right = max(line.x1 for line in lines)
        if len(lines) > 2 and all(len(line.text) == 1 and line.text.isalpha() for line in lines):       # written downwards
            pitches = [b.base - a.base for a, b in zip(lines, lines[1:])]
            return lines[0].text + "".join(" " * (pitch > 1.3 * min(pitches)) + line.text
                                           for pitch, line in zip(pitches, lines[1:]))
        for i, line in enumerate(lines):
            if not i:
                text = flat(line.words)
                continue
            last = lines[i - 1]
            full = right - last.x1 < line.words[0].x1 - line.words[0].x0 + 0.5 * line.size and line.x1 - line.x0 > 0
            if full and line.words[0].text[0] not in "-•○□·※*" and not is_number(line.text) and len(lines) > 1:
                # Where two more letters had room, no word was broken off.
                roomy = width - (last.x1 - last.x0) > 3 * last.size and not text.endswith("-")
                text = self._join(text + " " * roomy, last, line, flat(line.words)).replace("  ", " ")
            else:
                text += "\n" + flat(line.words)
        return text

    def _join(self, text: str, last: Line, line: Line, new: str) -> str:
        cut, between = self.lexicon.joint(plain_raw(last), line.text, last.words[-1].spaced)
        if cut:
            text = re.sub(r"[-‐](\]\([^()]*\))?$", r"\1", text)
        return text + between + new

    def _paragraph(self, lines: list[Line], skip: int = 0) -> str:
        text = rich(lines[0].words[skip:], self.notes)
        for last, line in zip(lines, lines[1:]):
            text = self._join(text, last, line, rich(line.words, self.notes))
        while (joined := _SAME_LINK.sub(r"\2", text)) != text:
            text = joined
        return text

    def _markdown(self, part: _Part) -> str:
        if part.kind == "table":
            return part.table.markdown(self._cell)
        if part.kind == "heading":
            return "#" * part.level + " " + self._paragraph(part.lines)
        if part.kind == "code":
            left = min(line.x0 for line in part.lines)
            wide = median((word.x1 - word.x0) / len(word.text) for line in part.lines for word in line.words) or 5.0
            rows = []
            for line in part.lines:
                row = " " * round((line.x0 - left) / wide)
                for word, after in zip(line.words, [*line.words[1:], None]):
                    row += word.text + (" " * max(1, round((after.x0 - word.x1) / wide)) if after else "")
                rows.append(row)
            fence = "```" if not any("```" in row for row in rows) else "~~~~"
            return "\n".join([fence, *rows, fence])
        if part.kind in ("formula", "figure"):
            return "\n".join(rich(line.words, self.notes) for line in part.lines)
        if part.kind == "list":
            return "\n".join("  " * depth + (mark + " " if mark else "") + self._paragraph(lines, skip=1).strip()
                             for depth, mark, lines in part.items)
        if part.kind == "footnote":
            notes: list[list[Line]] = []
            for line in part.lines:
                if not notes or _NOTE_MARK.match(line.words[0].text) and (
                        line.words[0].script == "sup" or line.words[0].text.rstrip(")") in self.notes):
                    notes.append([])
                notes[-1].append(line)
            texts = []
            for note in notes:
                label = note[0].words[0].text.rstrip(")")
                if label in self.notes and len(note[0].words) > 1:
                    texts.append(f"[^{label}]: " + self._paragraph(note, skip=1))
                else:
                    texts.append(self._paragraph(note))
            return "\n".join(texts)
        return _BLOCK_START.sub(r"\\", self._paragraph(part.lines))


def plain_raw(line: Line) -> str:
    """The text of the line with a soft hyphen at its end, which `plain` leaves out."""
    return line.text + ("\u00ad" if line.words[-1].text.endswith("\u00ad") else "")


def _all_lines(part: _Part) -> list[Line]:
    return part.lines or [line for _, _, lines in part.items for line in lines]


def _lists(parts: list[_Part]) -> list[_Part]:
    """Neighbouring list items become one list; the depth follows from where their marks stand."""
    result: list[_Part] = []
    for part in parts:
        if part.kind != "list":
            result.append(part)
            continue
        first = part.lines[0]
        name, text = first.facts["mark"], first.words[0].text
        mark = "-" if name in ("bullet", "dash") else text if name == "number" else "- " + text
        if not (result and result[-1].kind == "list"):
            result.append(_Part("list", [], part.box))
        group = result[-1]
        lefts = sorted({round(lines[0].x0 / 4) for _, _, lines in group.items})
        place = round(first.x0 / 4)
        depth = sum(left < place - 1 for left in lefts)
        if group.items:
            depth = min(depth, group.items[-1][0] + 1)
        group.items.append((depth, mark, part.lines))
        group.box = _union(group.box, part.box)
    return result


def _table_beside(rows: list[list[list[Word]]], reach: tuple) -> float:
    """Where a table begins that stands on the blank right margin of a picture: three names in it, their numbers outside.

    With one number to a name it can as well be the picture of a chart that goes on: there both stay where they are."""
    names = []
    for row in rows:
        for k, part in enumerate(row[:-2]):
            if (all(_within(word, reach) for word in part) and any(char.isalpha() for word in part for char in word.text)
                    and not any(_within(word, reach) for piece in row[-2:] for word in piece)
                    and all(is_number(word.text) or word.script for piece in row[k + 1:] for word in piece)):
                names.append(part[0].x0)
                break
    return min(names) if len(names) >= 3 else math.inf


def _below_last_line(lines: list[Line], x: float, top: float) -> float:
    """The short last line of a title or paragraph that reaches over both columns does not belong to the left one."""
    for i in range(1, len(lines)):
        last, line = lines[i - 1], lines[i]
        if line.top < top:
            continue
        if not (last.x0 < x < last.x1 and line.x1 < x and line.base - last.base < 1.5 * line.size
                and _look(line) == _look(last) and abs(line.x0 - last.x0) < 0.3 * line.size):
            break
        top = line.bottom
        break
    return top


def _beside(main: list[_Part], notes: list[_Part]) -> list[_Part]:
    """Read a note at the side before the block that begins next to it or below it."""
    result = list(main)
    for note in notes:
        at = next((i for i, part in enumerate(result) if part not in notes and part.box[1] >= note.box[1] - 5), len(result))
        result.insert(at, note)
    return result


def _right_edges(lines: list[Line]) -> list[float]:
    """Where a full line would end, for each line: as far as its neighbours of the same size and indent reach."""
    return [max(near.x1 for near in lines[max(0, i - 5):i + 6]
                if abs(near.size - line.size) <= 0.1 * line.size and abs(near.x0 - line.x0) < 2.5 * line.size or near is line)
            for i, line in enumerate(lines)]


def _usual_pitch(lines: list[Line]) -> float:
    pitches = Counter(round((b.base - a.base) * 2) / 2 for a, b in zip(lines, lines[1:]) if b.base - a.base > 0.75 * b.size
                      and b.base - a.base < 3 * b.size)
    if not pitches:
        return 1.2 * lines[0].size
    most = max(pitches.values())
    return min(pitch for pitch, count in pitches.items() if count >= 0.5 * most)


def _tallness(rows: list, size: float) -> float:
    """How many lines of text would fill the rows; a picture counts by its height."""
    return sum(max(1.0, (row[1] - row[0]) / (1.4 * size)) for row in rows)


def _width(words: list[Word]) -> float:
    return max(word.x1 for word in words) - min(word.x0 for word in words) if words else 0.0


def _box(lines: list[Line]) -> tuple:
    return (min(line.x0 for line in lines), min(line.top for line in lines),
            max(line.x1 for line in lines), max(line.bottom for line in lines))


def _union(a: tuple, b: tuple) -> tuple:
    return min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])


def _overlap(a: tuple, b: tuple) -> float:
    return max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))


def _holds_text(box: tuple, words: list[Word], bases: list[float]) -> bool:
    """Whether at least three words stand in the box; the words are sorted by their baselines."""
    count = 0
    for i in range(bisect_left(bases, box[1]), len(words)):
        if bases[i] > box[3] + words[i].size:
            break
        count += _within(words[i], box)
        if count > 2:
            return True
    return False


def _within(word: Word, box: tuple) -> bool:
    return box[0] <= word.middle <= box[2] and box[1] <= word.own - 0.3 * word.size <= box[3]
