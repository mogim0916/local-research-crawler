"""Glyphs to words and lines, by where they stand and not by the order in which the file draws them."""

from __future__ import annotations

import re
import unicodedata
from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import dataclass, field
from statistics import median

from ._pdf_objects import Font, Frame, Glyph

_ACCENTS = {"´": "\u0301", "`": "\u0300", "¨": "\u0308", "ˆ": "\u0302", "^": "\u0302", "˜": "\u0303", "¯": "\u0304",
            "˘": "\u0306", "˙": "\u0307", "˚": "\u030a", "ˇ": "\u030c", "˝": "\u030b", "¸": "\u0327", "˛": "\u0328"}
_LETTER = r"A-Za-zÀ-ɏͰ-ϿЀ-ӿ"
_LATIN_END = re.compile(rf"[{_LETTER}]{{2,}}-$")
_ADDRESS = re.compile(r"(?:https?://|www\.)\S*$")
# A line of Korean never starts a word with one of these: they are endings of the word before.
_KOREAN_ENDING = re.compile(r"(?:은|는|을|를|의|에|에서|에게|와|과|로|으로|이다|하다|하고|하여|하는|한다|된다|되는|다)[.,)]*$")
SPACED = 0.17             # em between two letters that makes a word gap
_WIDE_SPACED = 0.5        # the same where a Chinese or Japanese character stands: those are set with loose gaps


def is_han_kana(char: str) -> bool:
    return ("\u3000" <= char <= "\u30ff" or "\u3400" <= char <= "\u9fff" or "\uf900" <= char <= "\ufaff"
            or "\uff00" <= char <= "\uffef" or "\U00020000" <= char <= "\U0003ffff")


def is_hangul(char: str) -> bool:
    return "\uac00" <= char <= "\ud7a3" or "\u3131" <= char <= "\u318e"


def is_rtl(char: str) -> bool:
    return "\u0590" <= char <= "\u08ff" or "\ufb1d" <= char <= "\ufdff" or "\ufe70" <= char <= "\ufefc"


@dataclass(slots=True)
class Word:
    text: str
    x0: float
    x1: float
    base: float            # of the line it belongs to; `own` is where it stands itself
    size: float
    font: Font
    mcid: int = -1
    spaced: bool = False   # the file has a space character behind it
    own: float = 0.0
    script: str = ""       # "sup" or "sub"
    glued: bool = False    # belongs to the next word without a gap (a drop cap)
    link: str = ""
    drop: bool = False

    @property
    def top(self) -> float:
        return self.own - 0.8 * self.size

    @property
    def bottom(self) -> float:
        return self.own + 0.2 * self.size

    @property
    def middle(self) -> float:
        return (self.x0 + self.x1) / 2


@dataclass(slots=True)
class Line:
    words: list[Word]
    base: float
    size: float
    x0: float
    x1: float
    facts: dict = field(default_factory=dict)

    @property
    def top(self) -> float:
        return self.base - 0.8 * self.size

    @property
    def bottom(self) -> float:
        return self.base + 0.2 * self.size

    @property
    def text(self) -> str:
        return plain(self.words)

    def share(self, test) -> float:
        """The share of the characters whose word passes the test."""
        total = sum(len(word.text) for word in self.words)
        return sum(len(word.text) for word in self.words if test(word)) / total if total else 0.0


def make_words(glyphs: list[Glyph], frame: Frame, facts: Counter, walls: list[tuple] = ()) -> list[Word]:
    """The words of all glyphs that run in the direction of the frame, sorted down the page.

    `walls` are upright rules (place, top, bottom): however close the letters stand, a rule between them parts words.
    """
    placed = []
    upright = frame.cos == 1
    for glyph in glyphs:
        if upright:
            box = glyph.box
            u, v, u0, u1 = glyph.x - frame.u0, -glyph.y - frame.v0, box[0] - frame.u0, box[2] - frame.u0
        else:
            u, v = frame.point(glyph.x, glyph.y)
            u0, _, u1, _ = frame.rect(glyph.box)
        if not u0 - 1 <= u <= u1 + 1:      # a font with a broken box: trust the origin
            u0, u1 = u, u + max(u1 - u0, 0.0)
        placed.append((v, u0, u1, glyph))
    placed = _true_widths(placed)
    placed.sort(key=lambda item: item[0])
    words: list[Word] = []
    row: list = []
    first = last = 0.0
    for item in placed:
        size = item[3].run.size or 1.0
        if row and (item[0] - last > 0.12 * size or item[0] - first > 0.3 * size):
            words.extend(_row_words(row, facts, walls))
            row = []
        if not row:
            first = item[0]
        row.append(item)
        last = item[0]
    if row:
        words.extend(_row_words(row, facts, walls))
    _attach_scripts(words)
    words.sort(key=lambda word: (word.base, word.x0))
    return words


