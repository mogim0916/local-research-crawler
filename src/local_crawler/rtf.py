"""Rich Text Format, read in one pass with bounded memory. Written from Microsoft's RTF specification 1.9.1.

A group (`{...}`) keeps its own state. Text goes to the open paragraph of a story: the body, a footnote or a text box.
Everything that a person does not see (hidden and deleted text, instructions, data) is skipped or counted.
"""

from __future__ import annotations

import codecs
import re
from bisect import bisect_right
from collections import Counter
from functools import lru_cache

from ._office_text import Flow, Links, Notes, finish, number_text, raised, symbol_text, web_address
from .document_base import MAX_OUTPUT_CHARS, MAX_SPAN, DocumentParseError
from .xml_package import bounded

MAX_TOKENS = 4_000_000
MAX_DEPTH = 1000
MAX_TABLE_DEPTH = 20
MAX_CELLS = 300_000
_SAME_EDGE = 45         # twips (0.8 mm): cell borders of different rows that are meant to be the same line

_TOKEN = re.compile(rb"\\([a-zA-Z]+)(-?[0-9]{1,10})? ?|((?:\\'[0-9a-fA-F]{2})+)|\\(.)|([{}])|([^\\{}\r\n\x00]+)|[\r\n\x00]+",
                    re.S)
_SPECIAL = re.compile(rb"[{}\\]")
_BINARY = re.compile(rb"\\bin([0-9]{1,10}) ?")
_CHARSETS = {0: 1252, 77: 10000, 128: 932, 129: 949, 130: 1361, 134: 936, 136: 950, 161: 1253, 162: 1254, 163: 1258,
             177: 1255, 178: 1256, 186: 1257, 204: 1251, 222: 874, 238: 1250, 254: 437, 255: 437}
_CHARACTERS = {
    "tab": "\t", "line": "\n", "page": "\n", "column": "\n", "lbr": "\n", "emdash": "—", "endash": "–", "bullet": "•",
    "lquote": "‘", "rquote": "’", "ldblquote": "“", "rdblquote": "”", "emspace": "\u2003", "enspace": "\u2002",
    "qmspace": "\u2005", "zwj": "\u200d", "zwnj": "\u200c"}
_DROPPED = frozenset((
    "colortbl filetbl revtbl xe tc tcn rxe txe nonshppict shprslt sp private1 comment subject operator keywords doccomm"
    " category company manager hlinkbase buptim printim nonesttables pntxta pntxtb ftnsep ftnsepc ftncn aftnsep aftnsepc"
    " aftncn header headerl headerr headerf footer footerl footerr footerf pict annotation listtable listoverridetable"
    " objdata template").split())
_STARRED = frozenset("shpinst shppict ud fldinst nesttableprops do cs".split())      # `\*` groups that hold visible text
_HEADING_NAME = re.compile(r"(?:heading|제목|개요)\s*([1-9])", re.I)
_TITLE_NAMES = frozenset(("title", "제목", "표제"))


@lru_cache(maxsize=256)
def _codec(page: int) -> str:
    name = {0: "cp1252", 10000: "mac_roman", 1361: "johab", 51949: "euc_kr", 65001: "utf-8"}.get(page, f"cp{page}")
    try:
        return codecs.lookup(name).name
    except LookupError:
        return "cp1252"


class _State:
    """What a group inherits and gives back."""

    def __init__(self):
        self.place, self.sink, self.url, self.field = "body", None, "", None
        self.uc, self.font, self.in_object = 1, None, False
        self.plain()
        self.pard()

    def plain(self) -> None:
        self.hidden, self.deleted, self.shift = False, False, 0

    def pard(self) -> None:
        self.in_table, self.depth, self.style, self.outline, self.listed, self.level = False, 1, 0, None, False, 0

    def copy(self) -> _State:
        other = _State.__new__(_State)
        other.__dict__ = self.__dict__.copy()
        return other


class _Row:
    """The definition of a table row: cells as (right edge, horizontal merge, vertical merge)."""

    def __init__(self):
        self.cells, self.left, self.header = [], 0, False
        self.across = self.down = ""


class _Table:
    def __init__(self):
        self.rows: list[tuple[list[Flow], _Row]] = []
        self.cells: list[Flow] = []
        self.cell = Flow(inline=True)


