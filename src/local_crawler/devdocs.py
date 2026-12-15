"""Static, bounded documentation discovery and exact-source section retrieval.

No model, translation, browser, or external crawling service is invoked. The
caller owns the SafeFetcher and optional archive callbacks. TTLs are in hours.
"""

from __future__ import annotations

import asyncio
from collections import Counter, OrderedDict
import copy
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from functools import lru_cache
import hashlib
import inspect
from importlib.resources import files
import json
import math
import re
import time
import unicodedata
from urllib.parse import parse_qsl, unquote, urljoin, urlsplit
from trafilatura.utils import decode_file

from defusedxml import ElementTree as ET
from .extraction import extract_html_page
from .html_tree import parse_html_tree
from .markdown_source import MARKDOWN_MIMES, markdown_alternates, parse_markdown_source
from .network import normalize_url, url_in_scope
from .document_types import document_suffix, reject_unsupported_binary, attachment_filename
from .documents import parse_document_bytes
from .docc import is_docc_url, parse_docc
from .heritage_api import is_heritage_record_url, parse_heritage_record
from .site_navigation import navigation_links, embedded_documents
from .korean_match import AUXILIARY_WEIGHT, auxiliary_terms, auxiliary_matches
from .query_intent import (PreparedText, build_query_plan, rank_web_candidates,
                           evaluate_document_alignment, section_alignment, intent_diagnostics,
                           matched_query_terms, first_query_match_position, positive_index_text)

ADMISSION_QUERY_ALIASES = {"모집요강": ("모집안내", "모집 안내")}

RESPONSE_BYTES = 48 * 1024
MAX_DISCOVERY_REQUESTS = 8
MAX_DISCOVERY_BYTES = 10 * 1024 * 1024
MAX_LLMS_BYTES = 1024 * 1024
MAX_LLMS_LINKS = 2000
MAX_SITEMAP_URLS = 5000
MAX_SITEMAP_CHILDREN = 5
_TOKEN = re.compile(r"--[\w-]+|[A-Za-z_][\w]*(?:[.:-][\w-]+)*|\d[\d,]*(?:\.\d+)?(?:[MmKk])?|[^\W_]+", re.UNICODE)
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_NUMERIC_MILLION_RE = re.compile(r"(?i)\b1\s+million\b")
_NUMERIC_1M_RE = re.compile(r"(?i)\b1m\b")
_QUOTED_ID_RE = re.compile(r'''([`'"])(--[\w-]+|[A-Za-z_][\w]*(?:[.:-][\w-]+)*)\1''')
_SPLIT_DELIM_RE = re.compile(r"[-_.:/]+")
_HANGUL_TERM_RE = re.compile(r"[가-힣]{2,32}")
_MOJIP_SPACE_RE = re.compile(r"모집\s+안내")
_MILLION_RAW_RE = re.compile(r"\b(?:1\s+million|1m|1,000,000)\b")
_EXT_RE = re.compile(r"\.(?:md|mdx|html?)$", re.I)
_EXCLUDED_PATTERNS = (
    re.compile(r"(?m)^[^\r\n]*(?:__NEXT_DATA__|self\.__next_f|__next_f\.push)[^\r\n]{2048,}"),
    re.compile(r"(?ms)^\s*[\[{][^\n]{2048,}\s*$"),
    re.compile(r"[A-Za-z0-9+/=]{2048,}"),
    re.compile(r"(?m)(?:^\s*(?:[-*+]\s+)?\[[^\]\n]+\]\([^\n]+\)\s*\n){5,}"),
)
_HTML_COMMENT_RE = re.compile(r"<!--.*?(?:-->|$)")
_HTML_TABLE_START_RE = re.compile(r"^ {0,3}<table(?=[\s/>])", re.I)
_HTML_TABLE_TAG_RE = re.compile(r"<(/?)table(?=[\s/>])[^>]*>", re.I)
_MD_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{3,}.*\|")
_ATX_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
_SETEXT_UNDERLINE_RE = re.compile(r"^ {0,3}(={3,}|-{3,})[ \t]*$")
_DOC_LINK_EXT_RE = re.compile(r"\.(?:hwp|xlsx?|pptx?|zip|png|jpe?g|gif|mp4|md|mdx|json|jsonl|txt|xml)$", re.I)
_DOC_TITLE_EXT_RE = re.compile(r"\.(?:pdf|docx|epub|hwpx|hwp)(?:$|[\s)])", re.I)
_DOC_QUERY_EXT_RE = re.compile(r"\.(?:pdf|docx|epub|hwpx|hwp)$", re.I)
_LLMS_LINK_RE = re.compile(r"(?m)^\s*[-*]?\s*\[([^\]]+)\]\(([^\s)]+)\)(?:\s*:\s*(.*))?")
_ADMISSION_YEAR_RE = re.compile(r"(?:20\d{2}(?:학년도|년도|년)?|학년도|년도)")
_ACADEMIC_YEAR_RE = re.compile(r"20\d{2}(?=\s*학년도)")
# Conversational grammar is not a documentation topic. Negations and technical
# identifiers remain searchable; this affects ranking only, never source text.
_QUERY_GRAMMAR = frozenset("a an the and or of to for from with by on in at as is are was were be been being "
    "do does did how what which who when where can could would should i we you your my our me it its "
    "this that these those please have has had will may into through than then there specific particular".split())


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _size(value) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _metadata_projection(value, maximum=1200):
    """Compact tool metadata only; the complete archive evidence is retained."""
    if _size(value) <= maximum:
        return copy.deepcopy(value)
    if isinstance(value, dict):
        result = {"metadata_truncated": True}
        preferred = ("status", "full_text", "limited", "partial", "text_fidelity_verified",
                     "source_completeness_verified", "scientific_validity_verified", "layout_preserved",
                     "ocr_supported", "confidence", "engine", "limitations", "warnings",
                     "pages_total", "pages_extracted", "page_ranges")
        for key in dict.fromkeys((*preferred, *value)):
            if key not in value:
                continue
            remaining = maximum - _size(result) - len(key.encode("utf-8")) - 10
            if remaining < 8:
                break
            candidate = _metadata_projection(value[key], min(350, remaining))
            if isinstance(candidate, dict) and set(candidate) == {"metadata_truncated"}:
                continue
            if _size({**result, key: candidate}) <= maximum:
                result[key] = candidate
        return result
    if isinstance(value, list):
        result = []
        for item in value:
            remaining = maximum - _size(result) - 1
            if remaining < 8 or len(result) >= 32:
                break
            # Structured observations are atomic: preserve text/field/range
            # together rather than replacing them with empty truncation stubs.
            if _size(item) <= remaining:
                result.append(copy.deepcopy(item))
            elif isinstance(item, str):
                candidate = _metadata_projection(item, remaining)
                if _size([*result, candidate]) <= maximum:
                    result.append(candidate)
        return result
    return str(value).encode("utf-8")[:max(0, maximum - 8)].decode("utf-8", errors="ignore") + "…"


def _bounded(result: dict) -> dict:
    """Bound whole records while retaining each section's exact page context."""
    while _size(result) > RESPONSE_BYTES:
        target = next((key for key in ("sites", "entries", "not_selected_candidates", "rejected_pages")
                       if result.get(key)), None)
        page_index = None
        if target is None:
            linked = {(row["url"], row.get("content_sha256")) for row in result.get("sections", [])}
            page_index = next((index for index in range(len(result.get("pages", [])) - 1, -1, -1)
                if (result["pages"][index].get("source_url", result["pages"][index]["url"]),
                    result["pages"][index].get("content_sha256")) not in linked), None)
            target = "pages" if page_index is not None else "sections" if result.get("sections") else None
        if target is None:
            raise ValueError("Documentation response metadata exceeds the response limit.")
        removed = result[target].pop(page_index) if page_index is not None else result[target].pop()
        result["truncated"] = True
        result.setdefault("warnings", [])
        if "response_byte_limit" not in result["warnings"]:
            result["warnings"].append("response_byte_limit")
        if target in {"entries", "sites"}:
            result["next_offset"] = result.get("offset", 0) + len(result[target])
        if "sections" in result:
            result["status"] = "partial"
        if target == "sections":
            result["continue"] = {"url": removed["url"], "offset": removed["char_range"][0]}
    return result


def tokenize(text: str) -> list[str]:
    # Deduplicate while streaming rather than retaining every repeated word of
    # a multi-megabyte page before creating the tiny unique-token dictionary.
    tokens = dict.fromkeys(match.group().casefold() for match in _TOKEN.finditer(text))
    # Numeric equivalence affects only the index/query, never the stored source.
    normalized = _NUMERIC_MILLION_RE.sub("1000000", text)
    normalized = _NUMERIC_1M_RE.sub("1000000", normalized)
    normalized = normalized.replace("1,000,000", "1000000")
    if normalized != text:
        tokens.update(dict.fromkeys(match.group().casefold() for match in _TOKEN.finditer(normalized)))
    return list(tokens)


def _quoted_identifiers(text: str) -> set[str]:
    return {match.group(2).casefold() for match in _QUOTED_ID_RE.finditer(text)}


