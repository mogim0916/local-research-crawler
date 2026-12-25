"""Text of binary Hangul documents (HWP 5.0); no office program, no rendering, nothing in the file is run or fetched.

Layout of the records and controls: Hancom's "한글문서파일형식 5.0 revision 1.3". Documents that their author locked
(password, distribution, DRM) are refused, never opened some other way.
"""
from __future__ import annotations

from array import array
from collections import Counter
import re
import struct
import sys
from urllib.parse import quote

from ._hwp5_records import (
    CHART, CTRL_HEADER, EQEDIT, FORM, LIST_HEADER, MAX_SECTIONS, MEMO_LIST, OLE, PARA_HEADER, PARA_TEXT, PICTURE,
    TABLE, TEXTART, VIDEO, DocInfo, Record, RecordReader, Streams, damaged, format_number,
    read_docinfo, string, summary_information, too_big, u16, u32, utf16,
)
from ._office_text import literal, table_text
from .document_base import (
    MAX_OUTPUT_CHARS, Cell, DocumentParseError, Output, document_page,
)
from .ole_file import MAGIC, OleFile

MAX_INPUT_BYTES = 64 * 1024 * 1024
MAX_TABLE_SLOTS = 200_000
MAX_LINKS = 2000
MAX_HEADING_CHARS = 150

_HWP3 = b"HWP Document File V3."
_SIGNATURE = b"HWP Document File"
# FileHeader property bits.
_COMPRESSED, _PASSWORD, _DISTRIBUTION, _DRM, _CERTIFICATE, _CERTIFICATE_DRM, _TRACKED = (
    1 << 0, 1 << 1, 1 << 2, 1 << 4, 1 << 8, 1 << 10, 1 << 14)

# Control characters in paragraph text (table 6). The others below 32 occupy eight WCHARs.
_CHARS = {10: "\n", 24: "-", 30: "\u00a0", 31: "\u3000"}
_ONE_WIDE = {0, 10, 13, *range(24, 32)}
_EXTENDED = {1, 2, 3, 11, 12, 14, 15, 16, 17, 18, 21, 22, 23}

_HEADING_STYLE = re.compile(r"(개요|제목)\s*([1-9])?(?![0-9])")
_PATH = re.compile(r"\^(10|[1-9nN])")
_PRIVATE_USE = re.compile("[\ue000-\uf8ff\U000f0000-\U0010fffd]")
# What Markdown would read as markup although the document shows it as text.
_BLOCK_START = re.compile(r"(?m)^(?=#{1,6}(?:\s|$)|>)")


def _control_id(value: int) -> str:
    return value.to_bytes(4, "big").decode("latin-1")


def _lists(records: list[Record]):
    """Yield (list header, its paragraphs) and (None, any other record): paragraphs FOLLOW their header as siblings."""
    header, paragraphs = None, []
    for record in records:
        if record.tag == PARA_HEADER and header is not None:
            paragraphs.append(record)
            continue
        if header is not None:
            yield header, paragraphs
            header, paragraphs = None, []
        if record.tag == LIST_HEADER:
            header = record
        else:
            yield None, record
    if header is not None:
        yield header, paragraphs


def _caption_first(header: Record) -> bool:
    """Captions on the left or above come before their object (table 73)."""
    return len(header.data) >= 12 and u32(header.data, 8) & 3 in (0, 2)


def link_target(command: str) -> str:
    """The address in a hyperlink command ("https\\://…;1;0;0;"), only if it is a web or mail address."""
    address = re.match(r"(?:\\.|[^;\\])*", command, re.S)[0]
    address = re.sub(r"\\(.)", r"\1", address, flags=re.S).strip()
    if not re.match(r"(?i)(?:https?://|mailto:)[^\s]", address):
        return ""
    return quote(address, safe="%/:?&=#@+,;!$'*-._~[]")