def _true_widths(placed: list) -> list:
    """Repair fonts that declare no widths, as those of Hancom Office: every glyph then claims a full square.

    The steps between the glyphs of one run show the true widths, also for the glyph that ends a run.
    """
    steps: dict[tuple, float] = {}
    pairs, broken = Counter(), Counter()
    for (_, u0, u1, glyph), (_, after, _, other) in zip(placed, placed[1:]):
        if glyph.run is other.run and (size := glyph.run.size) and after > u0 + 0.1 * size:
            font = id(glyph.run.font)
            pairs[font] += 1
            if u1 - after > 0.15 * size:
                broken[font] += 1
                steps[font, glyph.text] = max((after - u0) / size, steps.get((font, glyph.text), 0.0))
    fonts = {font for font, count in broken.items() if count >= 3 and count > 0.05 * pairs[font]}
    if not fonts:
        return placed
    usual = {font: median(step for (own, _), step in steps.items() if own == font) for font in fonts}
    result = []
    for i, (v, u0, u1, glyph) in enumerate(placed):
        font, size = id(glyph.run.font), glyph.run.size
        if font in fonts:
            step = steps.get((font, glyph.text)) or (usual[font] if glyph.text.isascii() else None)
            if i + 1 < len(placed) and placed[i + 1][3].run is glyph.run and placed[i + 1][1] > u0 + 0.1 * size:
                u1 = min(u1, placed[i + 1][1])
            elif step:
                u1 = min(u1, u0 + step * size)
                if i + 1 < len(placed) and placed[i + 1][0] == v and 0 < placed[i + 1][1] - u1 < 0.3 * size:
                    u1 = placed[i + 1][1]                # such a file has its spaces as characters
        result.append((v, u0, u1, glyph))
    return result


def _row_words(row: list, facts: Counter, walls: list[tuple]) -> list[Word]:
    row.sort(key=lambda item: (item[1], item[2]))
    marks: list = []                   # [text, x0, x1, glyph, space before it]
    space = False
    for _, x0, x1, glyph in row:
        if not glyph.ink:
            space = True
            continue
        text, size = glyph.text, glyph.run.size or 1.0
        if "\ufb00" <= text <= "\ufb06" or "\uff61" <= text <= "\uff9f":
            text = unicodedata.normalize("NFKC", text)
        if marks and x0 < marks[-1][2] - 0.1 * size:                # over the letter before
            if x1 - x0 > 0.02 * size and any(
                    mark[0] == text and abs(mark[1] - x0) < 0.15 * size and abs(mark[3].run.size - size) < 0.1 * size
                    # Two equal letters in the very same place of one run are a ligature such as ff.
                    and (mark[3].run is not glyph.run or mark[1] != x0) for mark in marks[-4:]):
                facts["repeated_characters"] += 1                   # drawn twice to look bold
                continue
            if composed := _compose(marks[-1], text, x0, x1):
                marks[-1][0], marks[-1][1], marks[-1][2] = composed, min(marks[-1][1], x0), max(marks[-1][2], x1)
                continue
        marks.append([text, x0, x1, glyph, space])
        space = False
    if not marks:
        return []
    gaps = [(b[1] - a[2]) / (b[3].run.size or 1.0) for a, b in zip(marks, marks[1:])]
    near = [gap for mark, gap in zip(marks[1:], gaps) if not mark[4] and gap < 0.6]
    tracking = min(max(median(near), 0.0), 0.35) if len(near) > 3 else 0.0
    spaced = tracking + _word_gap([gap - tracking for gap in near])
    level = row[0][0] - 0.3 * marks[0][3].run.size
    near_walls = sorted(place for place, top, bottom in walls if top <= level <= bottom)
    words, start = [], 0
    for i in range(1, len(marks) + 1):
        if i < len(marks):
            gap = gaps[i - 1]
            if near_walls and gap > 0.06 and _parted(near_walls, marks[i - 1], marks[i]):
                gap = 9.0
            elif -0.3 < gap <= 0.05:
                continue
            wide = is_han_kana(marks[i][0][0]) or is_han_kana(marks[i - 1][0][-1])
            need = 0.05 if marks[i][4] else tracking + _WIDE_SPACED if wide else spaced
            if gap <= need and gap > -1.5:
                continue
        part = marks[start:i]
        run = part[0][3].run
        words.append(Word("".join(mark[0] for mark in part), part[0][1], max(mark[2] for mark in part),
                          row[0][0], max(mark[3].run.size for mark in part), run.font, run.mcid,
                          spaced=marks[i][4] if i < len(marks) else space))
        start = i
    base = median(item[0] for item in row)
    for word in words:
        word.base = word.own = base
    return words