def _ranking_tokens(text: str, *, preserve=(), normalized: str | None = None,
                    pretokenized: list[str] | None = None) -> list[str]:
    """Retain exact flags/identifiers and add their lexical components.

    For example auto-compact also matches 'auto compact', while --auto-compact
    remains an exact identifier. No stemming or source rewriting is performed.
    """
    text = normalized if normalized is not None else unicodedata.normalize("NFC", text)
    base_tokens = pretokenized if pretokenized is not None else tokenize(text)
    result = []
    for token in base_tokens:
        result.append(token)
        result.extend(part for part in _SPLIT_DELIM_RE.split(token) if part)
    explicit = set(preserve) | _quoted_identifiers(text)
    # Limited Korean substring matching is an index operation; source bytes,
    # section text and char offsets are untouched. No translation or stemming.
    for term in sorted(preserve)[:64]:
        if _HANGUL_TERM_RE.fullmatch(term) and term in text:
            result.append(term)
        elif term == "모집안내" and _MOJIP_SPACE_RE.search(text):
            result.append(term)
    meaningful = [token for token in result if token not in _QUERY_GRAMMAR or token in explicit]
    # Standalone language keywords (is/and/or/...) are legitimate technical
    # queries. Explicit inline-code/quoted identifiers also survive a question.
    return list(dict.fromkeys(meaningful or result))


def _matching_tokens(text, terms, auxiliary=(), *, plan=None, view=None):
    nfc_text = unicodedata.normalize("NFC", text)
    exact_list = tokenize(nfc_text)
    tokens = set(_ranking_tokens(nfc_text, preserve=terms, normalized=nfc_text, pretokenized=exact_list))
    exact = set(exact_list)
    weights = {}
    for match in auxiliary_matches(text, auxiliary):
        for part in match.term.parts:
            if part in terms:
                tokens.add(part)
                if part not in exact:
                    weights[part] = AUXILIARY_WEIGHT
    if plan is not None:
        supported = set(matched_query_terms(text, plan, terms, view=view))
        tokens.difference_update(terms - supported)
        for term in supported:
            tokens.add(term)
            if term not in exact:
                weights[term] = min(weights.get(term, 1), AUXILIARY_WEIGHT)
    return tokens, weights


def rank_candidates(entries: list[dict], query: str) -> list[dict]:
    """Metadata-only BM25; title/path weights favor focused documentation pages."""
    terms = set(_ranking_tokens(query))
    explicit = _quoted_identifiers(query)
    auxiliary = auxiliary_terms(query)
    fields = []
    for row in entries:
        title, title_weights = _matching_tokens(row.get("title", ""), terms, auxiliary)
        description, description_weights = _matching_tokens(row.get("description", ""), terms, auxiliary)
        parts = urlsplit(row["url"])
        path = unquote(parts.path + " " + parts.query)
        path = _EXT_RE.sub("", path)
        location, location_weights = _matching_tokens(path, terms, auxiliary)
        counts = Counter({token: 3 * (token in title) * title_weights.get(token, 1)
                          + (token in description) * description_weights.get(token, 1)
                          + 2 * (token in location) * location_weights.get(token, 1)
                          for token in title | description | location})
        fields.append(counts)
    df = Counter(term for counts in fields for term in terms if counts[term])
    average = sum(sum(counts.values()) for counts in fields) / max(1, len(fields))
    def score(counts):
        length = sum(counts.values())
        total = 0
        for term in terms & counts.keys():
            idf = math.log(1 + (len(fields) - df[term] + .5) / (df[term] + .5))
            frequency = counts[term]
            total += idf * frequency * 2.2 / (frequency + 1.2 * (.25 + .75 * length / max(1, average)))
            if term in explicit:
                total += 2
        return total
    ordered = sorted(zip(entries, fields), key=lambda pair: (-score(pair[1]), pair[0]["url"]))
    # Avoid spending the small read budget on both /guide and /guide.md. These
    # remain separate map entries/URLs, not an asserted canonical identity.
    # Defer another spelling of a path stem until distinct document paths have
    # had a chance to be read.
    first, repeated, stems = [], [], set()
    for row, _ in ordered:
        parts = urlsplit(row["url"])
        stem = (parts.scheme, parts.netloc, _EXT_RE.sub("", parts.path), parts.query)
        if stem in stems:
            repeated.append(row)
        else:
            stems.add(stem)
            first.append(row)
    return first + repeated


def _excluded_ranges(text: str) -> list[tuple[int, int]]:
    """Index-only noise exclusions. The stored Markdown is never rewritten."""
    excluded = []
    for pattern in _EXCLUDED_PATTERNS:
        excluded.extend((m.start(), m.end()) for m in pattern.finditer(text))
    return sorted(excluded)


def _indexed_text(text: str, start: int, end: int, excluded) -> str:
    parts, cursor = [], start
    for left, right in excluded:
        if right <= cursor or left >= end:
            continue
        parts.append(text[cursor:max(cursor, left)])
        cursor = max(cursor, right)
    parts.append(text[min(cursor, end):end])
    return "\n".join(parts)


@dataclass(frozen=True)
class Section:
    start: int
    end: int
    heading_path: tuple[str, ...]
    index_text: str
    code_count: int
    table_count: int


def _protected_blocks(text: str):
    """Line-aligned fence/HTML-table spans and structural counts, source unchanged."""
    spans, fence, depth, start, cursor, code_count, table_count = [], None, 0, 0, 0, 0, 0
    comment = False
    for line in text.splitlines(keepends=True):
        marker = _FENCE.match(line)
        if fence:
            if marker and marker.group(1)[0] == fence[0] and len(marker.group(1)) >= len(fence):
                fence = None
                spans.append((start, cursor + len(line), "code"))
        elif not depth and marker and not comment:
            fence, start = marker.group(1), cursor
            code_count += 1
        else:
            # Outside a raw HTML block, tag literals in prose, inline code,
            # comments and indented code do not begin a Markdown HTML table.
            scan_line = line
            if comment:
                stop = line.find("-->")
                if stop < 0:
                    cursor += len(line)
                    continue
                scan_line, comment = " " * (stop + 3) + line[stop + 3:], False
            if "<!--" in scan_line:
                comments = list(_HTML_COMMENT_RE.finditer(scan_line))
                for match in reversed(comments):
                    if not match.group().endswith("-->"):
                        comment = True
                    scan_line = scan_line[:match.start()] + " " * len(match.group()) + scan_line[match.end():]
            table_line = depth or ("<" in scan_line and _HTML_TABLE_START_RE.match(scan_line))
            tags = _HTML_TABLE_TAG_RE.finditer(scan_line) if table_line else ()
            for tag in tags:
                if tag.group(1) and depth:
                    depth = max(0, depth - 1)
                    if not depth:
                        spans.append((start, cursor + len(line), "table"))
                elif not tag.group(1):
                    if not depth:
                        start = cursor
                    depth += 1
                    table_count += 1
            if not depth and "|" in line and _MD_TABLE_SEP_RE.match(line):
                table_count += 1
        cursor += len(line)
    if fence or depth:
        spans.append((start, len(text), "code" if fence else "table"))
    return spans, code_count, table_count


def _lexical_term_position(text: str, terms: set[str]):
    """Find an index match with its original character position, including NFD."""
    normalized = unicodedata.normalize("NFC", text).casefold()
    exact = next((match.start() for match in _TOKEN.finditer(normalized) if match.group() in terms), None)
    matches = [exact] if exact is not None else []
    for term in sorted(terms)[:64]:
        if _HANGUL_TERM_RE.fullmatch(term):
            found = normalized.find(term)
            if found >= 0:
                matches.append(found)
        if term == "모집안내":
            match = _MOJIP_SPACE_RE.search(normalized)
            if match:
                matches.append(match.start())
    if "1000000" in terms:
        match = _MILLION_RAW_RE.search(normalized)
        if match:
            matches.append(match.start())
    if not matches:
        return None
    target = min(matches)
    if normalized == text:
        return target
    # Map only the prefix preceding the match, one normalization cluster at a
    # time. No normalized copy of every growing prefix or per-character map.
    start, consumed, hangul_state = 0, 0, 0
    for index, char in enumerate(text):
        point = ord(char)
        combines = ((hangul_state == 1 and 0x1161 <= point <= 0x1175)
                    or (hangul_state == 2 and 0x11A8 <= point <= 0x11C2))
        if index > start and (unicodedata.combining(char) or combines):
            hangul_state = hangul_state + 1 if combines else 0
            continue
        if index > start:
            consumed += len(unicodedata.normalize("NFC", text[start:index]).casefold())
            if consumed > target:
                return start
        start = index
        hangul_state = (1 if 0x1100 <= point <= 0x1112 else
                        2 if 0xAC00 <= point <= 0xD7A3 and (point - 0xAC00) % 28 == 0 else 0)
    return start


def _term_position(text: str, terms: set[str], auxiliary=(), *, plan=None):
    lexical = _lexical_term_position(text, terms)
    positions = [match.start for match in auxiliary_matches(text, auxiliary)
                 if terms.intersection(match.term.parts)]
    if lexical is not None:
        positions.append(lexical)
    if plan is not None:
        aligned = first_query_match_position(text, plan, terms)
        if aligned is not None:
            positions.append(aligned)
    return min(positions, default=None)


def _index_sections_full(text: str) -> tuple[list[Section], list[tuple[int, int]]]:
    """ATX/setext headings outside fences. Offsets always address original text."""
    lines = text.splitlines(keepends=True)
    headings, offset, fence = [], 0, None
    previous = None
    protected, _, _ = _protected_blocks(text)
    protected_cursor = 0
    for line in lines:
        while protected_cursor < len(protected) and protected[protected_cursor][1] <= offset:
            protected_cursor += 1
        in_table = (protected_cursor < len(protected) and protected[protected_cursor][0] <= offset
                    and protected[protected_cursor][2] == "table")
        stripped = line.rstrip("\r\n")
        marker = _FENCE.match(stripped)
        if in_table:
            pass
        elif fence:
            if marker and marker.group(1)[0] == fence[0] and len(marker.group(1)) >= len(fence):
                fence = None
        elif marker:
            fence = marker.group(1)
        elif not in_table:
            atx = _ATX_HEADING_RE.match(stripped)
            underline = _SETEXT_UNDERLINE_RE.match(stripped)
            if atx:
                headings.append((offset, len(atx.group(1)), atx.group(2)))
            elif underline and previous and previous[1].strip() and not previous[1].startswith(("#", "|", "-", "*", ">")):
                headings.append((previous[0], 1 if underline.group(1)[0] == "=" else 2, previous[1].strip()))
        previous = None if in_table else (offset, stripped)
        offset += len(line)
    excluded = _excluded_ranges(text)
    sections, path = [], []
    boundaries = [(0, 0, "")] if not headings or headings[0][0] else []
    boundaries.extend(headings)
    for index, (start, level, title) in enumerate(boundaries):
        end = boundaries[index + 1][0] if index + 1 < len(boundaries) else len(text)
        if level:
            path = path[:level - 1]
            path.append(title)
        body = text[start:end]
        indexed = _indexed_text(text, start, end, excluded)
        _, codes, tables = _protected_blocks(body)
        sections.append(Section(start, end, tuple(path), indexed,
                                codes, tables))
    return sections, excluded