class HangulBody:
    """What the binary and the XML form of a Hangul document share: numbering, headings, tables, notes and links."""

    def __init__(self, info: DocInfo):
        self.info = info
        self.omitted: Counter = Counter()
        self.warnings: list[str] = []
        self.counters: dict[int, list] = {}
        self.outline = 0                      # numbering id of the current section's outline
        self.notes: list[tuple[int, list]] = []
        self.note_count = self.chars = self.equations = 0
        self.links: dict[str, str] = {}
        self.odd_numbers = False

    def take(self, text: str) -> str:
        self.chars += len(text)
        if self.chars > MAX_OUTPUT_CHARS:
            raise too_big(f"the text exceeds {MAX_OUTPUT_CHARS:,} characters.")
        return text

    def number(self, value: int, shape: int) -> str:
        text, exact = format_number(value, shape)
        self.odd_numbers |= not exact
        return text

    def mark(self, shape: int) -> tuple[str, int]:
        """The number or bullet of a paragraph, and its outline level (0 if it is no outline paragraph)."""
        head, level, identity = self.info.para_shapes.get(shape, (0, 0, 0))
        if head == 3:
            bullet = self.info.bullets.get(identity)
            return "" if bullet is None else bullet if bullet.strip("\0\uffff ") else "-", 0
        if head == 0:
            return "", 0
        outline = level + 1 if head == 1 else 0
        identity = self.outline if head == 1 else identity
        numbering = self.info.numberings.get(identity)
        if numbering is None or level >= len(numbering.formats):
            return "", outline
        counter = self.counters.setdefault(identity, [None] * len(numbering.formats))
        counter[level] = numbering.starts[level] if counter[level] is None else counter[level] + 1
        counter[level + 1:] = [None] * (len(counter) - level - 1)
        for upper in range(level):
            if counter[upper] is None:
                counter[upper] = numbering.starts[upper]

        def part(index: int) -> str:
            return self.number(counter[index], numbering.shapes[index])

        def expand(match: re.Match) -> str:
            if match[1] in "nN":
                return ".".join(part(index) for index in range(level + 1)) + ("." if match[1] == "N" else "")
            index = int(match[1]) - 1
            if index >= len(counter):
                return ""
            return part(index) if counter[index] is not None else self.number(numbering.starts[index],
                                                                            numbering.shapes[index])

        template = numbering.formats[level]
        if len(template) > 64:
            raise damaged("a numbering format is implausibly long.")
        return _PATH.sub(expand, template).strip(), outline

    def compose(self, written: Paragraph, shape: int, style: int) -> list[str]:
        """The blocks of a paragraph, with its number and heading level at its first run of text."""
        plain = written.plain
        mark, outline = self.mark(shape)
        named = _HEADING_STYLE.match(self.info.styles.get(style, ""))
        level = outline or (int(named[2] or 1) if named else 0)
        written.flush()
        blocks = []
        waiting = bool(mark)
        if mark:
            self.take(mark)
        for is_block, text in written.output:
            if not is_block:
                text = text.strip(" \t\n\u3000\u00a0")
                if not plain:
                    text = _BLOCK_START.sub(r"\\", text)
                if not text:
                    continue
                heading = bool(level) and not plain and "\n" not in text and len(text) <= MAX_HEADING_CHARS
                if waiting:
                    shown = mark if plain else literal(mark)
                    text, waiting = f"{shown} {text}", False
                if heading:
                    text = "#" * min(level, 6) + " " + text
                level = 0
            blocks.append(text)
        if waiting and blocks:                 # the paragraph holds only objects: the number still stands before them
            blocks.insert(0, mark)
        return blocks

    def grid(self, cells: list[tuple], *, repeat_header: bool, plain: bool, read) -> list[str]:
        """A table from cells of (row, column, rowspan, colspan, content); `read(content, plain=…)` gives their blocks."""
        cells = sorted(cells, key=lambda cell: cell[:2])
        if len(cells) == 1:                     # a frame around text, not a table
            return read(cells[0][4], plain=plain)
        if not cells:
            return []
        height = cells[-1][0] + 1
        width = max(cell[1] for cell in cells) + 1
        merged = any(cell[2] > 1 or cell[3] > 1 for cell in cells)
        if len(cells) > MAX_TABLE_SLOTS or height + len(cells) > MAX_TABLE_SLOTS or (
                not merged and height * width > MAX_TABLE_SLOTS):
            raise too_big("a table is too large.")
        rows: list[list] = [[] for _ in range(height)]
        for row, column, rowspan, colspan, content in cells:
            text = "\n".join(read(content, plain=True))
            if not merged:                      # keep every value in its column even if a cell is absent
                rows[row].extend([Cell()] * (column - len(rows[row])))
            rows[row].append(Cell(text, rowspan, colspan))
        if plain:                               # a table inside a cell: its rows as lines, all text kept
            lines = (" | ".join(cell.text.replace("\n", " ") for cell in row) for row in rows)
            return [line for line in lines if line.strip(" |")]
        markdown = table_text(rows, header=repeat_header)
        return [markdown] if markdown else []

    def note(self, blocks: list[str], number: int) -> str:
        self.notes.append((number, blocks))
        return f"[^{number}]"

    def note_blocks(self) -> list[str]:
        """The notes of the section that ends here."""
        blocks = [f"[^{number}]: " + "\n".join(note).replace("\n", "\n    ") for number, note in sorted(self.notes)]
        self.notes.clear()
        return blocks

    def page(self, output: Output, engine: str, facts: dict, sections: int) -> dict:
        """The result; `facts` are the title, author and times of the file."""
        markdown = output.text()
        if self.equations:
            self.warnings.append(f"{self.equations} equation(s) are given as Hangul equation script, not typeset.")
        if self.odd_numbers:
            self.warnings.append("Some automatic numbers are beyond their numbering style and are written in digits.")
        if _PRIVATE_USE.search(markdown):
            self.warnings.append("Private-use characters (old Hangul or symbol fonts) are kept as stored and may not display.")
        return document_page(
            markdown, engine=engine, title=facts.get("title", ""), title_provenance=f"{engine} document information",
            authors=[facts["author"]] if facts.get("author") else [],
            # Documents are started from old templates, so the last saving is what dates the text.
            published_at=facts.get("saved") or facts.get("created"),
            links=[{"url": url, "text": text} for url, text in self.links.items()], warnings=self.warnings,
            omitted=self.omitted, section_count=sections, equation_count=self.equations)


