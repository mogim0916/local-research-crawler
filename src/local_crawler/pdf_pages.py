"""The text of every page of a PDF from the best reader: by position, by pypdf where that failed, by OCR for scans."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from difflib import SequenceMatcher
import time

from . import ocr, pdf_layout_worker
from ._parser_workers import only_waiting
from .document_base import DocumentParseError, PdfOptions
from .ocr_models import models_folder

LAYOUT_SHARE = 0.7         # of the time; the rest is for the second look, and for OCR what is left


@dataclass(slots=True)
class PdfPage:
    number: int
    text: str = ""
    reader: str = ""       # "pdf_layout", "pypdf" or "ocr"; empty when nothing could read the page
    state: str = ""        # what the layout reader saw: "text", "no_text", "scan" or "broken_text"
    facts: dict = field(default_factory=dict)
    blocks: list[dict] = field(default_factory=list)
    problem: DocumentParseError | None = None

    def fill(self, reader: str, text: str, blocks=()) -> None:
        self.reader, self.text, self.problem = reader, text if text.strip() else "", None
        self.blocks = [{"page": self.number, "type": kind, "box": list(box), "markdown": markdown}
                       for kind, box, markdown in blocks]


def read_pages(content: bytes, first: int, last: int, options: PdfOptions,
               plain_text: Callable[[int], str], *, unlocked: bool = False) -> tuple[list[PdfPage], dict | None]:
    """The pages in order, and the report about OCR if a page needed it.

    `plain_text` is the reader without positions. It works in this process and is asked only for a page that the layout
    reader could not read, or whose own facts say that its text is wrong. `unlocked`: see `_pdf_access`.
    """
    deadline = time.monotonic() + options.seconds
    pages = [PdfPage(number) for number in range(first, last + 1)]
    if options.mode == "ocr":
        return pages, _read_by_ocr(content, pages, deadline, unlocked, must=True)
    layout = pdf_layout_worker.read_layout(content, first, last, seconds=LAYOUT_SHARE * options.seconds,
                                           blocks=options.blocks, unlocked=unlocked)
    begun = any("skipped" not in found["facts"] for found in layout.values())
    for page in pages:
        if (found := layout.get(page.number)) is not None:
            page.state, page.facts = found["text_state"], found["facts"]
            if "skipped" not in page.facts:
                page.fill("pdf_layout", found["markdown"], found["blocks"])
            elif begun and page.facts["skipped"] == "deadline":
                page.problem = _too_late(page)          # the next call reads it with its columns and tables
                continue
        if not page.reader or _doubtful(page):
            _look_again(page, plain_text, deadline)
    scans = [page for page in pages if page.state in ("scan", "broken_text") and page.reader != "pypdf"]
    if options.mode == "fast" or not scans:
        return pages, None
    return pages, _read_by_ocr(content, scans, deadline, unlocked)


def _doubtful(page: PdfPage) -> bool:
    """Whether the layout reader says itself that the page may have other text than it gave."""
    # PDFium shows nothing of a page whose content breaks the rules of the format; text that it saw but that no reader
    # of the page can see is another matter and stays out.
    saw_nothing = page.state == "no_text" and not any(map(page.facts.get, ("hidden_characters", "characters_outside")))
    return (saw_nothing or page.state == "broken_text"
            or page.facts.get("characters_outside", 0) > _letters(page.text))


def _too_late(page: PdfPage) -> DocumentParseError:
    return DocumentParseError(f"pdf_timeout: the time limit ended before page {page.number} was read.", code="timeout")


def _look_again(page: PdfPage, plain_text: Callable[[int], str], deadline: float) -> None:
    if time.monotonic() >= deadline:
        page.problem = page.problem or _too_late(page)
        return
    try:
        text = plain_text(page.number)
    except DocumentParseError as exc:
        page.problem = None if page.reader else exc
        return
    if not page.reader or text.strip() and (not page.text or _letters(text) > 1.1 * _letters(page.text)):
        page.fill("pypdf", text)


def _keep_text(exact: Sequence[dict], read: Sequence[tuple]) -> list[tuple]:
    """What was read from the picture of a page, with the few words that the page has as text in place of their readings."""
    blocks = list(read)
    for item in exact:
        if not item["markdown"].strip():
            continue
        left, top, right, bottom = item["box"]
        around = left - 4, top - 4, right + 4, bottom + 4           # that of a figure is much larger than its words
        again = [i for i, (_, box, text) in enumerate(blocks) if (share := _inside(box, around)) and (
            share > 0.5 and item["type"] != "figure" or _alike(text, item["markdown"]))]
        place = again[0] if again else next((i for i, block in enumerate(blocks) if block[1][1] > top), len(blocks))
        blocks[place:place] = [(item["type"], tuple(item["box"]), item["markdown"])]
        for i in reversed(again):
            del blocks[i + 1]
    return blocks


def _alike(read: str, exact: str) -> bool:
    """Whether one text can be a bad reading of the other."""
    a, b = ("".join(filter(str.isalnum, text)).casefold() for text in (read, exact))
    return len(a) <= 2 * len(b) and SequenceMatcher(None, a, b, autojunk=False).ratio() > 0.5


def _inside(box: Sequence[float], other: Sequence[float]) -> float:
    """The share of the box that lies in the other one."""
    width, height = (min(box[k + 2], other[k + 2]) - max(box[k], other[k]) for k in (0, 1))
    return max(width, 0) * max(height, 0) / max((box[2] - box[0]) * (box[3] - box[1]), 1e-6)


def _letters(text: str) -> int:
    """How many characters are surely text: codes without a meaning are neither letters nor digits."""
    return sum(map(str.isalnum, text))


def _read_by_ocr(content: bytes, pages: list[PdfPage], deadline: float, unlocked: bool, *, must: bool = False) -> dict:
    numbers = [page.number for page in pages]
    status = ocr.ocr_status(models_folder())
    if not status["ready"]:
        if must:
            raise DocumentParseError("ocr_unavailable: " + status["reason"], code="unsupported_format")
        return {"status": "unavailable", "pages": [], "pages_not_read": numbers, "reason": status["reason"]}
    readings, reason = {}, ""
    only_waiting()                          # one page can take seconds, and other documents need no OCR
    try:
        readings = ocr.read_pdf_pages(content, numbers, timeout=deadline - time.monotonic(), unlocked=unlocked)
    except DocumentParseError as exc:
        if must:
            raise
        reason = str(exc)
    for page in pages:
        reading = readings.get(page.number)
        if reading is None:
            continue
        page.facts |= {"ocr_confidence": reading.confidence, "ocr_notes": list(reading.warnings)}
        if reading.lines or not page.reader:
            blocks = _keep_text(page.blocks, reading.blocks) if page.state == "scan" else reading.blocks
            page.fill("ocr", "\n\n".join(text for _, _, text in blocks if text), blocks)
    missing = [number for number in numbers if number not in readings]
    late = time.monotonic() >= deadline
    if missing and not reason:
        reason = "제한 시간 안에 글자를 다 읽지 못했습니다." if late else "글자 인식 프로세스가 이 쪽을 읽지 못했습니다."
    for page in pages:
        if page.number in missing and not page.text:
            page.reader, page.problem = "", DocumentParseError(reason, code="timeout" if late else "parser_limit")
    return {"status": "partial" if missing else "done", "pages": [n for n in numbers if n in readings],
            "pages_not_read": missing, "reason": reason}