def _parted(walls: list[float], before: list, after: list) -> bool:
    slack = 0.12 * (after[3].run.size or 1.0)
    i = bisect_left(walls, before[2] - slack)
    return i < len(walls) and walls[i] <= after[1] + slack and before[1] < walls[i] < after[2]


def _word_gap(gaps: list[float]) -> float:
    """From where a gap ends a word. A line set tight shows it by the jump between its two kinds of gaps."""
    middle = sorted(gap for gap in gaps if 0.02 < gap < 0.4)
    if len(gaps) < 12 or not middle:
        return SPACED
    jump, low = max((b - a, a) for a, b in zip([0.02, *middle], middle) if a < 0.12)
    return min(max(low + jump / 2, 0.09), SPACED) if jump > 0.05 else SPACED


def _compose(mark: list, text: str, x0: float, x1: float) -> str:
    """A letter and an accent drawn over it, as TeX does, are one letter for the reader."""
    accent, letter = (mark[0], text) if mark[0] in _ACCENTS else (text, mark[0])
    if accent not in _ACCENTS or len(letter) != 1 or not letter.isalpha():
        return ""
    if min(mark[2], x1) - max(mark[1], x0) < 0.5 * min(mark[2] - mark[1], x1 - x0) or x1 <= x0:
        return ""
    letter = {"ı": "i", "ȷ": "j"}.get(letter, letter)
    composed = unicodedata.normalize("NFC", letter + _ACCENTS[accent])
    return composed if len(composed) == 1 else ""


def _attach_scripts(words: list[Word]) -> None:
    """Give raised, lowered and initial letters the line of the word they stand at."""
    order = sorted(words, key=lambda word: word.base)
    bases = [word.base for word in order]
    largest = max((word.size for word in words), default=0.0)
    usual = Counter()
    for word in words:
        usual[round(word.size, 1)] += len(word.text)
    body = usual.most_common(1)[0][0] if usual else 0.0
    for word in sorted(words, key=lambda word: -word.size):
        if word.size > 0.9 * largest and largest < 1.8 * body:
            continue
        reach = 0.9 * min(largest, 3 * word.size)
        near = order[bisect_left(bases, word.own - reach):bisect_right(bases, word.own + reach)]
        best, distance = None, 0.3
        for other in near[:400]:
            if other is word or word.size > 0.86 * other.size or other.size > 4 * word.size:
                continue
            shift = (word.own - other.own) / other.size
            if not (-0.75 < shift < -0.12 or 0.05 < shift < 0.45):
                continue
            gap = max(word.x0 - other.x1, other.x0 - word.x1) / other.size
            if -0.3 < gap < distance:
                best, distance = other, gap
        if best is not None:
            word.script = "sup" if word.own < best.own else "sub"
            word.base = best.base
    marks = [word for word in words if word.script]
    for mark in marks:                                          # "1, 2": the second mark stands beside the first
        for word in order[bisect_left(bases, mark.own - 0.5):bisect_right(bases, mark.own + 0.5)]:
            if (not word.script and abs(word.size - mark.size) < 0.05 * mark.size and re.match(r"(?:\d{1,2}|\w|[*†‡§])[,)]?$", word.text)
                    and 0 <= word.x0 - mark.x1 < 0.5 * mark.size):
                word.script, word.base = mark.script, mark.base
                marks.append(word)
    for word in words:
        if body and word.size > 1.8 * body and len(word.text) <= 2 and word.text[0].isalpha() and not word.script:
            beside = [other for other in order[bisect_left(bases, word.own - word.size):bisect_right(bases, word.own + 1)]
                      if other.size < word.size / 1.7 and -1 < other.x0 - word.x1 < 1.2 * body]
            if len(beside) >= 2 and beside[0].own < word.own - 0.5 * body:
                word.base = word.own = beside[0].base
                word.size, word.glued = beside[0].size, word.text not in ("A", "I")


