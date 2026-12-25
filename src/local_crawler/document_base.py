"""What all document parsers share: their error, output limits, unit ranges, tables and the shape of a result.

A parser is a function `parse(content: bytes, **selection) -> dict` that returns `document_page(...)` or raises
`DocumentParseError`. It never returns an empty document as a success and never drops content silently: what it
cannot render is counted in `omitted`.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from html import escape

from .errors import CrawlerError

MAX_DOCUMENT_PAGES = 3000
MAX_DOCUMENT_CHARS = 6_000_000
MAX_OUTPUT_CHARS = 2_000_000
MAX_SPAN = 1000
PDF_MODES = ("auto", "fast", "ocr")


@dataclass(frozen=True, slots=True)
class PdfOptions:
    """How a PDF is read: "fast" from its text alone, "ocr" from pictures of its pages, "auto" by OCR only where a page
    has no usable text and OCR is installed."""

    mode: str = "auto"
    blocks: bool = False           # also list every block with its place on the page
    seconds: float = 120.0         # for the whole call; the result names the pages that did not fit

    def __post_init__(self):
        if self.mode not in PDF_MODES or not 0 < self.seconds <= 3600:
            raise ValueError("Unknown PDF mode or time limit.")


class DocumentParseError(CrawlerError):
    """The input cannot be safely converted by the lightweight parser."""


class EmptyPDFTextError(DocumentParseError):
    """No non-whitespace text was extracted from the requested PDF pages."""

    code = "pdf_no_extracted_text"

    def __init__(self, page_count: int):
        super().__init__("PDF has no extractable text; it may be scanned and require OCR.")
        self.page_count = page_count


def parse_range(value: str, total: int, *, window_limit: int = 300) -> tuple[int, int, str, bool]:
    """Validate a single 1-based inclusive range, clipping the last unit only."""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,4}(?:-[0-9]{1,4})?", value.strip()):
        raise DocumentParseError("invalid_range: use N or A-B.", code="unsupported")
    fields = value.strip().split("-")
    first, requested_last = int(fields[0]), int(fields[-1])
    if not 1 <= first <= requested_last <= MAX_DOCUMENT_PAGES or requested_last - first + 1 > window_limit:
        raise DocumentParseError(f"invalid_range: range must be within 1-3000 and at most {window_limit} units.",
            code="unsupported")
    if first > total:
        raise DocumentParseError("invalid_range: first unit exceeds document length.", code="unsupported")
    last = min(requested_last, total)
    return first, last, str(first) if first == last else f"{first}-{last}", last != requested_last


def first_run(numbers: Iterable[int], limit: int = 300) -> str | None:
    """The range to ask for next: the first unbroken run of these units. A longer one would read some of them again."""
    left = sorted(set(numbers))
    if not left:
        return None
    last = left[0]
    while last + 1 - left[0] < min(limit, len(left)) and left[last + 1 - left[0]] == last + 1:
        last += 1
    return str(last) if last == left[0] else f"{left[0]}-{last}"


def indexed_blocks(blocks: dict[str, str], total: int, *, kind: str = "Page") -> tuple[str, dict]:
    """Construct exact block offsets with explicit gaps, without parsing generated headings."""
    pieces, index, position, previous = [], {}, 0, 0
    for number in sorted(map(int, blocks)):
        if number > previous + 1:
            gap = f"[{kind}s {previous + 1}-{number - 1} not extracted]"
            pieces.append(gap)
            position += len(gap) + 2
        text = blocks[str(number)]
        index[str(number)] = [position, position + len(text)]
        pieces.append(text)
        position += len(text) + 2
        previous = number
    if previous < total:
        pieces.append(f"[{kind}s {previous + 1}-{total} not extracted]")
    markdown = "\n\n".join(pieces)
    if len(markdown) > MAX_DOCUMENT_CHARS:
        raise DocumentParseError("document_output_limit: merged document exceeds 6,000,000 characters.",
            code="parser_limit")
    return markdown, index


class Output:
    """Markdown blocks under one character limit, so that no parser has to build a huge text before it finds out."""

    def __init__(self, limit: int = MAX_OUTPUT_CHARS):
        self.limit, self.size, self.blocks = limit, 0, []

    def add(self, block: str) -> None:
        block = block.strip("\n")
        if not block.strip():
            return
        self.size += len(block) + (2 if self.blocks else 0)
        if self.size > self.limit:
            raise DocumentParseError(f"Extracted text exceeds the {self.limit:,}-character limit.", code="parser_limit")
        self.blocks.append(block)

    def text(self) -> str:
        return "\n\n".join(self.blocks)


@dataclass(frozen=True, slots=True)
class Cell:
    """One table cell as plain text. A line break inside it is a newline."""

    text: str = ""
    rowspan: int = 1
    colspan: int = 1


def table_markdown(rows: Sequence[Sequence[Cell | str]], *, header: bool = False) -> str:
    """Write one table; each row lists the cells that START in it, as in HTML.

    Merged cells make it an HTML table, because a pipe table would have to invent or drop values. Without merged cells it
    is a pipe table. `header=False` leaves the header line empty instead of claiming that the first row is one.
    """
    table = [[cell if isinstance(cell, Cell) else Cell(cell) for cell in row] for row in rows]
    if not any(cell.text.strip() for row in table for cell in row):
        return ""
    for row in table:
        for cell in row:
            if not (1 <= cell.rowspan <= MAX_SPAN and 1 <= cell.colspan <= MAX_SPAN):
                raise DocumentParseError("invalid_table: invalid cell span.", code="unsupported")
    if any(cell.rowspan > 1 or cell.colspan > 1 for row in table for cell in row):
        lines = ["<table>"]
        for row in table:
            cells = []
            for cell in row:
                span = "".join(f' {name}="{value}"' for name, value in
                               (("rowspan", cell.rowspan), ("colspan", cell.colspan)) if value > 1)
                cells.append(f"<td{span}>" + escape(cell.text.strip(), quote=False).replace("\n", "<br/>") + "</td>")
            lines.append("<tr>" + "".join(cells) + "</tr>")
        return "\n".join([*lines, "</table>"])
    columns = max(len(row) for row in table)
    texts = [[cell.text.strip().replace("\\", "\\\\").replace("|", "\\|").replace("\n", "<br>") for cell in row]
             + [""] * (columns - len(row)) for row in table]
    head = texts.pop(0) if header else [""] * columns
    return "\n".join("| " + " | ".join(row) + " |" for row in (head, ["---"] * columns, *texts))


def document_page(markdown: str, *, engine: str, title: str = "", title_provenance: str | None = None,
                  authors: Iterable[str] = (), published_at: str | None = None, links: Iterable[dict] = (),
                  warnings: Iterable[str] = (), omitted: Mapping[str, int] | None = None, **facts) -> dict:
    """The result of a parser. `omitted` counts what the document has and this text lacks, by kind ("image", "chart", …)."""
    if not markdown.strip():
        raise DocumentParseError(f"{engine}_no_text: no supported body text.", code="empty")
    left_out = {kind: count for kind, count in sorted((omitted or {}).items()) if count}
    notes = list(warnings)
    if left_out:
        notes.append("Not rendered: " + ", ".join(f"{kind} ({count})" for kind, count in left_out.items())
                     + ". Review them in the original document.")
    return {"engine": engine, "markdown": markdown, "title": title, "title_provenance": title_provenance if title else None,
            "authors": list(authors), "published_at": published_at, "links": list(links), "warnings": notes,
            "quality": {"status": "limited" if left_out else "extracted", "method": engine, "text_fidelity_verified": False,
                        "source_completeness_verified": False, "unsupported_elements": left_out}, **facts}