class Paragraph:
    """One paragraph in reading order: runs of inline text, interrupted by the blocks of tables and boxes.

    `plain` is text inside a table cell or a note: no headings, no Markdown tables.
    """

    def __init__(self, body: HangulBody, plain: bool):
        self.body, self.plain = body, plain
        self.output: list[tuple[bool, str]] = []        # (is a block, text)
        self._inline: list[str] = []
        self._fields: list[tuple[int, str]] = []        # (where the field's text starts in `_inline`, link address)

    def text(self, text: str) -> None:
        if text:
            self.body.take(text)
            self._inline.append(text if self.plain else literal(text, lines=False))

    def open_field(self, address: str = "") -> None:
        self._fields.append((len(self._inline), address))

    def close_field(self) -> None:
        if not self._fields:
            return
        start, address = self._fields.pop()
        label = "".join(self._inline[start:])
        if address and label.strip():
            escaped = label.replace("[", "\\[").replace("]", "\\]")
            self._inline[start:] = [f"[{escaped}]({address})"]
            if len(self.body.links) < MAX_LINKS:
                self.body.links.setdefault(address, label.strip())

    def blocks(self, blocks: list[str]) -> None:
        if blocks:
            addresses = [address for _, address in self._fields]
            self.flush()
            self.output.extend((True, block) for block in blocks)
            self._fields.extend((0, address) for address in addresses)

    def flush(self) -> None:
        while self._fields:
            self.close_field()
        text = "".join(self._inline)
        self._inline.clear()
        if text.strip():
            self.output.append((False, text))