def make_lines(words: list[Word]) -> list[Line]:
    """Words that share a baseline, whatever lies between them."""
    if len(words) == 1:
        return [_line(list(words))]
    lines: list[Line] = []
    row: list[Word] = []
    for word in sorted(words, key=lambda word: word.base):
        if row and word.base - row[0].base > 0.35 * min(word.size, max(item.size for item in row)):
            lines.append(_line(row))
            row = []
        row.append(word)
    if row:
        lines.append(_line(row))
    return lines


def _line(row: list[Word]) -> Line:
    if len(row) == 1:
        word, = row
        return Line(row, word.base, round(word.size, 1), word.x0, word.x1)
    row = sorted(row, key=lambda word: word.x0)
    main = [word for word in row if not word.script] or row
    sizes = Counter()
    for word in main:
        sizes[round(word.size, 1)] += len(word.text)
    size = sizes.most_common(1)[0][0]
    return Line(row, median(word.base for word in main), size, row[0].x0, max(word.x1 for word in row))


def segments(line: Line, gap: float) -> list[list[Word]]:
    """The line cut where its words stand further apart than the gap."""
    parts, reach = [[line.words[0]]], line.words[0].x1
    for word in line.words[1:]:
        if word.x0 - reach > gap:
            parts.append([word])
        else:
            parts[-1].append(word)
        reach = max(reach, word.x1)
    return parts


def _joint(left: Word, right: Word) -> str:
    if left.glued:
        return ""
    gap = (right.x0 - left.x1) / max(left.size, right.size, 1.0)
    if left.script != right.script and gap <= SPACED and not left.spaced:
        return ""
    return " "


def plain(words: list[Word]) -> str:
    """The text of one line without any marks."""
    return "".join(word.text + (_joint(word, after) if after else "") for word, after in
                   zip(words, [*words[1:], None])).replace("\u00ad", "")