def _heading_only(text: str, section: Section) -> bool:
    """A heading whose own section has no text before the next heading (its sub-sections carry it)."""
    if not section.heading_path:
        return False
    lines = text[section.start:section.end].splitlines()
    skip = 2 if len(lines) > 1 and not _ATX_HEADING_RE.match(lines[0]) and _SETEXT_UNDERLINE_RE.match(lines[1]) else 1
    return not any(re.search(r"\w", line) for line in lines[skip:])


def _subtree_ends(rows: list[Section], length: int) -> dict[int, int]:
    """Where each heading's sub-sections end: at the next heading of the same or a higher level."""
    ends = {}
    for index, row in enumerate(rows):
        depth = len(row.heading_path)
        ends[row.start] = next((later.start for later in rows[index + 1:] if len(later.heading_path) <= depth), length)
    return ends


def index_sections(text: str) -> tuple[list[Section], int]:
    """ATX/setext headings outside fences. Offsets always address original text."""
    sections, excluded = _index_sections_full(text)
    return sections, len(excluded)


def _blocks(text: str, start: int, end: int) -> list[tuple[int, int]]:
    """Paragraph blocks, keeping complete code fences and consecutive table rows."""
    protected, _, _ = _protected_blocks(text[start:end])
    protected = [(start + left, start + right) for left, right, _ in protected]
    protected_cursor = 0
    blocks, cursor, block_start, table = [], start, start, False
    for line in text[start:end].splitlines(keepends=True):
        while protected_cursor < len(protected) and protected[protected_cursor][1] <= cursor:
            protected_cursor += 1
        if protected_cursor < len(protected) and protected[protected_cursor][0] <= cursor:
            left, right = protected[protected_cursor]
            if cursor == left:
                if cursor > block_start:
                    blocks.append((block_start, cursor))
                blocks.append((left, right))
            cursor += len(line)
            block_start, table = cursor, False
            continue
        is_table = "|" in line and bool(line.strip())
        if table and not is_table:
            blocks.append((block_start, cursor))
            block_start = cursor
        elif is_table and not table:
            if cursor > block_start:
                blocks.append((block_start, cursor))
                block_start = cursor
        cursor += len(line)
        if not is_table and not line.strip():
            if cursor > block_start:
                blocks.append((block_start, cursor))
            block_start = cursor
        table = is_table
    if cursor > block_start:
        blocks.append((block_start, cursor))
    return blocks


def _leading_paragraph_span(text: str, section: Section, maximum: int) -> tuple[int, int]:
    if section.end - section.start <= maximum:
        return section.start, section.end
    blocks = _blocks(text, section.start, section.end)
    if blocks and blocks[0][1] - section.start <= maximum:
        start = section.start
        end = blocks[0][1]
        for _, right in blocks[1:]:
            if right - start <= maximum:
                end = right
            else:
                break
        return start, end
    return section.start, min(section.end, section.start + maximum)


