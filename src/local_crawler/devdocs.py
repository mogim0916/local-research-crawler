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
from itertools import chain
import json
import math
import re
import time
from typing import NamedTuple
import unicodedata
from urllib.parse import parse_qsl, unquote, urljoin, urlsplit
from trafilatura.utils import decode_file

from defusedxml import ElementTree as ET
from ._parser_workers import ParserSlot, run_parser
from .archive import NewerCapturePreserved
from .extraction import extract_html_page
from .html_encoding import html_options
from .response_projection import text_quote_hold
from .review_registry import annotate_reviewed_page
from .markdown_source import MARKDOWN_MIMES, markdown_alternates, parse_markdown_source
from .network import (
    CrawlerNetworkError, download_receipt, guard_redirects, network_error_code, network_status_code, normalize_url,
    require_complete_result, url_in_scope,
)
from .document_types import document_suffix, reject_unsupported_binary, attachment_filename
from .documents import (
    EmptyPDFTextError,
    PDF_QUOTE_HOLD,
    is_pdf_extraction,
    parse_document_bytes,
    pdf_quotation_limits,
)
from .docc import is_docc_url, parse_docc
from .heritage_api import is_heritage_record_url, parse_heritage_record
from .site_navigation import immediate_refresh, navigation_from_tree, embedded_from_tree, navigation_tree
from .korean_match import AUXILIARY_WEIGHT, auxiliary_terms, auxiliary_matches
from ._korean_passages import korean_passage
from ._korean_programs import has_program_notice, program_entry, program_request
from ._section_scope import (comparison_pairs, mask_examples, matches_pair, requested_roles, sibling_roles,
                             source_labels)
from ._prose_evidence import author_lead, author_query_title, heading_lead, prose_start
from ._section_notes import (
    ambiguous_table_context, bind_note_headings, compatible_note, pipe_atoms, scoped_pipe_table,
    table_note, table_unit_span,
)
from ._query_scope import academic_year_key, ambiguous_academic_lead, mask_scope_references
from ._table_focus import (
    TableFocus, bare_number_row, has_text_values, needs_binding, qualified_measurement, table_context_text,
)
from .query_intent import (PreparedText, build_query_plan, rank_web_candidates,
                           evaluate_document_alignment, section_alignment, intent_diagnostics,
                           matched_query_terms, first_query_match_position, positive_index_text,
                           inline_api_evidence, requested_section_scope, weekday_schedule_term,
                           ordinal_history_question, ordinal_history_term,
                           scope_title_matches, _VERSION_PATH, _ATX_HEADING_RE,
                           _comparison_query, _visible_markdown, _QUOTED_PROSE,
                           _bounded_label, _SOURCE_PARTICLES, _UNCONFIRMED_LABEL,
                           _allowed_sense_negation_spans)

ADMISSION_QUERY_ALIASES = {"모집요강": ("모집안내", "모집 안내")}

QUERY_SECONDS = 90
RESPONSE_BYTES = 48 * 1024
MAX_DISCOVERY_REQUESTS = 8
MAX_DISCOVERY_BYTES = 10 * 1024 * 1024
MAX_LLMS_BYTES = 1024 * 1024
MAX_LLMS_LINKS = 2000
MAX_SITEMAP_URLS = 5000
MAX_SITEMAP_CHILDREN = 5
_TOKEN = re.compile(r"--[\w-]+|[A-Za-z_][\w]*(?:[.:-][\w-]+)*|\d[\d,]*(?:\.\d+)?(?:[MmKk])?|[^\W_]+", re.UNICODE)
_HTML_TABLE = re.compile(r"<table(?=[\s/>])", re.I)
_TABLE_LABEL = re.compile(
    r"""<(th|td|caption)(?:\s+(?:scope|headers|id|colspan|rowspan)=(?:"[\w -]+"|'[\w -]+'|[\w-]+))*"""
    r"\s*>[^<>]*</\1>", re.I,
)
_TABLE_HEADER_ROW = re.compile(r"<tr\s*>\s*(?:" + _TABLE_LABEL.pattern + r"\s*)+</tr>", re.I)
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