class _Body(HangulBody):
    def __init__(self, info: DocInfo):
        super().__init__(info)
        self.memo_fields = self.memo_lists = 0

    def paragraphs(self, records: list[Record], *, plain: bool) -> list[str]:
        return [block for record in records for block in self.paragraph(record, plain=plain)]

    def paragraph(self, record: Record, *, plain: bool) -> list[str]:
        header = record.data
        controls = [child for child in record.children if child.tag == CTRL_HEADER and len(child.data) >= 4]
        used = [False] * len(controls)
        cursor = 0
        written = Paragraph(self, plain)
        text_record = record.child(PARA_TEXT)
        if text_record is not None:
            data = text_record.data
            if len(data) % 2:
                raise damaged("paragraph text has an odd length.")
            units = array("H", data.tobytes())
            if sys.byteorder == "big":
                units.byteswap()
            position = start = 0
            count = len(units)
            while position < count:
                unit = units[position]
                if unit >= 32:
                    position += 1
                    continue
                written.text(utf16(data[2 * start:2 * position]))
                width = 1 if unit in _ONE_WIDE else 8
                if position + width > count:
                    raise damaged("a control character is truncated.")
                if unit in _CHARS:
                    written.text(_CHARS[unit])
                elif unit == 9:
                    written.text("\t")
                elif unit == 4:
                    written.close_field()
                elif unit in _EXTENDED:
                    identity = units[position + 1] | units[position + 2] << 16
                    for index in range(cursor, len(controls)):
                        if u32(controls[index].data, 0) == identity:
                            used[index], cursor = True, index + 1
                            self.place(controls[index], written)
                            break
                    else:
                        self.omitted["missing_control"] += 1
                position += width
                start = position
            written.text(utf16(data[2 * start:]))
        for index, control in enumerate(controls):
            if not used[index]:                # a control without its character still has content
                self.place(control, written)
        return self.compose(written, u16(header, 8), header[10] if len(header) > 10 else -1)

    def place(self, control: Record, written: Paragraph) -> None:
        identity = _control_id(u32(control.data, 0))
        if identity.startswith("%"):
            if identity == "%%me":
                self.memo_fields += 1
            elif identity.startswith("%%*"):
                self.omitted["revision_mark"] += 1
            written.open_field(link_target(string(control.data, 9)[0]) if identity == "%hlk" else "")
            return
        text, blocks = self.control(identity, control, plain=written.plain)
        written.text(text)
        written.blocks(blocks)

    # --- controls ---

    def control(self, identity: str, control: Record, *, plain: bool) -> tuple[str, list[str]]:
        """The inline text and the blocks that one control stands for."""
        data = control.data
        if identity == "tbl ":
            return "", self.table(control, plain=plain)
        if identity == "gso ":
            return "", self.drawing(control, plain=plain)
        if identity == "eqed":
            equation = control.child(EQEDIT)
            script = string(equation.data, 4)[0].strip() if equation is not None else ""
            if not script:
                self.omitted["equation"] += 1
                return "", []
            self.equations += 1
            return f"[수식: {script}]", []
        if identity in ("fn  ", "en  "):
            self.note_count += 1
            number = self.note_count
            body = [block for header, records in _lists(control.children) if header is not None
                    for block in self.paragraphs(records, plain=True)]
            return self.note(body, number), []
        if identity == "atno":
            attributes, value = u32(data, 4), u16(data, 8)
            kind, shape = attributes & 0xF, attributes >> 4 & 0xFF
            if kind in (1, 2):                  # the note's own number: our mark stands for it
                return "", []
            if kind == 0:
                self.omitted["page_number"] += 1
                return "", []
            affixes = [utf16(data[offset:offset + 2]).strip("\0") for offset in (12, 14)]
            return affixes[0] + self.number(value, shape) + affixes[1], []
        if identity == "tdut":                  # ruby: main text, then the text above or below it
            main, offset = string(data, 4)
            sub = string(data, offset)[0]
            return (f"{main}({sub})" if sub else main), []
        if identity == "tcps":                  # overlapping characters
            return string(data, 4)[0], []
        if identity in ("head", "foot"):
            self.omitted["header" if identity == "head" else "footer"] += 1
        elif identity == "tcmt":
            self.omitted["hidden_comment"] += 1
        elif identity == "pgnp":
            self.omitted["page_number"] += 1
        elif identity == "form":
            self.omitted["form_object"] += 1
        elif identity == "secd":
            if any(header is not None and any(item.child(PARA_TEXT) for item in records)
                   for header, records in _lists(control.children)):
                self.omitted["master_page"] += 1
        elif identity not in ("cold", "nwno", "pghd", "pgct", "idxm", "bokm"):
            self.omitted["unknown_control"] += 1
            return "", [block for header, records in _lists(control.children) if header is not None
                        for block in self.paragraphs(records, plain=plain)]
        return "", []

    def table(self, control: Record, *, plain: bool) -> list[str]:
        before, after, cells, repeat_header = [], [], [], False
        found = False
        for header, item in _lists(control.children):
            if header is None:
                if item.tag == TABLE:
                    found, repeat_header = True, bool(u32(item.data, 0) & 4)
            elif not found:                     # a list before the table record is the caption
                (before if _caption_first(header) else after).append(item)
            else:
                data = header.data
                column, row, columns, rows = (u16(data, offset) for offset in (8, 10, 12, 14))
                cells.append((row, column, max(rows, 1), max(columns, 1), item))
        if not found:
            raise damaged("a table has no table record.")
        blocks = [block for records in before for block in self.paragraphs(records, plain=plain)]
        blocks += self.grid(cells, repeat_header=repeat_header, plain=plain, read=self.paragraphs)
        blocks += [block for records in after for block in self.paragraphs(records, plain=plain)]
        return blocks

    def drawing(self, control: Record, *, plain: bool) -> list[str]:
        """Text boxes, text art, captions; pictures, OLE objects and bare shapes are counted."""
        before, middle, after = [], [], []
        seen = [False]

        def walk(records: list[Record], top: bool) -> None:
            for header, item in _lists(records):
                if header is not None:
                    seen[0] = True
                    target = middle if not top else before if _caption_first(header) else after
                    target.extend(self.paragraphs(item, plain=plain))
                    continue
                kind = {PICTURE: "image", OLE: "ole_object", CHART: "chart", VIDEO: "video",
                        FORM: "form_object"}.get(item.tag)
                if kind:
                    self.omitted[kind] += 1
                    seen[0] = True
                elif item.tag == TEXTART:
                    text = string(item.data, 32)[0].strip()
                    if text:
                        seen[0] = True
                        self.take(text)
                        middle.append(text if plain else literal(text, lines=False))
                walk(item.children, False)

        walk(control.children, True)
        if not seen[0]:
            self.omitted["drawing"] += 1
        return before + middle + after

    # --- sections ---

    def section(self, roots: list[Record]) -> list[str]:
        if not roots or roots[0].tag != PARA_HEADER:
            raise damaged("a section does not start with a paragraph.")
        for child in roots[0].children:
            if child.tag == CTRL_HEADER and len(child.data) >= 20 and _control_id(u32(child.data, 0)) == "secd":
                self.outline = u16(child.data, 18)
        body = []
        for index, record in enumerate(roots):
            if record.tag != PARA_HEADER:       # memo texts follow the last paragraph
                rest = [item.tag for item in roots[index:]]
                self.memo_lists += max(rest.count(MEMO_LIST), rest.count(LIST_HEADER))
                break
            body.append(record)
        self.memo_lists += sum(child.tag == MEMO_LIST for record in body for child in record.children)
        return self.paragraphs(body, plain=False) + self.note_blocks()