def _excerpt(text: str, section: Section, terms: set[str], maximum: int, auxiliary=(), *, plan=None,
             allow_unmatched: bool = False, excluded_ranges=None):
    all_excluded = excluded_ranges if excluded_ranges is not None else _excluded_ranges(text)
    exclusions = [(max(section.start, a), min(section.end, b))
                  for a, b in all_excluded if a < section.end and b > section.start]
    if exclusions:
        protected, _, _ = _protected_blocks(text[section.start:section.end])
        for left, right, _ in protected:
            left, right = section.start + left, section.start + right
            exclusions = [(min(a, left), max(b, right)) if a < right and b > left else (a, b)
                          for a, b in exclusions]
        exclusions.sort()
        clean, cursor = [], section.start
        for left, right in exclusions:
            if left > cursor:
                clean.append((cursor, left))
            cursor = max(cursor, right)
        if cursor < section.end:
            clean.append((cursor, section.end))
        scored_spans = []
        for left, right in clean:
            subset = Section(left, right, section.heading_path, text[left:right], 0, 0)
            span = _excerpt(text, subset, terms, maximum, auxiliary, plan=plan,
                            allow_unmatched=allow_unmatched, excluded_ranges=())
            if span:
                match_count = len(terms.intersection(_matching_tokens(text[span[0]:span[1]], terms, auxiliary, plan=plan)[0]))
                if match_count:
                    scored_spans.append((match_count, span))
        best_span = max(scored_spans, key=lambda item: item[0])[1] if scored_spans else None
        if best_span is not None or not allow_unmatched or not clean:
            return best_span
        first_left, first_right = clean[0]
        return _leading_paragraph_span(
            text, Section(first_left, first_right, section.heading_path, text[first_left:first_right], 0, 0), maximum
        )
    if section.end - section.start <= maximum:
        return section.start, section.end
    blocks = _blocks(text, section.start, section.end)
    eligible = [(a, b) for a, b in blocks if b - a <= maximum]
    eligible_scores = [
        (len(terms.intersection(_matching_tokens(text[a:b], terms, auxiliary, plan=plan)[0])), a, b)
        for a, b in eligible
    ]
    if not eligible_scores or not any(score > 0 for score, _, _ in eligible_scores):
        # Ordinary long prose may be clipped. Fences and tables remain indivisible.
        for left, right in blocks:
            body = text[left:right]
            if _protected_blocks(body)[0] or any("|" in line for line in body.splitlines()):
                continue
            found = _term_position(body, terms, auxiliary, plan=plan)
            if found is not None:
                left += max(0, found - maximum // 4)
                return left, min(right, left + maximum)
        if allow_unmatched:
            return _leading_paragraph_span(text, section, maximum)
        return None
    _, start, end = max(eligible_scores, key=lambda item: (item[0], -(item[1] - section.start)))
    for left, right in reversed(blocks):
        if right == start and end - left <= maximum:
            start = left
    for left, right in blocks:
        if left == end and right - start <= maximum:
            end = right
    return start, end


class _Budget:
    def __init__(self, fetcher, *, max_pages=0):
        self.fetcher = fetcher
        self.discovery_requests = 0
        self.page_requests = 0
        self.max_pages = max_pages
        self.bytes = 0
        # bytes is the charged discovery budget, including conservative size
        # failure reservations. Keep known receipt separate from estimates.
        self.downloaded_bytes = 0
        self.estimated_bytes = 0
        self.reasons = []
        self.errors = []

    async def fetch(self, url, scope, *, discovery=False, limit=None, allowed_scopes=None, _seen=None):
        if discovery:
            if self.bytes >= MAX_DISCOVERY_BYTES:
                self.reasons.append("discovery_byte_limit")
                raise ValueError("discovery_byte_limit")
            if self.discovery_requests >= MAX_DISCOVERY_REQUESTS:
                self.reasons.append("discovery_request_limit")
                raise ValueError("discovery_request_limit")
            self.discovery_requests += 1
        else:
            if self.page_requests >= self.max_pages:
                self.reasons.append("page_request_limit")
                raise ValueError("page_request_limit")
            self.page_requests += 1
        request_limit = limit
        if discovery:
            remaining = MAX_DISCOVERY_BYTES - self.bytes
            request_limit = remaining if limit is None else min(limit, remaining)

        def charge(value, *, fallback=0, size_failure=False):
            if not discovery:
                return
            received = max(fallback, getattr(value, "downloaded_bytes", None) or 0)
            reported = getattr(value, "download_charge_bytes", None)
            charged = max(received, reported if reported is not None else (
                request_limit if size_failure else 0))
            self.downloaded_bytes += received
            self.estimated_bytes += charged - received
            self.bytes += charged
            if self.bytes >= MAX_DISCOVERY_BYTES and "discovery_byte_limit" not in self.reasons:
                self.reasons.append("discovery_byte_limit")

        try:
            result = await self.fetcher.fetch(url, scope_prefix=scope, max_bytes=request_limit)
        except ValueError as exc:
            charge(exc, size_failure=_error(exc) == "too_large")
            # SafeFetcher rejects a redirect *before* requesting an out-of-scope
            # target. Only a registry-declared second scope can be tried afresh,
            # with its own robots check and the same public-address safeguards.
            target = getattr(exc, "url", "")
            seen = (_seen or set()) | {url}
            other = next((item for item in (allowed_scopes or [])
                          if target and item != scope and url_in_scope(target, item)), None)
            if "scope" not in str(exc).lower() or not other or target in seen or len(seen) >= 5:
                raise
            return await self.fetch(target, other, discovery=discovery, limit=limit,
                                    allowed_scopes=allowed_scopes, _seen=seen)
        if discovery:
            # Downloaded response bytes consume the aggregate budget even when
            # the individual resource is rejected below. Once exhausted, later
            # discovery attempts must stop before issuing another request.
            charge(result, fallback=len(result.content))
            if self.bytes > MAX_DISCOVERY_BYTES:
                self.reasons.append("discovery_byte_limit")
                raise ValueError("discovery_byte_limit")
        if not url_in_scope(result.url, scope):
            raise ValueError("redirect_out_of_scope")
        if not 200 <= result.status_code < 300:
            raise ValueError("http_error")
        if limit is not None and len(result.content) > limit:
            raise ValueError("too_large")
        return result


def _error(exc) -> str:
    message = str(exc).lower()
    # Parser diagnostics describe the representation, never request budgets.
    if "encrypted" in message:
        return "encrypted_document"
    if message.startswith("unsupported_document_format:"):
        return "unsupported_format"
    if message.startswith(("hwpx_", "docc_", "heritage_")):
        return "parser_limit" if "limit" in message else "unsupported_format"
    if "recognized bot challenge" in message or "recognized browser/human verification" in message:
        return "challenge"
    if "recognized login" in message:
        return "login_required"
    if "access-denied" in message:
        return "access_denied"
    if message.startswith("source_host_stopped"):
        return "source_host_stopped"
    if "robots" in message:
        return "robots_disallowed" if "disallow" in message else "robots_unavailable"
    if "scope" in message:
        return "redirect_out_of_scope"
    if "js_shell" in message:
        return "js_shell"
    if isinstance(exc, TimeoutError) or any(value in message for value in
                                           ("timeout", "timed out", "time limit", "time_limit")):
        return "timeout"
    if "size" in message or "too_large" in message or "download" in message:
        return "too_large"
    if "limit" in message:
        return "budget_exhausted"
    if getattr(exc, "status_code", None) or "http" in message:
        return "http_error"
    return "unsupported" if isinstance(exc, (ValueError, UnicodeError)) else "network_error"


def _clean_link(raw: str, base: str, scopes: list[str]) -> str | None:
    try:
        clean = normalize_url(urljoin(base, raw))
    except ValueError:
        return None
    return clean if any(url_in_scope(clean, scope) for scope in scopes) else None


def _document_link(url: str, title="") -> bool:
    if document_suffix(url, "", b"") or _DOC_LINK_EXT_RE.search(urlsplit(url).path):
        return True
    if _DOC_TITLE_EXT_RE.search(title):
        return True
    try:
        return any(_DOC_QUERY_EXT_RE.search(value)
                   for _, value in parse_qsl(urlsplit(url).query, max_num_fields=100))
    except ValueError:
        return False


async def _discover(budget, root, scopes, hints, query="", *, entries=None):
    entries = entries if entries is not None else []
    seen = set()
    sitemap_count = 0
    def add(raw, title="", description="", source="link", lastmod=None):
        nonlocal sitemap_count
        clean = _clean_link(raw, root, scopes)
        if not clean or clean in seen or len(entries) >= MAX_SITEMAP_URLS + MAX_LLMS_LINKS + 5000:
            return
        if source == "sitemap":
            sitemap_count += 1
            if sitemap_count > MAX_SITEMAP_URLS:
                budget.reasons.append("sitemap_url_limit")
                return
        seen.add(clean)
        entries.append({"url": clean, "title": title[:500], "description": description[:1000],
                        "source": source, "lastmod": lastmod})
    if hints.get("include_root"):
        add(root, hints.get("root_title", ""), hints.get("root_description", ""), source="registered_root")
    for seed in hints.get("seed_urls", [])[:100]:
        if isinstance(seed, dict):
            add(seed.get("url", ""), seed.get("title", ""), seed.get("description", ""), source="registry_seed")
        elif isinstance(seed, str):
            add(seed, source="registry_seed")
    origin = root.split("/", 3)[:3]
    origin = "/".join(origin) + "/"
    llms = hints.get("llms_txt", [urljoin(root.rstrip("/") + "/", "llms.txt"), urljoin(origin, "llms.txt")])
    sitemaps = hints.get("sitemap", [urljoin(origin, "sitemap.xml")])
    for endpoint in dict.fromkeys(llms):
        if budget.discovery_requests >= MAX_DISCOVERY_REQUESTS - 1:
            budget.reasons.append("discovery_request_limit")
            break
        if not url_in_scope(endpoint, origin):
            continue
        try:
            response = await budget.fetch(endpoint, origin, discovery=True, limit=MAX_LLMS_BYTES)
            text = response.content.decode("utf-8-sig", errors="strict")
            count = 0
            for match in _LLMS_LINK_RE.finditer(text):
                count += 1
                if count > MAX_LLMS_LINKS:
                    budget.reasons.append("llms_link_limit")
                    break
                add(urljoin(endpoint, match.group(2)), match.group(1), match.group(3) or "", "llms")
        except Exception as exc:
            budget.errors.append({"url": endpoint, "status": _error(exc), "stage": "llms"})
    if hints.get("robots_sitemap_hints"):
        cached_sitemaps = getattr(budget.fetcher, "cached_sitemaps", None)
        if callable(cached_sitemaps):
            for target in cached_sitemaps(root)[:5]:
                clean = _clean_link(target, root, scopes)
                if clean and url_in_scope(clean, origin) and clean not in sitemaps:
                    sitemaps = [*sitemaps, clean]
    children = []
    for endpoint in dict.fromkeys(sitemaps):
        if budget.discovery_requests >= MAX_DISCOVERY_REQUESTS - 1:
            budget.reasons.append("discovery_request_limit")
            break
        try:
            response = await budget.fetch(endpoint, origin, discovery=True, limit=MAX_DISCOVERY_BYTES)
            xml = ET.fromstring(response.content)
            name = xml.tag.rsplit("}", 1)[-1]
            if name == "sitemapindex":
                locations = [node.text for node in xml.findall("{*}sitemap/{*}loc") if node.text]
                if len(locations) > MAX_SITEMAP_CHILDREN:
                    budget.reasons.append("sitemap_child_limit")
                children.extend(locations[:MAX_SITEMAP_CHILDREN])
            elif name == "urlset":
                for item in xml.findall("{*}url"):
                    add(item.findtext("{*}loc", ""), source="sitemap", lastmod=item.findtext("{*}lastmod"))
            else:
                raise ValueError("unsupported sitemap root")
        except Exception as exc:
            budget.errors.append({"url": endpoint, "status": _error(exc), "stage": "sitemap"})
    for endpoint in dict.fromkeys(children):
        if budget.discovery_requests >= MAX_DISCOVERY_REQUESTS - 1:
            budget.reasons.append("sitemap_child_limit")
            break
        if not url_in_scope(endpoint, origin):
            continue
        try:
            response = await budget.fetch(endpoint, origin, discovery=True, limit=MAX_DISCOVERY_BYTES)
            xml = ET.fromstring(response.content)
            if xml.tag.rsplit("}", 1)[-1] == "sitemapindex":
                budget.reasons.append("sitemap_depth_limit")
                continue
            if xml.tag.rsplit("}", 1)[-1] != "urlset":
                raise ValueError("unsupported sitemap root")
            for item in xml.findall("{*}url"):
                add(item.findtext("{*}loc", ""), source="sitemap", lastmod=item.findtext("{*}lastmod"))
        except Exception as exc:
            budget.errors.append({"url": endpoint, "status": _error(exc), "stage": "sitemap"})
    # Seed links are a fallback and supplement, never unbounded breadth-first crawl.
    followed = {root}
    if budget.discovery_requests < MAX_DISCOVERY_REQUESTS and not _document_link(root):
        try:
            response = await budget.fetch(root, next(scope for scope in scopes if url_in_scope(root, scope)),
                                          discovery=True, limit=MAX_DISCOVERY_BYTES, allowed_scopes=scopes)
            followed.add(response.url)
            reject_unsupported_binary(response.content, response.content_type, response.url, response.headers)
            tree = parse_html_tree(response.content, response.url)
            if tree is None:
                raise ValueError("unsupported HTML index")
            titles = tree.xpath("//title/text()")
            context_title = hints.get("root_title") or (titles[0].strip() if titles else "")
            for node in tree.xpath("//a[@href]")[:5000]:
                target = urljoin(response.url, node.get("href"))
                add(target, " ".join(node.itertext()).strip(),
                    description=context_title if document_suffix(target, "", b"") else "", source="seed_link")
            for row in navigation_links(response.content, response.url):
                add(row["url"], source=row["source"])
            for row in embedded_documents(response.content, response.url):
                add(row["url"], context_title, description=context_title, source=row["source"])
        except Exception as exc:
            budget.errors.append({"url": root, "status": _error(exc), "stage": "seed"})
    # Opt-in bounded link expansion for institutional indexes without a useful
    # sitemap. Query-specific maps get separate cache keys. Every read shares
    # the same eight-request/byte/time budget, scope checks and robots policy.
    depth = min(2, max(0, hints.get("link_depth", 0)))
    frontier = list(entries)
    for level in range(depth):
        next_frontier = []
        ranked = rank_candidates(frontier, query) if query else frontier
        for row in ranked:
            target = row["url"]
            if target in followed or budget.discovery_requests >= MAX_DISCOVERY_REQUESTS:
                continue
            if _document_link(target, row.get("title", "")):
                continue
            followed.add(target)
            scope = next(item for item in scopes if url_in_scope(target, item))
            try:
                response = await budget.fetch(target, scope, discovery=True, limit=MAX_DISCOVERY_BYTES,
                                              allowed_scopes=scopes)
                mime = response.content_type.split(";", 1)[0].strip().lower()
                if mime not in {"text/html", "application/xhtml+xml", ""}:
                    continue
                reject_unsupported_binary(response.content, response.content_type, response.url, response.headers)
                followed.add(response.url)
                tree = parse_html_tree(response.content, response.url)
                if tree is None:
                    raise ValueError("unsupported HTML index")
                titles = tree.xpath("//title/text()")
                context_title = " | ".join(filter(None, [row.get("title", ""), titles[0].strip() if titles else ""]))
                before = len(entries)
                for node in tree.xpath("//a[@href]")[:5000]:
                    link_target = urljoin(response.url, node.get("href"))
                    add(link_target, " ".join(node.itertext()).strip(),
                        description=context_title if document_suffix(link_target, "", b"") else "", source="index_link")
                for item in navigation_links(response.content, response.url):
                    add(item["url"], source=item["source"])
                for item in embedded_documents(response.content, response.url):
                    add(item["url"], context_title, description=context_title, source=item["source"])
                next_frontier.extend(entries[before:])
            except Exception as exc:
                budget.errors.append({"url": target, "status": _error(exc), "stage": "index_link"})
            # Reserve part of the discovery budget for the next depth.
            if len(followed) >= 1 + 2 * (level + 1):
                if any(item["url"] not in followed for item in ranked):
                    budget.reasons.append("index_link_limit")
                break
        frontier = next_frontier
    if depth and frontier and budget.discovery_requests >= MAX_DISCOVERY_REQUESTS:
        budget.reasons.append("discovery_request_limit")
    return entries


async def discover_docs(fetcher, root_url: str, *, scopes=None, discovery=None, query="") -> dict:
    """Standalone bounded discovery for crawl_docs. Does not fetch document bodies."""
    root = normalize_url(root_url)
    scopes = [normalize_url(scope) for scope in (scopes or [root])]
    if not any(url_in_scope(root, scope) for scope in scopes):
        raise ValueError("root_url is outside scopes")
    budget = _Budget(fetcher)
    entries = []
    try:
        async with asyncio.timeout(90):
            await _discover(budget, root, scopes, discovery or {}, query, entries=entries)
    except TimeoutError:
        budget.reasons.append("total_timeout")
    return {"entries": entries, "truncated": bool(budget.reasons),
            "discovery": {"requests": budget.discovery_requests, "bytes": budget.bytes,
                          "downloaded_bytes": budget.downloaded_bytes, "estimated_bytes": budget.estimated_bytes,
                          "errors": budget.errors, "limits_reached": list(dict.fromkeys(budget.reasons))}}


@lru_cache(maxsize=1)
def _packaged_registry_text() -> str:
    return files("local_crawler").joinpath("devdocs_sites.json").read_text(encoding="utf-8")


def _approx_bytes(value) -> int:
    total = 0
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            total += len(item) + 2
        elif isinstance(item, bytes):
            total += len(item) + 3
        elif isinstance(item, dict):
            total += 4
            for k, v in item.items():
                total += (len(k) + 4) if isinstance(k, str) else 16
                if isinstance(v, (str, bytes, dict, list, tuple, Section)):
                    stack.append(v)
                else:
                    total += 16
        elif isinstance(item, (list, tuple)):
            total += 4
            for v in item:
                if isinstance(v, (str, bytes, dict, list, tuple, Section)):
                    stack.append(v)
                else:
                    total += 16
        elif isinstance(item, Section):
            total += 64 + len(item.index_text)
            for h in item.heading_path:
                total += len(h) + 4
        else:
            total += 16
    return total


class _SizedCache(OrderedDict):
    def __init__(self):
        super().__init__()
        self._sizes: dict = {}
        self.total_bytes = 0

    def __setitem__(self, key, value):
        if key in self._sizes:
            self.total_bytes -= self._sizes[key]
        size = _approx_bytes(value)
        self._sizes[key] = size
        self.total_bytes += size
        super().__setitem__(key, value)

    def __delitem__(self, key):
        super().__delitem__(key)
        self.total_bytes -= self._sizes.pop(key, 0)

    def pop(self, key, *args):
        had = key in self
        value = super().pop(key, *args)
        if had:
            self.total_bytes -= self._sizes.pop(key, 0)
        return value

    def popitem(self, last=True):
        key, value = super().popitem(last=last)
        self.total_bytes -= self._sizes.pop(key, 0)
        return key, value

    def setdefault(self, key, default=None):
        if key in self:
            return self[key]
        self[key] = default
        return default

    def update(self, *args, **kwargs):
        for k, v in dict(*args, **kwargs).items():
            self[k] = v

    def clear(self):
        super().clear()
        self._sizes.clear()
        self.total_bytes = 0


class DevDocs:
    def __init__(self, fetcher, *, get_cached=None, save_page=None,
                 extract_html=extract_html_page, max_download_bytes=10 * 1024 * 1024,
                 registry=None, save_original=None, document_semaphore=None, generic_link_depth=0):
        if type(generic_link_depth) is not int or generic_link_depth not in (0, 1):
            raise ValueError("generic_link_depth must be 0 or 1.")
        self.fetcher, self.get_cached, self.save_page = fetcher, get_cached, save_page
        self.extract_html = extract_html
        self.max_download_bytes = max_download_bytes
        self.save_original = save_original
        self.document_semaphore = document_semaphore or asyncio.Semaphore(1)
        self.generic_link_depth = generic_link_depth
        self.registry = registry if registry is not None else json.loads(_packaged_registry_text())["sites"]
        self._pages, self._maps, self._indexes = _SizedCache(), _SizedCache(), _SizedCache()

    def _scope(self, site, root_url):
        entry = None
        if site:
            entry = next((row for row in self.registry if site == row["id"] or site in row.get("aliases", [])), None)
            if entry is None:
                if site in {"web", "primary_sources", "met"}:
                    raise ValueError(f"'{site}' is a research_web discovery source, not a site profile; "
                                     f"use research_web(..., sources=['{site}']).")
                try:
                    host = urlsplit(site if "://" in site else f"https://{site}").hostname or ""
                except ValueError:
                    host = ""
                if "." in host and " " not in site:
                    # A web address passed as a profile id: say which argument takes it.
                    raise ValueError(f"Unknown documentation site: site takes a registered profile id from "
                                     f"map_docs(), not a web address. For {host} use domains=['{host}'] to "
                                     f"narrow discovery, or root_url='https://{host}/' to read inside that site.")
                raise ValueError("Unknown documentation site.")
        if not site and not root_url:
            raise ValueError("Specify site or root_url.")
        scopes = [normalize_url(scope) for scope in entry["scopes"]] if entry else [normalize_url(root_url)]
        root = normalize_url(root_url) if root_url else scopes[0]
        if not any(url_in_scope(root, scope) for scope in scopes):
            raise ValueError("root_url is outside the registered scopes.")
        verified = bool(entry and entry.get("verification", {}).get("status") == "verified"
                        and entry["verification"].get("robots_allowed") is True
                        and entry["verification"].get("sample_query_passed") is True
                        and entry.get("official_basis", {}).get("checked_at"))
        return entry, root, scopes, {"site": entry["id"] if entry else None,
            "root_url": root, "scopes": scopes,
            "official_status": "registry_verified" if verified else "user_supplied_unverified",
            **({"registry_verification": copy.deepcopy(entry.get("verification", {}))} if entry else {}),
            **({"site_kind": entry["kind"], "access_policy": entry.get("access_policy", "check_current_terms"),
                "access_note": entry.get("access_note"), "policy_urls": entry.get("policy_urls", [])}
               if entry and entry.get("kind") else {})}

    @staticmethod
    def _ttl(ttl_hours):
        if type(ttl_hours) is not int or not 0 <= ttl_hours <= 720:
            raise ValueError("ttl_hours must be an integer from 0 to 720.")

    @staticmethod
    def _put(cache, key, value, maximum, *, bytes_limit=16 * 1024 * 1024):
        cache[key] = value
        cache.move_to_end(key)
        if isinstance(cache, _SizedCache):
            while len(cache) > maximum or cache.total_bytes > bytes_limit:
                cache.popitem(last=False)
        else:
            while len(cache) > maximum or sum(len(repr(row)) for row in cache.values()) > bytes_limit:
                cache.popitem(last=False)

    async def _mapping(self, entry, root, scopes, ttl_hours, query=""):
        discovery = copy.deepcopy((entry or {}).get("discovery") or {})
        if entry is None and self.generic_link_depth:
            discovery["link_depth"] = self.generic_link_depth
            discovery["robots_sitemap_hints"] = True
        if (entry or {}).get("access_policy") == "metadata_only":
            candidates = [root, *(entry or {}).get("policy_urls", [])]
            rows = [{"url": url, "title": "", "description": "", "source": "registry_metadata", "lastmod": None}
                    for url in dict.fromkeys(candidates) if _clean_link(url, root, scopes)]
            return {"entries": rows, "truncated": False,
                    "discovery": {"requests": 0, "errors": [], "limits_reached": [],
                                  "metadata_only": True, "note": entry.get("access_note")}}
        focus = query if discovery.get("link_depth") else ""
        key = (root, tuple(scopes), json.dumps(discovery, sort_keys=True, separators=(",", ":")), focus)
        cached = self._maps.get(key)
        if ttl_hours and cached and time.time() - cached[0] < ttl_hours * 3600:
            self._maps.move_to_end(key)
            result = copy.deepcopy(cached[1])
            result["discovery"]["requests"] = 0
            result["discovery"]["cached"] = True
            return result
        result = await discover_docs(self.fetcher, root, scopes=scopes, discovery=discovery, query=focus)
        self._put(self._maps, key, (time.time(), copy.deepcopy(result)), 16)
        return result

    async def map_docs(self, site=None, root_url=None, filter="", limit=100, offset=0, ttl_hours=24):
        self._ttl(ttl_hours)
        if not isinstance(filter, str) or len(filter) > 500 or type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("filter must be <=500 characters; limit must be 1..500.")
        if type(offset) is not int or not 0 <= offset <= 10000:
            raise ValueError("offset must be 0..10000.")
        if not site and not root_url:
            needle = unicodedata.normalize("NFC", filter).casefold().strip()
            matches = [row for row in self.registry if not needle or needle in unicodedata.normalize(
                "NFC", " ".join(str(row.get(key, "")) for key in ("id", "name", "publisher", "kind", "aliases"))).casefold()]
            end = offset + limit
            return _bounded({"sites": copy.deepcopy(matches[offset:end]), "count": len(matches),
                             "total": len(matches), "offset": offset,
                             "next_offset": end if end < len(matches) else None,
                             "truncated": end < len(matches), "status": "ok"})
        entry, root, scopes, scope = self._scope(site, root_url)
        mapped = await self._mapping(entry, root, scopes, ttl_hours, filter)
        terms = set(_ranking_tokens(filter))
        auxiliary = auxiliary_terms(filter)
        rows = [row for row in mapped["entries"] if not terms or terms <= _matching_tokens(
            unquote(row["url"]) + " " + row["title"] + " " + row["description"], terms, auxiliary)[0]]
        end = offset + limit
        return _bounded({"status": "metadata_only" if mapped["discovery"].get("metadata_only") else
                         "partial" if mapped["truncated"] else "ok", "scope": scope,
                         "entries": rows[offset:end], "total": len(rows), "offset": offset,
                         "next_offset": end if end < len(rows) else None,
                         "truncated": mapped["truncated"] or end < len(rows), "discovery": mapped["discovery"]})

    def _cache(self, url, ttl_hours):
        if not ttl_hours:
            return None
        # Window reads can extend the archive after our in-process copy was
        # made. Consult that authoritative snapshot before the memory cache.
        page = self.get_cached(url, ttl_hours) if self.get_cached else None
        if page and page.get("devdocs") and page.get("markdown"):
            digest = _sha(page["markdown"])
            raw_hash = page["devdocs"].get("raw_sha256")
            original_hash = page.get("original", {}).get("sha256")
            profiled_url = page["devdocs"].get("response_url")
            if (page["devdocs"].get("content_sha256", digest) != digest
                    or (raw_hash and original_hash and raw_hash != original_hash)
                    or (profiled_url and profiled_url != page.get("final_url", page.get("url")))):
                self._pages.pop(url, None)
                return None
            fetched = datetime.fromisoformat(page["devdocs"]["retrieved_at"]).timestamp()
            self._put(self._pages, url, (fetched, copy.deepcopy(page)), 32)
            return page
        if page is not None:
            # A fresh non-devdocs acquisition supersedes this cached profile.
            self._pages.pop(url, None)
            return None
        cached = self._pages.get(url)
        if cached and time.time() - cached[0] < ttl_hours * 3600:
            digest = _sha(cached[1]["markdown"])
            if cached[1].get("devdocs", {}).get("content_sha256", digest) != digest:
                self._pages.pop(url, None)
                return None
            self._pages.move_to_end(url)
            return copy.deepcopy(cached[1])
        return None

    async def _page(self, url, scopes, entry, ttl_hours, budget):
        scope = next((scope for scope in scopes if url_in_scope(url, scope)), None)
        if scope is None:
            raise ValueError("URL is outside the requested documentation scope.")
        cached = self._cache(url, ttl_hours)
        if cached:
            # A page acquired under a broader scope may have redirected or
            # selected a canonical representation outside this request's scope.
            final = cached.get("final_url") or url
            if not any(url_in_scope(final, allowed) for allowed in scopes):
                raise ValueError("Cached document is outside the requested documentation scope.")
            canonical = (cached.get("devdocs") or {}).get("canonical_url")
            if canonical and not any(url_in_scope(canonical, allowed) for allowed in scopes):
                # Like a fresh HTML read, cite the in-scope response rather
                # than a broader canonical alias. Preserve the stored evidence.
                cached = copy.deepcopy(cached)
                cached["devdocs"]["canonical_url"] = final
            return cached, "cached"
        alternate = (entry or {}).get("markdown_alternate", {})
        candidates = markdown_alternates(url, scopes, rule=alternate.get("rule") if alternate.get("verified") else None)
        attempts, response, page = [], None, None
        # A URL ending .md is itself an explicit Markdown signal supplied by the caller/map.
        requests = list(dict.fromkeys(candidates + [url]))
        while requests:
            target = requests.pop(0)
            if target in attempts:
                continue
            attempts.append(target)
            try:
                response = await budget.fetch(target, scope, limit=self.max_download_bytes, allowed_scopes=scopes)
                mime = response.content_type.split(";", 1)[0].strip().lower()
                reject_unsupported_binary(response.content, response.content_type, response.url, response.headers)
                suffix = document_suffix(response.url, response.content_type, response.content, response.headers)
                if is_heritage_record_url(response.url):
                    async with self.document_semaphore:
                        page = await asyncio.to_thread(parse_heritage_record, response.content, response.url)
                    break
                if is_docc_url(response.url):
                    async with self.document_semaphore:
                        page = await asyncio.to_thread(parse_docc, response.content, response.url)
                    page["source_links"] = page.get("links", [])
                    page["links"] = [row["url"] for row in page.get("links", [])]
                    page["representation"] = "docc-json-extracted"
                    break
                if suffix:
                    async with self.document_semaphore:
                        page = await asyncio.to_thread(parse_document_bytes, response.content, suffix,
                                                       max_input_bytes=self.max_download_bytes)
                    page["representation"] = "document-extracted"
                    filename = attachment_filename(response.headers)
                    if filename and not page.get("title"):
                        page.update(title=filename, title_provenance="content_disposition_filename_hint")
                    if self.save_original:
                        parameters = inspect.signature(self.save_original).parameters
                        options = {"requested_url": url} if "requested_url" in parameters else {}
                        page["original"] = await asyncio.to_thread(self.save_original, response, suffix, **options)
                    break
                if mime in MARKDOWN_MIMES and (target != url or urlsplit(target).path.endswith(".md")
                                               or mime != "text/plain"):
                    page = parse_markdown_source(response.content, response.content_type, response.url)
                    break
                if mime == "text/plain":
                    page = {"title": response.url.rsplit("/", 1)[-1], "authors": [], "published_at": None,
                            "markdown": decode_file(response.content), "engine": "plain-text",
                            "representation": "text-original", "content_kind": "plain_text", "links": [],
                            "quality": {"status": "extracted", "text_fidelity_verified": False,
                                        "source_completeness_verified": False, "encoding_inferred": True},
                            "warnings": ["Plain text was decoded without inferring author, publication date or claim validity."]}
                    break
                if mime not in {"text/html", "application/xhtml+xml", ""}:
                    raise ValueError("unsupported MIME")
                # Keep a valid static HTML fallback if the signalled MD alternate is invalid.
                fallback = self.extract_html(response.content, response.url)
                if not fallback.get("markdown", "").strip():
                    from .browser import js_shell_candidate
                    raise ValueError("js_shell: empty HTML body" if js_shell_candidate("", response.content) else "empty HTML body")
                fallback.setdefault("representation", "html-extracted")
                links = markdown_alternates(response.url, scopes, headers=response.headers,
                                             html_content=response.content)
                for candidate in links:
                    if candidate not in attempts and candidate not in requests:
                        requests.insert(0, candidate)
                page = fallback
                if requests and budget.page_requests < budget.max_pages:
                    fallback_response = response
                    try:
                        alternate_url = requests.pop(0)
                        alternate_scope = next(item for item in scopes if url_in_scope(alternate_url, item))
                        other = await budget.fetch(alternate_url, alternate_scope, limit=self.max_download_bytes,
                                                   allowed_scopes=scopes)
                        page = parse_markdown_source(other.content, other.content_type, other.url)
                        response = other
                    except Exception as exc:
                        page = fallback
                        response = fallback_response
                        page.setdefault("warnings", []).append("Markdown alternate rejected: " + _error(exc))
                break
            except Exception as exc:
                # Never use alternate requests to bypass policy/HTTP denial.
                if (_error(exc) in {"robots_disallowed", "robots_unavailable", "redirect_out_of_scope", "too_large", "budget_exhausted",
                                    "challenge", "login_required", "access_denied", "source_host_stopped"}
                        or getattr(exc, "status_code", None) in {403, 429}):
                    raise
                if not requests:
                    raise
        if page is None or response is None:
            raise ValueError("unsupported representation")
        obtained = _now()
        from .admissions import admissions_context
        context = admissions_context(page, response.url)
        if context is not None:
            page["admissions_context"] = context
        headers = response.headers
        canonical, anchors = response.url, {}
        if page.get("representation") in {"html-extracted", "html-mediawiki"}:
            try:
                tree = parse_html_tree(response.content, response.url)
                if tree is None:
                    raise ValueError("unsupported HTML anchors")
                for node in tree.xpath("//*[self::h1 or self::h2 or self::h3 or self::h4 or self::h5 or self::h6][@id]"):
                    anchors[" ".join(node.itertext()).strip().rstrip("¶").strip()] = node.get("id")
                for node in tree.xpath("//link[@href]"):
                    if "canonical" in node.get("rel", "").lower().split():
                        canonical = _clean_link(node.get("href"), response.url, scopes) or response.url
            except (ValueError, TypeError):
                pass
        versioning = (entry or {}).get("versioning", {})
        version = {"kind": versioning.get("kind", "unknown"), "value": None, "alias": False}
        if version["kind"] == "rolling_current":
            version["value"] = "rolling_current"
        elif version["kind"] == "path_segment":
            match = re.search(versioning.get("pattern", r"(?!)"), urlsplit(response.url).path)
            if match:
                version.update(value=match.group(1), alias=match.group(1) in versioning.get("aliases", []))
        page.update(url=url, final_url=response.url, fetched_at=obtained, cached=False)
        page["devdocs"] = {"representation": page["representation"], "retrieved_at": obtained,
            "response_url": response.url,
            "http_last_modified": headers.get("last-modified"), "http_etag": headers.get("etag"),
            "content_language": headers.get("content-language"), "content_sha256": _sha(page["markdown"]),
            "raw_sha256": hashlib.sha256(response.content).hexdigest(), "version_label": version,
            "canonical_url": canonical, "anchors": anchors, "attempted_urls": attempts}
        if self.save_page:
            saved = self.save_page(copy.deepcopy(page))
            if isinstance(saved, dict):
                page = saved
                page["devdocs"]["content_sha256"] = _sha(page["markdown"])
        self._put(self._pages, url, (time.time(), copy.deepcopy(page)), 32)
        return page, "read"

    def select_sections(self, loaded, query, *, max_sections=6, max_chars_per_section=4000,
                        plan=None, admission_alias=False, enforce_alignment=True, precomputed_alignments=None,
                        deadline=None, semantic_rerank=False):
        """Rank one shared section corpus without modifying any source text.

        semantic_rerank: a semantic reranker judges the chosen passages next, so the first
        passage of every page with strong or moderate document support gets the lower
        relative floor, whatever its own lexical level. Otherwise a better-matching top page
        would push a related second page out before the reranker sees it.
        """
        plan = plan or build_query_plan(query, scoped=True,
            aliases=ADMISSION_QUERY_ALIASES if admission_alias else None)
        terms = set(plan.core_terms)
        if admission_alias:
            terms.add("모집안내")
        relevant_terms = {term for term in terms if not _ADMISSION_YEAR_RE.fullmatch(term)} if admission_alias else terms
        auxiliary = auxiliary_terms(query)
        explicit_terms = _quoted_identifiers(query)
        warnings, alignments, rejected = [], [], []

        def expired():
            if deadline is not None and time.monotonic() >= deadline:
                if "total_timeout" not in warnings:
                    warnings.append("total_timeout")
                return True
            return False

        accepted, document_context = [], {}
        for page in loaded:
            if expired():
                break
            cached = (precomputed_alignments or {}).get(page["url"], {})
            alignment = copy.deepcopy(cached["alignment"]) if cached.get("content_sha256") == _sha(page["markdown"]) else evaluate_document_alignment(page, plan)
            alignments.append({"url": page["url"], **alignment})
            if enforce_alignment and not alignment["eligible"]:
                rejected.append({"url": page["url"], "title": page.get("title", "")[:600],
                    "reason": alignment["reason"], "matched_terms": alignment["matched_terms"],
                    "missing_terms": alignment["missing_terms"]})
                continue
            accepted.append(page)
            document_context[page["url"]] = alignment
        loaded = accepted
        verified_pool = any(document_context[page["url"]].get("support_level") in {"strong", "moderate"} for page in loaded)
        sections, corpus, continuation = [], [], None
        suppressed, subtree_ends = set(), {}
        for page in loaded:
            if expired():
                break
            if enforce_alignment and verified_pool and document_context[page["url"]].get("support_level") == "weak_unverified":
                suppressed.add(page["url"])
                continue
            key = (page["url"], _sha(page["markdown"]))
            indexed = self._indexes.get(key)
            if indexed is None:
                rows, excluded_ranges = _index_sections_full(page["markdown"])
                excluded_count = len(excluded_ranges)
                indexed = (rows, excluded_count, excluded_ranges)
                self._put(self._indexes, key, indexed, 64)
            else:
                self._indexes.move_to_end(key)
                if len(indexed) == 2:
                    rows, excluded_count = indexed
                    excluded_ranges = None
                else:
                    rows, excluded_count, excluded_ranges = indexed
            subtree_ends[page["url"]] = _subtree_ends(rows, len(page["markdown"]))
            for row in rows:
                if expired():
                    break
                view = PreparedText(row.index_text)
                counts = Counter(match.group().casefold() for match in _TOKEN.finditer(positive_index_text(row.index_text, plan, view=view)))
                tokens, weights = _matching_tokens(row.index_text, terms, auxiliary, plan=plan, view=view)
                for unsupported in terms - tokens:
                    counts.pop(unsupported, None)
                for additional in tokens - set(counts):
                    counts[additional] = 1
                corpus.append((page, row, counts, excluded_count, excluded_ranges, weights, view))
        df = Counter(term for _, _, counts, _, _, _, _ in corpus for term in terms if counts[term])
        average = sum(sum(counts.values()) for _, _, counts, _, _, _, _ in corpus) / max(1, len(corpus))
        scored = []
        for page, section, counts, excluded, excluded_ranges, weights, view in corpus:
            if expired():
                break
            score, matched = 0.0, sorted(terms & set(counts))
            is_decision_rescued = document_context[page["url"]].get("reason") == "decision_semantic_alignment"
            if admission_alias and not relevant_terms.intersection(matched) and not is_decision_rescued:
                continue
            length = sum(counts.values())
            headings = _matching_tokens(" ".join(section.heading_path), terms, auxiliary, plan=plan)[0]
            for term in matched:
                frequency = counts[term]
                idf = math.log(1 + (len(corpus) - df[term] + .5) / (df[term] + .5))
                value = idf * frequency * 2.2 / (frequency + 1.2 * (.25 + .75 * length / max(average, 1)))
                score += value * (2 if term in headings else 1) * weights.get(term, 1)
                if term.startswith("--") or "_" in term or "." in term or term in explicit_terms:
                    score += 2 * weights.get(term, 1)
            if matched:
                alignment = section_alignment(section.index_text, section.heading_path, plan,
                    document_context[page["url"]], token_count=length,
                    protected=bool(section.code_count or section.table_count), view=view)
                if enforce_alignment and not alignment["eligible"]:
                    continue
                score = (score * alignment["score_multiplier"] + alignment["score_bonus"]
                         + min(3.0, document_context[page["url"]]["score"] * .25))
                scored.append((score, page, section, matched, excluded, excluded_ranges, alignment["level"]))
            elif is_decision_rescued and len(section.index_text.strip()) >= 40:
                base_score = 1.0 + min(2.0, document_context[page["url"]]["score"] * .25)
                scored.append((base_score, page, section, matched, excluded, excluded_ranges, "medium"))
        best = max((row[0] for row in scored), default=0)
        ordered = sorted(scored, key=lambda row: -row[0])
        # First give up to two passages per source a chance; fill remaining
        # slots afterwards. All scores use the same cross-document corpus.
        counts, first, overflow = Counter(), [], []
        for item in ordered:
            url = item[1]["url"]
            (first if counts[url] < 2 else overflow).append(item)
            counts[url] += 1
        seen_section_urls = set()
        for score, page, section, matched, excluded, excluded_ranges, section_level in first + overflow:
            if expired():
                break
            is_decision_rescued = document_context[page["url"]].get("reason") == "decision_semantic_alignment"
            if _heading_only(page["markdown"], section):
                # A bare heading (a page title over its sub-sections) is read together with them.
                section = replace(section, end=subtree_ends[page["url"]].get(section.start, section.end))
            verified_first = (
                page["url"] not in seen_section_urls
                and document_context[page["url"]].get("support_level") in {"strong", "moderate"}
                and (semantic_rerank or section_level in {"strong", "medium"})
            )
            allow_rescued_floor = is_decision_rescued and page["url"] not in seen_section_urls and score >= .1
            if (score < max(.1, best * (.15 if verified_first else .25)) and not allow_rescued_floor) or len(sections) >= max_sections:
                continue
            excerpt_terms = relevant_terms
            span = _excerpt(page["markdown"], section, excerpt_terms, max_chars_per_section, auxiliary,
                            plan=plan, allow_unmatched=is_decision_rescued, excluded_ranges=excluded_ranges)
            if span is None:
                warnings.append("oversized_protected_block")
                if continuation is None:
                    for left, right in _blocks(page["markdown"], section.start, section.end):
                        body = page["markdown"][left:right]
                        if (right - left > max_chars_per_section
                                and (_protected_blocks(body)[0] or "|" in body)
                                and excerpt_terms.intersection(_matching_tokens(body, excerpt_terms, auxiliary, plan=plan)[0])):
                            continuation = {"url": page["url"], "offset": left,
                                "reason": "oversized_protected_block", "limited": True,
                                "reader": "read_archive" if self.save_page else "source_url"}
                            break
                continue
            start, end = span
            if any(row["url"] == page["url"] and start < row["char_range"][1] and row["char_range"][0] < end
                   for row in sections):
                continue  # already shown inside a heading read with its sub-sections
            text = page["markdown"][start:end]
            _, codes, tables = _protected_blocks(text)
            excerpt_alignment = section_alignment(text, section.heading_path, plan,
                document_context[page["url"]], token_count=len(_TOKEN.findall(text)),
                protected=bool(codes or tables))
            if is_decision_rescued:
                if enforce_alignment and not excerpt_alignment["eligible"] and (
                    excerpt_alignment["matched_terms"] or excerpt_alignment["denied_only_terms"]
                ):
                    continue
            else:
                if enforce_alignment and not excerpt_alignment["eligible"]:
                    continue
                if admission_alias and not relevant_terms.intersection(_matching_tokens(text, relevant_terms, auxiliary, plan=plan)[0]):
                    continue
                resolved_excluded = excluded_ranges if excluded_ranges is not None else _excluded_ranges(page["markdown"])
                if not terms.intersection(_matching_tokens(_indexed_text(page["markdown"], start, end,
                                                                  resolved_excluded), terms, auxiliary, plan=plan)[0]):
                    continue
            meta = copy.deepcopy(page["devdocs"])
            anchors = meta.pop("anchors", {})
            meta.pop("attempted_urls", None)
            anchor = anchors.get(section.heading_path[-1]) if section.heading_path else None
            if admission_alias:
                kinds = ["admissions_guide_alias"] if "모집안내" in (
                    _ranking_tokens(text, preserve={"모집안내"})) and "모집요강" not in (
                    _ranking_tokens(text, preserve={"모집요강"})) else (
                        ["query_terms"] if terms.intersection(_ranking_tokens(text, preserve=terms)) else [])
            else:
                kinds = ["query_terms"] if terms.intersection(_ranking_tokens(text, preserve=terms)) else []
            kinds.extend(sorted({match.term.kind for match in auxiliary_matches(text, auxiliary)
                                 if terms.intersection(match.term.parts)}))
            sections.append({"url": page["url"], "text": text, "heading_path": list(section.heading_path),
                "char_range": [start, end], "section_char_range": [section.start, section.end],
                "score": round(score, 4), "matched_terms": matched, "excluded_regions": excluded,
                "intent_alignment": {"level": ("medium" if is_decision_rescued and not excerpt_alignment["matched_terms"]
                                               else excerpt_alignment["level"]),
                                     "document_level": document_context[page["url"]]["level"]},
                "code_count": codes,
                "table_count": tables,
                "truncated": start != section.start or end != section.end,
                "continue": {"url": page["url"], "offset": end} if end < section.end else None,
                "academic_years": sorted(set(_ACADEMIC_YEAR_RE.findall(text))),
                "match_kinds": kinds,
                "table_structure": "not_reconstructed" if page.get("engine") == "pypdf" else "source_extraction",
                "anchor": {"verified": bool(anchor), "id": anchor}, **meta})
            seen_section_urls.add(page["url"])
        selected_urls = {section["url"] for section in sections}
        omitted = [{"url": page["url"], "reason": (
            "suppressed_by_verified_pool" if page["url"] in suppressed else
            "selection_timeout" if "total_timeout" in warnings else "no_selected_section"),
            "alignment_reason": document_context[page["url"]]["reason"],
            "support_level": document_context[page["url"]]["support_level"]}
            for page in loaded if page["url"] not in selected_urls]
        return {"sections": sections, "continue": continuation, "warnings": warnings,
                "alignments": alignments, "rejected_pages": rejected, "omitted_pages": omitted}

    async def query_docs(self, query, site=None, root_url=None, urls=None, max_pages=5,
                         max_sections=6, max_chars_per_section=4000, ttl_hours=24, *,
                         context=None, must_include=None, exclude_terms=None, entity_type="any"):
        self._ttl(ttl_hours)
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 2000:
            raise ValueError("query must contain 1..2000 characters.")
        for name, value, lower, upper in (("max_pages", max_pages, 1, 8), ("max_sections", max_sections, 1, 10),
                                          ("max_chars_per_section", max_chars_per_section, 500, 12000)):
            if type(value) is not int or not lower <= value <= upper:
                raise ValueError(f"{name} must be {lower}..{upper}.")
        if urls is not None and (not isinstance(urls, list) or not 1 <= len(urls) <= 10
                                 or not all(isinstance(url, str) for url in urls)):
            raise ValueError("urls must be a list of 1..10 URLs.")
        entry, root, scopes, scope = self._scope(site, root_url)
        plan = build_query_plan(query, context=context, must_include=must_include,
            exclude_terms=exclude_terms, entity_type=entity_type, scoped=True,
            aliases=ADMISSION_QUERY_ALIASES if (entry or {}).get("kind") == "admissions" else None)
        enforce = bool(context or must_include or exclude_terms or entity_type != "any" or entry is None)
        if (entry or {}).get("access_policy") == "metadata_only":
            mapped = await self._mapping(entry, root, scopes, ttl_hours, query)
            return {"status": "metadata_only", "scope": scope, "discovery": mapped["discovery"],
                    "pages": [], "sections": [], "not_selected_candidates": mapped["entries"],
                    "truncated": False, "warnings": [entry.get("access_note", "Review current access policy.")]}
        terms = set(_ranking_tokens(query))
        admission_alias = bool((entry or {}).get("kind") == "admissions" and "모집요강" in terms)
        if admission_alias:
            terms.add("모집안내")
        budget, mapped, page_rows, candidates = _Budget(self.fetcher, max_pages=max_pages), {}, [], []
        loaded, warnings = [], []
        try:
            async with asyncio.timeout(90):
                if urls is not None:
                    candidates = []
                    for raw in urls:
                        clean = _clean_link(raw, root, scopes)
                        if clean is None:
                            raise ValueError("Requested URL is outside the documentation scope.")
                        if clean not in [item["url"] for item in candidates]:
                            candidates.append({"url": clean, "title": "", "description": ""})
                else:
                    mapped = await self._mapping(entry, root, scopes, ttl_hours, query)
                    candidates = mapped["entries"]
                    candidates = rank_candidates(candidates, query + (" 모집안내" if admission_alias else ""))
                    if enforce:
                        candidates, _ = rank_web_candidates(candidates, plan, use_provider_prior=False)
                targets = [row for row in candidates if not enforce or urls is not None
                           or row.get("intent_alignment", {}).get("eligible", True)]
                for candidate in targets[:max_pages]:
                    url = candidate["url"]
                    try:
                        page, status = await self._page(url, scopes, entry, ttl_hours, budget)
                        meta = copy.deepcopy(page["devdocs"])
                        meta.pop("anchors", None)
                        meta.pop("attempted_urls", None)
                        age = max(0, time.time() - datetime.fromisoformat(meta["retrieved_at"]).timestamp())
                        page_rows.append({"url": url, "final_url": page.get("final_url", url), "status": status,
                                          **({"source_url": page["url"]} if page["url"] != url else {}),
                                          "cache_age_seconds": round(age, 3), "warnings": page.get("warnings", []),
                                          **({"document_coverage": _metadata_projection(page["coverage"])} if "coverage" in page else {}),
                                          **({"extraction_quality": _metadata_projection(page["quality"])} if "quality" in page else {}),
                                          **({"full_text": _metadata_projection(page["full_text"])} if "full_text" in page else {}),
                                          **({"admissions_context": copy.deepcopy(page["admissions_context"])} if "admissions_context" in page else {}),
                                          **meta})
                        loaded.append(page)
                    except Exception as exc:
                        page_rows.append({"url": url, "status": _error(exc),
                                          **({"error_code": "encrypted_password_required" if "password" in str(exc).lower()
                                              else "encrypted_document_unsupported"} if "encrypted" in str(exc).lower() else {}),
                                          **({"error_code": str(exc).split(": ", 1)[0]}
                                             if str(exc).startswith(("unsupported_document_format:", "hwpx_", "docc_", "heritage_")) else {})})
                if not candidates:
                    warnings.append("no_document_candidates")
        except TimeoutError:
            warnings.append("total_timeout")
        selected = self.select_sections(loaded, query, max_sections=max_sections,
            max_chars_per_section=max_chars_per_section, plan=plan,
            admission_alias=admission_alias, enforce_alignment=enforce)
        sections, continuation = selected["sections"], selected["continue"]
        warnings.extend(selected["warnings"])
        requested_years = set(_ACADEMIC_YEAR_RE.findall(query))
        if requested_years and any(row["academic_years"] and not requested_years.intersection(row["academic_years"])
                                   for row in sections):
            warnings.append("academic_year_mismatch")
        failures = any(row["status"] not in {"read", "cached"} for row in page_rows)
        status = "ok" if sections else "no_relevant_sections"
        if failures or warnings or budget.reasons or mapped.get("truncated"):
            status = "partial" if loaded else "blocked" if any("robots" in row["status"] for row in page_rows) else "error"
        if enforce and candidates and not sections and not failures and not budget.reasons and not warnings:
            status = "no_aligned_candidates"
        if not loaded and any("robots" in row["status"] for row in mapped.get("discovery", {}).get("errors", [])):
            status = "blocked"
        times = [page["devdocs"]["retrieved_at"] for page in loaded]
        discovery = mapped.get("discovery", {"requests": 0, "errors": [], "limits_reached": []})
        return _bounded({"status": status, "scope": scope, "discovery": discovery, "pages": page_rows,
            "sections": sections, "not_selected_candidates": [row for row in candidates
                if row["url"] not in {page["url"] for page in page_rows}][:5],
            "intent_diagnostics": intent_diagnostics(plan, candidates, selected["alignments"]),
            "rejected_pages": selected["rejected_pages"],
            **({"continue": continuation} if continuation else {}),
            "as_of": {"earliest": min(times) if times else None, "latest": max(times) if times else None},
            "query_normalization": {"tokens": sorted(terms), "numeric_equivalences": ["1M", "1000000", "1,000,000", "1 million"],
                                    "admissions_guide_alias": {"모집요강": ["모집안내", "모집 안내"]} if admission_alias else {},
                                    "hangul_infix": "NFC index-only; 2..32 Hangul syllables, at most 64 query terms; no stemming/translation",
                                    "auxiliary_matching": {"weight": AUXILIARY_WEIGHT, "max_terms": 64,
                                        "max_compact_chars": 32, "kinds": ["korean_spacefold", "letter_digit_boundary"]},
                                    "ranking_only": "conversational grammar excluded; exact identifiers plus lexical components"},
            "limits": {"discovery_requests": discovery["requests"], "page_requests": budget.page_requests,
                       "max_pages": max_pages, "max_sections": max_sections, "max_response_bytes": RESPONSE_BYTES},
            "truncated": bool(budget.reasons or mapped.get("truncated")),
            "warnings": list(dict.fromkeys(warnings + budget.reasons))})
