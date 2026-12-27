"""Opt-in views of one HTML extraction. No fetching or archive writes here."""

from functools import lru_cache
from hashlib import sha256
import json
import re
from typing import Literal, get_args
from urllib.parse import unquote, urlsplit

from ._research_document_links import _PRIVATE
from ._table_source import MAX_TABLE_MARKDOWN_CHARS, source_tables
from .html_dom import MAX_LINKS, _DISCLOSURE_END, _DISCLOSURE_START
from .html_visibility import HTML_VISIBILITY_REVISION
from .visual_source import public_archive_url

ScrapeField = Literal["metadata", "links", "tables", "markdown"]
FIELDS = get_args(ScrapeField)
_LIMIT = 48 * 1024
_METADATA = ("title", "authors", "published_at", "updated_at", "engine", "fetched_at")
# Raw source slices are never rewritten. Withhold a slice if it carries
# an absolute URL with userinfo or a query, even across the response boundary.
_URL_RUN = re.compile(r'https?://[^\s<>"]*', re.I)
_INLINE = re.compile(r"(?<![!\\])\[([^\[\]\n\\]{1,200})\]\((https?://[^()\s<>]{1,2048})\)")


_TABLE_TAG = re.compile(r"<table(?=[\s/>])", re.I)
_PROTECTED_TEX = re.compile(
    r"\\\((?:(?!\\[()])[^\n])+\\\)|\\\[[ \t]*\n(?:(?!\\[\[\]])[\s\S])*\\\]"
    r"|\$\$(?:(?!\$\$)[\s\S])+\$\$|(?<![\w$])\$[^\n$]{1,2000}\$(?![\w$])"
)


def _protected_tex(state, silent):
    match = _PROTECTED_TEX.match(state.src, state.pos, state.posMax)
    if match is None:
        return False
    if not silent:
        state.push("code_inline", "code", 0)
    state.pos = match.end()
    return True


@lru_cache(maxsize=1)
def _literal_parser():
    # Supplied in the runtime by FastMCP's Rich requirement and pinned in
    # the Windows lock. No request text lives on the shared parser.
    from markdown_it import MarkdownIt

    parser = MarkdownIt("commonmark")
    parser.inline.ruler.before("escape", "crawler_protected_tex", _protected_tex)
    return parser


def _parsed_tables(markdown):
    if "<" not in markdown or not _TABLE_TAG.search(markdown):
        return ()
    return source_tables(markdown, _literal_parser(), _PROTECTED_TEX)


def _mask_ranges(markdown, ranges):
    if not ranges:
        return markdown
    parts, cursor = [], 0
    for start, end in ranges:
        if end > cursor:
            parts.append(markdown[cursor:start])
            # Keep positions and line boundaries of the stored representation.
            parts.append(re.sub(r"[^\r\n]", " ", markdown[max(cursor, start):end]))
            cursor = end
    parts.append(markdown[cursor:])
    return "".join(parts)


def _private_url(text):
    # Parentheses and apostrophes are legal in paths. Scan each run once,
    # even when many URL prefixes are concatenated in the same word.
    return next((m for m in _URL_RUN.finditer(text) if "?" in m[0] or "@" in m[0]), None)


def validate_fields(fields, pages, images):
    if (not isinstance(fields, list) or not 1 <= len(fields) <= len(FIELDS)
            or any(type(key) is not str or key not in FIELDS for key in fields)
            or len(set(fields)) != len(fields)):
        raise ValueError("Choose distinct fields from metadata, links, tables, markdown.")
    if pages is not None or images:
        raise ValueError("HTML fields cannot be combined with pages or include_source_images.")


def _size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


def _url(raw, *, source=False):
    # Candidate syntax only. The normal network checks still apply when opened.
    if not isinstance(raw, str) or len(raw) > 2048 or re.search(r"[#\\\s]", raw):
        return None
    if "?" in raw and (not source or not re.fullmatch(r"(?:id|page|no|idx)=[0-9]{1,16}", raw.partition("?")[2])):
        return None
    try:
        url = public_archive_url(raw)
        parts = urlsplit(url)
        path = unquote(parts.path, errors="strict")
        if (len(url) > 2048 or not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", parts.hostname)
                or parts.hostname.endswith((".lan", ".home", ".arpa", ".onion"))
                or _PRIVATE.search(path) or re.search(r"[^\w. /()-]", path)):
            return None
        return url
    except ValueError:
        return None


def _metadata(page, omitted):
    result = {}
    for name in _METADATA:
        value = page.get(name)
        items = value if name == "authors" else [value]
        if (not isinstance(items, list) or not 1 <= len(items) <= 20
                or any(not isinstance(v, str) or not v or len(v) > 1000
                       or _private_url(v) or re.search(r"[\ud800-\udfff]", v) for v in items)
                or _size(value) > 1024):
            omitted.append(name)
        else:
            result[name] = value
    return result


