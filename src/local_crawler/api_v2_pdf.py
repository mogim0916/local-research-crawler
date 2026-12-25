"""A PDF in the shape of Firecrawl's v2 answers: its pages joined to one text, `pages` and `blocks`."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

_TYPES = {"heading": "section_header", "header": "page_header", "footer": "page_footer", "paragraph": "text",
          "list": "text", "footnote": "text", "code": "text"}        # the others have the same name there


def page_texts(markdown: str, metadata: dict[str, Any]) -> list[tuple[int, str]] | None:
    """(number, text) of every page of a PDF; None for anything else. The spans leave the metadata."""
    spans = metadata.pop("pdfPages", None)
    return None if spans is None else [(number, markdown[start:end]) for number, start, end in spans]


def join_pages(texts: Sequence[tuple[int, str]], *, markers: bool) -> str:
    if not markers:
        return "\n\n".join(text for _, text in texts if text)
    return "".join(text if at == 0 else f"\n\n---\n\n<!-- page {number} -->\n\n{text}"
                   for at, (number, text) in enumerate(texts))


def page_list(texts: Sequence[tuple[int, str]], clean: Callable[[str], str]) -> list[dict[str, Any]]:
    return [{"pageNumber": number, "markdown": clean(text)} for number, text in texts]


def block_list(texts: Sequence[tuple[int, str]], found: Mapping[str, Any], ocr: Mapping[str, Any], markdown: str,
               clean: Callable[[str], str]) -> list[dict[str, Any]]:
    """Every page with its blocks. `markdown` is the text of the answer, into which the spans point."""
    pages = {number: _page(number, found["sizes"].get(str(number)), number in ocr.get("pagesNotRead", ()))
             for number, _ in texts}
    cursor, titled = 0, False
    for block in found["items"]:
        if (page := pages.get(block["page"])) is None:
            continue
        content, kind = clean(block["markdown"]), _TYPES.get(block["type"], block["type"])
        if not titled and block["type"] == "heading" and content.startswith("# "):
            kind, titled = "title", True
        start = markdown.find(content, cursor) if content else -1
        if start >= 0:
            cursor = start + len(content)
        order = len(page["items"])
        page["items"].append({
            "id": f"p{block['page']}.b{order}", "type": kind, "label": block["type"],
            "bbox": _part_of_page(block["box"], page["width"], page["height"]), "content": content,
            "markdownSpan": [start, cursor] if start >= 0 else None, "readingOrder": order,
            "source": "layout_ocr" if block["page"] in ocr.get("pages", ()) else "native_text",
            "confidence": {"layout": None, "ocr": None}})
    return list(pages.values())


def _page(number: int, size: Sequence[float] | None, unread: bool) -> dict[str, Any]:
    width, height = size or (None, None)
    return {"pageNumber": number, "width": width, "height": height, "status": "failed" if unread else "ok", "items": []}


def _part_of_page(box: Sequence[float], width: float | None, height: float | None) -> list[float] | None:
    if not width or not height:
        return None
    return [round(min(1.0, max(0.0, value / whole)), 4)
            for value, whole in zip(box, (width, height, width, height), strict=True)]
