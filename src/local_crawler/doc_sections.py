"""The section index of a Markdown body: headings, protected blocks and exact offsets."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import re
import unicodedata

from .doc_terms import _HANGUL_TERM_RE, _MOJIP_SPACE_RE, _TOKEN
from .korean_match import auxiliary_matches
from .query_intent import _ATX_HEADING_RE, first_query_match_position

_HTML_TABLE = re.compile(r"<table(?=[\s/>])", re.I)
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_MILLION_RAW_RE = re.compile(r"\b(?:1\s+million|1m|1,000,000)\b")
_EXCLUDED_PATTERNS = (
    re.compile(r"(?m)^[^\r\n]*(?:__NEXT_DATA__|self\.__next_f|__next_f\.push)[^\r\n]{2048,}"),
    re.compile(r"(?ms)^\s*[\[{][^\n]{2048,}\s*$"),
    re.compile(r"[A-Za-z0-9+/=]{2048,}"),
    re.compile(r"(?m)(?:^\s*(?:[-*+]\s+)?\[[^\]\n]+\]\([^\n]+\)\s*\n){5,}"),
)
_SENTENCE_AFTER_LIST = re.compile(r"(?m)^[ \t]*[-*+][ \t][^\n]*\n\s*(\[[^\]\n]+[.。!?]\]\([^\n]+\)\s*)\Z")
_HTML_COMMENT_RE = re.compile(r"<!--.*?(?:-->|$)")
_HTML_TABLE_START_RE = re.compile(r"^ {0,3}<table(?=[\s/>])", re.I)
_HTML_TABLE_TAG_RE = re.compile(r"<(/?)table(?=[\s/>])[^>]*>", re.I)
_MD_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{3,}.*\|")
_SETEXT_UNDERLINE_RE = re.compile(r"^ {0,3}(={3,}|-{3,})[ \t]*$")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _excluded_ranges(text: str) -> list[tuple[int, int]]:
    """Index-only noise exclusions. The stored Markdown is never rewritten."""
    excluded = []
    for pattern in _EXCLUDED_PATTERNS:
        for found in pattern.finditer(text):
            # A linked sentence below a list of links is a statement of its own.
            sentence = _SENTENCE_AFTER_LIST.search(text, *found.span())
            excluded.append((found.start(), sentence.start(1) if sentence else found.end()))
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


_HEADING_ONLY = re.compile(r" {0,3}(?:#{1,6}[ \t]+[^\n]+|[^\n]+\n {0,3}(?:={3,}|-{3,}))\s*")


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