_RAISED = str.maketrans("0123456789+-−=()abcdefghijklmnoprstuvwxyz", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁻⁼⁽⁾ᵃᵇᶜᵈᵉᶠᵍʰⁱʲᵏˡᵐⁿᵒᵖʳˢᵗᵘᵛʷˣʸᶻ")
_LOWERED = str.maketrans("0123456789+-−=()", "₀₁₂₃₄₅₆₇₈₉₊₋₋₌₍₎")


def flat(words: list[Word]) -> str:
    """One line without markup, for a table cell; raised and lowered characters are written as such."""
    parts = []
    words = _logical(words)
    for word, after in zip(words, [*words[1:], None]):
        text = word.text
        if word.script:
            text = text.translate(_RAISED if word.script == "sup" else _LOWERED)
        parts.append(text + (_joint(word, after) if after else ""))
    return "".join(parts).replace("\u00ad", "")


def rich(words: list[Word], notes: frozenset = frozenset()) -> str:
    """One line as Markdown: links, raised and lowered letters, references to the footnotes of the page."""
    words = _logical(words)
    parts, i = [], 0
    while i < len(words):
        end = i + 1
        while end < len(words) and words[end].link == words[i].link and words[end].script == words[i].script:
            end += 1
        group = words[i:end]
        text = "".join(word.text + (_joint(word, after) if after else "") for word, after in zip(group, [*group[1:], None]))
        text = text.replace("\\", "\\\\").replace("*", r"\*").replace("<", "&lt;")
        script, link = group[0].script, group[0].link
        if script == "sup" and text in notes:
            text = f"[^{text}]"
        else:
            text = f"<{script}>{text}</{script}>" if script else text
            if link:
                text = "[" + text.replace("[", r"\[").replace("]", r"\]") + "](" + re.sub(
                    r"[()\s]", lambda match: f"%{ord(match[0]):02X}", link) + ")"
        parts.append(text)
        if end < len(words):
            parts.append(_joint(words[end - 1], words[end]))
        i = end
    return "".join(parts)


def _logical(words: list[Word]) -> list[Word]:
    """Arabic and Hebrew stand from right to left; the text file has them in the order in which they are read."""
    if not any(is_rtl(char) for word in words for char in word.text[:1] + word.text[-1:]):
        return words
    base = sum(is_rtl(char) for word in words for char in word.text) * 2 > sum(len(word.text) for word in words)
    turned = [Word(word.text[::-1] if any(map(is_rtl, word.text)) else word.text, word.x0, word.x1, word.base, word.size,
                   word.font, word.mcid, word.spaced, word.own, word.script, word.glued, word.link) for word in words]
    groups: list[list[Word]] = []
    for word in turned:
        rtl = any(map(is_rtl, word.text)) or (base and not any(char.isalnum() for char in word.text))
        if groups and groups[-1][0] == rtl:
            groups[-1][1].append(word)
        else:
            groups.append([rtl, [word]])
    ordered = [word for rtl, group in (reversed(groups) if base else groups) for word in (group[::-1] if rtl else group)]
    x = 0.0
    for word in ordered:                    # keep one gap between them: the measured ones belong to the old order
        width = word.x1 - word.x0
        word.x0, word.x1 = x, x + width
        x += width + word.size * 0.3
    return ordered


class Lexicon:
    """The words the document itself writes: evidence for how a word divided at a line end is written."""

    def __init__(self) -> None:
        self.words: Counter = Counter()
        self._ends: list[tuple[str, str]] = []
        self.line_ends = self.marked_ends = self.parted = self.divided = 0

    def learn(self, lines: list[Line]) -> None:
        for line in lines:
            for word in line.words[1:-1]:
                self.words[_bare(word.text)] += 1
            if is_hangul(line.words[-1].text[-1]):
                self.line_ends += 1
                self.marked_ends += line.words[-1].spaced
        for line, after in zip(lines, lines[1:]):
            tail, head = _bare(line.words[-1].text), _bare(after.words[0].text)
            if tail and head and is_hangul(tail[-1]) and is_hangul(head[0]) and len(line.words) > 3 < len(after.words):
                self._ends.append((tail, head))

    def close(self) -> None:
        """Judge from all line ends whether this document breaks its lines between words or between any two letters."""
        for tail, head in self._ends:
            whole, parts = self.words[tail + head] > 0, self.words[tail] > 0 and self.words[head] > 0
            self.divided += whole and not parts
            self.parted += parts and not whole

    def joint(self, left: str, right: str, spaced: bool) -> tuple[int, str]:
        """How two lines of one paragraph join: characters to take from the end of the first, and what goes between."""
        if not left or not right:
            return 0, ""
        end, start = left[-1], right[0]
        tail, head = left.rsplit(None, 1)[-1], right.split(None, 1)[0]
        if end == "\u00ad":
            return 1, ""
        if end in "-‐":
            if not start.isalnum():
                return 0, " " if tail in "-‐" else ""
            if tail in "-‐":
                return 0, " "
            whole, parted = _bare(tail[:-1] + head), _bare(tail + head)
            if not _LATIN_END.search(tail) or not start.islower() or self.words[parted] > self.words[whole]:
                return 0, ""
            return 1, ""
        if _ADDRESS.search(tail) and re.match(r"[\w/?=&%.#~-]+(?:\s|$)", right) and (end in "/?=&%.#_" or start in "/?=&%.#_"):
            return 0, ""
        if is_han_kana(end) and (is_han_kana(start) or start.isalnum()) or is_han_kana(start) and not is_hangul(end):
            return 0, " " if spaced and not is_han_kana(start) else ""
        if is_hangul(end) and (is_hangul(start) or not start.isalnum() and start not in "([{<‘“「『*※"):
            return 0, self._korean(_bare(tail), _bare(head), head, spaced)
        return 0, " "

    def _korean(self, tail: str, head: str, raw_head: str, spaced: bool) -> str:
        if spaced:
            return " "
        if self.line_ends > 20 and self.marked_ends > 0.3 * self.line_ends:
            return ""                      # this file writes the space at a line end, and here is none
        if _KOREAN_ENDING.match(raw_head) or not is_hangul(raw_head[0]):
            return ""
        whole, parts = self.words[tail + head], min(self.words[tail], self.words[head])
        if whole or parts:
            return "" if whole > parts else " "
        return "" if self.divided > 0.25 * (self.divided + self.parted) else " "


def _bare(word: str) -> str:
    return word.strip(".,;:()[]{}<>\"'“”‘’「」『』·…").lower()
