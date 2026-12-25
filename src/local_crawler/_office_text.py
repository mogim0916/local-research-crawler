"""What the readers of office documents share: inline text, links, list marks, the flow of blocks and the notes."""

from __future__ import annotations

import re
from collections import Counter
from urllib.parse import quote, urlsplit

from .document_base import MAX_OUTPUT_CHARS, MAX_SPAN, Cell, DocumentParseError, Output, document_page, table_markdown

MAX_LINKS = 1000


# -- inline text -----------------------------------------------------------------

_SUPER = str.maketrans("0123456789+-−=()ni", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁻⁼⁽⁾ⁿⁱ")
_SUB = str.maketrans("0123456789+-−=()", "₀₁₂₃₄₅₆₇₈₉₊₋₋₌₍₎")


MARKUP = re.compile(r"<(?=[A-Za-z/!?])(?!https?://|mailto:)|\](?=\((?!https?://|mailto:|\)))", re.I)
_LINE_MARKUP = re.compile(r"(?m)^(?=#{1,6}(?:\s|$)|>|(?:=+|-{2,}|`{3,}|~{3,})\s*$)")


def literal(text: str, *, lines: bool = True) -> str:
    """Text whose characters Markdown would take for a tag, a link, a heading or a rule. Links to the web stay links."""
    text = MARKUP.sub(r"\\\g<0>", text)
    return _LINE_MARKUP.sub(r"\\", text) if lines else text


def table_text(rows, *, header: bool = False) -> str:
    """The table with its literal characters kept; in an HTML table they are escaped already."""
    markdown = table_markdown(rows, header=header)
    return markdown if markdown.startswith("<table>") else literal(markdown, lines=False).replace("\\<br>", "<br>")


def raised(text: str, position: int) -> str:
    """Raised (1) or lowered (-1) characters where Unicode has them: 10⁶ must not arrive as 106."""
    table = _SUPER if position > 0 else _SUB
    return text.translate(table) if position and all(ord(char) in table or char.isspace() for char in text) else text


def web_address(url: str | None) -> str:
    """The address if a reader may follow it from Markdown, else an empty string."""
    url = (url or "").strip()
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    if len(url) > 4000 or not (parts.scheme.lower() in {"http", "https"} and parts.netloc
                               or parts.scheme.lower() == "mailto" and parts.path):
        return ""
    url = re.sub(r"[\s<>\x00-\x1f\\]", lambda match: quote(match[0]), url)
    return url if url.count("(") == url.count(")") else url.replace("(", "%28").replace(")", "%29")


class Links:
    """Writes links and keeps the list of them."""

    def __init__(self):
        self.rows: dict[str, dict] = {}

    def write(self, text: str, url: str) -> str:
        label = " ".join(text.split())
        if not label or not url:
            return text
        if len(self.rows) < MAX_LINKS:
            self.rows.setdefault(url, {"url": url, "text": label[:500]})
        before, after = text[:len(text) - len(text.lstrip())], text[len(text.rstrip()):]
        return before + (f"<{url}>" if label == url else f"[{label}]({url})") + after

    def join(self, runs: list[tuple[str, str]]) -> str:
        """Runs of (text, address); neighbours with the same address are one link."""
        parts, open_text, open_url = [], "", ""
        for text, url in [*runs, ("", "\x00")]:
            if url == open_url:
                open_text += text
                continue
            parts.append(self.write(open_text, open_url))
            open_text, open_url = text, url
        return "".join(parts)


# The two symbol fonts that Office writes into text, for the characters whose meaning would be lost.
_SYMBOL = dict(zip(
    range(0x41, 0x5B), "ΑΒΧΔΕΦΓΗΙϑΚΛΜΝΟΠΘΡΣΤΥςΩΞΨΖ")) | dict(zip(
    range(0x61, 0x7B), "αβχδεφγηιϕκλμνοπθρστυϖωξψζ")) | {
    0x22: "∀", 0x24: "∃", 0x27: "∋", 0x2A: "∗", 0x2D: "−", 0x40: "≅", 0x5C: "∴", 0x5E: "⊥", 0x7E: "∼",
    0xA2: "′", 0xA3: "≤", 0xA4: "⁄", 0xA5: "∞", 0xAB: "↔", 0xAC: "←", 0xAD: "↑", 0xAE: "→", 0xAF: "↓", 0xB0: "°",
    0xB1: "±", 0xB2: "″", 0xB3: "≥", 0xB4: "×", 0xB5: "∝", 0xB6: "∂", 0xB7: "•", 0xB8: "÷", 0xB9: "≠", 0xBA: "≡",
    0xBB: "≈", 0xBC: "…", 0xC4: "⊗", 0xC5: "⊕", 0xC6: "∅", 0xC7: "∩", 0xC8: "∪", 0xC9: "⊃", 0xCA: "⊇", 0xCB: "⊄",
    0xCC: "⊂", 0xCD: "⊆", 0xCE: "∈", 0xCF: "∉", 0xD0: "∠", 0xD1: "∇", 0xD5: "∏", 0xD6: "√", 0xD7: "⋅", 0xD8: "¬",
    0xD9: "∧", 0xDA: "∨", 0xDB: "⇔", 0xDC: "⇐", 0xDD: "⇑", 0xDE: "⇒", 0xDF: "⇓", 0xE5: "∑", 0xF2: "∫"}
_WINGDINGS = {
    0x20: " ", 0x6C: "●", 0x6E: "■", 0x6F: "□", 0x71: "❑", 0x75: "◆", 0x76: "❖", 0x9F: "•", 0xA7: "▪", 0xA8: "◻",
    0xD8: "➢", 0xDF: "←", 0xE0: "→", 0xE1: "↑", 0xE2: "↓", 0xE8: "➔", 0xF0: "⇨", 0xFB: "✗", 0xFC: "✓", 0xFD: "☒",
    0xFE: "☑"}

SYMBOL_FONTS = {"symbol": _SYMBOL, "wingdings": _WINGDINGS}


def symbol_text(text: str, font: str) -> tuple[str, int]:
    """Text set in a symbol font as Unicode, and the number of characters that have no known equal."""
    table = SYMBOL_FONTS.get(font.strip().lower(), {})
    out, unknown = [], 0
    for char in text:
        if ord(char) > 0xFF and not 0xF020 <= ord(char) <= 0xF0FF:
            out.append(char)            # already Unicode
            continue
        code = ord(char) - 0xF000 if 0xF020 <= ord(char) <= 0xF0FF else ord(char)
        if code in table:
            out.append(table[code])
        elif code < 0x80 and table is _SYMBOL or char.isspace():
            out.append(chr(code))       # digits and punctuation are the same in Symbol
        else:
            out.append("\ufffd")
            unknown += 1
    return "".join(out), unknown


# -- list marks ------------------------------------------------------------------

_SEQUENCES = {
    "ganada": "가나다라마바사아자차카타파하", "consonant": "ㄱㄴㄷㄹㅁㅂㅅㅇㅈㅊㅋㅌㅍㅎ",
    "circled": "".join(map(chr, [*range(0x2460, 0x2474), *range(0x3251, 0x3260), *range(0x32B1, 0x32C0)])),
    "circled_ganada": "".join(map(chr, range(0x326E, 0x327C))),
    "circled_consonant": "".join(map(chr, range(0x3260, 0x326E))),
    "black_circled": "".join(map(chr, [*range(0x2776, 0x2780), *range(0x24EB, 0x24F5)])),
    "hangul": "일이삼사오육칠팔구십"}


def _roman(number: int) -> str:
    text = ""
    for value, mark in zip((1000, 900, 500, 400, 100, 90, 50, 40, 10, 9, 5, 4, 1),
                           "M CM D CD C XC L XL X IX V IV I".split()):
        text += mark * (number // value)
        number %= value
    return text


def _chinese(number: int) -> str:
    digits, (tens, ones) = "一二三四五六七八九", divmod(number, 10)
    return ("" if tens == 0 else "十" if tens == 1 else digits[tens - 1] + "十") + (digits[ones - 1] if ones else "")


def number_text(number: int, kind: str) -> str:
    """A list number as it is shown. What a kind cannot count is shown in digits."""
    if kind in {"lower", "upper"} and 0 < number < 18_000:
        text = ""
        while number:
            number, rest = divmod(number - 1, 26)
            text = chr(97 + rest) + text
        return text if kind == "lower" else text.upper()
    if kind in {"roman", "ROMAN"} and 0 < number < 4000:
        return _roman(number) if kind == "ROMAN" else _roman(number).lower()
    if kind == "chinese" and 0 < number < 100:
        return _chinese(number)
    if kind == "wide":
        return str(number).translate({48 + digit: 0xFF10 + digit for digit in range(10)})
    sequence = _SEQUENCES.get(kind, "")
    return sequence[number - 1] if 0 < number <= len(sequence) else str(number)


def list_mark(mark: str) -> str:
    """The Markdown mark for a shown mark: numbers stay, `가.` and `①` stay behind a dash, a bullet is a dash."""
    mark = " ".join(mark.split())
    if re.fullmatch(r"[0-9]{1,9}[.)]", mark):
        return mark
    bullet = len(mark) < 2 and (mark == "o" or not mark.isalnum()) or "\ue000" <= mark[:1] <= "\uf8ff"
    return "-" if bullet or mark == "\ufffd" else "- " + mark


# -- blocks ----------------------------------------------------------------------

class Flow:
    """The blocks of the body, or with `inline` the lines of a table cell or a note."""

    def __init__(self, *, inline: bool = False):
        self.inline, self.blocks, self.size = inline, [], 0
        self._levels: list[tuple[int, int, int]] = []       # open list items: level, indent, width of the mark
        self._listing = False       # the last block is a list and takes the next item

    def _append(self, block: str, *, joined: bool = False) -> None:
        self.size += len(block) + 2
        if not joined:
            self._levels = []
        if self.size > MAX_OUTPUT_CHARS:
            raise DocumentParseError(f"Extracted text exceeds the {MAX_OUTPUT_CHARS:,}-character limit.",
                                     code="parser_limit")
        if joined and self._listing:
            self.blocks[-1].append(block)
        else:
            self.blocks.append([block] if joined else block)
        self._listing = joined

    def end_list(self) -> None:
        """The next item begins a new list, unless it only goes on in the last one."""
        self._listing = False

    def para(self, text: str) -> None:
        if text.strip():
            self.end_list()
            lines = [line.strip(" \t\r") for line in text.strip().split("\n")]
            self._append("\n".join(lines) if self.inline else literal("  \n".join(filter(None, lines))))

    def heading(self, level: int, text: str) -> None:
        if self.inline:
            self.para(text)
        elif text := " ".join(text.split()):
            self.end_list()
            self._append("#" * max(1, min(6, level)) + " " + literal(text, lines=False))

    def item(self, level: int, mark: str, text: str) -> None:
        if not text.strip():
            return
        mark = list_mark(mark)
        if not self._listing:
            # Writers put items into lists of their own. With nothing between them, bullets and lower levels go on.
            same = self._levels and mark.startswith("-") and self.blocks[-1][0].startswith("- ")
            self._listing = bool(same or self._levels and level > self._levels[0][0])
            if not self._listing:
                self._levels = []
        while self._levels and self._levels[-1][0] >= level:
            self._levels.pop()
        indent = sum(self._levels[-1][1:]) if self._levels else 0
        width = 2 if mark.startswith("-") else len(mark) + 1
        self._levels.append((level, indent, width))
        self._append(self._indented(mark + " ", text, indent, width), joined=True)

    def more(self, level: int, text: str) -> None:
        """A further paragraph of the open list item at this level."""
        while self._levels and self._levels[-1][0] > level:
            self._levels.pop()
        if not self._levels or not self._listing:
            self.para(text)
        elif text.strip():
            indent = sum(self._levels[-1][1:])
            self._append(("" if self.inline else "\n") + self._indented("", text, indent, 0), joined=True)

    def _indented(self, mark: str, text: str, indent: int, width: int) -> str:
        text = text.strip() if self.inline else literal(text.strip())
        lines = [line.strip(" \t\r") for line in text.split("\n")]
        return " " * indent + mark + ("  \n" + " " * (indent + width)).join(filter(None, lines))

    def table(self, rows: list[list[tuple[Flow, int, int]]], *, header: bool = False) -> None:
        """Rows of (content, rowspan, colspan) for the cells that start in them. A table of one cell is only a frame."""
        self.end_list()
        filled = [cell for row in rows for cell in row]
        if len(filled) == 1:
            self.extend(filled[0][0])
        elif self.inline:
            for row in rows:
                self.para(" | ".join(cell.cell_text().replace("\n", " ") for cell, _, _ in row))
        else:
            self._append(table_text(
                [[Cell(cell.cell_text(), max(1, min(height, len(rows) - number, MAX_SPAN)), max(1, min(width, MAX_SPAN)))
                  for cell, height, width in row] for number, row in enumerate(rows)], header=header))

    def extend(self, other: Flow) -> None:
        self.end_list()
        for block in other.blocks:
            if self.inline == other.inline:
                self._append("\n".join(block) if isinstance(block, list) else block)
            elif isinstance(block, list):
                self._append(literal("\n".join(block), lines=False))
            else:
                self.para(block)

    def text(self) -> str:
        blocks = ("\n".join(block) if isinstance(block, list) else block for block in self.blocks)
        return ("\n" if self.inline else "\n\n").join(filter(None, blocks))

    def cell_text(self) -> str:
        """The text of a table cell. The bullet of a lone item says nothing, and before a number it reads as a minus."""
        text = self.text()
        return text.removeprefix("- ") if len(self.blocks) == 1 and isinstance(self.blocks[0], list) and (
            len(self.blocks[0]) == 1) else text


class Notes:
    """Footnotes and endnotes: a reference in the text and the notes themselves at the end."""

    def __init__(self):
        self.rows: dict[str, str] = {}

    def add(self, body: Flow, shown: str = "") -> str:
        """Take a note; the reference carries the shown number unless another note has it already."""
        label = shown.strip()
        if not re.fullmatch(r"\w{1,12}", label) or label in self.rows:
            number = len(self.rows) + 1
            while str(number) in self.rows:
                number += 1
            label = str(number)
        self.rows[label] = body.text()
        return f"[^{label}]"

    def write(self, output: Output) -> None:
        for label, text in self.rows.items():
            output.add(f"[^{label}]: " + literal(text, lines=False).replace("\n", "\n    "))


def finish(flow: Flow, engine: str, *, notes: Notes | None = None, links: Links, omitted: Counter,
           title: str = "", heading: str = "", authors=(), created: str = "", modified: str = "", warnings=(),
           **facts) -> dict:
    """The result; `title` is the one of the file's properties, `heading` the first one of the text.

    The dates are those of the file. They are no date of publication and are not given as one.
    """
    output = Output()
    for block in flow.blocks:
        output.add("\n".join(block) if isinstance(block, list) else block)
    if notes:
        notes.write(output)
    title, heading = " ".join(title.split())[:1000], " ".join(heading.split())[:1000]
    if sum(char.isalpha() for char in title) < 2:
        title = ""          # a program's leftover such as "3" names nothing
    dates = {name: value.strip()[:40] for name, value in (("created_at", created), ("modified_at", modified)) if value}
    return document_page(output.text(), engine=engine, title=title or heading,
                         title_provenance=f"{engine} document properties" if title else f"{engine} first heading",
                         authors=[name for name in dict.fromkeys(" ".join(name.split())[:300] for name in authors) if name],
                         links=links.rows.values(), warnings=warnings, omitted=omitted, **dates, **facts)