def _retrieval_range(pages):
    """Compare acquisition instants while retaining each citation's original offset."""
    stamps = sorted((p["retrieved_at"] for p in pages if "retrieved_at" in p), key=datetime.fromisoformat)
    return {"earliest": stamps[0] if stamps else None, "latest": stamps[-1] if stamps else None}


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
        preferred = ("status", "cache_source_revalidation", "encoding_uncertain", "body_usable", "body_usable_reasons",
                     "full_text", "limited", "partial", "text_fidelity_verified",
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
        # A visual follow-up must not displace the source or text reading hint.
        if pdf := next((row for row in reversed(result.get("pages", [])) if row.get("read_pdf_page_hint")), None):
            del pdf["read_pdf_page_hint"], pdf["visual_status"]
            continue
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


def _ranking_and_exact_tokens(text: str, *, preserve=(), normalized: str | None = None,
                              pretokenized: list[str] | None = None) -> tuple[list[str], list[str]]:
    """Return expanded ranking terms and the original tokens for exact-match weights.

    For example auto-compact also matches 'auto compact', while --auto-compact
    remains an exact identifier. No stemming or source rewriting is performed.
    """
    text = normalized if normalized is not None else unicodedata.normalize("NFC", text)
    exact = pretokenized if pretokenized is not None else tokenize(text)
    result = []
    for token in exact:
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
    return list(dict.fromkeys(meaningful or result)), exact


def _ranking_tokens(text: str, *, preserve=(), normalized: str | None = None,
                    pretokenized: list[str] | None = None) -> list[str]:
    return _ranking_and_exact_tokens(text, preserve=preserve, normalized=normalized,
                                     pretokenized=pretokenized)[0]


def _matching_tokens(text, terms, auxiliary=(), *, plan=None, view=None, schedule=False):
    tokens, exact = map(set, _ranking_and_exact_tokens(text, preserve=terms))
    weights = {}
    for match in auxiliary_matches(text, auxiliary):
        for part in match.term.parts:
            if part in terms:
                tokens.add(part)
                if part not in exact:
                    weights[part] = AUXILIARY_WEIGHT
    if plan is not None:
        if schedule and view is None:
            view = PreparedText(text, markdown=True)
        supported = set(matched_query_terms(text, plan, terms, view=view))
        if schedule and (day := weekday_schedule_term(view, plan, supported)) in terms:
            supported.add(day)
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


@dataclass(frozen=True)
class _ProseSection(Section):
    """A shortened candidate within a full, independently indexed section."""
    parent_range: tuple[int, int]
    heading_only: bool = False


@dataclass(frozen=True)
class _ScopedSection(Section):
    scope: tuple
    parent_range: tuple[int, int]
    local_value: float


@dataclass(frozen=True)
class _DependentSection(_ScopedSection):
    """An elliptical answer whose subject is in the surrounding source."""


@dataclass(frozen=True)
class _TableSection(_ScopedSection):
    table_evidence: dict
    history_term: str | None = None


def _protected_blocks(text: str):
    """Line-aligned fence/HTML-table spans and structural counts, source unchanged."""
    # A fence, HTML table or Markdown table divider requires one of these
    # characters. All other input uses the local parser, even malformed blocks.
    if "`" not in text and "~" not in text and "<" not in text and "|" not in text:
        return [], 0, 0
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


def index_sections(text: str) -> tuple[list[Section], int]:
    """ATX/setext headings outside fences. Offsets always address original text."""
    sections, excluded = _index_sections_full(text)
    return sections, len(excluded)


def _index_sections_full(text: str, excluded=None) -> tuple[list[Section], list[tuple[int, int]]]:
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
    if excluded is None:
        excluded = _excluded_ranges(text)
    sections, ancestors = [], []
    boundaries = [(0, 0, "")] if not headings or headings[0][0] else []
    boundaries.extend(headings)
    for index, (start, level, title) in enumerate(boundaries):
        end = boundaries[index + 1][0] if index + 1 < len(boundaries) else len(text)
        if level:
            # Heading levels may skip numbers or start below h1. Depth in the
            # current path is not the source heading level.
            while ancestors and ancestors[-1][0] >= level:
                ancestors.pop()
            ancestors.append((level, title))
        body = text[start:end]
        indexed = _indexed_text(text, start, end, excluded)
        _, codes, tables = _protected_blocks(body)
        sections.append(Section(start, end, tuple(name for _, name in ancestors), indexed,
                                codes, tables))
    return sections, excluded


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


_SENTENCE_END = re.compile(r"[.!?。！？](?:[”’\"']?)[ \t\r\n]+(?=\S)")
_SCOPE_BOUNDARY = re.compile(r"[.!?。！？,;，；][”’\"']?[ \t]+|\r?\n+")
_LOCAL_TITLE = re.compile(r"^ {0,3}(?:\*\*(?P<bold>[^*\n]{3,140})\*\*[ \t]*$|"
                          r"\[(?P<link>[^\]\n]{3,140})\]\([^\n]*\)[ \t]*$)")
_CYCLE_LABEL = re.compile(r"^(?:\S+ )?(?:19|20)\d{2}\s*학년도\s+(?:요강\s+문장|수시|정시)(?:\s|$)")
_SCOPE_NOISE = re.compile(r"^(?:copyright\b|all rights reserved\b|footer\b|"
                          r"navigation\b|관련 링크|저작권|ⓒ|©|\[)", re.I)
_ATX_LABEL = re.compile(r"^ {0,3}#{1,6}[ \t]+")
_HEADING_ONLY = re.compile(r" {0,3}(?:#{1,6}[ \t]+[^\n]+|[^\n]+\n {0,3}(?:={3,}|-{3,}))\s*")
_PROSE_SCOPE_START = re.compile(
    r"^\s*(?:[-*+※•]\s*)?(?:(?:다음으로(?:는)?|다음은|먼저|이어서|참고로|반면|다만|단|한편|이후|"
    r"또한|그러나|이와 달리|지난|in|for|from|since)\s*,?\s+)?", re.I)
_SCOPE_GAP = re.compile(r"(?:학년도|모집|의|수시|정시|[ \t:·—-])*"
                        r"(?:v|version[ \t]+|academic[ \t]+year[ \t:：]+)?", re.I)
_SCOPE_COMPARAND = re.compile(r"^(?:학년도|모집)?(?:(?:과|와)(?:는)?\s+(?:달리|다르게|비교|대조)|보다| 말고)")
_PROSE_LABELS = {"program", "institution", "academic_year", "admission_round", "version", "edition_year"}
_RECORD_FORMAT = re.compile(r"\b(album|single|ep|bootleg)\b", re.I)
_TRACK_TIME = re.compile(r"(?m)^\d{1,2}:\d{2}\s+\w")
_LINK_DESTINATION = re.compile(r"(?<=\])\([^\n)]*\)")
_HEADING_LINK = re.compile(r"(?<!!)\[([^\[\]\n]{1,300})\]\([^\n()]{0,2048}\)")
_SCOPED_NONBODY = re.compile(
    r"<(?P<tag>nav|footer|aside)\b[^>]*>[\s\S]*?</(?P=tag)\s*>"
    r"|<(?P<hidden>[a-z][\w:-]*)\b[^>]*(?:\shidden\b|aria-hidden\s*=\s*['\"]?true|"
    r"display\s*:\s*none|visibility\s*:\s*hidden)"
    r"[^>]*>[\s\S]*?</(?P=hidden)\s*>", re.I,
)


def _repeated_heading_starts(markdown, rows, maximum, expired):
    """Find the adjacent ancestor that distinguishes a repeated heading path.

    Work backward through heading-only rows, at most five ancestors per child.
    A sibling, prose, a link or an excluded region ends the contiguous prefix.
    This is presentation context only. It cannot supply a missing body match.
    """
    if "<" in markdown and re.search(r"<[A-Za-z!/?]", markdown):
        return {}
    owners, repeated, prefixes = {}, set(), []
    for index, child in enumerate(rows):
        if expired():
            return {}
        path = child.heading_path
        if len(path) < 2 or child.code_count or child.table_count or len(path[-1]) > maximum:
            continue
        suffix = (unicodedata.normalize("NFC", path[-1]),)
        for depth in range(1, min(index + 1, len(path))):
            # Even if this branch has intervening prose, another branch with
            # the same heading may have room for its own direct parent.
            if len(path[-depth - 1]) > maximum:
                break
            label = unicodedata.normalize("NFC", path[-depth - 1])
            if owners.setdefault(suffix, label) != label:
                repeated.add(suffix)
            parent = rows[index - depth]
            if (parent.heading_path != path[:-depth] or child.start - parent.start >= maximum
                    or not _HEADING_ONLY.fullmatch(markdown, parent.start, parent.end)
                    or parent.index_text != markdown[parent.start:parent.end]
                    or re.search(r"[\[\]<>|\x60]|https?://", parent.index_text)):
                break
            prefixes.append((suffix, child.start, parent.start))
            suffix = (label, *suffix)
    starts = {}
    for suffix, child, parent in prefixes:
        if expired():
            return {}
        if suffix in repeated:
            starts[child] = parent
    return starts


def _opposed_parent(path, alternatives, plan, view, prefix):
    """Apply an established sibling distinction to the child below that label."""
    from .query_intent import _comparison_query, _opposed_heading, _right_bounded_match

    if prefix and plan.exclude_terms and not _comparison_query(plan):
        label = PreparedText(prefix, markdown=True).literal_view.positive
        if any(_right_bounded_match(label, term, plan) for term in plan.exclude_terms):
            return True
    if not alternatives:
        return False
    return any(_opposed_heading(heading, alternatives, view, plan, ancestor=True)
               for heading in path[:-1])


def _prefix_fits(prefix, section, requested):
    """Do not add back an outer year or role superseded by a nearer label."""
    if not requested:
        return True
    observed = _scope_observations(prefix, requested, 0, "heading")
    return all(values and values.keys() == {item["value"] for item in section.scope if item["kind"] == kind}
               for kind, values in observed.items())


def _scope_observations(label, requested, offset, source):
    observations = {}
    if source in {"heading", "local_title"} or source.startswith("table_"):
        label, blocked = mask_scope_references(label, requested)
        observations.update((kind, {}) for kind in blocked)
    for kind, value, span in source_labels(label, requested, offset):
        observations.setdefault(kind, {}).setdefault(value, {"kind": kind, "value": value,
            "char_range": span, "source": source})
    for value in scope_title_matches(label, requested.get("title", ())):
        observations.setdefault("title", {})[value] = {"kind": "title", "value": value,
            "char_range": [offset, offset + len(label)], "source": source}
    if "record_format" in requested and source != "prose_scope":
        matches = list(_RECORD_FORMAT.finditer(label))
        if matches:
            mark = matches[-1]
            value = mark[0].lower()
            observations["record_format"] = {value: {"kind": "record_format", "value": value,
                "char_range": [offset + mark.start(), offset + mark.end()], "source": source}}
    return observations


def _heading_scopes(markdown, rows, requested, excluded, roles=None):
    """Resolve ancestor headings by depth and preserve their source positions."""
    stack = []
    for section in rows:
        first, separator, rest = markdown[section.start:section.end].partition("\n")
        marker = _ATX_LABEL.match(first)
        if marker:
            offset = marker.end()
            level = first[:offset].count("#")
        elif separator and re.match(r"^ {0,3}(?:={3,}|-{3,})\s*(?:\n|$)", rest):
            level, offset = (1 if rest.lstrip().startswith("=") else 2), 0
        else:
            yield {}
            continue
        label = first[offset:].rstrip(" #\r")
        while stack and stack[-1][0] >= level:
            stack.pop()
        if any(a < section.start + len(first) and b > section.start for a, b in excluded):
            yield {}
            continue
        # Preserve visible heading labels at source offsets without interpreting link URLs.
        label = _HEADING_LINK.sub(lambda m: (" " + m[1]).ljust(len(m[0])), label)
        observed = _scope_observations(mask_examples(label), requested, section.start + offset, "heading")
        if roles and section.start in roles:
            observed["source_role"] = roles[section.start]
        stack.append((level, observed))
        inherited = {}
        for _, observations in stack:
            inherited.update(observations)
        yield inherited


def _prose_scope(prefix, requested, position):
    """Only consecutive subject labels establish scope, not examples elsewhere."""
    if _SCOPE_NOISE.match(prefix.lstrip()) or prefix.lstrip().startswith(("#", ">", "<", "\x60")):
        return {}
    lead = _PROSE_SCOPE_START.match(prefix).end()
    observed = {}
    for kind, value, (left, right) in sorted(
            source_labels(prefix, requested), key=lambda item: item[2][0]):
        if not _SCOPE_GAP.fullmatch(prefix[lead:left]) or kind in observed:
            break
        if _SCOPE_COMPARAND.match(prefix[right:]):
            return {}
        observed[kind] = {value: {"kind": kind, "value": value, "source": "prose_scope",
                                  "char_range": [position + left, position + right]}}
        lead = right
    return observed


def _local_partitions(markdown, section, inherited, requested, excluded):
    """Keep independent authored records and edition/track changes apart."""
    base = dict(inherited)
    active = dict(base)
    start = section.start
    # For fixed requested labels, only nonempty observations depend on source position.
    last_empty_prefix = None
    for left, right in _blocks(markdown, start, section.end):
        body = markdown[left:right]
        label_line, _, continuation = body.partition("\n")
        if ("academic_year" in requested and "|" not in body and not _ATX_LABEL.match(label_line)
                and ambiguous_academic_lead(body)):
            if start < left:
                yield start, left, active
            # Stop after the example, never at a period in an introductory "e.g.".
            end = _SENTENCE_END.search(body, re.search(r"\d", body).end())
            if not end:
                start = right
                continue
            start = left = left + end.end()
            body = markdown[left:right]
            label_line, _, continuation = body.partition("\n")
        title = _LOCAL_TITLE.fullmatch(label_line)
        label = None
        offset = left
        # A linked title is local only when its block contains the attached
        # text, rather than borrowing scope from surrounding navigation.
        if title and (title["bold"] or continuation.startswith(("  ", "\t"))):
            group = "bold" if title["bold"] else "link"
            label, offset = title[group], left + title.start(group)
        elif _CYCLE_LABEL.match(label_line) and not any(symbol in label_line for symbol in "[]|"):
            label = label_line
        elif re.search(r"^\s*(?:\([^)]+\))?(?:19|20)\d{2}\s*학년도", label_line) and len(label_line) < 140:
            if not any(symbol in label_line for symbol in "[]|"):
                label = label_line
        if (label and len(label) <= 140 and not _SCOPE_NOISE.match(label)
                and (title or not _SCOPE_BOUNDARY.search(label) and not re.search(
                    r"학년도(?:와|과)(?:는)?\s+(?:달리|비교|대조)", label))):
            observed = _scope_observations(label, requested, offset, "local_title")
            # Any standalone bold title ends a record when comparing two
            # explicitly named works/editions.
            if observed or title and title["bold"] and "title" in requested:
                if any(a < left + len(label_line) and b > left for a, b in excluded):
                    continue
                same_scope = all(active.get(kind, {}).keys() == values.keys()
                                 for kind, values in observed.items())
                if not same_scope or not observed or title:
                    if start < left:
                        yield start, left, active
                    active = {**base, **observed}
                    start = left
        if not _PROSE_LABELS.intersection(requested):
            continue
        if "|" in body or _protected_blocks(body)[0] or any(a < right and b > left for a, b in excluded):
            continue
        boundaries = [left, *(left + mark.end() for mark in _SCOPE_BOUNDARY.finditer(mask_examples(body))), right]
        for position, limit in zip(boundaries, boundaries[1:]):
            # A comma inside a heading cannot turn an example into a new prose scope.
            if position < left + len(label_line) and _ATX_LABEL.match(label_line):
                continue
            prefix = markdown[position:min(limit, position + 160)]
            if prefix == last_empty_prefix:
                continue
            updates = _prose_scope(prefix, requested, position)
            if not updates:
                last_empty_prefix = prefix
                continue
            if all(active.get(kind, {}).keys() == values.keys() for kind, values in updates.items()):
                continue
            if position > start:
                yield start, position, active
            active = {**active, **updates}
            start = position
    if start < section.end:
        yield start, section.end, active


def _window_atoms(text, left, right, maximum):
    for start, end in pipe_atoms(text, _blocks(text, left, right), right):
        if end - start <= maximum:
            yield start, end
            continue
        body = text[start:end]
        if _protected_blocks(body)[0] or "|" in body:
            yield start, end
            continue
        # A heading need not have an intervening blank line. Treat it as a
        # separate atom, so a complete following sentence can still fit.
        heading = _HEADING_ONLY.match(body) if "\n" in body else None
        if heading and heading.end() < len(body):
            yield start, start + heading.end()
            start += heading.end()
            body = text[start:end]
        cursor = start
        for marker in _SENTENCE_END.finditer(body):
            boundary = start + marker.end()
            yield cursor, boundary
            cursor = boundary
        yield cursor, end


def _inside_value(text, at):
    """Avoid cutting a signed decimal, a combining mark, or a decomposed Hangul syllable."""
    if not 0 < at < len(text):
        return False
    prev, char = text[at - 1], text[at]
    if unicodedata.combining(char) or "\u1161" <= char <= "\u1175" or "\u11a8" <= char <= "\u11c2":
        return True
    if char.isdecimal():
        return prev.isdecimal() or prev in "−+-,."
    return prev.isdecimal() and (char in "%‰" or (
        char in ",." and at + 1 < len(text) and text[at + 1].isdecimal()))


def _word_start(text, left, match):
    """Avoid opening on a fraction of a value, without losing the match."""
    if left and not text[left - 1].isspace():
        gap = re.search(r"\s+", text[left:match])
        if gap:
            return left + gap.end()
        while left < match and _inside_value(text, left):
            left += 1
    return left


def _match_window(body, found, maximum):
    left = _word_start(body, max(0, found - maximum // 4), found)
    right = min(left + maximum, len(body))
    # If a later value would be split, leave the whole word to the next read.
    if right < len(body) and not body[right].isspace() and not body[right - 1].isspace():
        right = next((i for i in range(right - 1, max(found, right - maximum // 4), -1)
                      if body[i].isspace()), right)
        boundary = right
        while boundary > found and _inside_value(body, boundary):
            boundary -= 1
        if boundary > found:
            right = boundary
    return left, right


def _sentence_windows(body, maximum, terms, auxiliary, plan, expired):
    """Try the conclusion first, then the early match if the tail lost terms."""
    found = _term_position(body, terms, auxiliary, plan=plan)
    if found is None or expired and expired():
        return
    tail = len(body) - maximum
    # An early mention need not be the only one. Keep the usual term ranking
    # if the ending has fewer matches. Never stitch two fragments together.
    later = found - tail if found >= tail else _term_position(body[tail:], terms, auxiliary, plan=plan)
    if later is not None:
        left = _word_start(body, tail, tail + later)
        if not _inside_value(body, left):
            yield left, len(body)
            if found >= tail:
                return
    yield _match_window(body, found, maximum)


def _leading_paragraph_span(text, start, end, maximum, clipped, *, focus=None):
    """Fallback for semantic matches, subject to the same boundaries as lexical hits."""
    atoms = _window_atoms(text, start, end, maximum)
    for left, right in atoms:
        if focus is not None and right <= focus:
            continue
        if right - left > maximum:
            body = text[left:right]
            if "|" in body or _protected_blocks(body)[0] or _HEADING_ONLY.fullmatch(body):
                return None
            body = body.rstrip()
            if len(body) <= maximum:
                return (left, left + len(body)) if body else None
            a, b = _match_window(body, focus - left if focus is not None else 0, maximum)
            span = left + a, left + b
            if clipped is not None:
                clipped[span] = (left, left + len(body))
            return span
        for _, next_end in atoms:
            if next_end - left > maximum:
                break
            right = next_end
        return left, right
    return None


def _source_windows(text, left, right, maximum, terms, auxiliary, plan, references=(), *,
                    clipped=None, expired=None):
    """Enumerate adjacent windows over paragraph/sentence boundaries."""
    atoms = list(_window_atoms(text, left, right, maximum))
    last = 0
    for index, (start, end) in enumerate(atoms):
        if end - start > maximum:
            if expired and expired():
                return
            body = text[start:end]
            if _protected_blocks(body)[0] or "|" in body:
                continue
            # Whitespace after a sentence is expendable. Its last word is not.
            start += len(body) - len(body.lstrip())
            body = body.strip()
            end = start + len(body)
            if len(body) <= maximum:
                if body:
                    yield start, end
                continue
            # Prefer an entire authored reference to the incidental version
            # strings in the Markdown destinations of neighboring links.
            if references and "[`" in body:
                folded = body.casefold()
                found = next((position for term in references
                              if (position := folded.find("[`" + term.casefold() + "`]")) >= 0), None)
                if found is not None:
                    window_start = start + max(0, found - maximum // 4)
                    yield window_start, min(end, window_start + maximum)
                    tail = len(body) - maximum
                    destination = next((mark for mark in _LINK_DESTINATION.finditer(body)
                                        if mark.start() <= tail < mark.end()), None)
                    yield start + (destination.end() if destination else tail), end
                    continue
            for a, b in _sentence_windows(body, maximum, terms, auxiliary, plan, expired):
                span = (start + a, start + b)
                if clipped is not None:
                    clipped[span] = (start, end)
                yield span
            continue
        last = max(last, index)
        while last + 1 < len(atoms) and atoms[last + 1][1] - start <= maximum:
            last += 1
        yield start, atoms[last][1]


def _scope_windows(markdown, rows, ranges, requested, page, plan, terms, auxiliary, maximum, expired, references,
                   roles=None, *, clipped=None):
    ranges = sorted(ranges)
    version = _VERSION_PATH.search(urlsplit(page.get("final_url") or page["url"]).path)
    url_scope = {}
    if version and "version" in requested:
        value = version[1]
        if value not in requested["version"]:
            return
        url_scope = {"version": {value: {"kind": "version", "value": value,
            "source": "captured_url", "url": page.get("final_url") or page["url"]}}}
    for original, headings in zip(rows, _heading_scopes(markdown, rows, requested, ranges, roles), strict=True):
        if expired():
            break
        for left, right, scope in _local_partitions(markdown, original, {**url_scope, **headings}, requested, ranges):
            if expired():
                return
            if any(kind in scope and not values.intersection(scope[kind]) for kind, values in requested.items()):
                continue
            if "title" in requested and "title" not in scope:
                continue
            evidence = tuple(item for kind in requested for item in scope.get(kind, {}).values())
            known_terms = {value for values in requested.values() for value in values}
            candidates = {}
            begin = left
            if (not original.code_count and not original.table_count
                    and page.get("content_kind") not in {"metadata_observation", "collection_record"}):
                begin = prose_start(markdown, left, right, plan)
            for start, end in _source_windows(markdown, begin, right, maximum, terms, auxiliary, plan, references,
                                              clipped=clipped, expired=expired):
                if expired():
                    return
                if any(a < end and b > start for a, b in ranges):
                    continue
                text = markdown[start:end]
                # Compare a local body with a local body. Standalone labels
                # and navigation should contribute scope without winning on text.
                heading = _ATX_LABEL.match(text)
                if (heading and not text.partition("\n")[2].strip()
                        or _LOCAL_TITLE.fullmatch(text.strip())
                        or _SCOPE_NOISE.match(text.lstrip()) and "\n" not in text.strip()):
                    continue
                visible_labels = _LINK_DESTINATION.sub("", text)
                match = set(matched_query_terms(visible_labels, plan, terms))
                if not match:
                    continue
                topic = match - known_terms
                link_support = sum(href in text for href in references.values())
                track_support = len(_TRACK_TIME.findall(text)) if "record_format" in requested else 0
                # Preserve source order between sentences. Within one oversized
                # sentence an equally relevant ending is offered first.
                origin = clipped.get((start, end), (start, end))[0] if clipped else start
                rank = (link_support, -start if link_support else 0, track_support,
                        sum(min(len(term), 16) for term in topic), len(topic),
                        len(match), -origin)
                candidates[(start, end)] = rank
            if not candidates:
                continue
            (start, end), (link_support, _, track_support, *_) = max(candidates.items(), key=lambda candidate: candidate[1])
            text = markdown[start:end]
            _, codes, tables = _protected_blocks(text)
            yield _ScopedSection(start, end, original.heading_path, _LINK_DESTINATION.sub("", text),
                                 codes, tables, evidence, (left, right),
                                 4 * link_support + .5 * min(track_support, 8))


_SCRIPT_RE = (
    ("hangul", re.compile(r"[\uac00-\ud7a3]")),
    ("latin", re.compile(r"[A-Za-z]")),
    ("kana_han", re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")),
)
_NUMERIC_SCOPE_KINDS = frozenset({"academic_year", "edition_year", "version"})


def _text_scripts(values) -> set[str]:
    joined = " ".join(values)
    return {name for name, pattern in _SCRIPT_RE if pattern.search(joined)}


def _cross_lingual_scope_gap(kind: str, requested_values, observed_values) -> bool:
    if kind in _NUMERIC_SCOPE_KINDS:
        return False
    req_scripts = _text_scripts(requested_values)
    obs_scripts = _text_scripts(observed_values)
    return bool(req_scripts and obs_scripts and req_scripts.isdisjoint(obs_scripts))


def _unconfirmed_scope_fallback_rows(markdown, rows, ranges, requested, page, roles=None):
    """Yield clean, unconfirmed-scope candidate rows for a decision-rescued document.

    Only permits partitions whose observed scope labels are absent or belong to a
    disjoint alphabetic script (e.g., Korean query vs English document), never
    same-script, numeric/version, or explicit work-title mismatches.
    """
    version = _VERSION_PATH.search(urlsplit(page.get("final_url") or page["url"]).path)
    url_scope = {}
    if version and "version" in requested:
        value = version[1]
        if value not in requested["version"]:
            return []
        url_scope = {"version": {value: {"kind": "version", "value": value,
            "source": "captured_url", "url": page.get("final_url") or page["url"]}}}
    if "title" in requested:
        return []
    fallback = []
    for original, headings in zip(rows, _heading_scopes(markdown, rows, requested, ranges, roles), strict=True):
        for left, right, scope in _local_partitions(markdown, original, {**url_scope, **headings}, requested, ranges):
            if any(
                kind in scope
                and not values.intersection(scope[kind])
                and not _cross_lingual_scope_gap(kind, values, scope[kind])
                for kind, values in requested.items()
            ):
                continue
            exclusions = [(max(left, a), min(right, b)) for a, b in ranges if a < right and b > left]
            if exclusions:
                protected, _, _ = _protected_blocks(markdown[left:right])
                for p_left, p_right, _ in protected:
                    p_left, p_right = left + p_left, left + p_right
                    exclusions = [(min(a, p_left), max(b, p_right)) if a < p_right and b > p_left else (a, b)
                                  for a, b in exclusions]
                exclusions.sort()
                clean, cursor = [], left
                for a, b in exclusions:
                    if a > cursor:
                        clean.append((cursor, a))
                    cursor = max(cursor, b)
                if cursor < right:
                    clean.append((cursor, right))
            else:
                clean = [(left, right)]
            for start, end in clean:
                body = markdown[start:end]
                if not body.strip() or (original.heading_path and _HEADING_ONLY.fullmatch(body)):
                    continue
                if exclusions:
                    trimmed_start = start + len(body) - len(body.lstrip("\r\n"))
                    trimmed_end = start + len(body.rstrip("\r\n"))
                    if trimmed_start < trimmed_end:
                        start, end = trimmed_start, trimmed_end
                        body = markdown[start:end]
                    if not body.strip() or (original.heading_path and _HEADING_ONLY.fullmatch(body)):
                        continue
                _, codes, tables = _protected_blocks(body)
                fallback.append(Section(start, end, original.heading_path, body, codes, tables))
    return fallback


def _column_ranges(markdown, columns, limit):
    """Read contiguous header fragments without crossing the omitted reference column."""
    result = []
    previous = None
    for slot in columns:
        cell = slot.cell
        start, end = cell.span
        pipe = cell.span == cell.plain_span
        if not pipe and (end - start > limit or not _TABLE_LABEL.fullmatch(markdown[start:end])):
            start, end = cell.quote_span
        if (previous and previous.right == slot.left
                and re.fullmatch(r"[ \t]*\|[ \t]*" if pipe else r"\s*", markdown[result[-1][1]:start])):
            result[-1] = result[-1][0], end
        else:
            result.append((start, end))
        previous = slot
    return result


def _table_context(table, row, span, owners, headers, keys, markdown, heading, maximum,
                   note=None, scope=None, unit=None, unit_line=None, columns=(), record=None):
    """Keep explanatory labels separately readable at their original coordinates."""
    cell_excerpt = span != row.span
    references = {}
    readable = set()
    limit = min(maximum, 4000)
    if heading and heading[1] - heading[0] > limit:
        return None

    def label_ref(label, kind):
        ref = label.span
        if label.quote_span:
            # Include the exact field name or unit with an isolated cell. Don't
            # expose an unrelated link destination or arbitrary tag attributes.
            if ref[1] - ref[0] > limit or not _TABLE_LABEL.fullmatch(markdown[slice(*ref)]):
                ref = label.quote_span
            readable.add(ref)
        references[ref] = kind

    attached = {slot.cell.span for slot in headers}
    fragments = _column_ranges(markdown, columns, limit)
    header_source = {}
    if fragments:
        header = columns[0].row.span
        header_source = {"row_char_range": list(header), "row_text_sha256": _sha(markdown[slice(*header)])}
    for ref in fragments:
        references[ref] = "header_row"
        readable.add(ref)
    for slot in headers:
        if slot in columns:
            continue
        if slot.row.span == row.span and not cell_excerpt:
            continue
        if slot.row.span in references:
            continue
        if (slot.row.available and not cell_excerpt
                and slot.row.span[1] - slot.row.span[0] <= limit
                and all(cell.span in attached for cell in slot.row.cells)):
            block = markdown[slice(*slot.row.span)]
            if ((block.lstrip().startswith("|") or _TABLE_HEADER_ROW.fullmatch(block))
                    and all(cell.quote_span for cell in slot.row.cells)):
                kind = "header_row" if slot.row.header else "explicit_header_row"
                references[slot.row.span] = kind
                readable.add(slot.row.span)
                continue
        row_label = not slot.row.header and slot.cell.scope in {"", "row", "rowgroup"}
        label_ref(slot.cell, "row_label_cell" if row_label else "header_cell")
    for slot in (*owners, *keys):
        if cell_excerpt:
            label_ref(slot.cell, "row_label_cell")
        else:
            if not slot.row.available:
                return None
            references[slot.row.span] = "rowspan_owner"
    if table.caption:
        label_ref(table.caption, "caption")
    if unit:
        label_ref(unit, "unit_cell")
    if unit_line:
        references[unit_line] = "unit"
        readable.add(unit_line)
    if heading:
        references[heading] = "heading"
        if not re.search(r"[\[\]<>|\x60]|https?://", markdown[slice(*heading)]):
            readable.add(heading)
    if note:
        footnote, cell, *kind = note
        labels = [table.caption, *(slot.cell for slot in (*headers, *keys))] if cell_excerpt else ()
        # A single row's unmarked condition is still in scope when the other
        # cells are all included as labels for its sole value.
        if (cell_excerpt and cell == row.span
                and all(c.span == span or c is unit or c in labels for c in row.cells)):
            cell = span
        if span[0] <= cell[0] < cell[1] <= span[1] and compatible_note(markdown, footnote, scope, labels):
            references[footnote] = kind[0] if kind else "footnote"
            readable.add(footnote)
    for kind in ("column_note_label", "column_note"):
        if record and kind in record:
            ref = tuple(record[kind]["char_range"])
            if not table.span[0] <= ref[0] < ref[1] <= table.span[1]:
                return None
            references[ref] = kind
            readable.add(ref)
    if (len(references) > 8 or any(start >= end for start, end in references)
            or sum(end - start for start, end in references) > limit):
        return None
    evidence = {"table_char_range": list(table.span),
                "row_text_sha256": _sha(markdown[slice(*row.span)]),
                "context": [{"kind": kind, "char_range": list(ref), "text_sha256": _sha(markdown[slice(*ref)]),
                             **(header_source if ref in fragments else {}),
                             **({"text": markdown[slice(*ref)]} if kind == "footnote" or ref in readable else {})}
                            for ref, kind in sorted(references.items())]}
    if cell_excerpt:
        evidence.update(row_char_range=list(row.span), cell_text_sha256=_sha(markdown[slice(*span)]))
    return evidence


def _table_scope(label, requested, markdown, source):
    if not requested:
        return {}
    if label.plain_span is None:
        return None if _scope_observations(label.text, requested, 0, source) else {}
    start, end = label.plain_span
    return _scope_observations(markdown[start:end], requested, start, source)


def _merge_table_scope(destination, source):
    for kind, values in source.items():
        destination.setdefault(kind, {}).update(values)


def _cell_scope(slot, attached, requested, markdown):
    direct = _table_scope(slot.cell, requested, markdown, "table_cell")
    if direct is None:
        return None
    scope, coverage = {}, {}
    _merge_table_scope(scope, direct)
    for header, bounds in attached.items():
        if not header.cell.available:
            return None
        if not header.cell.header:
            continue
        observed = _table_scope(header.cell, requested, markdown, "table_header_cell")
        if observed is None:
            return None
        _merge_table_scope(scope, observed)
        if slot.cell.colspan > 1:
            left, right = bounds or (slot.left, slot.right)
            for kind in observed.keys() - direct.keys():
                coverage.setdefault(kind, set()).update(range(max(left, slot.left), min(right, slot.right)))
    if any(len(columns) != slot.cell.colspan for columns in coverage.values()):
        return None
    return scope


def _table_fit(scope, requested):
    return (all(kind not in scope or len(scope[kind]) == 1 and values.intersection(scope[kind])
                for kind, values in requested.items())
            and all(kind not in requested or kind in scope for kind in ("title", "institution")))


def _table_label_text(cells):
    return "\n\x00\n".join(cell.text for cell in cells if cell.text)


def _table_row_labels(units, slot, shared, observed, conflicts, requested, markdown):
    """A shared label must have its own source cell outside the competing values."""
    direct, keys = {}, []
    for label, (_, local) in units.items():
        if label.left >= slot.left or conflicts.intersection(local):
            continue
        own = _table_scope(label.cell, requested, markdown, "table_cell") or {}
        chosen = {kind: values for kind, values in own.items()
                  if kind in shared and kind not in observed and values.keys() == shared[kind].keys()}
        if chosen:
            direct.update(chosen)
            keys.append(label)
    return direct, keys


def _table_heading(markdown, section, excluded):
    if not section.heading_path:
        return None
    first_end = markdown.find("\n", section.start, section.end)
    if first_end < 0:
        first_end = section.end
    end = first_end
    if not _ATX_LABEL.match(markdown[section.start:first_end]):
        next_end = markdown.find("\n", first_end + 1, section.end)
        end = section.end if next_end < 0 else next_end
        if not re.fullmatch(r" {0,3}(?:={3,}|-{3,})\s*", markdown[first_end + 1:end]):
            return None
    if any(a < end and b > section.start for a, b in excluded):
        return None
    return section.start, end - int(markdown[end - 1:end] == "\r")


def _table_topic(table, markdown, heading, terms, plan, unit_line=None):
    """Short values can be named by the table's own immediately attached label."""
    if not terms:
        return ""
    labels = []
    if table.caption and table.caption.plain_span is not None:
        labels.append(table.caption.text)
    before = unit_line[0] if unit_line else table.span[0]
    if heading and not markdown[heading[1]:before].strip():
        label = markdown[slice(*heading)]
        if not re.search(r"[\[\]<>|\x60]|https?://", label):
            labels.append(label)
    return next((label for label in labels
                 if terms.issubset(matched_query_terms(label, plan, terms))), "")


def _competing_headers(headers, requested):
    """Do not promote a whole row using labels from incompatible columns."""
    missing = _PROSE_LABELS.difference(requested)
    seen = {}
    for header in headers:
        for kind, value, _ in source_labels(header.cell.text, missing):
            if seen.setdefault(kind, value) != value:
                return True
    return False


def _preserved_window(page, indexed, ranges, requested, plan, maximum, expired):
    from ._preserved_table import measurement_intersection, unresolved_condition
    from ._section_notes import adjacent_note
    from .query_intent import _exclusions, _must_match_term, _required_evidence

    markdown, spans = page["markdown"], page["preserved_table_ranges"]
    managed = {tuple(span) for span in spans}
    unavailable = (), managed, (spans[0][0], "table_row_context_unavailable")
    directory = page.get("table_navigation_end", 0)    # a flattened menu is not an instruction list
    if requested or expired() or any(markdown[directory:end].strip() for _, end in ranges):
        return unavailable
    result = measurement_intersection(markdown, spans, plan, expired)
    if not result:
        return unavailable
    table, slot, headers, publisher = result
    start, end = slot.cell.span
    parent = next((s for s in indexed if s.start <= table.span[0] < table.span[1] <= s.end), None)
    if not parent or end - start > maximum:
        return unavailable
    heading = _table_heading(markdown, parent, ranges)
    note = table_note(markdown, table)
    if adjacent_note(markdown, table.span[1], len(markdown)):
        if not note or note[1] != slot.cell.span:
            return unavailable
        managed.add(note[0])
    headings = (page.get("title") or "", *parent.heading_path)
    if unresolved_condition(markdown, table, headers, note, headings, publisher):
        return unavailable
    context = _table_context(table, slot.row, slot.cell.span, (), headers, (), markdown,
                             heading, maximum - (end - start), note, {})
    if (not context or not qualified_measurement(slot.cell.text, context["context"])
            or note and not any(item["kind"] == "footnote" for item in context["context"])
            or any("text" not in item for item in context["context"])):
        return unavailable
    labels = _table_label_text((slot.cell, *(h.cell for h in headers)))
    view = PreparedText(labels)
    if not all(_required_evidence(view, _must_match_term(t), plan)
               for t in (*plan.must_include, *plan.context_terms)):
        return unavailable
    if plan.exclude_terms and _exclusions(
            "\n".join([labels, *(part["text"] for part in context["context"])]), plan)[0]:
        return unavailable
    # The two explicit header links supply the same local proximity as a
    # nearby mention, without counting terms in a catalogue-like caption.
    row = _TableSection(start, end, parent.heading_path, view.positive, 0, 1, (),
                        table.span, 1.0, context)
    if not plan.navigation_requested and (prefix := page.get("table_navigation_end")):
        managed.add((0, prefix))
    return [row], managed, None


def _table_windows(markdown, indexed, ranges, requested, page, plan, terms, auxiliary, maximum, expired,
                   roles=None, *, record=None, missing_note=False):
    """Score local visible rows while retaining separate original coordinates."""
    from ._korean_table_grounding import asks_for_annual_record
    from ._preserved_table import MEASUREMENT_CUE, TABLE_NOTICE
    from ._table_source import source_tables
    from .query_intent import (
        _PROTECTED_TEX, _exclusions, _literal_parser, _must_match_term, _required_evidence,
    )

    tables = source_tables(markdown, _literal_parser(), _PROTECTED_TEX) if _HTML_TABLE.search(markdown) else ()
    if tables is None:
        return (), {(0, len(markdown))}, (0, "table_row_context_unavailable")
    history = (ordinal_history_question(plan, str(page.get("title") or ""))
               if tables and not requested and page.get("content_kind") != "collection_record" else None)
    history_rows, history_tables = set(), set()
    if history:
        field = re.compile(rf"(?:주요 ?)?{history['field']}")
        for table in tables:
            if table.caption and history["field"] in unicodedata.normalize("NFC", table.caption.text):
                history_tables.add(table.span)
            for row in table.rows:
                if any(c.header and field.fullmatch(unicodedata.normalize("NFC", c.text)) for c in row.cells):
                    history_rows.add(row.span)
                    history_tables.add(table.span)
    if (page.get("quality", {}).get("complex_tables")
            and MEASUREMENT_CUE.search(unicodedata.normalize("NFC", plan.raw_query))):
        if page.get("preserved_table_ranges") and page.get("representation") == "html-extracted":
            return _preserved_window(page, indexed, ranges, requested, plan, maximum, expired)
        fences = set() if tables else {(a, b) for a, b, kind in _protected_blocks(markdown)[0]
                  if kind == "code" and markdown[max(0, a - len(TABLE_NOTICE)):a] == TABLE_NOTICE}
        if fences:
            return (), fences, (min(fences)[0], "table_row_context_unavailable")
    if "|" in markdown:
        pipe_tables = []
        for section in indexed:
            if expired():
                break
            if not section.table_count:
                continue
            for start, end in _blocks(markdown, section.start, section.end):
                bound = record and start == record["table_char_range"][0]
                if table := scoped_pipe_table(markdown, start, end, requested, terms, plan, bound=bound,
                                             lookup=bool(bound and record.get("lookup_columns"))):
                    pipe_tables.append(table)
        tables = [*tables, *pipe_tables]
    if not tables:
        # The legacy index can still identify an oversized protected block
        # when the exact parser cannot bind a complete, rendered source row.
        oversized = next(((left, right) for left, right, kind in _protected_blocks(markdown)[0]
                          if kind == "table" and right - left > maximum), None)
        return ((), {oversized}, (oversized[0], "oversized_protected_block")) if oversized else ((), (), None)
    annual = asks_for_annual_record(plan.raw_query)
    if record:
        # A Markdown block can include its terminal newline. Use precisely
        # the span parsed by the document reader, never trim a cell.
        left, right = record["table_char_range"]
        tables = [replace(t, span=(left, right)) if t.span[0] == left and t.span[1] >= right
                  and not markdown[right:t.span[1]].strip("\r\n") else t for t in tables]
    local_record = record and (record.get("lookup_columns") or record.get("multiple_tables")
                               or record.get("footnote") or record.get("adjacent_text")
                               or markdown[right:right + 33].lstrip().startswith(("※", "†", "‡"))
                               or record.get("unit") or record.get("heading"))
    notes = {table.span: note for table in tables
             if (note := table_note(markdown, table, reserve_marked=annual))}
    blocked = {t.span for t in tables if missing_note and re.search(r"\d[※†‡]", markdown[slice(*t.span)])}
    managed = blocked | {table.span for table in tables if (local_record or table.span[1] - table.span[0] > maximum
                           or table.withheld or requested or plan.must_include or table.span in notes
                           or needs_binding(table, terms, plan))}
    if not managed:
        return (), (), None
    candidates = []
    unavailable = None
    required = tuple(_must_match_term(term) for term in plan.must_include)
    scope_values = {value for values in requested.values() for value in values}
    topic_terms = {term for term in terms if term not in scope_values
                   and not _scope_observations(term, requested, 0, "table_cell")}
    headings = list(_heading_scopes(markdown, indexed, requested, ranges, roles)) if requested else [{}] * len(indexed)
    version = _VERSION_PATH.search(urlsplit(page.get("final_url") or page["url"]).path)
    if version and "version" in requested and version[1] not in requested["version"]:
        return (), managed, None
    for table in tables:
        if expired():
            break
        if (table.span not in managed or requested and table.quoted
                or any(a < table.span[1] and b > table.span[0] for a, b in ranges)):
            continue
        if table.span in blocked:
            unavailable = unavailable or (table.span[0], "table_row_context_unavailable")
            continue
        if record and (list(table.span) != record["table_char_range"]
                       or _sha(markdown[slice(*table.span)]) != record["table_text_sha256"]):
            continue
        parent = next(((section, scope) for section, scope in zip(indexed, headings, strict=True)
                       if section.start <= table.span[0] < table.span[1] <= section.end), None)
        layout = table.layout() if parent is not None and table.rows and table.withheld != (table.span,) else None
        caption = _table_scope(table.caption, requested, markdown, "table_caption") if table.caption else {}
        hint = (table.span[0], "table_row_context_unavailable")
        if layout is None or caption is None:
            unavailable = unavailable or hint
            continue
        section, inherited = parent
        heading = _table_heading(markdown, section, ranges)
        unit_line = table_unit_span(markdown, table.span[0], section.start)
        if unit_line and any(a < unit_line[1] and b > unit_line[0] for a, b in ranges):
            unit_line = None
        if annual and ambiguous_table_context(markdown, *table.span, table.caption, unit_line):
            unavailable = unavailable or hint
            continue
        topic = _table_topic(table, markdown, heading, topic_terms, plan, unit_line) if requested else ""
        note = notes.get(table.span)
        if record and "footnote" in record:
            note = tuple(record["footnote"]["char_range"]), tuple(record["cell_char_range"])
        elif record and "adjacent_text" in record:
            note = tuple(record["adjacent_text"]["char_range"]), tuple(record["cell_char_range"]), "adjacent_text"
        if note and not any(a < note[0][1] and b > note[0][0] for a, b in ranges):
            managed.add(note[0])
        else:
            note = None
        note_span = note[0] if note else None
        first_candidate = len(candidates)
        incomplete = False
        focused_unmatched = False
        base = {**inherited, **caption}
        label = markdown[slice(*heading)] if heading else ""
        if re.search(r"[\[\]<>|\x60]|https?://", label):
            label = ""
        before = unit_line[0] if unit_line else table.span[0]
        lead = markdown[max(heading[1], before - 1000):before].strip() if label else ""
        if lead and re.search(r"[\[\]<>|\x60]|https?://", lead):
            lead = "\x00"
        bound_note = record and "footnote" in record
        nearby = record and "adjacent_text" in record
        focus = TableFocus(layout, table, label, lead, topic_terms, plan, markdown[slice(*note[0])] if note else "",
                           markdown[slice(*unit_line)] if unit_line else "", location=record)
        # Only an authored HTML row with its own label and a single value
        # can support this reading. Do not fall back to all sibling fields.
        history_table = table.span in history_tables
        if bound_note:
            focus.requires_note = True
        elif focus.active and not nearby:
            note = focus.resolve_note(layout, note)
        if focus.missing_note or focus.requires_note and not note:
            unavailable = unavailable or hint
            continue
        if version and "version" in requested and "version" not in base:
            base["version"] = {version[1]: {"kind": "version", "value": version[1],
                "source": "captured_url", "url": page.get("final_url") or page["url"]}}
        for row, actual, owners in layout.rows:
            if expired():
                break
            if row.header or record and list(row.span) != record["row_char_range"]:
                continue
            if focus.requires_note and not row.span[0] <= note[1][0] < note[1][1] <= row.span[1]:
                continue
            row_view = PreparedText(_table_label_text(slot.cell for slot in actual))
            row_hits = terms.intersection(_matching_tokens(row_view.positive, terms, auxiliary, plan=plan)[0])
            if not row_hits and not topic and not focus.active:
                continue
            if not row.available or len(actual) + len(owners) > 128:
                unavailable = unavailable or hint
                continue
            units, headers, row_scope = {}, {}, {}
            for slot in (*owners, *actual):
                # A scoped TH describes other cells, not a separate value.
                if slot.cell.header:
                    continue
                attached = layout.applicable(slot)
                observed = _cell_scope(slot, attached, requested, markdown) if attached is not None else None
                if observed is None:
                    incomplete = True
                    break
                units[slot] = attached, observed
                headers.update(attached)
                _merge_table_scope(row_scope, observed)
            else:
                conflict = {kind for kind, values in row_scope.items() if len(values) > 1}
                # Distinct fields can share the same year. A topic named only
                # by one column does not authorize quoting its neighbors.
                needs_topic = bool(requested and topic_terms and not row_hits.intersection(topic_terms))
                focused = focus.isolate(row_hits, len(units) > 1)
                history_term = None
                if history_table:
                    if (len(history_rows) != 1 or row.span not in history_rows or not row_hits
                            or owners or len(actual) != 2 or len(units) != 1 or len(headers) != 1
                            or actual[0] not in headers or actual[0].cell.scope != "row"
                            or not actual[0].cell.plain_span or table.quoted or table.withheld
                            or not table.caption or not table.caption.quote_span or table.span in notes or unit_line
                            or any(s.cell.colspan != 1 or s.cell.rowspan != 1 for s in actual)
                            or not focus.matches_field(actual[1], headers, ())
                            or re.search(r"<(?!/?(?:tr|th|td|div|p|br)\b)", markdown[slice(*row.span)], re.I)):
                        continue
                    context = table_context_text(markdown, table, section.heading_path, section_start=section.start)
                    history_term = ordinal_history_term(history, actual[1].cell.text, context)
                    if not history_term:
                        continue
                    focused = False
                if bare_number_row(actual, headers, topic_terms.intersection(row_hits)):
                    continue
                if requested and (needs_topic or required) and _competing_headers(headers, requested):
                    unavailable = unavailable or hint
                    continue
                if not conflict and not focused:
                    if needs_topic and not topic:
                        continue
                    scope = {**base, **row_scope}
                    if not _table_fit(scope, requested):
                        continue
                    if row.span[1] - row.span[0] > maximum:
                        unavailable = unavailable or (table.span[0], "oversized_protected_block")
                        continue
                    context = None
                    # A leading row heading has its own column name. Display
                    # that name only when it does not displace any other label.
                    if (focus.keep_record and not owners and actual and actual[0].cell.header
                            and actual[0].cell.colspan == 1):
                        axis = layout.applicable(actual[0])
                        if axis and all(h in layout.columns and h.cell.available and h.cell.quote_span
                                        and h.left == 0 and h.right == 1 for h in axis):
                            context = _table_context(table, row, row.span, owners, {**headers, **axis}, (),
                                                     markdown, heading, maximum, note, scope, unit_line=unit_line)
                    if context is None:
                        context = _table_context(table, row, row.span, owners, headers, (), markdown, heading,
                                                 maximum, note, scope, unit_line=unit_line)
                    if context is None or focus.requires_note and not any(
                            part["kind"] == "footnote" for part in context["context"]):
                        incomplete = True
                        unavailable = unavailable or hint
                        continue
                    if required or needs_topic:
                        labels = _table_label_text(slot.cell for slot in dict.fromkeys(
                            (*owners, *actual, *headers)))
                        scoped_view = PreparedText(labels)
                        if required and requested and not all(
                                _required_evidence(scoped_view, term, plan) for term in required):
                            continue
                        if needs_topic:
                            if not units or not row_scope or requested.keys() - scope.keys():
                                continue
                            row_view = PreparedText(labels + "\n\x00\n" + topic)
                    evidence = tuple(item for kind in requested for item in scope.get(kind, {}).values())
                    weight = sum(_required_evidence(row_view, term, plan) for term in required)
                    candidates.append(_TableSection(*row.span, section.heading_path, row_view.positive,
                        0, 1, evidence, table.span, AUXILIARY_WEIGHT if history_term else 2.5 * weight,
                        context, history_term))
                    continue

                # A row containing independently scoped values cannot serve as a
                # single quotation. Keep only cells with a resolved scope on
                # every conflicting axis, and keep labels in separate ranges.
                shared = {kind: values for kind, values in row_scope.items() if kind not in conflict}
                found = False
                for slot in actual:
                    if slot not in units:
                        continue
                    attached, observed = units[slot]
                    context_headers = attached
                    if not conflict <= observed.keys():
                        continue
                    start, end = slot.cell.span
                    if focused:
                        # A date or organization in an unrelated TD never
                        # overrides the caption on a field selected by name.
                        keys = focus.row_key(slot, attached)
                        if not focus.match(slot, attached, keys):
                            continue
                        source = "table_header_cell" if keys and keys[0].cell.header else "table_cell"
                        direct = _table_scope(keys[0].cell, requested, markdown, source) if keys else {}
                        if focus.year_header and "academic_year" in requested:
                            # A labeled academic-year key is more specific than the H1.
                            if not keys or direct is None or keys[0].cell.plain_span is None:
                                unavailable = unavailable or hint
                                continue
                            key = keys[0].cell
                            if year := academic_year_key(markdown[slice(*key.plain_span)]):
                                direct["academic_year"] = {year: {
                                    "kind": "academic_year", "value": year, "source": source,
                                    "char_range": [key.plain_span[0], key.plain_span[0] + len(year)],
                                }}
                            if ("academic_year" not in direct or "academic_year" in observed
                                    and observed["academic_year"].keys() != direct["academic_year"].keys()):
                                unavailable = unavailable or hint
                                continue
                            context_headers = (*attached, focus.year_header)
                        if direct is None or any(not values.keys() <= caption[kind].keys()
                                for kind, values in {**direct, **observed}.items() if kind in caption):
                            unavailable = unavailable or hint
                            continue
                    else:
                        if not _table_fit({**base, **shared, **observed}, requested):
                            continue
                        direct, keys = _table_row_labels(units, slot, shared, observed, conflict, requested, markdown)
                        if any(kind not in observed and kind not in direct and kind not in base for kind in shared):
                            continue
                        # A heading can name the subject while only the columns
                        # carry a requested year. Keep the non-scope row key too.
                        for key in focus.row_key(slot, attached):
                            if key not in keys and key in units and not conflict.intersection(units[key][1]):
                                keys.append(key)
                    scope = {**base, **direct, **observed}
                    if not _table_fit(scope, requested) or focused and requested.keys() - scope.keys():
                        continue
                    if end - start > maximum:
                        unavailable = unavailable or (table.span[0], "oversized_protected_block")
                        continue
                    if not slot.cell.text.strip("\x00 \t\r\n"):
                        continue
                    if (keys and focus.key_header and focus.key_header not in context_headers
                            and focus.keys.get(row.span) in keys):
                        context_headers = (*context_headers, focus.key_header)
                    fields = focus.context_labels(slot, context_headers, keys, units)
                    if fields is None:
                        incomplete = True
                        unavailable = unavailable or hint
                        continue
                    context_headers, unit = fields
                    field_cells = [label.cell for label in (*context_headers, *keys)]
                    if unit:
                        field_cells.append(unit)
                    labels = _table_label_text((slot.cell, *field_cells))
                    view = PreparedText(labels)
                    if required and not all(_required_evidence(view, term, plan) for term in required):
                        continue
                    if focused:
                        view = PreparedText(labels + "\n\x00\n" + focus.context)
                    elif not (topic_terms or terms).intersection(
                            _matching_tokens(view.positive, terms, auxiliary, plan=plan)[0]):
                        if not topic or not attached or requested.keys() - scope.keys():
                            continue
                        view = PreparedText(labels + "\n\x00\n" + topic)
                    context = _table_context(table, row, slot.cell.span, (), context_headers, keys,
                                             markdown, heading, maximum, note, scope, unit, unit_line,
                                             columns=focus.measurement.columns if focus.measurement else (),
                                             record=record)
                    if (context is None or not qualified_measurement(slot.cell.text, context["context"])
                            or focus.requires_note and not any(p["kind"] == "footnote" for p in context["context"])):
                        incomplete = True
                        unavailable = unavailable or hint
                        continue
                    if plan.exclude_terms and _exclusions("\n".join([
                            labels, *(p["text"] for p in context["context"] if "text" in p)]), plan)[0]:
                        incomplete = True
                        continue
                    evidence = tuple(item for kind in requested for item in scope.get(kind, {}).values())
                    candidates.append(_TableSection(start, end, section.heading_path, view.positive,
                        0, 1, evidence, table.span, 2.5 * len(required), context))
                    found = True
                if found or focused:
                    if focused and not found and row_hits:
                        focused_unmatched = True
                    continue
            unavailable = unavailable or hint
        note_kept_together = (
            note_span is not None
            and section.start <= min(table.span[0], note_span[0])
            and max(table.span[1], note_span[1]) <= section.end
            and section.end - section.start <= maximum
            and not any(a < section.end and b > section.start for a, b in ranges)
            and not any(span not in (table.span, note_span)
                        and span[0] < section.end and span[1] > section.start
                        for span in managed)
        )
        note_excluded = bool(
            plan.exclude_terms and note_span is not None
            and _exclusions(markdown[slice(*note_span)], plan)[0]
        )
        if (not record and not requested and not history_table and not incomplete and len(candidates) == first_candidate
                and not table.withheld and table.span[1] - table.span[0] <= maximum and has_text_values(table)
                and (table.span not in notes or (note_kept_together and not note_excluded))):
            # No cell could be bound on its own, e.g. the subject is named only
            # by the document heading. Without a requested scope to enforce,
            # keep a labeled table whole in its section instead of masking it
            # out. Only release an attached footnote when the entire enclosing
            # section fits in one window without competing exclusions or spans.
            managed.discard(table.span)
            if note_span is not None:
                managed.discard(note_span)
        elif (not record and not requested and not history_table and len(candidates) == first_candidate
              and (focused_unmatched or note_excluded) and (table.span in notes or note_span is not None)):
            unavailable = unavailable or hint
    if record:
        for candidate in candidates:
            candidate.table_evidence.update(table_index=record["table_index"],
                                            table_text_sha256=record["table_text_sha256"])
            if value := record.get("value_char_range"):
                candidate.table_evidence.update(value_char_range=value, value_text_sha256=record["value_text_sha256"])
    return candidates, managed, unavailable


class _HeadingFallback(NamedTuple):
    """A source span that can fill a free slot after normal selection."""
    start: int
    end: int


class _ClippedHeadingFallback(_HeadingFallback):
    """An incomplete tie can offer a reread, never an independent quotation."""

    __slots__ = ()


_DISCLAIMED_TOPIC = re.compile(
    r"(?:관한|대한|다룬|다루는|소개하는|설명하는|관련(?:된|한)?)\s*(?:보도\s*)?"
    r"(?:글|자료|문서|안내문?|주제|내용|페이지|소식|기사|보고서|공지|게시물)[이가은는도]?\s*아(?:니|닌|닙|님)"
)
_LINK_PROMPT = re.compile(
    r"^(?:please\s+)?(?:(?:click|tap)\s+here|(?:follow|visit)\s+(?:this|the)\s+link)\b|"
    r"(?:바로\s*가기|(?:더|자세히)\s*보기|(?:여기|링크)(?:을|를)?\s*클릭(?:하세요|해\s*주세요)?)$",
    re.I,
)


def _independent_prose(text, plan):
    """Require positive body evidence before promoting an otherwise lost span."""
    if plan.exclude_terms:
        from .query_intent import _exclusions
        if _exclusions(text, plan)[0]:
            return False
    normalized = unicodedata.normalize("NFC", text)
    if _DISCLAIMED_TOPIC.search(normalized):
        return False
    # A series of prompts can repeat every query word without making a claim.
    sentences = (s.strip() for s in re.split(r"[.!?。\n]+", normalized))
    return any(s and not _LINK_PROMPT.search(s) for s in sentences)


_REFERENCE_REQUEST = re.compile(
    r"문헌|참고\s*(?:자료|도서|서적)|서지|주석|각주|미주|인용|출처|저작권|"
    r"\b(?:references?|bibliography|footnotes?|endnotes?|citations?|cite|copyright)\b", re.I,
)
_REFERENCE_LABEL = re.compile(
    r"(?:(?:참고|인용)(?:문헌|자료|도서|서적)|문헌목록|출처|(?:저작권|인용)(?:안내|정보|방법)?|"
    r"references|bibliography|workscited|howtocite|copyright)", re.I,
)
_NOTE_LABEL = re.compile(r"(?:주석|각주|미주|footnotes?|endnotes?)\d*", re.I)
_CITATION_NOTICE = re.compile(r"저작권|인용|출처\s*표(?:시|기)|copyright|[©ⓒ]", re.I)
_QUOTED_WORK = re.compile(r"「[^「」\n]*」|『[^『』\n]*』|《[^《》\n]*》|〈[^〈〉\n]*〉")
# Hold a denial of the subject or availability of its information. A
# negative statement about a separate property can still answer the query.
_UNAVAILABLE_SUBJECT = re.compile(
    rf"{_SOURCE_PARTICLES}\s*(?:(?:관련\s*)?(?:정보|자료|설명|안내|내용){_SOURCE_PARTICLES}\s*)?"
    rf"(?:{_UNCONFIRMED_LABEL.pattern})"
)


def _prefer_korean_prose(plan):
    query = unicodedata.normalize("NFC", plan.raw_query)
    if not _HANGUL_TERM_RE.search(query) or plan.navigation_requested or _comparison_query(plan):
        return False
    return not any(_REFERENCE_REQUEST.search(unicodedata.normalize("NFC", part))
                   for part in (query, plan._context_text, *plan.must_include))


def _reference_section(section):
    # A substantive footnote can itself answer the question.
    for heading in section.heading_path:
        label = "".join(unicodedata.normalize("NFC", heading).split())
        if _REFERENCE_LABEL.fullmatch(label):
            return True
        if _NOTE_LABEL.fullmatch(label) and _CITATION_NOTICE.search(
                unicodedata.normalize("NFC", section.index_text)):
            return True
    return False


def _supported_prose(text, title, plan, matched, *, require_subject=False):
    # Check the actual excerpt outside labels, examples and quoted works.
    visible, headings = _visible_markdown(text, scope_only=True)
    prose = "\n".join(line for i, line in enumerate(visible.split("\n")) if i not in headings)
    prose = _QUOTED_WORK.sub("\x00", _QUOTED_PROSE.sub("\x00", prose))
    view = PreparedText(prose)
    direct = matched_query_terms(prose, plan, matched, view=view)
    if not direct or len(_TOKEN.findall(prose)) <= len(direct) or not _independent_prose(prose, plan):
        return False
    if plan.must_include:
        from .query_intent import _must_match_term, _required_evidence
        if not all(_required_evidence(view, _must_match_term(term), plan) for term in plan.must_include):
            return False
    if require_subject or len(direct) == 1:
        from .query_language import literal_variants

        subject = unicodedata.normalize("NFC", title).strip()
        if (re.fullmatch("[가-힣]{3,60}", subject)
                and any(subject in literal_variants(term) for term in direct)):
            # A link or label cannot borrow prose from a different sentence.
            name = _bounded_label(subject)
            return any((hit := name.search(sentence)) and not _UNAVAILABLE_SUBJECT.match(sentence, hit.end())
                       and len(_TOKEN.findall(sentence)) > 1 and _independent_prose(sentence, plan)
                       for paragraph in view.prose_positive.split("\n\n")
                       for sentence in _SENTENCE_END.split(paragraph))
        if require_subject:
            return False
    # A lone match on a publisher or generic field should not displace
    # references when the document title identifies a different subject.
    title_terms = matched_query_terms(title, plan)
    return len(direct) > 1 or not title_terms or direct[0] in title_terms


def _record_description(record, tail, room, plan):
    """Keep a contiguous lead when a field list crowds out its own description."""
    title, sep, fields = record.partition("\n\n")
    if not sep or not record.endswith("\n\n") or not (match := _LOCAL_TITLE.fullmatch(title)):
        return ""
    name = match["bold"]
    if not name or not re.fullmatch(r"[가-힣]+(?: [가-힣]+)+", name):
        return ""
    rows = fields.rstrip().splitlines()
    if len(rows) < 2 or not all(re.fullmatch(r"- \*\*[^*]+\*\* .+", row) for row in rows):
        return ""
    if len(matched_query_terms(name, plan)) < 2 or not matched_query_terms(
            " ".join(row.split("**")[1] for row in rows), plan):
        return ""
    names = [name]
    first, *_, last = name.split()
    for row in rows:
        # A catalog designation may precede the alternate name and date.
        if alias := re.match(r"- \*\*(?:다른\s*명칭|별칭|이명)\*\* ([가-힣 ]+)(?=[(,]|$)", row):
            value = alias[1].strip()
            if variant := re.search(rf"\b{first} (?:.{{1,100}} )?{last}$", value):
                names.append(variant[0])
    tail = tail.partition("\n")[0]
    end = 0
    for stop in _SENTENCE_END.finditer(tail):
        sentence = tail[end:stop.end()].rstrip()
        if stop.end() > room or re.search(r"[*#|<>\x60~\[\]]", sentence) or not sentence.endswith("다."):
            break
        if not end and not any(
                sentence.startswith((n + "은 ", n + "는 ")) or sentence.endswith(" " + n + "이다.")
                for n in names):
            return ""
        # Stop on a topic switch instead of carrying another object's facts.
        if end and (_PROSE_SCOPE_START.match(sentence).end()
                    or re.match(r"(?:다른|또 다른|별개|그와 달리) ", sentence)
                    or re.match(r"(?!(?:이|그|해당) )(?:[가-힣]+ ){0,3}[가-힣]+[은는이가] ", sentence)):
            break
        end = stop.end()
    if re.match(r"(?:단|다만|그러나|하지만|예외|반면|그렇지만)(?:[ ,]|$)", tail[end:]):
        return ""
    return tail[:end]


def _expanded_excerpt(span, blocks, maximum):
    # Keep sentence windows and clean partitions at their original bounds.
    if span not in blocks:
        return span
    start, end = span
    for left, right in reversed(blocks):
        if right == start and end - left <= maximum:
            start = left
    for left, right in blocks:
        if left == end and right - start <= maximum:
            end = right
    return start, end


_SCHEDULE_NOTE = re.compile(
    r"[※†‡]|(?<!\w)(?:단[ ,，]|다만|예외)|예약자?만|예약 *필수|(?:입장|접수) *마감"
)


def _incomplete_schedule(markdown, start, end, section):
    # A sentence window may end just before a condition in its paragraph.
    # A table can also separate the hours from a qualifying note.
    left, right = getattr(section, "parent_range", (section.start, section.end))
    if ((start > section.start and markdown[start - 1] != "\n")
            or (end < section.end and markdown[end - 1] != "\n")):
        return True
    return any(_SCHEDULE_NOTE.search(unicodedata.normalize("NFC", fragment))
               for fragment in (markdown[left:start], markdown[end:right]) if fragment)


def _schedule_passage(markdown, row, plan, excluded):
    """Quote one complete stretch of prose, never join material across a table."""
    blocks = pipe_atoms(markdown, _blocks(markdown, row.start, row.end), row.end)
    cursor = row.start
    for left, right in chain(blocks, [(row.end, row.end)]):
        if left < row.end and not _protected_blocks(markdown[left:right])[2]:
            continue
        if left > cursor and not any(a < left and b > cursor for a, b in excluded):
            text = markdown[cursor:left]
            view = PreparedText(text, markdown=True)
            if weekday_schedule_term(view, plan, matched_query_terms(text, plan, view=view)):
                return _ProseSection(cursor, left, row.heading_path, text, 0, 0, (row.start, row.end))
        cursor = right
    return row


def _passage_rows(markdown, rows, plan, document, maximum, clipped, expired):
    """Narrow only an independently eligible source statement.

    Keep the original heading and partition boundaries. Ranking on this
    passage prevents a competing time or credit in another section from
    winning the same source's slot on literal frequency alone.
    """
    if not (focus := korean_passage(plan, markdown, document, maximum=maximum, expired=expired)):
        return rows
    rows = list(rows)
    start, end = focus.start, focus.end
    for row in rows:
        left, right = getattr(row, "parent_range", (row.start, row.end))
        if not left <= start < end <= right or row.code_count or row.table_count:
            continue
        if start < prose_start(markdown, left, right, plan):
            break
        if end - start > maximum:
            span = _leading_paragraph_span(markdown, start, end, maximum, None)
            if not span:
                break
            start, end = span
        text = markdown[start:end]
        record_limit = focus.local_match == "record_limit"
        # For a named absence statement the denial can cover the title too.
        # Rank on the explicit title span and return the full, weak notice.
        index = markdown[slice(*focus.title)] if record_limit else text
        local = section_alignment(index, row.heading_path, plan, document)
        if not matched_query_terms(index, plan) or not local["eligible"]:
            break
        if focus.ranked and not focus.scoped and local["level"] == "weak" and document.get("level") == "strong":
            # A shorter sentence can lose context that made a complete
            # reading possible. Retain the ordinary window if it already
            # covers the requested statement, without upgrading the snippet.
            previous = (row.start, row.end) if isinstance(row, _ScopedSection) else _excerpt(
                markdown, row, set(plan.core_terms), maximum, auxiliary_terms(plan.raw_query),
                plan=plan, excluded_ranges=(), expired=expired)
            if previous and previous[0] <= focus.start and focus.end <= previous[1]:
                break
        evidence = getattr(row, "scope", ())
        if focus.title:
            a, b = focus.title
            if not (left <= a < b <= start or record_limit and start <= a < b <= end):
                break
            title = markdown[a:b]
            evidence += ({"kind": "title", "source": "prose_scope", "value": title,
                          "char_range": [a, b], "text_sha256": _sha(title)},)
        incomplete = (start, end) != (focus.start, focus.end)
        if incomplete:
            # A following qualification did not fit. Keep a reopening hint
            # for the whole statement and never offer the prefix as a quote.
            clipped[start, end] = (focus.start, focus.end)
        kind = _DependentSection if focus.implicit_subject or incomplete else _ScopedSection
        # A locally matched condition can supply a weak lead despite few
        # literal terms. Keep the existing threshold for competing pages.
        local_value = .1 if focus.local_match and document.get("reason") == "partial_meaning_support" else 0
        return [kind(start, end, row.heading_path, index, 0, 0, evidence, (left, right), local_value)]
    return rows


def _excerpt(text: str, section: Section, terms: set[str], maximum: int, auxiliary=(), *, plan=None,
             allow_unmatched: bool = False, excluded_ranges=None, clipped=None, expired=None, schedule=False):
    all_excluded = excluded_ranges if excluded_ranges is not None else _excluded_ranges(text)
    exclusions = [(max(section.start, a), min(section.end, b))
                  for a, b in all_excluded if a < section.end and b > section.start]
    if not exclusions and section.end - section.start <= maximum:
        return section.start, section.end

    def choose(spans, blocks=()):
        winner, score, winner_terms, held = None, 0, set(), None
        for span in spans:
            if expired and expired():
                return None
            if not span:
                continue
            if isinstance(span, _ClippedHeadingFallback):
                held = held or span
                continue
            if isinstance(span, _HeadingFallback):
                return span
            body = text[slice(*span)]
            # A complete match normally ends the search. Only an unmergeable
            # heading needs another, independently supported prose candidate.
            fallback = winner is not None and score == len(terms)
            if fallback:
                if (_FENCE.match(body) or "|" in body or _SCOPE_NOISE.match(body.lstrip())
                        or _HEADING_ONLY.fullmatch(body) or _LOCAL_TITLE.fullmatch(body.strip())):
                    continue
                body = mask_examples(body)
            tokens, weights = _matching_tokens(body, terms, auxiliary, plan=plan, schedule=schedule)
            matches = terms.intersection(tokens)
            hits = len(matches)
            # A clipped sentence may repeat the heading with extra Korean
            # aliases (e.g. an identifier with a particle). These weaker hits
            # must not bypass the safeguards for a tied rereading lead.
            reread = (not fallback and score >= 2 and matches >= winner_terms
                      and plan is not None and clipped and span in clipped and section.heading_path
                      and _HEADING_ONLY.fullmatch(text, *winner)
                      and all(term in weights and re.search("[가-힣]", term)
                              for term in matches - winner_terms))
            if reread:
                if held:
                    continue
                from .query_intent import _near
                body = mask_examples(body)
                if _SCOPE_NOISE.match(body.lstrip()) or not _near(
                        positive_index_text(body, plan), winner_terms, plan, normalized=True):
                    continue
            if reread or (fallback and hits == score):
                if plan and plan.must_include:
                    from .query_intent import _must_match_term, _required_evidence
                    view = PreparedText(body, markdown=True).literal_view
                    if not all(_required_evidence(view, _must_match_term(t), plan) for t in plan.must_include):
                        continue
                if fallback:
                    return _HeadingFallback(*_expanded_excerpt(span, blocks, maximum))
                held = _ClippedHeadingFallback(*span)
                continue
            if hits > score:
                winner, score, winner_terms, held = span, hits, matches, None
                if score == len(terms):
                    winner = _expanded_excerpt(winner, blocks, maximum)
                    if not section.heading_path or not _HEADING_ONLY.fullmatch(text, *winner):
                        return winner
        if winner and score < len(terms):
            winner = _expanded_excerpt(winner, blocks, maximum)
            if held and _HEADING_ONLY.fullmatch(text, *winner):
                return held
        return winner or held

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
        spans = []
        for left, right in clean:
            if expired and expired():
                return None
            subset = Section(left, right, section.heading_path, text[left:right], 0, 0)
            span = _excerpt(text, subset, terms, maximum, auxiliary, plan=plan,
                            allow_unmatched=allow_unmatched, excluded_ranges=(), clipped=clipped,
                            expired=expired, schedule=schedule)
            spans.append(span)
        best_span = choose(spans)
        if best_span is not None or not allow_unmatched or not clean:
            return best_span
        return _leading_paragraph_span(text, *clean[0], maximum, clipped)
    blocks = pipe_atoms(text, _blocks(text, section.start, section.end), section.end)
    def fitting_blocks():
        for a, b in blocks:
            if b - a <= maximum:
                yield a, b
            elif b - a <= maximum + 2 and _HTML_TABLE_START_RE.match(text[a:b]):
                # The line parser owns the EOL. A complete table can fit
                # exactly when its line terminator lies outside the quote.
                body = text[a:b].rstrip("\r\n")
                if len(body) <= maximum and body.lower().endswith("</table>"):
                    yield a, a + len(body)

    eligible = fitting_blocks()
    # Short blocks precede equally good sentence windows, in source order.
    long_windows = (
        span for left, right in blocks if right - left > maximum
        for span in _source_windows(text, left, right, maximum, terms, auxiliary, plan,
                                    clipped=clipped, expired=expired)
    )
    winner = choose(chain(eligible, long_windows), blocks)
    if winner is None:
        if expired and expired():
            return None
        # Ordinary long prose may be clipped. Fences and tables remain indivisible.
        for left, right in blocks:
            if expired and expired():
                return None
            body = text[left:right]
            if _protected_blocks(body)[0] or "|" in body:
                continue
            found = _term_position(body, terms, auxiliary, plan=plan)
            if found is not None:
                return _leading_paragraph_span(text, left, right, maximum, clipped, focus=left + found)
        if allow_unmatched:
            return _leading_paragraph_span(text, section.start, section.end, maximum, clipped)
        return None
    return winner


class _Budget:
    def __init__(self, fetcher, *, max_pages=0):
        self.fetcher = fetcher
        self.discovery_requests = 0
        self.page_requests = 0
        self.page_bytes = 0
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

        page_start = self.page_bytes

        def charge(value, *, fallback=0, size_failure=False):
            reserve = (request_limit or 0) if size_failure and discovery else 0
            received, charged = download_receipt(value, fallback, reserve)
            if not discovery:
                self.page_bytes += charged
                return
            self.downloaded_bytes += received
            self.estimated_bytes += charged - received
            self.bytes += charged
            if self.bytes >= MAX_DISCOVERY_BYTES and "discovery_byte_limit" not in self.reasons:
                self.reasons.append("discovery_byte_limit")

        try:
            result = await self.fetcher.fetch(url, scope_prefix=scope, max_bytes=request_limit)
        except Exception as exc:
            code = _error(exc)
            charge(exc, size_failure=code == "too_large")
            if not isinstance(exc, ValueError):
                raise
            # SafeFetcher rejects a redirect *before* requesting an out-of-scope
            # target. Only a registry-declared second scope can be tried afresh,
            # with its own robots check and the same public-address safeguards.
            target = getattr(exc, "url", "")
            seen = (_seen or set()) | {url}
            other = next((item for item in (allowed_scopes or [])
                          if target and item != scope and url_in_scope(target, item)), None)
            if (code != "redirect_out_of_scope" or network_status_code(exc) in {403, 429}
                    or not other or target in seen or len(seen) >= 5):
                raise
            if not discovery and limit is not None:
                limit -= self.page_bytes - page_start
                if limit <= 0:
                    raise ValueError("too_large") from exc
            return await self.fetch(target, other, discovery=discovery, limit=limit,
                                    allowed_scopes=allowed_scopes, _seen=seen)
        charge(result, fallback=len(result.content))
        # Charge bytes even if the individual response is rejected below.
        if discovery and self.bytes > MAX_DISCOVERY_BYTES:
            self.reasons.append("discovery_byte_limit")
            raise ValueError("discovery_byte_limit")
        if not url_in_scope(result.url, scope):
            raise ValueError("redirect_out_of_scope")
        require_complete_result(result, request_limit)
        return result


class CachedHTMLScopeUnavailable(ValueError):
    """A retained HTML extraction cannot support automated source selection."""


def _error(exc) -> str:
    if isinstance(exc, NewerCapturePreserved):
        return exc.code
    if code := network_error_code(exc):
        return code
    if isinstance(exc, UnicodeDecodeError):
        return "decode_error"
    message = str(exc).lower()
    # A total budget can be exhausted even when the next document would fit
    # its own cap. Older adapters signal these failures only by message.
    if message.partition(":")[0] == "download_byte_limit":
        return "download_byte_limit"
    if message == "markdown_invalid_utf8":
        return "decode_error"
    if isinstance(exc, CrawlerNetworkError):
        if message.startswith("hostname could not be resolved"):
            return "dns_error"
        if message.startswith("blocked non-public destination"):
            return "non_public_destination"
        if message.startswith(("redirect loop", "too many redirects", "redirect has no location",
                               "redirect url is invalid")):
            return "redirect_error"
        if message.startswith(("server ignored identity encoding", "http request failed (decodingerror)")):
            return "decode_error"
        if "pacing allowance" in message:
            return "robots_pacing_limit"
    # Parser diagnostics describe the representation, never request budgets.
    if isinstance(exc, CachedHTMLScopeUnavailable):
        return "cached_html_source_scope_unavailable"
    if isinstance(exc, EmptyPDFTextError):
        return "pdf_no_extracted_text"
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
    if message.startswith("http request failed ("):
        return "network_error"
    if ("size" in message or "too_large" in message or "too large" in message
            or "download" in message and ("limit" in message or "exceed" in message)):
        return "too_large"
    if "limit" in message:
        return "budget_exhausted"
    if network_status_code(exc) or message.startswith(("http ", "http_")):
        return "http_error"
    if isinstance(exc, CrawlerNetworkError):
        return "network_error"
    return "unsupported" if isinstance(exc, (ValueError, UnicodeError)) else "network_error"


def _parser_error_details(exc) -> dict:
    """A transport message that resembles a parser diagnostic is still private."""
    if not isinstance(exc, ValueError) or isinstance(exc, CrawlerNetworkError):
        return {}
    message = str(exc)
    token = message.partition(": ")[0]
    if re.fullmatch(r"(?:unsupported_document_format:|hwpx_|docc_|heritage_)[a-z0-9_]{1,64}", token):
        return {"error_code": token}
    return {"error_code": "encrypted_document_unsupported"} if "encrypted" in message.lower() else {}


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


def _index_links(response, title, source, root, scopes):
    """Return plain link data without handing a mutable DOM to the caller."""
    tree = navigation_tree(response.content, response.url, content_type=response.content_type)
    if tree is None:
        raise ValueError("unsupported HTML index")
    titles = tree.xpath("//title/text()")
    page_title = titles[0].strip() if titles else ""
    if source == "seed_link":
        context_title = title or page_title
    else:
        context_title = " | ".join(filter(None, [title, page_title]))
    links = []

    def collect(target, title, description, source):
        if clean := _clean_link(target, root, scopes):
            links.append((clean, title[:500], description[:1000], source))

    for node in tree.xpath("//a[@href]")[:5000]:
        try:
            target = urljoin(response.url, node.get("href"))
        except ValueError as exc:
            # Preserve earlier in-scope results and the original discovery error.
            return links, exc
        collect(target, " ".join(node.itertext()).strip(),
                context_title if document_suffix(target, "", b"") else "", source)
    for row in navigation_from_tree(tree, response.url):
        collect(row["url"], "", "", row["source"])
    for row in embedded_from_tree(tree, response.url):
        collect(row["url"], context_title, context_title, row["source"])
    return links, None


async def _discover(budget, root, scopes, hints, query="", *, entries=None, sitemap_only_filter=None,
                    text_semaphore=None):
    text_semaphore = text_semaphore or ParserSlot()
    entries = entries if entries is not None else []
    seen = set()
    sitemap_count = 0

    def add_clean(clean, title, description, source, lastmod=None):
        nonlocal sitemap_count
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

    def add(raw, title="", description="", source="link", lastmod=None):
        add_clean(_clean_link(raw, root, scopes), title, description, source, lastmod)

    async def add_index(response, title, source):
        links, error = await run_parser(text_semaphore, _index_links, response, title, source, root, scopes)
        for link in links:
            add_clean(*link)
        if error is not None:
            raise error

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
        if sitemap_only_filter is not None and not sitemap_only_filter(endpoint):
            continue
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
    if sitemap_only_filter is not None:
        # Filtered crawl_docs checks and fetches the seed through its own page queue.
        return entries
    # Seed links are a fallback and supplement, never unbounded breadth-first crawl.
    followed = {root}
    if budget.discovery_requests < MAX_DISCOVERY_REQUESTS and not _document_link(root):
        try:
            response = await budget.fetch(root, next(scope for scope in scopes if url_in_scope(root, scope)),
                                          discovery=True, limit=MAX_DISCOVERY_BYTES, allowed_scopes=scopes)
            followed.add(response.url)
            reject_unsupported_binary(response.content, response.content_type, response.url, response.headers)
            await add_index(response, hints.get("root_title"), "seed_link")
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
                before = len(entries)
                await add_index(response, row.get("title"), "index_link")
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


async def discover_docs(fetcher, root_url: str, *, scopes=None, discovery=None, query="",
                        sitemap_only_filter=None, text_semaphore=None) -> dict:
    """Bounded discovery. A sitemap-only filter guards child maps and skips seed HTML."""
    root = normalize_url(root_url)
    scopes = [normalize_url(scope) for scope in (scopes or [root])]
    if not any(url_in_scope(root, scope) for scope in scopes):
        raise ValueError("root_url is outside scopes")
    budget = _Budget(fetcher)
    entries = []
    try:
        async with asyncio.timeout(90):
            await _discover(budget, root, scopes, discovery or {}, query, entries=entries,
                            sitemap_only_filter=sitemap_only_filter, text_semaphore=text_semaphore)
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


_ARCHIVE_NOT_LOADED = object()


def _html_fallback(extract_html, response, scopes):
    options = html_options(extract_html, response.content_type)
    fallback = extract_html(response.content, response.url, **options)
    if not fallback.get("markdown", "").strip():
        from .browser import js_shell_candidate
        signals = js_shell_candidate("", response.content, url=response.url, content_type=response.content_type)
        raise ValueError("js_shell: empty HTML body" if signals else "empty HTML body")
    fallback.setdefault("representation", "html-extracted")
    links = markdown_alternates(response.url, scopes, headers=response.headers,
                                html_content=response.content, content_type=response.content_type)
    return fallback, links


def _html_anchors(page, response, scopes):
    canonical, anchors = response.url, {}
    try:
        if page.get("quality", {}).get("complex_tables"):
            from ._preserved_table import preserved_table_ranges
            if spans := preserved_table_ranges(page, response):
                page["preserved_table_ranges"] = spans
        tree = navigation_tree(response.content, response.url, content_type=response.content_type)
        if tree is None:
            raise ValueError("unsupported HTML anchors")
        if page.get("preserved_table_ranges"):
            from ._preserved_table import navigation_prefix
            introduction = page["markdown"][:page["preserved_table_ranges"][0][0]]
            if prefix := navigation_prefix(tree, introduction):
                page["table_navigation_end"] = prefix
        for node in tree.xpath("//*[self::h1 or self::h2 or self::h3 or self::h4 or self::h5 or self::h6][@id]"):
            anchors[" ".join(node.itertext()).strip().rstrip("¶").strip()] = node.get("id")
        for node in tree.xpath("//link[@href]"):
            if "canonical" in node.get("rel", "").lower().split():
                canonical = _clean_link(node.get("href"), response.url, scopes) or response.url
    except (ValueError, TypeError):
        pass
    return canonical, anchors


class DevDocs:
    def __init__(self, fetcher, *, get_cached=None, save_page=None,
                 extract_html=extract_html_page, max_download_bytes=10 * 1024 * 1024,
                 registry=None, save_original=None, document_semaphore=None, generic_link_depth=0,
                 pdf_page_view=None, text_semaphore=None, acquired=None):
        if type(generic_link_depth) is not int or generic_link_depth not in (0, 1):
            raise ValueError("generic_link_depth must be 0 or 1.")
        self.fetcher, self.get_cached, self.save_page = fetcher, get_cached, save_page
        self.acquired = acquired or (lambda url: None)
        self.extract_html = extract_html
        self.max_download_bytes = max_download_bytes
        self.save_original = save_original
        self.pdf_page_view = pdf_page_view
        self.document_semaphore = document_semaphore or ParserSlot()
        self.text_semaphore = text_semaphore or ParserSlot()
        # Section indexing mutates this reader's _indexes cache. Serialize it
        # independently so a timed-out HTML parser cannot block partial results.
        self._section_slot = ParserSlot()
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
        result = await discover_docs(self.fetcher, root, scopes=scopes, discovery=discovery, query=focus,
                                     text_semaphore=self.text_semaphore)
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

    def _cache(self, url, ttl_hours, *, archive_page=_ARCHIVE_NOT_LOADED):
        if not ttl_hours:
            return None
        # Window reads can extend the archive after our in-process copy was
        # made. Consult that authoritative snapshot before the memory cache.
        page = archive_page
        if page is _ARCHIVE_NOT_LOADED:
            page = (self.get_cached(url, ttl_hours)
                    if self.get_cached and not inspect.iscoroutinefunction(self.get_cached) else None)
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

    def _check_refresh_policy(self, url):
        from .universal_research import _policy

        if _policy(url, self.registry):
            raise CrawlerNetworkError("HTML refresh left the permitted body scope.", url=url)

    async def _refresh_fetch(self, budget, target, scopes, remaining, seen):
        # The refresh must stay on its own origin even across HTTP redirects.
        # Do not retry in a second registered scope.
        scope = next((item for item in scopes if url_in_scope(target, item)), None)
        if scope is None:
            raise ValueError("HTML refresh left the requested documentation scope.")

        def check(url):
            if url in seen:
                raise CrawlerNetworkError("HTML refresh loop.", url=url)
            # Recovery checks each destination and reports the blocking profile.
            if not getattr(budget.fetcher, "read_recovery", False):
                self._check_refresh_policy(url)

        check(target)
        with guard_redirects(check):
            response = await budget.fetch(target, scope, limit=remaining)
        check(response.url)  # Also enforce the guard for injected fetchers.
        return response

    async def _page_response(self, url, target, scope, scopes, budget, attempts, navigation):
        """Resolve immediate HTML navigation before admitting any body or alternate."""
        # Include redirect bodies received during a registered scope migration.
        byte_limit = budget.page_bytes + self.max_download_bytes
        seen = set(attempts)
        response = await budget.fetch(target, scope, limit=self.max_download_bytes, allowed_scopes=scopes)
        while True:
            # Timestamp the response before it can queue for parsing or wait
            # for an alternate. A rejected alternate keeps the HTML receipt.
            receipt = self.acquired(url), _now()
            seen.add(response.url)
            remaining = byte_limit - budget.page_bytes
            mime = response.content_type.split(";", 1)[0].strip().lower()
            reject_unsupported_binary(response.content, response.content_type, response.url, response.headers)
            suffix = document_suffix(response.url, response.content_type, response.content, response.headers)
            if suffix or mime not in {"text/html", "application/xhtml+xml"}:
                break
            target = await run_parser(self.text_semaphore, immediate_refresh, response.content,
                                      response.url, content_type=response.content_type)
            if target is None:
                break
            navigation.append({"from": response.url, "to": target, "source": "meta_refresh"})
            if len(navigation) > 3:
                raise ValueError("HTML refresh hop limit")
            if remaining <= 0:
                raise ValueError("HTML refresh aggregate download limit")
            attempts.append(target)
            response = await self._refresh_fetch(budget, target, scopes, remaining, seen)
            seen.add(target)
        return response, mime, suffix, remaining, receipt

    async def _page(self, url, scopes, entry, ttl_hours, budget):
        """Return the page, its state and the exact selected response for fresh reads.

        The response stays separate from cacheable, serializable page data.
        """
        scope = next((scope for scope in scopes if url_in_scope(url, scope)), None)
        if scope is None:
            raise ValueError("URL is outside the requested documentation scope.")
        archive_page = None
        if ttl_hours and self.get_cached:
            if inspect.iscoroutinefunction(self.get_cached):
                archive_page = await self.get_cached(url, ttl_hours)
            else:
                archive_page = await asyncio.to_thread(self.get_cached, url, ttl_hours)
        cached = self._cache(url, ttl_hours, archive_page=archive_page)
        if cached:
            # A page acquired under a broader scope may have redirected or
            # selected a canonical representation outside this request's scope.
            final = cached.get("final_url") or url
            locations = [final, *(step[key] for step in cached.get("navigation", []) for key in ("from", "to"))]
            for location in locations:
                if not any(url_in_scope(location, allowed) for allowed in scopes):
                    raise ValueError("Cached document is outside the requested documentation scope.")
                if cached.get("navigation"):
                    self._check_refresh_policy(location)
            canonical = (cached.get("devdocs") or {}).get("canonical_url")
            if canonical and not any(url_in_scope(canonical, allowed) for allowed in scopes):
                # Like a fresh HTML read, cite the in-scope response rather
                # than a broader canonical alias. Preserve the stored evidence.
                cached = copy.deepcopy(cached)
                cached["devdocs"]["canonical_url"] = final
            return cached, "cached", None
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
            navigation = []
            try:
                response, mime, suffix, remaining, receipt = await self._page_response(
                    url, target, scope, scopes, budget, attempts, navigation)
                if navigation:
                    # Do not retry a superseded URL or treat its Markdown hints
                    # as evidence about the new page.
                    requests.clear()
                    origin = "/".join(response.url.split("/", 3)[:3]) + "/"
                    scopes = [item for item in scopes if url_in_scope(item, origin)]
                if is_heritage_record_url(response.url):
                    page = await run_parser(self.document_semaphore, parse_heritage_record, response.content, response.url)
                    break
                if is_docc_url(response.url):
                    page = await run_parser(self.document_semaphore, parse_docc, response.content, response.url)
                    page["source_links"] = page.get("links", [])
                    page["links"] = [row["url"] for row in page.get("links", [])]
                    page["representation"] = "docc-json-extracted"
                    break
                if suffix:
                    page = await run_parser(self.document_semaphore, parse_document_bytes, response.content,
                                            suffix, max_input_bytes=self.max_download_bytes)
                    page["representation"] = "document-extracted"
                    filename = attachment_filename(response.headers)
                    if filename and not page.get("title"):
                        page.update(title=filename, title_provenance="content_disposition_filename_hint")
                    if self.save_original:
                        parameters = inspect.signature(self.save_original).parameters
                        options = {"requested_url": url} if "requested_url" in parameters else {}
                        if "fetched_at" in parameters:
                            # The immutable sidecar and the archived row identify one acquisition.
                            _, obtained = receipt
                            options["fetched_at"] = datetime.fromisoformat(obtained).timestamp()
                        page["original"] = await asyncio.to_thread(self.save_original, response, suffix, **options)
                    break
                markdown_hint = ((target != url and not navigation)
                                 or urlsplit(response.url if navigation else target).path.endswith(".md"))
                if mime in MARKDOWN_MIMES and (mime != "text/plain" or markdown_hint):
                    page = await run_parser(self.text_semaphore, parse_markdown_source, response.content,
                                            response.content_type, response.url)
                    break
                if mime == "text/plain":
                    page = {"title": response.url.rsplit("/", 1)[-1], "authors": [], "published_at": None,
                            "markdown": await run_parser(self.text_semaphore, decode_file, response.content),
                            "engine": "plain-text",
                            "representation": "text-original", "content_kind": "plain_text", "links": [],
                            "quality": {"status": "extracted", "text_fidelity_verified": False,
                                        "source_completeness_verified": False, "encoding_inferred": True},
                            "warnings": ["Plain text was decoded without inferring author, publication date or claim validity."]}
                    break
                if mime not in {"text/html", "application/xhtml+xml", ""}:
                    raise ValueError("unsupported MIME")
                # Keep a valid static HTML fallback if the signalled MD alternate is invalid.
                fallback, links = await run_parser(self.text_semaphore, _html_fallback, self.extract_html,
                                                   response, scopes)
                for candidate in links:
                    if candidate not in attempts and candidate not in requests:
                        requests.insert(0, candidate)
                page = fallback
                if requests and budget.page_requests < budget.max_pages and (not navigation or remaining):
                    fallback_response = response
                    try:
                        alternate_url = requests.pop(0)
                        if navigation:
                            seen = {*attempts, response.url, *(step["from"] for step in navigation)}
                            other = await self._refresh_fetch(budget, alternate_url, scopes, remaining, seen)
                        else:
                            alternate_scope = next(item for item in scopes if url_in_scope(alternate_url, item))
                            other = await budget.fetch(alternate_url, alternate_scope, limit=self.max_download_bytes,
                                                       allowed_scopes=scopes)
                        other_receipt = self.acquired(url), _now()
                        page = await run_parser(self.text_semaphore, parse_markdown_source,
                                                other.content, other.content_type, other.url)
                        response, receipt = other, other_receipt
                    except Exception as exc:
                        page = fallback
                        response = fallback_response
                        page.setdefault("warnings", []).append("Markdown alternate rejected: " + _error(exc))
                break
            except Exception as exc:
                # Never use alternate requests to bypass policy/HTTP denial.
                if navigation:
                    raise
                if (_error(exc) in {"robots_disallowed", "robots_unavailable", "robots_pacing_limit",
                                    "redirect_out_of_scope", "too_large", "budget_exhausted", "download_byte_limit",
                                    "challenge", "login_required", "access_denied", "source_host_stopped"}
                        or network_status_code(exc) in {403, 429}):
                    raise
                if not requests:
                    raise
        if page is None or response is None:
            raise ValueError("unsupported representation")
        acquisition, obtained = receipt
        from .admissions import admissions_context
        context = admissions_context(page, response.url)
        if context is not None:
            page["admissions_context"] = context
        headers = response.headers
        canonical, anchors = response.url, {}
        if page.get("representation") in {"html-extracted", "html-mediawiki"}:
            canonical, anchors = await run_parser(self.text_semaphore, _html_anchors, page, response, scopes)
        versioning = (entry or {}).get("versioning", {})
        version = {"kind": versioning.get("kind", "unknown"), "value": None, "alias": False}
        if version["kind"] == "rolling_current":
            version["value"] = "rolling_current"
        elif version["kind"] == "path_segment":
            match = re.search(versioning.get("pattern", r"(?!)"), urlsplit(response.url).path)
            if match:
                version.update(value=match.group(1), alias=match.group(1) in versioning.get("aliases", []))
        page.update(url=url, final_url=response.url, fetched_at=obtained, cached=False)
        if navigation:
            page["navigation"] = navigation
        page["devdocs"] = {"representation": page["representation"], "retrieved_at": obtained,
            "response_url": response.url,
            "http_last_modified": headers.get("last-modified"), "http_etag": headers.get("etag"),
            "content_language": headers.get("content-language"), "content_sha256": _sha(page["markdown"]),
            "raw_sha256": hashlib.sha256(response.content).hexdigest(), "version_label": version,
            "canonical_url": canonical, "anchors": anchors, "attempted_urls": attempts}
        if self.save_page:
            pending = copy.deepcopy(page)
            saved = self.save_page(acquisition.bind(pending) if acquisition else pending)
            if isinstance(saved, dict):
                page = saved
                page["devdocs"]["content_sha256"] = _sha(page["markdown"])
        self._put(self._pages, url, (time.time(), copy.deepcopy(page)), 32)
        if acquisition and not self.save_page:
            # research_web defers the write. Never put this receipt in the cache.
            page = acquisition.bind(page)
        return page, "read", response

    def select_sections(self, loaded, query, *, max_sections=6, max_chars_per_section=4000,
                        plan=None, admission_alias=False, enforce_alignment=True, precomputed_alignments=None,
                        deadline=None):
        """Rank one shared section corpus without modifying any source text."""
        plan = plan or build_query_plan(query, scoped=True,
            aliases=ADMISSION_QUERY_ALIASES if admission_alias else None)
        terms = set(plan.core_terms)
        if admission_alias:
            terms.add("모집안내")
        relevant_terms = {term for term in terms if not _ADMISSION_YEAR_RE.fullmatch(term)} if admission_alias else terms
        auxiliary = auxiliary_terms(query)
        explicit_terms = _quoted_identifiers(query)
        requested_scope = requested_section_scope(plan)
        pairs = comparison_pairs(plan, requested_scope)
        role_hint = requested_roles(plan)
        page_scopes = {}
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
            if cached.get("content_sha256") == _sha(page["markdown"]):
                alignment = copy.deepcopy(cached["alignment"])
            else:
                alignment = evaluate_document_alignment(page, plan, expired=expired)
                if expired():
                    break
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
        # The cached index must be independent of the requested scope. Reuse
        # source coordinates across identical bodies only within this request.
        exclusion_ranges = {}
        scoped_ranges = {}
        managed_tables = {}
        clipped_sentences = {}
        heading_starts = {}
        suppressed = set()
        unconfirmed_scope_pages = set()

        def selection_ranges(markdown):
            if markdown not in exclusion_ranges:
                exclusion_ranges[markdown] = _excluded_ranges(markdown)
            ranges = exclusion_ranges[markdown]
            if not (requested_scope or role_hint) or "<" not in markdown:
                return ranges
            if markdown not in scoped_ranges:
                scoped_ranges[markdown] = sorted(set(ranges).union(
                    match.span() for match in _SCOPED_NONBODY.finditer(markdown)))
            return scoped_ranges[markdown]

        for page in loaded:
            if expired():
                break
            if (not requested_scope and enforce_alignment and verified_pool
                    and document_context[page["url"]].get("support_level") == "weak_unverified"):
                suppressed.add(page["url"])
                continue
            markdown = page["markdown"]
            key = (page["url"], _sha(markdown))
            indexed = self._indexes.get(key)
            if indexed is None:
                rows, ranges = _index_sections_full(markdown, exclusion_ranges.get(markdown))
                exclusion_ranges[markdown] = ranges
                indexed = rows, len(ranges)
                self._put(self._indexes, key, indexed, 64)
            else:
                self._indexes.move_to_end(key)
            rows, excluded = indexed[:2]
            if (len(rows) >= 4
                    and page.get("content_kind") not in {"metadata_observation", "collection_record"}):
                heading_starts[page["url"]] = _repeated_heading_starts(
                    markdown, rows, max_chars_per_section, expired)
                if "total_timeout" in warnings:
                    break
            roles = {}
            # If these exact siblings are already disambiguated, let the
            # passage matcher retain explicit discussion under either heading.
            alternatives = document_context[page["url"]].get("alternative_headings", {})
            if role_hint and len(rows) > 1 and not any(
                {other.replace(" ", ""), target.replace(" ", "")} == set(role_hint[0])
                for other, target in alternatives.items()
            ):
                roles = sibling_roles(markdown, rows, role_hint[0], selection_ranges(markdown))
            scope = {**requested_scope, "source_role": role_hint[1]} if roles else requested_scope
            page_scopes[page["url"]] = scope
            pipe_tables = "|" in markdown and any(row.table_count for row in rows)
            if pipe_tables and len(rows) > 1:
                rows = bind_note_headings(markdown, rows, _heading_scopes(
                    markdown, rows, scope, selection_ranges(markdown), roles))
            table_rows, table_ranges = (), ()
            if (page.get("content_kind") not in {"plain_text", "metadata_observation"}
                    and page.get("engine") != "pypdf" and (_HTML_TABLE.search(markdown) or pipe_tables)):
                # An unresolved year/row intersection cannot be replaced by
                # the whole grid or nearby prose scored on the table's terms.
                if document_context[page["url"]].get("table_condition_unbound") == "matrix_scope":
                    continue
                ranges = selection_ranges(markdown)
                table_record = document_context[page["url"]].get("table_record")
                missing_note = not table_record and document_context[page["url"]].get("table_condition_unbound") == "footnote"
                table_rows, table_ranges, unavailable = _table_windows(
                    markdown, rows, ranges, scope, page, plan,
                    relevant_terms, auxiliary, max_chars_per_section, expired, roles,
                    record=table_record, missing_note=missing_note)
                if table_ranges:
                    managed_tables[page["url"]] = table_ranges
                    if not scope:
                        # Do not rank surrounding prose on terms in separately
                        # scored cells or in an exception belonging to another field.
                        masked = sorted([*ranges, *table_ranges])
                        rows = [replace(row, index_text=_indexed_text(markdown, row.start, row.end, masked))
                                for row in rows]
                if unavailable and unavailable[1] == "oversized_protected_block" and unavailable[1] not in warnings:
                    warnings.append(unavailable[1])
                if unavailable is not None and continuation is None and not page.get(
                    "quality", {}
                ).get("cache_source_revalidation"):
                    offset, reason = unavailable
                    continuation = {"url": page["url"], "offset": offset,
                                    "reason": reason, "limited": True,
                                    "reader": "read_archive" if self.save_page else "source_url"}
            if scope:
                is_decision_rescued = document_context[page["url"]].get("reason") == "decision_semantic_alignment"
                hidden_ranges = [*selection_ranges(markdown), *table_ranges]
                scoped = _scope_windows(markdown, rows, hidden_ranges, scope, page,
                                        plan, relevant_terms, auxiliary, max_chars_per_section, expired,
                                        document_context[page["url"]].get("inline_api_references", {}), roles,
                                        clipped=clipped_sentences.setdefault(page["url"], {}))
                if is_decision_rescued:
                    scoped = list(scoped)
                    table_list = list(table_rows)
                    if (not scoped and not table_list and not pairs and not expired()
                            and not (enforce_alignment and verified_pool
                                     and document_context[page["url"]].get("support_level") == "weak_unverified")):
                        fallback_rows = _unconfirmed_scope_fallback_rows(
                            markdown, rows, sorted(hidden_ranges), scope, page, roles
                        )
                        if fallback_rows:
                            scoped = fallback_rows
                            unconfirmed_scope_pages.add(page["url"])
                    rows, table_rows = chain(table_list, scoped), ()
                else:
                    rows, table_rows = chain(table_rows, scoped), ()
                if (enforce_alignment and verified_pool
                        and document_context[page["url"]].get("support_level") == "weak_unverified"):
                    suppressed.add(page["url"])
                    rows = (row for row in rows if {"institution", "academic_year"}.issubset(
                        kind for kind, count in Counter(item["kind"] for item in row.scope).items() if count == 1
                    ))
            if (enforce_alignment and not (admission_alias or table_ranges or excluded or pairs
                                           or page["url"] in unconfirmed_scope_pages)
                    and page.get("content_kind") not in {"metadata_observation", "collection_record"}):
                rows = _passage_rows(markdown, rows, plan, document_context[page["url"]],
                                     max_chars_per_section, clipped_sentences.setdefault(page["url"], {}), expired)
            for row in chain(table_rows, rows):
                if expired():
                    break
                if pairs and not matches_pair(row.scope, pairs):
                    continue
                if row.heading_path and _HEADING_ONLY.fullmatch(row.index_text):
                    continue
                if (row.table_count and not row.code_count and not isinstance(row, _ScopedSection)
                        and document_context[page["url"]].get("weekday_list")):
                    row = _schedule_passage(markdown, row, plan, [*selection_ranges(markdown), *table_ranges])
                if (not isinstance(row, _ScopedSection) and not row.code_count and not row.table_count
                        and page.get("content_kind") not in {"metadata_observation", "collection_record"}):
                    begin = prose_start(markdown, row.start, row.end, plan)
                    if begin == row.end:
                        continue
                    if begin > row.start:
                        hidden = sorted([*selection_ranges(markdown), *table_ranges])
                        content = _indexed_text(markdown, begin, row.end, hidden)
                        row = _ProseSection(begin, row.end, row.heading_path, content, 0, 0,
                                            (row.start, row.end))
                    elif (row.heading_path and len(row.index_text) == row.end - begin
                          and (lead := heading_lead(markdown, begin, row.end, plan))):
                        if lead.end == begin:
                            continue
                        row = _ProseSection(begin, lead.end, row.heading_path, markdown[begin:lead.end],
                                            0, 0, (begin, row.end), heading_only=True)
                view = PreparedText(row.index_text, markdown=True)
                if (document_context[page["url"]].get("refutation_sense_negation")
                        and not (row.code_count or row.table_count)):
                    allowed_spans = _allowed_sense_negation_spans(view, plan)
                    if allowed_spans:
                        view = view.relax_sense_negation_spans(allowed_spans)
                if (enforce_alignment and len(row.heading_path) > 1 and not row.code_count
                        and not row.table_count and (alternatives or plan.exclude_terms)):
                    parent = heading_starts.get(page["url"], {}).get(row.start, row.start)
                    if _opposed_parent(row.heading_path, alternatives, plan, view, markdown[parent:row.start]):
                        continue
                counts = Counter(match.group().casefold() for match in _TOKEN.finditer(positive_index_text(row.index_text, plan, view=view)))
                schedule = document_context[page["url"]].get("weekday_list") and not (row.code_count or row.table_count)
                tokens, weights = _matching_tokens(row.index_text, terms, auxiliary, plan=plan, view=view,
                                                    schedule=schedule)
                for unsupported in terms - tokens:
                    counts.pop(unsupported, None)
                for additional in tokens - set(counts):
                    counts[additional] = 1
                corpus.append((page, row, counts, excluded, weights, view))
        df = Counter(term for _, _, counts, _, _, _ in corpus for term in terms if counts[term])
        average = sum(sum(counts.values()) for _, _, counts, _, _, _ in corpus) / max(1, len(corpus))
        scored = []
        for page, section, counts, excluded, weights, view in corpus:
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
                    protected=bool(section.code_count or section.table_count), view=view,
                    source_span=(section.start, section.end), table_evidence=getattr(section, "table_evidence", None))
                if enforce_alignment and not alignment["eligible"]:
                    continue
                score = (score * alignment["score_multiplier"] + alignment["score_bonus"]
                         + min(3.0, document_context[page["url"]]["score"] * .25))
                if isinstance(section, _ScopedSection):
                    score += .5 * len({item["kind"] for item in section.scope}) + section.local_value
                dependent = (isinstance(section, _DependentSection)
                             or isinstance(section, _TableSection) and section.history_term
                             or page["url"] in unconfirmed_scope_pages)
                level = "weak" if dependent else alignment["level"]
                scored.append((score, page, section, matched, excluded, level))
            elif is_decision_rescued and len(section.index_text.strip()) >= 40:
                base_score = 1.0 + min(2.0, document_context[page["url"]]["score"] * .25)
                level = "weak" if page["url"] in unconfirmed_scope_pages else "medium"
                scored.append((base_score, page, section, matched, excluded, level))
        best = max((row[0] for row in scored), default=0)
        ordered = sorted(scored, key=lambda row: -row[0])
        # A passing use of a rare verb can outrank a definition. Only rotate
        # existing weak prose slots on the same page, keeping scores and floors.
        if (enforce_alignment and not (requested_scope or admission_alias)
                and (title := author_query_title(plan)) and _prefer_korean_prose(plan)):
            slots_by_url = {}
            for i, (score, page, section, _, _, level) in enumerate(ordered):
                if (level != "weak" or page.get("title") != title or score < max(.1, best * .25)
                        or section.table_count or section.code_count or isinstance(section, _ScopedSection)):
                    continue
                slots = slots_by_url.setdefault(page["url"], [])
                if (slots and section.heading_path and section.heading_path[-1] in {"내용 요약", "요약", "정의"}
                        and section.end - section.start <= max_chars_per_section
                        and author_lead(page["markdown"][section.start:section.end], title)):
                    carry = ordered[i]
                    for slot in slots:
                        ordered[slot], carry = carry, ordered[slot]
                    ordered[i] = carry
                    slots.clear()
                else:
                    slots.append(i)
        # First give up to two passages per source a chance; fill remaining
        # slots afterwards. All scores use the same cross-document corpus.
        counts, first, overflow = Counter(), [], []
        for item in ordered:
            url = item[1]["url"]
            (first if counts[url] < 2 else overflow).append(item)
            counts[url] += 1
        # Give each requested edition its own slot before consuming more slots
        # on the same edition. Ambiguous labels cannot satisfy a side.
        comparison_kind = next((kind for kind, values in requested_scope.items() if len(values) > 1), None)
        if not comparison_kind and role_hint and len(role_hint[1]) > 1 and any(
                "source_role" in scope for scope in page_scopes.values()):
            comparison_kind = "source_role"
        if comparison_kind:
            sides, remainder = set(), []
            first = []
            for item in ordered:
                side = {value["value"] for value in getattr(item[2], "scope", ()) if value["kind"] == comparison_kind}
                if len(side) == 1 and side.isdisjoint(sides):
                    first.append(item)
                    sides.update(side)
                else:
                    remainder.append(item)
            overflow = remainder
        seen_section_urls = set()
        prefer_prose = (enforce_alignment and not (requested_scope or comparison_kind or admission_alias)
                        and _prefer_korean_prose(plan))
        verified_floor, regular_floor = max(.1, best * .15), max(.1, best * .25)
        prose_floor = regular_floor
        if prefer_prose and ordered and _reference_section(ordered[0][2]):
            # A bibliography can repeat the query in every book title. Compare
            # potential replacements with the best non-reference passage, while
            # retaining the absolute lower bound used for verified passages.
            best_prose = next((row[0] for row in ordered if not _reference_section(row[2])), best)
            prose_floor = max(verified_floor, best_prose * .25)
        reference_slots, displaced_references = {}, []
        recovered, heading_leads, guide_items, raw_markup = [], [], [], {}

        def passages():
            for item in chain(first, overflow):
                yield item, False
            # An item can match only via a compound time label. Reserve all
            # existing slots before checking weaker items in source order.
            room = max_sections - len(sections) - len(displaced_references) - len(recovered) - len(heading_leads)
            if (room <= 0 or not sections or not enforce_alignment or requested_scope or admission_alias
                    or not (guide := program_request(plan))):
                return
            guide_pages = {}
            for item in scored:
                if len(guide_items) >= room or expired():
                    return
                score, page, section, matched, _, level = item
                url = page["url"]
                if (level != "weak" or score >= regular_floor or guide.activity not in matched
                        or url not in seen_section_urls or _reference_section(section)
                        or type(section) is not Section or section.code_count or section.table_count
                        or section.end - section.start > max_chars_per_section
                        or section.index_text != page["markdown"][section.start:section.end]):
                    continue
                if url not in guide_pages:
                    guide_pages[url] = has_program_notice(guide, plan, page, document_context[url], sections)
                if guide_pages[url] and program_entry(guide, section):
                    yield item, True

        for (score, page, section, matched, excluded, section_level), supplemental in passages():
            if expired():
                break
            heading_only = isinstance(section, _ProseSection) and section.heading_only
            if heading_only and len(sections) + len(recovered) + len(heading_leads) >= max_sections:
                continue
            url = page["url"]
            is_decision_rescued = document_context[url].get("reason") == "decision_semantic_alignment"
            verified = (document_context[url].get("support_level") in {"strong", "moderate"}
                        and section_level in {"strong", "medium"})
            first_for_page = url not in seen_section_urls
            floor = verified_floor if verified and first_for_page else regular_floor
            allow_rescued_floor = is_decision_rescued and first_for_page and score >= .1
            ordinary = len(sections) < max_sections and (score >= floor or allow_rescued_floor or supplemental)
            # A reference can provisionally take the first verified passage's
            # slot. Check later prose from that same page at the same floor.
            # A weaker match can only take an equally weak reference slot
            # within the same article, with its literal subject in the excerpt.
            slots = reference_slots.get(url)
            weak_exchange = (bool(slots) and section_level == "weak" and score >= prose_floor
                             and document_context[url].get("support_level") == "moderate"
                             and plan.clarity == "multi_term"
                             and all(sections[i]["intent_alignment"]["level"] == "weak" for i, _ in slots))
            replace_reference = (slots and (weak_exchange or verified and score >= verified_floor)
                                 and not (heading_only or section.code_count or section.table_count)
                                 and not _reference_section(section))
            if not ordinary and not replace_reference:
                continue
            excerpt_terms = relevant_terms
            markdown = page["markdown"]
            ranges = selection_ranges(markdown)
            if page["url"] in managed_tables:
                ranges = [*ranges, *managed_tables[page["url"]]]
            scoped_excerpt = isinstance(section, _ScopedSection)
            clipped = clipped_sentences.get(page["url"], {})
            span = (section.start, section.end) if scoped_excerpt else _excerpt(
                markdown, section, excerpt_terms, max_chars_per_section, auxiliary,
                plan=plan, allow_unmatched=is_decision_rescued, excluded_ranges=ranges,
                clipped=clipped, expired=expired if deadline is not None else None,
                schedule=document_context[url].get("weekday_list") in matched)
            if "total_timeout" in warnings:
                break
            archive_offsets = not page.get("quality", {}).get("cache_source_revalidation")
            if span is None:
                if not ordinary:
                    continue
                warnings.append("oversized_protected_block")
                if continuation is None and archive_offsets:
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
            fallback = isinstance(span, _HeadingFallback)
            if fallback:
                # A clipped window can begin inside an opaque HTML element.
                if markdown not in raw_markup:
                    raw_markup[markdown] = "<" in markdown and bool(re.search(r"<[A-Za-z!/?]", markdown))
                if (len(sections) + len(recovered) >= max_sections or raw_markup[markdown]
                        or page.get("content_kind") in {"metadata_observation", "collection_record"}):
                    continue
            start, end = span
            text = page["markdown"][start:end]
            if section.heading_path and _HEADING_ONLY.fullmatch(text):
                continue
            _, codes, tables = _protected_blocks(text)
            table_row = isinstance(section, _TableSection)
            use_local_index = table_row or isinstance(section, _DependentSection)
            evidence_text = section.index_text if use_local_index else text
            if table_row:
                tables = 1
            token_count = len(_TOKEN.findall(evidence_text))
            excerpt_alignment = section_alignment(evidence_text, section.heading_path, plan,
                document_context[page["url"]], token_count=token_count,
                protected=bool(codes or tables), source_span=(start, end),
                table_evidence=getattr(section, "table_evidence", None))
            if excerpt_alignment.get("weekday_list") and (
                    span in clipped or _incomplete_schedule(markdown, start, end, section)):
                continue
            # Be conservative with labels, isolated terms and disclaimed topics.
            reread = isinstance(span, _ClippedHeadingFallback)
            if reread and (span not in clipped or not excerpt_alignment["eligible"]
                           or excerpt_alignment["weak_short_terms"] or excerpt_alignment["denied_only_terms"]
                           or document_context[page["url"]].get("support_level") not in {"strong", "moderate"}):
                continue
            if fallback:
                # An exclusion may be just beyond the cut. Check the actual
                # sentence before telling the caller to reopen that range.
                source = markdown[slice(*clipped[span])] if reread else text
                if ((not reread and excerpt_alignment["level"] != "strong") or codes or tables
                        or token_count <= len(excerpt_terms)
                        or (len(excerpt_terms) > 1 and excerpt_alignment["score_bonus"] <= 0)
                        or not _independent_prose(source, plan)):
                    continue
                if expired():
                    break
            if is_decision_rescued:
                if enforce_alignment and not excerpt_alignment["eligible"] and (
                    excerpt_alignment["matched_terms"] or excerpt_alignment["denied_only_terms"]
                ):
                    continue
            else:
                if enforce_alignment and not excerpt_alignment["eligible"]:
                    continue
                if admission_alias and not relevant_terms.intersection(_matching_tokens(evidence_text, relevant_terms, auxiliary, plan=plan)[0]):
                    continue
                checked_text = evidence_text if use_local_index else _indexed_text(markdown, start, end, ranges)
                if not terms.intersection(_matching_tokens(checked_text,
                                                           terms, auxiliary, plan=plan)[0]):
                    continue
            scope_start, scope_end = getattr(section, "parent_range", (section.start, section.end))
            if (text.startswith("**") and not (scoped_excerpt or codes or tables or fallback or span in clipped
                                               or replace_reference or is_decision_rescued)
                    and excerpt_alignment["eligible"] and end < section.end and len(text) < max_chars_per_section):
                room = max_chars_per_section - len(text)
                lead = _record_description(text, markdown[end:min(section.end, end + room + 32)], room, plan)
                if (lead and not any(a < end + len(lead) and b > end for a, b in ranges)
                        and section_alignment(text + lead, section.heading_path, plan, document_context[page["url"]],
                                              token_count=len(_TOKEN.findall(text + lead))) == excerpt_alignment):
                    end += len(lead)
                    text = evidence_text = markdown[start:end]
            parent = heading_starts.get(page["url"], {}).get(start)
            if (parent is not None and start == scope_start and end - parent <= max_chars_per_section
                    and not (table_row or codes or tables or fallback or span in clipped)
                    and not any(a < start and b > parent for a, b in ranges)
                    and _prefix_fits(markdown[parent:start], section, page_scopes[page["url"]])):
                start = scope_start = parent
                text = evidence_text = markdown[start:end]
            meta = copy.deepcopy(page["devdocs"])
            anchors = meta.pop("anchors", {})
            meta.pop("attempted_urls", None)
            anchor = anchors.get(section.heading_path[-1]) if section.heading_path else None
            if (admission_alias and "모집안내" in _ranking_tokens(text, preserve={"모집안내"})
                    and "모집요강" not in _ranking_tokens(text, preserve={"모집요강"})):
                kinds = ["admissions_guide_alias"]
            else:
                kinds = ["query_terms"] if terms.intersection(_ranking_tokens(evidence_text, preserve=terms)) else []
            kinds.extend(sorted({match.term.kind for match in auxiliary_matches(evidence_text, auxiliary)
                                 if terms.intersection(match.term.parts)}))
            local_index = section.index_text if scoped_excerpt else _indexed_text(markdown, start, end, ranges)
            local_terms = terms.intersection(_matching_tokens(local_index, terms, auxiliary, plan=plan)[0])
            if table_row and section.history_term:
                kinds.append("korean_ordinal_history")
                local_terms.add(section.history_term)
            if (isinstance(section, _DependentSection) or (table_row and section.history_term)
                    or url in unconfirmed_scope_pages):
                excerpt_alignment["level"] = "weak"
            if day := excerpt_alignment.get("weekday_list"):
                kinds.append("korean_weekday_list")
                local_terms.add(day)
            local_terms = sorted(local_terms)
            if replace_reference:
                replace_reference = (not (fallback or codes or tables or span in clipped)
                                     and (excerpt_alignment["level"] in {"strong", "medium"} or (
                                         weak_exchange and not excerpt_alignment["weak_short_terms"]
                                         and not excerpt_alignment["denied_only_terms"]))
                                     and _supported_prose(local_index, str(page.get("title") or ""),
                                                          plan, local_terms, require_subject=weak_exchange))
                if not ordinary and not replace_reference:
                    continue
            evidence = section.scope if scoped_excerpt else ()
            scope_counts = Counter(item["kind"] for item in evidence)
            references = inline_api_evidence(
                text, page.get("final_url") or page["url"],
                document_context[page["url"]].get("inline_api_references", {}).keys(),
            )
            scope = page_scopes[page["url"]]
            scope_data = {"scope_evidence": list(evidence),
                          "unconfirmed_scope": sorted(kind for kind in scope if scope_counts[kind] != 1)
                          } if scope or evidence else {}
            target = heading_leads if heading_only else recovered if fallback else sections
            if supplemental:
                target = guide_items
            target.append({"url": page["url"], "text": text, "heading_path": list(section.heading_path),
                "char_range": [start, end], "section_char_range": [scope_start, scope_end],
                "score": round(score, 4), "matched_terms": local_terms, "excluded_regions": excluded,
                "intent_alignment": {"level": ("medium" if is_decision_rescued and not excerpt_alignment["matched_terms"]
                                               and url not in unconfirmed_scope_pages
                                               else excerpt_alignment["level"]),
                                     "document_level": document_context[page["url"]]["level"]},
                "code_count": codes,
                "table_count": tables,
                "truncated": start != scope_start or end != scope_end,
                "continue": {"url": page["url"], "offset": end} if archive_offsets and end < scope_end else None,
                "academic_years": sorted(set(_ACADEMIC_YEAR_RE.findall(text))),
                "match_kinds": kinds,
                "table_structure": ("source_cell" if "cell_text_sha256" in section.table_evidence else "source_row")
                    if table_row else (
                    "not_reconstructed" if page.get("engine") == "pypdf" else "source_extraction"),
                "anchor": {"verified": bool(anchor), "id": anchor}, **meta, **scope_data,
                **({"inline_api_references": references} if references else {}),
                **({"table_evidence": section.table_evidence} if table_row else {}),
                **({"quote_eligible": False, "quote_omission_reason": "incomplete_sentence",
                    "sentence_char_range": list(clipped[span])} if not table_row and span in clipped else {})})
            if supplemental:
                target[-1]["intent_alignment"]["level"] = "weak"
            elif heading_only:
                if span not in clipped:
                    target[-1].update(quote_eligible=False, quote_omission_reason="heading_only_match")
                target[-1]["intent_alignment"]["level"] = "weak"
            elif not fallback:
                if replace_reference:
                    # Rotate only this page's reference positions. Keep the
                    # score order of its references and every other page's slot.
                    slots = reference_slots.pop(url)
                    for position, _ in slots:
                        sections[position], sections[-1] = sections[-1], sections[position]
                    if weak_exchange:
                        # References moved one position down, possibly into
                        # the new last slot. Keep their original scores.
                        positions = [pos for pos, _ in slots[1:]]
                        if ordinary:
                            positions.append(len(sections) - 1)
                        if positions:
                            reference_slots[url] = [(pos, prev) for pos, (_, prev) in zip(positions, slots)]
                    if not ordinary:
                        # Do not spend another source's first-pass slot on the
                        # displaced entry, even if the budget is not full yet.
                        displaced = sections.pop()
                        if slots[-1][1] >= regular_floor:
                            displaced_references.append((slots[-1][1], displaced))
                elif (prefer_prose and (first_for_page or url in reference_slots)
                      and not (scope or is_decision_rescued or section.code_count or section.table_count)
                      and page.get("content_kind") not in {"metadata_observation", "collection_record"}
                      and _reference_section(section)):
                    reference_slots.setdefault(url, []).append((len(sections) - 1, score))
                seen_section_urls.add(url)
        # Recovered passages must not change the priority of successful ones.
        displaced_references.sort(key=lambda pair: -pair[0])
        sections.extend(row for _, row in displaced_references[:max_sections - len(sections)])
        sections.extend(recovered[:max_sections - len(sections)])
        sections.extend(heading_leads[:max_sections - len(sections)])
        sections.extend(guide_items[:max_sections - len(sections)])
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
        deadline = time.monotonic() + QUERY_SECONDS
        try:
            async with asyncio.timeout(QUERY_SECONDS):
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
                        page, status, _ = await self._page(url, scopes, entry, ttl_hours, budget)
                        page = annotate_reviewed_page(page)
                        meta = copy.deepcopy(page["devdocs"])
                        meta.pop("anchors", None)
                        meta.pop("attempted_urls", None)
                        age = max(0, time.time() - datetime.fromisoformat(meta["retrieved_at"]).timestamp())
                        page_rows.append({"url": url, "final_url": page.get("final_url", url), "status": status,
                                          **({"source_url": page["url"]} if page["url"] != url else {}),
                                          "cache_age_seconds": round(age, 3), "warnings": page.get("warnings", []),
                                          **({"encoding": page["encoding"]} if "encoding" in page else {}),
                                          **({"document_coverage": _metadata_projection(page["coverage"])} if "coverage" in page else {}),
                                          **({"extraction_quality": _metadata_projection(page["quality"])} if "quality" in page else {}),
                                          **({"full_text": _metadata_projection(page["full_text"])} if "full_text" in page else {}),
                                          **({"admissions_context": copy.deepcopy(page["admissions_context"])} if "admissions_context" in page else {}),
                                          **meta})
                        if is_pdf_extraction(page):
                            page_rows[-1].update(source_limits=pdf_quotation_limits(page),
                                section_omission_reason=PDF_QUOTE_HOLD,
                                read_document_hint={"url_or_path": page["url"]})
                            if page.get("page_window"):
                                page_rows[-1]["read_document_hint"]["pages"] = page["page_window"]
                            if PDF_QUOTE_HOLD not in warnings:
                                warnings.append(PDF_QUOTE_HOLD)
                            if self.pdf_page_view:
                                page_rows[-1].update(await run_parser(
                                    self.document_semaphore, self.pdf_page_view, page, page.get("page_window")))
                        elif hold := text_quote_hold(page):
                            page_rows[-1].update(quote_eligible=False, section_omission_reason=hold)
                            if hold not in warnings:
                                warnings.append(hold)
                        else:
                            loaded.append(page)
                    except Exception as exc:
                        page_rows.append({"url": url, "status": _error(exc), **_parser_error_details(exc)})
                if not candidates:
                    warnings.append("no_document_candidates")
                if time.monotonic() >= deadline:
                    raise TimeoutError
                selected = await run_parser(
                    self._section_slot, self.select_sections, loaded, query, max_sections=max_sections,
                    max_chars_per_section=max_chars_per_section, plan=plan, deadline=deadline,
                    admission_alias=admission_alias, enforce_alignment=enforce)
        except TimeoutError:
            selected = {"sections": [], "continue": None, "warnings": ["total_timeout"],
                        "alignments": [], "rejected_pages": []}
        if "total_timeout" in selected["warnings"]:
            budget.reasons.append("total_timeout")
        sections, continuation = selected["sections"], selected["continue"]
        warnings.extend(selected["warnings"])
        requested_years = plan.scope_request.wanted.get("academic_year")
        years = ({item["value"] for item in row.get("scope_evidence", ())
                  if item["kind"] == "academic_year"} or row["academic_years"] for row in sections)
        if requested_years and any(values and not requested_years.intersection(values) for values in years):
            warnings.append("academic_year_mismatch")
        failures = any(row["status"] not in {"read", "cached"} for row in page_rows)
        status = "ok" if sections else "no_relevant_sections"
        if failures or warnings or budget.reasons or mapped.get("truncated"):
            status = ("partial" if loaded or any(row.get("section_omission_reason") for row in page_rows)
                      else "blocked" if any("robots" in row["status"] for row in page_rows) else "error")
        if enforce and candidates and not sections and not failures and not budget.reasons and not warnings:
            status = "no_aligned_candidates"
        if not loaded and any("robots" in row["status"] for row in mapped.get("discovery", {}).get("errors", [])):
            status = "blocked"
        discovery = mapped.get("discovery", {"requests": 0, "errors": [], "limits_reached": []})
        return _bounded({"status": status, "scope": scope, "discovery": discovery, "pages": page_rows,
            "sections": sections, "not_selected_candidates": [row for row in candidates
                if row["url"] not in {page["url"] for page in page_rows}][:5],
            "intent_diagnostics": intent_diagnostics(plan, candidates, selected["alignments"]),
            "rejected_pages": selected["rejected_pages"],
            **({"continue": continuation} if continuation else {}),
            "as_of": _retrieval_range(page_rows),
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