def _blocks(text, *, skip_collapsed=False):
    offsets = [0, *(m.end() for m in re.finditer("\n", text)), len(text)]
    collapsed = 0
    for token in _literal_parser().parse(text):
        if skip_collapsed:
            if token.type == "html_block":
                marker = token.content.strip()
                if marker == _DISCLOSURE_START:
                    collapsed += 1
                elif marker == _DISCLOSURE_END and collapsed:
                    collapsed -= 1
            if collapsed:
                continue
        if token.type == "inline" and token.map:
            start, end = token.map
            yield offsets[start], offsets[end], token.children or []


def _links(page, text, omitted):
    raw = page.get("links")
    if not isinstance(raw, list):
        omitted.append("missing_link_inventory")
        return
    inventory = {x for x in raw[:MAX_LINKS] if isinstance(x, str) and len(x) <= 2048}
    if len(raw) >= MAX_LINKS:
        omitted.append("inventory_limit")
    # Require both an extracted anchor target and an unambiguous visible
    # Markdown link in the same source block. Never copy neighboring URLs.
    for start, end, children in _blocks(text, skip_collapsed=True):
        if any(child.type == "html_inline" for child in children):
            continue
        block = text[start:end]
        if len(block) > 16384:
            continue
        matches = list(_INLINE.finditer(block))
        opens = [i for i, child in enumerate(children) if child.type == "link_open"]
        if len(matches) != len(opens):
            continue
        for match, pos in zip(matches, opens, strict=True):
            label, raw_url = match.groups()
            if raw_url not in inventory:
                continue
            url = _url(raw_url)
            if (not url or url not in inventory or children[pos].attrGet("href") != raw_url
                    or pos + 2 >= len(children) or children[pos + 1].type != "text"
                    or children[pos + 1].content != label or children[pos + 2].type != "link_close"
                    or not label.strip() or _PRIVATE.search(label) or re.search(r"[:?@=]", label)):
                continue
            inventory.discard(url)
            item = {"url": url, "label": label, "content_read": False,
                    "start": start + match.start(), "end": start + match.end(),
                    "context_span": [start, end]}
            if len(block) <= 500 and not re.search(r"[:?@=]", block[:match.start()] + block[match.end():]):
                item["context"] = block
            yield item
    if inventory or len(raw) > MAX_LINKS or any(not isinstance(v, str) or len(v) > 2048 for v in raw):
        omitted.append("unsafe_unmatched_or_unrendered_links")


def _pipe_tables(text, omitted):
    """Accept only standalone rectangular Markdown blocks with explicit outer bars."""
    if "|" not in text:
        return
    for start, end, children in _blocks(text):
        block = text[start:end].rstrip("\r\n")
        lines = block.splitlines(keepends=True)
        if len(lines) < 2 or "|" not in lines[0] or not re.fullmatch(r"[ |:\t\r\n-]+", lines[1]):
            continue
        if (len(block) > _LIMIT or "\\" in block or "`" in block or "<" in block
                or any(child.type == "html_inline" for child in children)):
            omitted.append("unsupported_pipe_table")
            continue
        rows, headers, position = [], [], start
        for index, line in enumerate(lines):
            visible = line.strip()
            parts = visible[1:-1].split("|")
            if (not visible.startswith("|") or not visible.endswith("|") or len(parts) > 128
                    or index and len(parts) != len(headers)):
                break
            if index == 1:
                if not all(re.fullmatch(r":?-+:?", value.strip()) for value in parts):
                    break
            else:
                cells, offset = [], position + line.index("|") + 1
                for column, part in enumerate(parts):
                    span = [offset, offset + len(part)]
                    if not index:
                        headers.append(span)
                    cells.append({"span": span, "column": column, "header": not index,
                                  "rowspan": 1, "colspan": 1,
                                  "header_spans": [headers[column]] if index else None})
                    offset = span[1] + 1
                rows.append({"span": [position, position + len(line.rstrip("\r\n"))], "cells": cells})
            position += len(line)
        else:
            yield {"start": start, "end": start + len(block), "source": block,
                   "format": "markdown", "caption_span": None, "rows": rows}
            continue
        omitted.append("unsupported_pipe_table")


