"""How the pages of a saved PDF were read, whether that answers a new request, and what to tell the reader about OCR.

A parsed PDF says in `page["ocr"]` which pages were read from their picture and which are still unread. `pdf_modes` names
the pages that were read in another mode than "auto": {"ocr": [1, 2]}. Pages that it does not list were read in "auto".
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping
from dataclasses import replace
from functools import lru_cache
import time

from ._parser_workers import run_parser
from .document_base import MAX_DOCUMENT_PAGES, PdfOptions, first_run
from .documents import MAX_PDF_PAGES, document_index, parse_document_bytes
from .errors import CrawlerError
from .ocr import ocr_status
from .ocr_models import MODELS, models_folder

BEST_EFFORT = PdfOptions(seconds=20)        # for a caller that has no time limit of its own
TEXT_ONLY = PdfOptions(mode="fast")


async def read_document(slot, content: bytes, suffix: str, *, pdf: PdfOptions = BEST_EFFORT,
                        deadline: float | None = None, **options) -> dict:
    """`parse_document_bytes` in a parser slot, for a caller that needs the answer before `deadline` (time.monotonic).

    A PDF gives the pages that it has by then; any other document that takes longer fails.
    """
    reading = run_parser(slot, _read, content, suffix, pdf, deadline, size=len(content), **options)
    if deadline is None:
        return await reading
    try:
        async with asyncio.timeout(deadline - time.monotonic()):
            return await reading
    except TimeoutError:
        raise CrawlerError("제한 시간 안에 문서를 읽지 못했습니다.", code="timeout") from None


def _read(content: bytes, suffix: str, pdf: PdfOptions, deadline: float | None, **options) -> dict:
    # The wait for a free parser has counted, and some of the time stays for what follows the parser.
    if deadline is not None:
        pdf = replace(pdf, seconds=max(0.5, min(pdf.seconds, (deadline - time.monotonic()) * 0.9 - 1)))
    page = parse_document_bytes(content, suffix, pdf=pdf, **options)
    if suffix == ".pdf" and page.get("blocks"):
        page["page_sizes"] = pdf_page_sizes(content, {block["page"] for block in page["blocks"]})
    if suffix == ".pdf" and pdf.mode != "auto":
        page["pdf_modes"] = {pdf.mode: _extracted(page)}
    return page


def _extracted(page: Mapping) -> list[int]:
    index = page.get("page_index")
    return sorted(map(int, index)) if isinstance(index, Mapping) else list(range(1, page.get("page_count", 0) + 1))


def answers(page: Mapping, asked: PdfOptions, wanted: Iterable[int] | None) -> bool:
    """Whether a saved PDF is what a reading with these options would give. `wanted`: pages the caller named, if any.

    A page whose OCR did not fit into the time is read again only when it is named: otherwise every
    repetition would start from the first page and end at the same one.
    """
    if asked.blocks:
        return False                        # they are not kept
    pages, modes, ocr = set(_extracted(page) if wanted is None else wanted), page.get("pdf_modes") or {}, page.get("ocr") or {}
    if asked.mode == "ocr" and not pages <= set(modes.get("ocr", ())):
        return False
    if asked.mode == "fast":
        return not pages & {*modes.get("ocr", ()), *ocr.get("pages", ())}
    if asked.mode == "auto":
        if pages & set(modes.get("ocr", ())):
            return False
        quality = page.get("quality") or {}
        if (plain := pages & set(modes.get("fast", ()))) and (
                quality.get("body_usable") is False or plain & set(quality.get("empty_text_pages", ()))):
            return False
    if pages & set(ocr.get("pages_not_read", ())):
        return not ocr_state()["ready"] if ocr.get("status") == "unavailable" else wanted is None
    return True


def merged_reading(previous: Mapping | None, page: Mapping, numbers: Iterable[int]) -> dict:
    """`ocr` and `pdf_modes` of one PDF after the pages `numbers` of `page` replaced those of `previous`."""
    new, before = set(numbers), previous or {}

    def join(old, fresh) -> list[int]:
        return sorted(set(old or ()) - new | set(fresh or ()) & new)

    modes = {mode: found for mode in ("fast", "ocr")
             if (found := join((before.get("pdf_modes") or {}).get(mode), (page.get("pdf_modes") or {}).get(mode)))}
    old, fresh = before.get("ocr") or {}, page.get("ocr") or {}
    done, unread = (join(old.get(key), fresh.get(key)) for key in ("pages", "pages_not_read"))
    result = {"pdf_modes": modes} if modes else {}
    if done or unread:
        source = fresh if set(fresh.get("pages_not_read", ())) & new or not old else old
        status = "done" if not unread else "unavailable" if source.get("status") == "unavailable" and not done else "partial"
        result["ocr"] = {"status": status, "pages": done, "pages_not_read": unread,
                         "reason": source.get("reason", "") if unread else ""}
    return result


def ocr_state() -> dict:
    """`ocr_status` of this computer. It reads 45 MB of model files, so an answer holds until one of them changes."""
    folder, files = models_folder(), []
    for model in MODELS:
        try:
            found = (folder / model.name).stat()
            files.append((found.st_size, found.st_mtime_ns))
        except OSError:
            files.append(None)
    return _checked_state(folder, tuple(files))


@lru_cache(maxsize=4)
def _checked_state(folder, _files: tuple) -> dict:
    return ocr_status(folder)


def page_ranges(numbers: Iterable[int]) -> str:
    """[1, 2, 3, 7] as "1-3, 7"."""
    runs: list[list[int]] = []
    for number in sorted(set(numbers)):
        if runs and number == runs[-1][1] + 1:
            runs[-1][1] = number
        else:
            runs.append([number, number])
    return ", ".join(str(first) if first == last else f"{first}-{last}" for first, last in runs)


def _short(numbers: Iterable[int]) -> str:
    text = page_ranges(numbers)
    return text if len(text) <= 200 else text[:200].rpartition(",")[0] + ", …"


def ocr_summary(page: Mapping) -> dict | None:
    """The facts about OCR for an answer with a size limit. `next_pages` is the range that continues the reading."""
    if not (ocr := page.get("ocr")):
        return None
    unread = ocr["pages_not_read"]
    return {"status": ocr["status"], "pages": _short(ocr["pages"]), "pages_not_read": _short(unread),
            "reason": ocr["reason"], "next_pages": first_run(unread, MAX_PDF_PAGES),
            "notice": ocr_notice(page)}


def ocr_notice(page: Mapping) -> str:
    """One Korean text on what OCR did with this PDF; empty when it was not needed."""
    if not (ocr := page.get("ocr")):
        return ""
    parts = []
    if ocr["pages"]:
        parts.append(f"{_short(ocr['pages'])}쪽은 글자 인식(OCR)으로 읽었습니다. 숫자와 글자가 틀릴 수 있으니 원본과 대조하세요.")
    if ocr["pages_not_read"]:
        parts.append(f"{_short(ocr['pages_not_read'])}쪽의 그림 속 글자는 읽지 못했습니다. {ocr['reason']}".rstrip())
        if ocr["status"] == "partial":
            parts.append("쪽 범위(pages)를 지정해 다시 요청하면 이어서 읽습니다.")
    return " ".join(parts)


def empty_pdf_message(mode: str) -> str:
    """Why nothing could be read from a PDF, and what helps."""
    start = "PDF에서 추출할 텍스트가 없습니다. "
    if mode == "fast":
        return start + "fast 모드는 그림 속 글자를 읽지 않습니다. auto나 ocr 모드를 사용하세요."
    status = ocr_state()
    return start + ("글자 인식(OCR)으로도 제한 시간 안에 읽은 글이 없습니다. 제한 시간을 늘리거나 쪽 범위를 줄여 보세요."
                    if status["ready"] else status["reason"])


def pdf_text_pages(page: Mapping) -> list[tuple[int, int, int]]:
    """(number, start, end) of every extracted page in the Markdown, without its "## Page N" line.

    A Markdown text that was cut at its end gives the pages, or the part of a page, that are left.
    """
    text, found = page.get("markdown", ""), []
    for number, (start, end) in sorted((int(key), span) for key, span in document_index(dict(page)).items()):
        end = min(end, len(text))
        heading = f"## Page {number}"
        if text.startswith(heading, start):
            start = min(start + len(heading), end)
            while start < end and text[start] in "\r\n":
                start += 1
        if start <= end:
            found.append((number, start, end))
    return found


def pdf_facts(page: Mapping, *, most: int | None = None, spans: bool = False) -> dict:
    """What the metadata of an answer say about a PDF; no pages after the first `most`."""
    limit = most or MAX_DOCUMENT_PAGES
    facts = {"numPages": sum(number <= limit for number in _extracted(page)), "totalPages": page.get("page_count")}
    if ocr := page.get("ocr"):
        facts["ocr"] = {"status": ocr["status"], "pages": [n for n in ocr["pages"] if n <= limit],
                        "pagesNotRead": [n for n in ocr["pages_not_read"] if n <= limit], "reason": ocr["reason"]}
    if spans:
        facts["pdfPages"] = [list(row) for row in pdf_text_pages(page) if row[0] <= limit]
    return facts


def pdf_page_sizes(content: bytes, numbers: Iterable[int]) -> dict[int, tuple[float, float]]:
    """Width and height in points of the upright pages, as the boxes of `page["blocks"]` measure them."""
    from io import BytesIO

    from pypdf import PdfReader

    sizes = {}
    try:
        reader = PdfReader(BytesIO(content), strict=False)
        for number in sorted(set(numbers)):
            page = reader.pages[number - 1]
            media, crop = page.mediabox, page.cropbox       # what is visible lies in both
            width = min(media.right, crop.right) - max(media.left, crop.left)
            height = min(media.top, crop.top) - max(media.bottom, crop.bottom)
            if width > 0 < height:
                sizes[number] = tuple(map(float, (height, width) if page.rotation % 180 else (width, height)))
    except Exception:                       # a damaged page tree: the blocks stay without a size
        pass
    return sizes