class _Story:
    """The body, a note or a text box: its blocks, its open paragraph and its open tables."""

    def __init__(self, *, inline: bool = False):
        self.flow = Flow(inline=inline)
        self.runs: list[list] = []              # text, address, raised or lowered
        self.mark: list[str] | None = None      # the shown mark of the open list item
        self.after: list[Flow] = []             # text boxes that are anchored in the open paragraph
        self.tables: list[_Table] = []
        self.definitions: dict[int, _Row] = {}

    def target(self, depth: int) -> Flow:
        """The flow at a table depth; deeper tables end here."""
        while len(self.tables) > depth:
            table = self.tables.pop()
            if table.cells or table.cell.blocks:        # a last row without its end mark
                table.rows.append(([*table.cells, table.cell], self.definitions.get(len(self.tables) + 1) or _Row()))
            _write_table(table, self.tables[-1].cell if self.tables else self.flow)
        while len(self.tables) < depth:
            self.tables.append(_Table())
        return self.tables[-1].cell if self.tables else self.flow


def _write_table(table: _Table, flow: Flow) -> None:
    """Cells get their spans from the borders of all rows and from the merge marks."""
    lines: list[int] = []
    for edge in sorted({edge for _, row in table.rows for edge in (row.left, *(cell[0] for cell in row.cells)) if row.cells}):
        if not lines or edge - lines[-1] > _SAME_EDGE:
            lines.append(edge)
    rows, open_cells = [], {}           # column -> the cell above that goes on, and its last row
    for number, (contents, row) in enumerate(table.rows):
        cells, column = [], 0
        if row.cells and (column := bisect_right(lines, row.left) - 1) > 0:
            cells.append([Flow(inline=True), 1, column])
        for index, content in enumerate(contents):
            edge, across, down = row.cells[index] if index < len(row.cells) else (None, "", "")
            width = max(1, bisect_right(lines, edge) - 1 - column) if edge is not None else 1
            above = open_cells.get(column)
            if across == "merged" and cells:
                cells[-1][0].extend(content)
                cells[-1][2] += width
            elif down == "merged" and above and above[1] == number - 1 and above[0][1] < MAX_SPAN:
                above[0][0].extend(content)
                above[0][1] += 1
                above[1] = number
            else:
                cells.append([content, 1, width])
                if down:
                    open_cells[column] = [cells[-1], number]
            column += width
        rows.append(cells)
    flow.table(rows, header=bool(table.rows) and table.rows[0][1].header)