def _read(content: bytes) -> dict:
    ole = OleFile(content, "hwp")
    if not ole.exists("FileHeader"):
        raise DocumentParseError("hwp_unsupported_format: not a Hangul 5.0 document.", code="unsupported_format")
    header = ole.read("FileHeader") or b""
    if len(header) < 40 or not header.startswith(_SIGNATURE) or header[35] != 5:
        raise DocumentParseError("hwp_unsupported_format: unknown FileHeader signature or version.",
                                 code="unsupported_format")
    flags = u32(header, 36)
    if flags & _DISTRIBUTION:
        raise DocumentParseError("hwp_distribution_locked: a distribution (배포용) document; its author locked it.",
                                 code="encrypted_document")
    if flags & (_PASSWORD | _DRM | _CERTIFICATE | _CERTIFICATE_DRM):
        raise DocumentParseError("hwp_encrypted: password, DRM or certificate protected documents are not opened.",
                                 code="encrypted_document")
    streams = Streams(ole, bool(flags & _COMPRESSED))
    records = RecordReader()
    info = read_docinfo(records.tree(streams.read("DocInfo")))
    sections = 0
    while sections <= MAX_SECTIONS and ole.exists(f"BodyText/Section{sections}"):
        sections += 1
    if sections > MAX_SECTIONS:
        raise too_big("too many sections.")
    if not sections or sections < info.sections:
        raise damaged("a body section is missing.")

    body = _Body(info)
    output = Output()
    for index in range(sections):
        for block in body.section(records.tree(streams.read(f"BodyText/Section{index}"))):
            output.add(block)

    summary = {}
    if ole.exists("\x05HwpSummaryInformation"):
        try:
            summary = summary_information((ole.read("\x05HwpSummaryInformation") or b"")[:1 << 20])
        except (OSError, struct.error):
            body.warnings.append("The document information (title, author, date) is damaged and was not read.")

    if info.tracked_changes or flags & _TRACKED:
        body.omitted["tracked_change"] += 1
        body.warnings.append("The document records tracked changes; the text may include deleted or unaccepted passages.")
    if memos := max(body.memo_fields, body.memo_lists):
        body.omitted["memo"] += memos
    return body.page(output, "hwp5", summary, sections)


def parse_hwp5(content: bytes) -> dict:
    """Read the body of a binary .hwp document: text, tables, notes, numbering; everything left out is counted."""
    if not isinstance(content, bytes) or not content:
        raise DocumentParseError("hwp_invalid_input: expected nonempty bytes.", code="unsupported_format")
    if len(content) > MAX_INPUT_BYTES:
        raise too_big("the file exceeds the input limit.")
    if content.startswith(_HWP3):
        raise DocumentParseError("hwp3_unsupported: the Hangul 3.0 format is not read.", code="unsupported_format")
    if not content.startswith(MAGIC):
        raise DocumentParseError("hwp_unsupported_format: not a binary .hwp file.", code="unsupported_format")
    try:
        return _read(content)
    except DocumentParseError:
        raise
    except Exception as exc:  # hostile input: the field readers may fail in many ways
        raise damaged(f"the file cannot be read ({type(exc).__name__}).") from exc