def _tables(text, omitted):
    tables = _parsed_tables(text)
    if tables is None:
        omitted.append("table_parse_limit")
        return
    for table in tables:
        start, end = table.span
        if table.withheld or not table.rows or table.quoted:
            omitted.append("uncertain_visibility_or_structure")
            continue
        if end - start > _LIMIT or sum(len(row.cells) for row in table.rows) > 512:
            omitted.append("table_size_limit")
            continue
        layout = table.layout()
        if not layout:
            omitted.append("ambiguous_layout")
            continue
        rows = []
        for row, slots, _ in layout.rows:
            cells = []
            for slot in slots:
                cell = slot.cell
                headers = None if cell.header else layout.applicable(slot)
                cells.append({"span": list(cell.span), "column": slot.left, "header": cell.header,
                              "rowspan": cell.rowspan, "colspan": cell.colspan,
                              "header_spans": None if headers is None else [list(h.cell.span) for h in headers]})
            rows.append({"span": list(row.span), "cells": cells})
        yield {"start": start, "end": end, "format": "html", "source": text[start:end],
               "caption_span": list(table.caption.span) if table.caption else None, "rows": rows}

    yield from _pipe_tables(text, omitted)


def select_fields(page, fields, archive):
    if page.get("historical_source"):
        raise ValueError("Historical HTML cannot supply selected fields. Refresh or inspect read_archive.")
    quality = page.get("quality")
    if (not isinstance(quality, dict) or quality.get("html_visibility_revision") != HTML_VISIBILITY_REVISION
            or archive.stale_html_contract(page)):
        raise ValueError("Selected fields require a current HTML extraction. Use the ordinary document response.")
    text = page["markdown"]
    digest = sha256(text.encode()).hexdigest()
    url = _url(page["url"], source=True)
    stored = archive.get_stored(url, 10**12) if url else None
    saved = bool(stored and stored.get("markdown") == text and not archive.stale_html_contract(stored))
    result = {"url": url, "final_url": _url(page.get("final_url"), source=True), "content_sha256": digest,
              "total_chars": len(text), "archive_saved": saved, "quote_eligible": False,
              "quote_omission_reason": "Inspect the full source, visibility and warnings before quoting.",
              "scope": "Half-open character spans in extracted Markdown. Metadata is unverified page data. "
                       "Only unique simple inline links without queries, complete HTML tables and simple pipe tables are indexed.",
              "omissions": {}, "truncated": False}
    if not url or not result["final_url"]:
        result["omissions"]["source"] = ["missing_or_filtered_url"]
    if saved:
        result["read_archive_hint"] = {"url": url, "expected_content_sha256": digest, "offset": 0}
    if page.get("rendering") == "browser":
        render = page.get("render")
        summary = {}
        if isinstance(render, dict):
            for key in ("options", "settle_reason", "selector_found", "frames_inlined",
                        "frames_omitted", "shadow_roots", "scrolled", "partial", "limits_hit"):
                if key in render and _size(summary | {key: render[key]}) <= 1024:
                    summary[key] = render[key]
        result["rendering"] = "browser"
        if summary:
            result["render"] = summary
    if "metadata" in fields:
        missing = []
        result["metadata"] = _metadata(page, missing)
        result["metadata_source"] = "Extracted page fields, outside Markdown offsets and its SHA-256."
        if missing:
            result["omissions"]["metadata"] = missing
    # Reserve space for omission reports and continuation. Never split a table.
    remaining = _LIMIT - _size(result) - 2048
    parser_limit = (len(text) > MAX_TABLE_MARKDOWN_CHARS or text.count("\n") > 25000
                    or "\r" in text.replace("\r\n", ""))
    count = len(set(fields) - {"metadata"})
    for key, candidates in (("tables", lambda reasons: _tables(text, reasons)),
                            ("links", lambda reasons: _links(page, text, reasons))):
        if key not in fields:
            continue
        omitted = []
        items = result[key] = []
        if parser_limit:
            omitted.append("parser_limit")
        else:
            budget = remaining // count
            for item in candidates(omitted):
                if key == "tables" and _private_url(item["source"]):
                    omitted.append("filtered_url")
                    continue
                if saved:
                    item["read_archive_hint"] = dict(result["read_archive_hint"], offset=item["start"])
                size = _size(item) + 1
                if size > budget or len(items) == 100:
                    omitted.append("response_limit")
                    break
                items.append(item)
                remaining -= size
                budget -= size
        count -= 1
        if omitted:
            result["omissions"][key] = sorted(set(omitted))
    if "markdown" in fields:
        filtered = _private_url(text)
        end = filtered.start() if filtered else len(text)
        low, high = 0, min(end, remaining)
        while low < high:
            mid = (low + high + 1) // 2
            if _size(text[:mid]) <= remaining:
                low = mid
            else:
                high = mid - 1
        result.update(markdown=text[:low], start=0, end=low)
        if low < len(text):
            result["omissions"]["markdown"] = ["response_limit" if low < end else "filtered_url"]
            result["next_offset"] = low
    result["truncated"] = "next_offset" in result or any(reason.endswith("_limit") for reasons in result["omissions"].values()
                              for reason in reasons)
    return result