class _Reader:
    def __init__(self, content: bytes):
        self.data = content
        self.links, self.notes, self.omitted, self.warnings = Links(), Notes(), Counter(), []
        self.state, self.stack = _State(), []           # stack: the state outside a group and what ends the group
        self.story = _Story()
        self.fonts: dict[int, dict] = {}
        self.styles: dict[int, dict] = {}
        self.information = {"title": [], "author": []}
        self.dates = {"creatim": {}, "revtim": {}}
        self.page, self.default_font = 1252, 0
        self.raw = bytearray()          # bytes of the open run, in the code page of its font
        self.skip = 0                   # characters that only stand in for the last \u
        self.drop_next = False
        self.first_heading = ""
        self.characters = self.cells = self.tokens = 0
        self.unnumbered = False

    @staticmethod
    def damaged(reason: str) -> DocumentParseError:
        return DocumentParseError(f"rtf_damaged: {reason}", code="unsupported_format")

    @staticmethod
    def limit(reason: str) -> DocumentParseError:
        return DocumentParseError(f"rtf_limit: {reason}", code="parser_limit")

    # -- the pass over the file ------------------------------------------------------

    def read(self) -> None:
        data, position, end, match = self.data, 0, len(self.data), _TOKEN.match
        fresh = star = False            # directly after `{`, and after `\*`
        while position < end:
            token = match(data, position)
            if token is None:
                break
            position = token.end()
            self.tokens += 1
            if self.tokens > MAX_TOKENS:
                raise self.limit("too many control words.")
            kind = token.lastindex
            if kind == 6:                                   # text
                text = token[6]
                if self.skip:
                    text, self.skip = text[self.skip:], max(0, self.skip - len(text))
                self.raw += text
                fresh = False
            elif kind == 3:                                 # \'hh
                text = bytes.fromhex(token[3].replace(b"\\'", b"").decode("ascii"))
                if self.skip:
                    text, self.skip = text[self.skip:], max(0, self.skip - len(text))
                self.raw += text
                fresh = False
            elif kind == 5:
                if self.raw:
                    self.flush()
                self.skip = 0
                if token[5] == b"{":
                    if len(self.stack) >= MAX_DEPTH:
                        raise self.limit("groups are nested too deeply.")
                    self.stack.append([self.state, None])
                    self.state = self.state.copy()
                    if self.state.place == "styles":
                        style = {"name": [], "outline": None}
                        self.state.sink, self.state.field = style["name"], style
                        self.styles.setdefault(0, style)
                    fresh, star = True, False
                    if self.drop_next:
                        self.drop_next = False
                        position = self.group_end(position)
                    continue
                if not self.stack:
                    raise self.damaged("a group ends that never began.")
                closer = self.stack[-1][1]
                if len(self.stack) == 1:
                    self.paragraph()
                    self.story.target(0)
                elif closer:
                    closer()
                self.state = self.stack.pop()[0]
                fresh = False
                if not self.stack:
                    return
            elif kind in {1, 2}:
                if self.skip and token[1] != b"bin":
                    self.skip -= 1
                    continue
                if self.raw:
                    self.flush()
                word, value = token[1].decode("ascii"), None if token[2] is None else int(token[2])
                if word == "bin":
                    position = self.binary_end(position, value)
                elif star and word not in _STARRED or fresh and word in _DROPPED:
                    begin, position = position, self.group_end(position)
                    self.dropped(word, begin, position)
                else:
                    self.word(word, value)
                fresh = star = False
            elif kind == 4:
                symbol = token[4]
                if symbol == b"*":
                    star = True
                    continue
                if self.skip:
                    self.skip -= 1
                    continue
                if symbol in b"{}\\":
                    self.raw += symbol
                else:
                    if self.raw:
                        self.flush()
                    if symbol in b"\r\n":
                        self.paragraph()
                    elif symbol in b"~_\t":
                        self.put({b"~": "\u00a0", b"_": "-"}.get(symbol, "\t"))
                fresh = False
        raise self.damaged("the file ends before its last group is closed.")

    def binary_end(self, position: int, size: int | None) -> int:
        """Binary data is skipped by its declared length only where a group really goes on after it."""
        end = position + max(0, size or 0)
        if end >= len(self.data) or self.data[end:end + 1] not in b"}{\\\r\n ":
            raise self.damaged("binary data has a false length.")
        return end

    def group_end(self, position: int) -> int:
        """The place of the `}` that closes the open group."""
        depth = 1
        while token := _SPECIAL.search(self.data, position):
            self.tokens += 1
            if self.tokens > MAX_TOKENS:
                raise self.limit("too many control words.")
            position = token.end()
            if token[0] == b"{":
                depth += 1
            elif token[0] == b"}":
                depth -= 1
                if not depth:
                    return position - 1
            elif binary := _BINARY.match(self.data, position - 1):
                position = self.binary_end(binary.end(), int(binary[1]))
            else:
                position += 1           # an escaped brace, or the first letter of a word
        raise self.damaged("the file ends before its last group is closed.")

    def dropped(self, word: str, begin: int, end: int) -> None:
        if word == "pict":
            self.omitted["image"] += not self.state.in_object
        elif word == "sp":
            self.omitted["image"] += self.data.find(b"\\pict", begin, end) >= 0
        elif word == "annotation":
            self.omitted["comment"] += 1
        elif word.startswith(("header", "footer")):
            text = re.sub(rb"\\[a-zA-Z]+-?[0-9]* ?|\\[^'{}\\]|[{}\s]", b"", self.data[begin:min(end, begin + 100_000)])
            self.omitted[word[:6]] += bool(text)

    # -- text ------------------------------------------------------------------------

    def flush(self) -> None:
        if not self.raw:
            return
        raw, self.raw = bytes(self.raw), bytearray()
        font = self.fonts.get(self.default_font if self.state.font is None else self.state.font, {})
        charset = font.get("charset")
        if charset == 2 and self.state.place == "body":
            text, unknown = symbol_text(raw.decode("latin-1"), "".join(font["name"]).strip(" ;"))
            if self.state.sink is None and not self.state.hidden:
                self.omitted["symbol"] += unknown
        else:
            # Titles and names in the head of the file have no font.
            page = (font.get("page") or _CHARSETS.get(charset, self.page)) if self.state.place == "body" else self.page
            text = raw.decode(_codec(page), "replace")
        self.put(text)

    def put(self, text: str) -> None:
        state = self.state
        self.characters += len(text)
        if self.characters > 2 * MAX_OUTPUT_CHARS:
            raise self.limit("the text is too long.")
        if state.sink is not None:
            state.sink.append(text)
        elif state.place == "body":
            if state.hidden or state.deleted:
                self.omitted["hidden_text" if state.hidden else "deleted_text"] += bool(text.strip())
                return
            runs = self.story.runs
            if runs and runs[-1][1] == state.url and runs[-1][2] == state.shift and len(runs[-1][0]) < 4000:
                runs[-1][0] += text
            else:
                runs.append([text, state.url, state.shift])

    @staticmethod
    def _whole(text: str) -> str:
        """Two \\u words make one character beyond the first plane; half a pair is none."""
        if not re.search("[\ud800-\udfff]", text):
            return text
        return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")

    def paragraph(self, depth: int | None = None) -> None:
        """End the open paragraph in the table depth that its properties, or a cell mark, give."""
        state, story = self.state, self.story
        if state.place != "body":
            return
        if depth is None:
            depth = max(1, min(MAX_TABLE_DEPTH, state.depth)) if state.in_table else 0
        flow = story.target(depth)
        runs, story.runs = story.runs, []
        mark, story.mark = story.mark, None
        after, story.after = story.after, []
        if runs:
            text = self.links.join([(raised(self._whole(text), shift), url) for text, url, shift in runs])
            shown = None if mark is None else " ".join(self._whole("".join(mark)).split())
            level = self._heading(state)
            if level and text.strip():
                if any(char.isalnum() for char in shown or ""):
                    text = f"{shown} {text.strip()}"
                self.first_heading = self.first_heading or text
                flow.heading(level, text)
            elif shown or shown is None and state.listed:
                self.unnumbered = self.unnumbered or shown is None
                flow.item(state.level, shown or "-", text)
            else:
                flow.para(text)
        for box in after:
            flow.extend(box)

    def _heading(self, state: _State) -> int:
        style = self.styles.get(state.style, {})
        outline = state.outline if state.outline is not None else style.get("outline")
        if outline is not None:
            return outline + 1 if 0 <= outline <= 8 else 0
        name = "".join(style.get("name", ())).strip(" ;\r\n").split(";")[0].split(",")[0].strip()
        match = _HEADING_NAME.fullmatch(name)
        return int(match[1]) if match else int(name.lower() in _TITLE_NAMES)

    # -- control words -----------------------------------------------------------------

    def word(self, word: str, value: int | None) -> None:
        state = self.state
        if state.place == "fonts":
            if word == "f":
                font = self.fonts[value or 0] = {"name": []}
                state.sink, state.field = font["name"], font
            elif word in {"fcharset", "cpg"} and isinstance(state.field, dict):
                state.field["charset" if word == "fcharset" else "page"] = value
            return
        if state.place == "styles":
            if word == "s" and state.field:
                self.styles[value or 0] = state.field
            elif word == "outlinelevel" and state.field:
                state.field["outline"] = value
            return
        if state.place == "date":
            if word in {"yr", "mo", "dy"} and value is not None:
                state.field[word] = value
            return
        if state.place == "info":
            if word in self.information:
                state.sink = self.information[word]
            elif word in self.dates:
                state.place, state.field = "date", self.dates[word]
            elif word == "u":
                self._unicode(value)
            return
        if word in _CHARACTERS:
            self.put(_CHARACTERS[word])
        elif handler := _WORDS.get(word):
            handler(self, state, value)

    def _unicode(self, value: int | None) -> None:
        code = (value or 0) & 0xFFFF
        text = chr(code)
        if 0xF020 <= code <= 0xF0FF:
            font = self.fonts.get(self.default_font if self.state.font is None else self.state.font, {})
            text, unknown = symbol_text(text, "".join(font.get("name", ())).strip(" ;"))
            self.omitted["symbol"] += unknown if self.state.sink is None else 0
        elif code < 32:
            text = ""
        self.put(text)
        self.skip = self.state.uc

    def _font_table(self, state, value):
        state.place = "fonts"

    def _style_sheet(self, state, value):
        state.place = "styles"

    def _info(self, state, value):
        state.place, state.sink = "info", []

    def _list_text(self, state, value):
        if self.story.mark is None:
            self.story.mark = []
        state.sink = self.story.mark

    def _field(self, state, value):
        state.field = {"instruction": [], "result": False}
        outer, field = self.stack[-1][0], state.field

        def close():
            self.flush()
            instruction = "".join(field["instruction"]).strip()
            if field["result"] or outer.sink is not None:
                return
            # Two instructions draw characters that no result repeats.
            if circled := re.search(r"\\o(?:\\a[clr])*\s*\(\s*[○〇]\s*,\s*([0-9]{1,2})\s*\)", instruction):
                self.put(number_text(int(circled[1]), "circled"))
            elif symbol := re.match(r'SYMBOL\s+([0-9]{1,3})\b.*?\\f\s*"?([^"\\]+)', instruction, re.I):
                self.put(symbol_text(chr(int(symbol[1])), symbol[2])[0])
            elif instruction.upper().startswith("EQ"):
                self.omitted["equation"] += 1
        self.stack[-1][1] = close

    def _instruction(self, state, value):
        if isinstance(state.field, dict) and "instruction" in state.field:
            state.sink = state.field["instruction"]
        else:
            state.sink = []

    def _result(self, state, value):
        if not isinstance(state.field, dict) or "instruction" not in state.field:
            return
        match = re.match(r'\s*HYPERLINK\s+"([^"]*)"(?:\s+\\l\s+"([^"\s]*)")?', "".join(state.field["instruction"]), re.I)
        if match:
            state.url = web_address(match[1] + ("#" + match[2] if match[2] and "#" not in match[1] else ""))
        field, outer = state.field, self.stack[-1]
        before = self.characters

        def close():
            self.flush()
            field["result"] = self.characters > before
        outer[1] = close

    def _new_story(self, state, story: _Story, close) -> None:
        outer, self.story = self.story, story
        state.sink, state.url, state.place = None, "", "body"
        state.pard()
        state.plain()

        def end():
            self.flush()
            self.paragraph(0)
            self.story = outer
            close(outer, story)
        self.stack[-1][1] = end

    def _footnote(self, state, value):
        hidden = state.hidden or state.deleted

        def close(outer, story):
            if not hidden:
                outer.runs.append([self.notes.add(story.flow), "", 0])
        self._new_story(state, _Story(inline=True), close)

    def _text_box(self, state, value):
        self._new_story(state, _Story(), lambda outer, story: outer.after.append(story.flow))

    def _object(self, state, value):
        self.omitted["object"] += 1
        state.in_object = True

    def _upr(self, state, value):
        self.drop_next = True           # the same text without Unicode comes first

    # -- tables --------------------------------------------------------------------------

    def _definition(self, state) -> _Row:
        depth = max(2, min(MAX_TABLE_DEPTH, state.depth)) if state.place == "nested" else 1
        return self.story.definitions.setdefault(depth, _Row())

    def _row_begins(self, state, value):
        depth = max(2, min(MAX_TABLE_DEPTH, state.depth)) if state.place == "nested" else 1
        self.story.definitions[depth] = _Row()

    def _nested_properties(self, state, value):
        state.place = "nested"

    def _cell_edge(self, state, value):
        row = self._definition(state)
        if len(row.cells) >= MAX_SPAN:
            raise self.limit("a table row has too many cells.")
        row.cells.append((value or 0, row.across, row.down))
        row.across = row.down = ""

    def _cell_ends(self, state, value, depth: int = 1):
        self.cells += 1
        if self.cells > MAX_CELLS:
            raise self.limit("too many table cells.")
        self.paragraph(depth)
        self.story.target(depth)
        table = self.story.tables[-1]
        table.cells.append(table.cell)
        table.cell = Flow(inline=True)

    def _row_ends(self, state, value, depth: int = 1):
        self.story.target(depth)
        table = self.story.tables[-1]
        if table.cells:
            table.rows.append((table.cells, self.story.definitions.get(depth) or _Row()))
            table.cells = []

    def _nested_cell_ends(self, state, value):
        self._cell_ends(state, value, max(2, min(MAX_TABLE_DEPTH, state.depth)))

    def _nested_row_ends(self, state, value):
        self._row_ends(state, value, max(2, min(MAX_TABLE_DEPTH, state.depth)))


def _set(name: str, value=None):
    """A word that sets a property: to its own number, or to `value`; a 0 behind the word switches it off."""
    def handler(reader, state, number):
        setattr(state, name, (number or 0) if value is None else value if number != 0 else type(value)())
    return handler


def _mark(name: str, value: str):
    def handler(reader, state, number):
        setattr(reader._definition(state), name, value)
    return handler


def _plain(reader, state, value):
    state.font = None
    state.plain()


def _page(reader, state, value):
    reader.page = value or 1252


_WORDS = {
    "par": lambda reader, state, value: reader.paragraph(), "sect": lambda reader, state, value: reader.paragraph(),
    "pard": lambda reader, state, value: state.pard(), "plain": _plain, "u": lambda reader, state, value: reader._unicode(value),
    "uc": lambda reader, state, value: setattr(state, "uc", max(0, min(100, value if value is not None else 1))),
    "f": _set("font"), "v": _set("hidden", True), "deleted": _set("deleted", True), "super": _set("shift", 1),
    "sub": _set("shift", -1), "nosupersub": lambda reader, state, value: setattr(state, "shift", 0),
    "s": _set("style"), "outlinelevel": _set("outline"), "ilvl": lambda reader, state, value: setattr(
        state, "level", max(0, min(8, value or 0))),
    "ls": lambda reader, state, value: setattr(state, "listed", bool(value)),
    "intbl": _set("in_table", True), "itap": _set("depth"),
    "ansicpg": _page, "mac": lambda reader, state, value: _page(reader, state, 10000),
    "pc": lambda reader, state, value: _page(reader, state, 437),
    "pca": lambda reader, state, value: _page(reader, state, 850),
    "deff": lambda reader, state, value: setattr(reader, "default_font", value or 0),
    "fonttbl": _Reader._font_table, "stylesheet": _Reader._style_sheet, "info": _Reader._info,
    "listtext": _Reader._list_text, "pntext": _Reader._list_text, "field": _Reader._field,
    "fldinst": _Reader._instruction, "fldrslt": _Reader._result, "footnote": _Reader._footnote,
    "shptxt": _Reader._text_box, "dptxbxtext": _Reader._text_box, "object": _Reader._object, "upr": _Reader._upr,
    "trowd": _Reader._row_begins, "cellx": _Reader._cell_edge, "cell": _Reader._cell_ends, "row": _Reader._row_ends,
    "nestcell": _Reader._nested_cell_ends, "nestrow": _Reader._nested_row_ends,
    "nesttableprops": _Reader._nested_properties,
    "trleft": lambda reader, state, value: setattr(reader._definition(state), "left", value or 0),
    "trhdr": lambda reader, state, value: setattr(reader._definition(state), "header", True),
    "clmgf": _mark("across", "first"), "clmrg": _mark("across", "merged"),
    "clvmgf": _mark("down", "first"), "clvmrg": _mark("down", "merged"),
}


def _date(parts: dict) -> str:
    year, month, day = (parts.get(name, 0) for name in ("yr", "mo", "dy"))
    return f"{year:04}-{month:02}-{day:02}" if 1900 <= year <= 9999 and 1 <= month <= 12 and 1 <= day <= 31 else ""


@bounded("rtf")
def parse_rtf(content: bytes) -> dict:
    """Read a Rich Text document: headings, lists, tables, notes, links and text boxes in the order of the text."""
    begin = re.match(rb"(?:\xef\xbb\xbf)?\s{0,100}(?=\{\\rtf)", content)
    if begin is None:
        raise DocumentParseError("rtf_wrong_format: the file does not begin like RTF.", code="unsupported_format")
    reader = _Reader(content[begin.end():])
    reader.read()
    if reader.unnumbered:
        reader.warnings.append("Some list items carry no shown number in the file and are written with a dash.")
    title, author = (reader._whole("".join(reader.information[name])) for name in ("title", "author"))
    return finish(reader.story.flow, "rtf", notes=reader.notes, links=reader.links, omitted=reader.omitted,
                  warnings=reader.warnings, title=title, heading=reader.first_heading, authors=[author],
                  created=_date(reader.dates["creatim"]), modified=_date(reader.dates["revtim"]))
