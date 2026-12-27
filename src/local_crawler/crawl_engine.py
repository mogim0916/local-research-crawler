"""Whole-site crawl scheduler, scope compiler, and Firecrawl v2 discovery manager.

Coordinates UrlPolicy, PageReader, JobStore, optional sitemap fetching, and optional
incremental revisit planning strictly through crawl_contract types.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import heapq
import inspect
import json
import math
import os
import posixpath
import random
import re
import struct
import re._parser as sre_parse
import time
import unicodedata
import uuid
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import lru_cache
from typing import Any
from urllib.parse import unquote, urlsplit, urlunsplit

from .crawl_contract import (
    ACTIVE,
    MAX_DISCOVERY_DEPTH,
    MAX_JOB_PAGES,
    MAX_LINKS_PER_PAGE,
    MAX_RESULT_BYTES,
    CrawlRequest,
    JobKind,
    JobRecord,
    JobStore,
    PageRead,
    PageReader,
    ReadOptions,
    ReadProblem,
    ResultPage,
    Task,
    TaskError,
    UrlPolicy,
    Validators,
    is_private,
)
from .extraction_formats import JobBudget, JobExtraction
from .extraction_job import MAX_EXTRACT_PAGES, ExtractJob
from .urls import CONTROL_CHARACTER, ascii_host, bare_host, host_relation, is_internal_host, site_port

__all__ = ["CompiledScope", "CrawlEngine"]

_MAX_PATTERNS = 1000
_MAX_PATTERN_LENGTH = 2000
_MAX_URL_LENGTH = 8192
_MAX_REGEX_INPUT = 4096
_MAX_REPEAT_PRODUCT = 1000
_MAX_UNBOUNDED_REPEATS = 2
_MAX_SNAPSHOT_BYTES = 16 * 1024 * 1024
_MAX_SITEMAP_LASTMOD = 20_000
_MAX_SITEMAP_ENTRIES = 200_000
_MAX_DISCOVER_SCAN = 100_000
_MAX_DISCOVER_WARNINGS = 50
_MAX_CACHED_ORIGINS = 1024
_MAX_TRACKED_HOSTS = 2048
_MAX_SEARCH_LENGTH = 500
_MAX_SEARCH_TOKENS = 32
_MAX_REASON_LEN = 64
_ROBOTS_CACHE_TTL = 3600.0
_ROBOTS_ERROR_TTL = 60.0
_RETRY_POLL_INTERVAL = 0.5
_SITEMAP_TIMEOUT = 330.0             # the sitemap reader ends by itself at 300 with what it has
_SITEMAP_READ = "sitemap_read"       # job note: the site's list is stored in the queue
_STATE_HEADER = struct.Struct("<Q")  # results already known to the snapshot that follows
_LEASE_POLL_INTERVAL = 0.5
_CONNECT_FAILURE_CODES = frozenset({"network", "timeout", "dns", "tls"})
_SPACE_RE = re.compile(r"\s")
_TOKEN_RE = re.compile(r"[0-9A-Za-z\uAC00-\uD7A3\u3131-\u318E\u4E00-\u9FFF]+")
_UNICODE_FULL_RANGE = ((0, 0x10FFFF),)


def _decode_path_safely(raw_path: str) -> tuple[str, bool]:
    """Decode percent-encoding up to 5 rounds and normalize dot segments.

    Returns (normalized_path, ok). ok is False if excessively encoded.
    """
    path = raw_path or "/"
    had_trailing_slash = path.endswith("/")
    for _ in range(5):
        decoded = unquote(path, errors="replace")
        if decoded == path:
            break
        path = decoded
    else:
        return "", False
    # Check whether the final decoded form ended in a slash before normpath trims it.
    if path.endswith("/"):
        had_trailing_slash = True
    normalized = posixpath.normpath(path.replace("\\", "/"))
    if not normalized.startswith("/"):
        normalized = "/" + normalized
    # Keep a trailing slash for regex path matching (e.g. ^/docs/$), except root.
    if had_trailing_slash and normalized != "/" and not normalized.endswith("/"):
        normalized += "/"
    return unicodedata.normalize("NFC", normalized), True


@dataclass(frozen=True)
class _ParsedUrl:
    normalized: str
    scheme: str
    host: str
    apex: str
    port: int
    is_default_port: bool
    raw_path: str
    decoded_path: str
    prefix_path: str
    query: str


@lru_cache(maxsize=8192)
def _parse_url(raw_url: str) -> tuple[_ParsedUrl | None, str | None]:
    """Validate and parse an HTTP(S) URL. Returns (parsed, None) or (None, reason)."""
    if not isinstance(raw_url, str):
        return None, "invalid_url"
    if not raw_url or CONTROL_CHARACTER.search(raw_url):
        return None, "invalid_url"
    text = raw_url.strip()
    if not text or len(text) > _MAX_URL_LENGTH:
        return None, "invalid_url" if not text else "url_too_long"
    if _SPACE_RE.search(text):
        return None, "invalid_url"
    try:
        parts = urlsplit(text)
    except ValueError:
        return None, "invalid_url"
    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"}:
        return None, "unsupported_scheme"
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        return None, "credentials_not_allowed"
    if "\\" in parts.netloc:
        return None, "invalid_url"
    raw_host = parts.hostname
    if not raw_host or "%" in raw_host:
        return None, "invalid_url"
    try:
        port = parts.port
    except ValueError:
        return None, "invalid_url"
    if port is not None and not 1 <= port <= 65535:
        return None, "invalid_url"
    default_port = 443 if scheme == "https" else 80
    effective_port = port if port is not None else default_port
    if is_internal_host(raw_host):
        return None, "non_public"
    host = ascii_host(raw_host)
    if host is None:
        return None, "invalid_url"
    if is_internal_host(host):
        return None, "non_public"
    raw_path = parts.path or "/"
    decoded_path, ok = _decode_path_safely(raw_path)
    if not ok:
        return None, "ambiguous_path"
    prefix_path = decoded_path.rstrip("/")
    netloc_host = f"[{host}]" if ":" in host else host
    netloc = netloc_host if effective_port == default_port else f"{netloc_host}:{effective_port}"
    normalized = urlunsplit((scheme, netloc, raw_path, parts.query, ""))
    return (
        _ParsedUrl(
            normalized=normalized,
            scheme=scheme,
            host=host,
            apex=bare_host(host),
            port=effective_port,
            is_default_port=effective_port == default_port,
            raw_path=raw_path,
            decoded_path=decoded_path,
            prefix_path=prefix_path,
            query=parts.query,
        ),
        None,
    )


def _format_origin(parsed: _ParsedUrl) -> str:
    netloc_host = f"[{parsed.host}]" if ":" in parsed.host else parsed.host
    default_port = 443 if parsed.scheme == "https" else 80
    if parsed.port == default_port:
        return f"{parsed.scheme}://{netloc_host}"
    return f"{parsed.scheme}://{netloc_host}:{parsed.port}"


# --- Linear-time regex safety analyzer (prevents ReDoS without helper processes) ---

def _merge_ranges(ranges: list[tuple[int, int]]) -> tuple[tuple[int, int], ...]:
    if not ranges:
        return ()
    ordered = sorted(ranges)
    merged = [ordered[0]]
    for lo, hi in ordered[1:]:
        prev_lo, prev_hi = merged[-1]
        if lo <= prev_hi + 1:
            merged[-1] = (prev_lo, max(prev_hi, hi))
        else:
            merged.append((lo, hi))
    return tuple(merged)


def _complement_ranges(ranges: tuple[tuple[int, int], ...]) -> tuple[tuple[int, int], ...]:
    out: list[tuple[int, int]] = []
    cursor = 0
    for lo, hi in ranges:
        if cursor < lo:
            out.append((cursor, lo - 1))
        cursor = hi + 1
    if cursor <= 0x10FFFF:
        out.append((cursor, 0x10FFFF))
    return tuple(out)


def _ranges_overlap(
    left: tuple[tuple[int, int], ...], right: tuple[tuple[int, int], ...]
) -> bool:
    i = j = 0
    while i < len(left) and j < len(right):
        l_lo, l_hi = left[i]
        r_lo, r_hi = right[j]
        if l_lo <= r_hi and r_lo <= l_hi:
            return True
        if l_hi < r_hi:
            i += 1
        else:
            j += 1
    return False


def _fold_char_range(code: int, ignorecase: bool) -> list[tuple[int, int]]:
    if not ignorecase:
        return [(code, code)]
    ch = chr(code)
    variants = {ord(ch), ord(ch.lower()), ord(ch.upper())}
    return [(v, v) for v in variants]


def _category_ranges(cat: Any) -> tuple[tuple[int, int], ...] | None:
    if cat == sre_parse.CATEGORY_DIGIT:
        return ((48, 57),)
    if cat == sre_parse.CATEGORY_NOT_DIGIT:
        return _complement_ranges(((48, 57),))
    if cat == sre_parse.CATEGORY_SPACE:
        return ((9, 13), (32, 32))
    if cat == sre_parse.CATEGORY_NOT_SPACE:
        return _complement_ranges(((9, 13), (32, 32)))
    if cat == sre_parse.CATEGORY_WORD:
        return ((48, 57), (65, 90), (95, 95), (97, 122))
    if cat == sre_parse.CATEGORY_NOT_WORD:
        return _complement_ranges(((48, 57), (65, 90), (95, 95), (97, 122)))
    return None


def _item_charset(
    op: Any, av: Any, ignorecase: bool, dotall: bool
) -> tuple[tuple[int, int], ...] | None:
    """Return a conservative character-range set for a single-character AST node."""
    if op == sre_parse.LITERAL:
        return _merge_ranges(_fold_char_range(av, ignorecase))
    if op == sre_parse.NOT_LITERAL:
        excluded = _merge_ranges(_fold_char_range(av, ignorecase))
        return _complement_ranges(excluded)
    if op == sre_parse.ANY:
        return _UNICODE_FULL_RANGE if dotall else _complement_ranges(((10, 10),))
    if op == sre_parse.IN:
        negate = False
        collected: list[tuple[int, int]] = []
        for sub_op, sub_av in av:
            if sub_op == sre_parse.NEGATE:
                negate = True
            elif sub_op == sre_parse.LITERAL:
                collected.extend(_fold_char_range(sub_av, ignorecase))
            elif sub_op == sre_parse.RANGE:
                lo, hi = sub_av
                if ignorecase:
                    if hi - lo > 256:
                        return _UNICODE_FULL_RANGE
                    for code in range(lo, hi + 1):
                        collected.extend(_fold_char_range(code, True))
                else:
                    collected.append((lo, hi))
            elif sub_op == sre_parse.CATEGORY:
                # Unicode categories can match beyond ASCII; treat conservatively as broad.
                cat_r = _category_ranges(sub_av)
                if cat_r is None:
                    return _UNICODE_FULL_RANGE
                collected.extend(cat_r)
                if sub_av in (sre_parse.CATEGORY_WORD, sre_parse.CATEGORY_DIGIT,
                              sre_parse.CATEGORY_SPACE):
                    return _UNICODE_FULL_RANGE if negate else _merge_ranges(collected)
            else:
                return _UNICODE_FULL_RANGE
        merged = _merge_ranges(collected)
        return _complement_ranges(merged) if negate else merged
    return None


def _is_nullable_seq(seq: Sequence[tuple[Any, Any]]) -> bool:
    for op, av in seq:
        if op in (sre_parse.AT, sre_parse.ASSERT, sre_parse.ASSERT_NOT):
            continue
        if op == sre_parse.SUBPATTERN:
            if not _is_nullable_seq(av[3]):
                return False
        elif op in (sre_parse.MAX_REPEAT, sre_parse.MIN_REPEAT, sre_parse.POSSESSIVE_REPEAT):
            if av[0] > 0 and not _is_nullable_seq(av[2]):
                return False
        elif op == sre_parse.BRANCH:
            if not any(_is_nullable_seq(b) for b in av[1]):
                return False
        elif op == sre_parse.ATOMIC_GROUP:
            if not _is_nullable_seq(av):
                return False
        else:
            return False
    return True


def _first_charset_of_seq(
    seq: Sequence[tuple[Any, Any]], ignorecase: bool, dotall: bool
) -> tuple[tuple[int, int], ...] | None:
    """Return the first-character set of a non-nullable sequence, or None if unprovable."""
    for op, av in seq:
        if op in (sre_parse.AT, sre_parse.ASSERT, sre_parse.ASSERT_NOT):
            continue
        if op == sre_parse.SUBPATTERN:
            sub = _first_charset_of_seq(av[3], ignorecase, dotall)
            if sub is not None:
                return sub
            return None
        if op == sre_parse.ATOMIC_GROUP:
            return _first_charset_of_seq(av, ignorecase, dotall)
        return _item_charset(op, av, ignorecase, dotall)
    return None


def _repeat_body_charset(
    body: Sequence[tuple[Any, Any]], ignorecase: bool, dotall: bool
) -> tuple[tuple[int, int], ...] | None:
    """If a repeat body matches one single character class, return its ranges."""
    if len(body) != 1:
        return None
    op, av = body[0]
    if op == sre_parse.SUBPATTERN:
        return _repeat_body_charset(av[3], ignorecase, dotall)
    return _item_charset(op, av, ignorecase, dotall)


def _fmt_pattern(pattern: str) -> str:
    # Keep backslashes literal for printable patterns so callers can match the pattern name.
    if pattern.isprintable():
        return f"'{pattern}'"
    return repr(pattern)


def _check_regex_safety(pattern: str) -> re.Pattern[str]:
    """Compile a regex and reject patterns prone to catastrophic or severe polynomial ReDoS.

    Uses Python's stdlib re._parser AST so no subprocess or third-party engine is required:
    - rejects backreferences (NP-complete)
    - rejects nested variable quantifiers inside any repeat with max > 1 (e.g. (a+)+$, (.*a){20})
    - rejects overlapping or nullable alternations inside repeats (e.g. (a|aa)+, (a|a?)+)
    - rejects adjacent overlapping variable quantifiers (e.g. a*a*a*b, .*.*x)
    - caps cumulative fixed repetition products and total non-delimited unbounded repeats
    - rejects assertions inside repeats with max > 1
    """
    if not isinstance(pattern, str):
        raise ValueError(f"정규식 패턴은 문자열이어야 합니다: {pattern!r}")
    if len(pattern) > _MAX_PATTERN_LENGTH:
        raise ValueError(
            f"정규식 패턴이 최대 길이({_MAX_PATTERN_LENGTH}자)를 초과했습니다: {_fmt_pattern(pattern[:80])}"
        )
    try:
        compiled = re.compile(pattern)
        parsed = sre_parse.parse(pattern)
    except re.error as exc:
        raise ValueError(f"잘못된 정규식 패턴 {_fmt_pattern(pattern)}: {exc}") from exc

    flags = parsed.state.flags
    ignorecase = bool(flags & re.IGNORECASE)
    dotall = bool(flags & re.DOTALL)
    # Note: inline (?i)/(?s) flags inside a subpattern are reflected in parsed.state.flags
    # on Python 3.12 when scoped globally; for safety also track local flags per subpattern.
    _walk_seq(
        parsed,
        pattern=pattern,
        in_repeat=False,
        repeat_product=1,
        ignorecase=ignorecase,
        dotall=dotall,
    )
    return compiled


def _walk_seq(
    seq: Sequence[tuple[Any, Any]],
    *,
    pattern: str,
    in_repeat: bool,
    repeat_product: int,
    ignorecase: bool,
    dotall: bool,
) -> int:
    """Validate an AST sequence and return the max non-delimited unbounded repeat count."""
    items = list(seq)
    prev_var_charset: tuple[tuple[int, int], ...] | None = None
    unbounded_count = 0

    for idx, (op, av) in enumerate(items):
        if op in (sre_parse.GROUPREF, sre_parse.GROUPREF_EXISTS):
            raise ValueError(
                f"역참조를 포함한 안전하지 않은 정규식 패턴입니다: {_fmt_pattern(pattern)}"
            )

        if op in (sre_parse.ASSERT, sre_parse.ASSERT_NOT):
            if in_repeat:
                raise ValueError(
                    "반복 내부 전방/후방 탐색을 포함한 안전하지 않은 정규식 패턴입니다: "
                    f"{_fmt_pattern(pattern)}"
                )
            sub_count = _walk_seq(
                av[1],
                pattern=pattern,
                in_repeat=False,
                repeat_product=repeat_product,
                ignorecase=ignorecase,
                dotall=dotall,
            )
            unbounded_count = max(unbounded_count, sub_count)
            prev_var_charset = None
            continue

        if op == sre_parse.SUBPATTERN:
            add_flags, del_flags = av[1], av[2]
            sub_ic = (ignorecase or bool(add_flags & re.IGNORECASE)) and not bool(
                del_flags & re.IGNORECASE
            )
            sub_dot = (dotall or bool(add_flags & re.DOTALL)) and not bool(del_flags & re.DOTALL)
            sub_count = _walk_seq(
                av[3],
                pattern=pattern,
                in_repeat=in_repeat,
                repeat_product=repeat_product,
                ignorecase=sub_ic,
                dotall=sub_dot,
            )
            unbounded_count += sub_count
            prev_var_charset = None
            continue

        if op == sre_parse.ATOMIC_GROUP:
            sub_count = _walk_seq(
                av,
                pattern=pattern,
                in_repeat=in_repeat,
                repeat_product=repeat_product,
                ignorecase=ignorecase,
                dotall=dotall,
            )
            unbounded_count += sub_count
            prev_var_charset = None
            continue

        if op == sre_parse.BRANCH:
            branches = av[1]
            if in_repeat:
                seen_starts: list[tuple[tuple[int, int], ...]] = []
                for branch in branches:
                    if _is_nullable_seq(branch):
                        raise ValueError(
                            "반복 내부에 빈 문자열 매칭 분기가 있는 안전하지 않은 패턴입니다: "
                            f"{_fmt_pattern(pattern)}"
                        )
                    first = _first_charset_of_seq(branch, ignorecase, dotall)
                    if first is None:
                        raise ValueError(
                            "반복 내부에 겹칠 수 있는 분기가 있는 안전하지 않은 패턴입니다: "
                            f"{_fmt_pattern(pattern)}"
                        )
                    for existing in seen_starts:
                        if _ranges_overlap(existing, first):
                            raise ValueError(
                                "반복 내부에 중첩 가능한 분기가 있는 안전하지 않은 패턴입니다: "
                                f"{_fmt_pattern(pattern)}"
                            )
                    seen_starts.append(first)
            max_branch = 0
            for branch in branches:
                b_count = _walk_seq(
                    branch,
                    pattern=pattern,
                    in_repeat=in_repeat,
                    repeat_product=repeat_product,
                    ignorecase=ignorecase,
                    dotall=dotall,
                )
                if b_count > max_branch:
                    max_branch = b_count
            unbounded_count += max_branch
            prev_var_charset = None
            continue

        if op in (sre_parse.MAX_REPEAT, sre_parse.MIN_REPEAT, sre_parse.POSSESSIVE_REPEAT):
            min_rep, max_rep, body = av
            is_variable = min_rep != max_rep
            is_unbounded = max_rep == sre_parse.MAXREPEAT or (max_rep - min_rep) >= 20
            if max_rep != sre_parse.MAXREPEAT:
                new_product = repeat_product * max(1, max_rep)
                if new_product > _MAX_REPEAT_PRODUCT:
                    raise ValueError(
                        "반복 횟수가 과도하게 큰 안전하지 않은 정규식 패턴입니다: "
                        f"{_fmt_pattern(pattern)}"
                    )
            else:
                new_product = repeat_product

            if in_repeat and (is_variable or max_rep > 1):
                raise ValueError(
                    f"중첩된 반복으로 인해 안전하지 않은 정규식 패턴입니다: {_fmt_pattern(pattern)}"
                )

            _walk_seq(
                body,
                pattern=pattern,
                in_repeat=in_repeat or max_rep > 1,
                repeat_product=new_product,
                ignorecase=ignorecase,
                dotall=dotall,
            )

            body_charset = _repeat_body_charset(body, ignorecase, dotall) if is_variable else None
            if is_variable:
                effective_charset = body_charset or _UNICODE_FULL_RANGE
                if prev_var_charset is not None and _ranges_overlap(
                    prev_var_charset, effective_charset
                ):
                    raise ValueError(
                        "연속된 중복 가능 반복으로 인해 안전하지 않은 정규식 패턴입니다: "
                        f"{_fmt_pattern(pattern)}"
                    )
                if min_rep == 0 and prev_var_charset is not None:
                    # A nullable variable repeat (e.g. b?) can vanish, letting neighbors collide.
                    prev_var_charset = _merge_ranges(
                        list(prev_var_charset) + list(effective_charset)
                    )
                else:
                    prev_var_charset = effective_charset
                if is_unbounded:
                    # A negated class immediately followed by an excluded delimiter
                    # (e.g. [^/]+/) cannot backtrack across the delimiter.
                    delimited = False
                    if body_charset is not None and idx + 1 < len(items):
                        next_cs = _item_charset(
                            items[idx + 1][0], items[idx + 1][1], ignorecase, dotall
                        )
                        if next_cs is not None and not _ranges_overlap(body_charset, next_cs):
                            delimited = True
                    if not delimited:
                        unbounded_count += 1
            else:
                prev_var_charset = None
            continue

        # Any concrete non-nullable token breaks direct adjacency between repeats.
        if op != sre_parse.AT:
            prev_var_charset = None

    if unbounded_count > _MAX_UNBOUNDED_REPEATS:
        raise ValueError(
            "구분자 없는 무제한 반복이 너무 많은 안전하지 않은 정규식 패턴입니다: "
            f"{_fmt_pattern(pattern)}"
        )
    return unbounded_count


def _compile_patterns(patterns: Sequence[str], label: str) -> tuple[re.Pattern[str], ...]:
    if not isinstance(patterns, (tuple, list)):
        raise ValueError(f"{label}는 문자열 목록이어야 합니다.")
    if len(patterns) > _MAX_PATTERNS:
        raise ValueError(f"{label} 패턴 개수가 최대치({_MAX_PATTERNS})를 초과했습니다.")
    return tuple(_check_regex_safety(p) for p in patterns)


def _validate_request(request: CrawlRequest) -> None:
    if request.kind == "extract" and not (1 <= len(request.urls) <= request.limit <= MAX_EXTRACT_PAGES):
        raise ValueError("extract 작업은 최대 100쪽입니다.")
    if request.read.keep_tree and not isinstance(request.extra.get("scrapeOptions"), Mapping):
        raise ValueError("추출에 필요한 페이지 읽기 설정이 없습니다.")
    if request.kind not in ("crawl", "batch", "extract"):
        raise ValueError(f"지원하지 않는 작업 종류입니다: {request.kind!r}")
    if request.kind == "crawl" and len(request.urls) != 1:
        raise ValueError("crawl 작업은 시작 URL을 정확히 1개 지정해야 합니다.")
    if request.kind == "batch" and not 1 <= len(request.urls) <= MAX_JOB_PAGES:
        raise ValueError(f"batch 작업은 URL을 1..{MAX_JOB_PAGES}개 지정해야 합니다.")
    if type(request.limit) is not int or not 1 <= request.limit <= MAX_JOB_PAGES:
        raise ValueError(f"limit는 1..{MAX_JOB_PAGES} 범위의 정수여야 합니다.")
    if request.max_discovery_depth is not None:
        if (
            type(request.max_discovery_depth) is not int
            or not 0 <= request.max_discovery_depth <= MAX_DISCOVERY_DEPTH
        ):
            raise ValueError(
                f"max_discovery_depth는 0..{MAX_DISCOVERY_DEPTH} 범위의 정수여야 합니다."
            )
    if request.sitemap not in ("include", "skip", "only"):
        raise ValueError(f"지원하지 않는 sitemap 옵션입니다: {request.sitemap!r}")
    if request.delay_seconds is not None:
        if (
            type(request.delay_seconds) not in (int, float)
            or not math.isfinite(request.delay_seconds)
            or request.delay_seconds < 0
            or request.delay_seconds > 3600
        ):
            raise ValueError("delay_seconds는 0..3600 범위의 유한한 숫자여야 합니다.")
    if request.max_concurrency is not None:
        if type(request.max_concurrency) is not int or request.max_concurrency < 1:
            raise ValueError("max_concurrency는 1 이상의 정수여야 합니다.")
    if (
        type(request.ttl_seconds) not in (int, float)
        or not math.isfinite(request.ttl_seconds)
        or request.ttl_seconds <= 0
    ):
        raise ValueError("ttl_seconds는 0보다 큰 유한한 숫자여야 합니다.")
    if (
        type(request.read.timeout_seconds) not in (int, float)
        or not math.isfinite(request.read.timeout_seconds)
        or request.read.timeout_seconds <= 0
    ):
        raise ValueError("read.timeout_seconds는 0보다 큰 유한한 숫자여야 합니다.")


class CompiledScope:
    """Validated Firecrawl v2 compatible crawl scope implementing CrawlScope."""

    def __init__(self, request: CrawlRequest) -> None:
        _validate_request(request)
        self.kind: JobKind = request.kind
        self.regex_on_full_url = bool(request.regex_on_full_url)
        self.crawl_entire_domain = bool(request.crawl_entire_domain)
        self.allow_subdomains = bool(request.allow_subdomains)
        self.allow_external_links = bool(request.allow_external_links)
        self._include = _compile_patterns(request.include_paths, "include_paths")
        self._exclude = _compile_patterns(request.exclude_paths, "exclude_paths")

        parsed_seeds: list[_ParsedUrl] = []
        for raw in request.urls:
            parsed, err = _parse_url(raw)
            if parsed is None:
                raise ValueError(f"허용되지 않거나 잘못된 URL입니다 ({err}): {raw!r}")
            parsed_seeds.append(parsed)

        self.roots = ()
        if request.kind == "extract":
            self.roots = tuple(CompiledScope(replace(request, kind="crawl", urls=(url,)))
                               for url in request.extra["roots"])
        self._seeds = tuple(parsed_seeds)
        self._start = parsed_seeds[0]
        self.start_url = self._start.normalized
        self.start_origin = _format_origin(self._start)
        self.seed_urls = tuple(item.normalized for item in parsed_seeds)
        self.notes: tuple[str, ...] = ()
        self.start_url_overrode_patterns = False

        if self.kind == "crawl" and (self._include or self._exclude):
            pat_reason = self._pattern_reason(self._start)
            if pat_reason is not None:
                # Start URL is always read even when include/exclude patterns reject it.
                self.start_url_overrode_patterns = True
                self.notes = ("start_url_pattern_override",)

    def traversal(self, url: str) -> CompiledScope | None:
        if self.kind == "crawl":
            return self
        return next((scope for scope in self.roots if not scope.is_external(url) and scope.reason(url) is None), None)

    def _is_start_identity(self, parsed: _ParsedUrl) -> bool:
        if parsed.apex != self._start.apex:
            return False
        if not self._port_ok(parsed):
            return False
        if parsed.prefix_path != self._start.prefix_path:
            return False
        if self.regex_on_full_url and parsed.query != self._start.query:
            return False
        return True

    def _port_ok(self, parsed: _ParsedUrl) -> bool:
        return site_port(parsed.scheme, parsed.port) == site_port(self._start.scheme, self._start.port)

    def _host_relation(self, parsed: _ParsedUrl) -> str:
        return host_relation(parsed.host, self._start.host)

    def is_external(self, url: str) -> bool:
        """True when a valid URL belongs to a different host than the crawl start host."""
        if self.kind == "batch":
            return False
        parsed, err = _parse_url(url)
        if parsed is None or err is not None:
            return False
        rel = self._host_relation(parsed)
        if rel == "same":
            return False
        if rel == "subdomain" and self.allow_subdomains:
            return False
        return True

    def _decoded_full_url(self, parsed: _ParsedUrl) -> str:
        netloc_host = f"[{parsed.host}]" if ":" in parsed.host else parsed.host
        default_port = 443 if parsed.scheme == "https" else 80
        netloc = netloc_host if parsed.port == default_port else f"{netloc_host}:{parsed.port}"
        return urlunsplit((parsed.scheme, netloc, parsed.decoded_path, parsed.query, ""))

    def _pattern_reason(self, parsed: _ParsedUrl) -> str | None:
        if not self._include and not self._exclude:
            return None
        if self.regex_on_full_url:
            decoded_target = self._decoded_full_url(parsed)
            raw_target = parsed.normalized
        else:
            decoded_target = parsed.decoded_path
            raw_target = parsed.raw_path
        if len(decoded_target) > _MAX_REGEX_INPUT or len(raw_target) > _MAX_REGEX_INPUT:
            return "url_too_long"
        # Check exclusions against both decoded normalized and raw forms so encoding tricks fail closed.
        for regex in self._exclude:
            if regex.search(decoded_target) or (
                raw_target != decoded_target and regex.search(raw_target)
            ):
                return "excluded"
        if self._include:
            if not any(regex.search(decoded_target) for regex in self._include):
                return "not_included"
        return None

    def reason(self, url: str) -> str | None:
        """None if the URL belongs to the job, otherwise a short stable omission reason."""
        parsed, err = _parse_url(url)
        if parsed is None:
            return err or "invalid_url"
        if self.kind != "crawl":
            # Explicit public URLs allow safe public redirects. Traversals use their own narrower scope.
            return None

        rel = self._host_relation(parsed)
        if rel == "external":
            if not self.allow_external_links:
                return "external_host"
            return self._pattern_reason(parsed)

        if rel == "subdomain" and not self.allow_subdomains:
            if not self.allow_external_links:
                return "external_host"
            return self._pattern_reason(parsed)

        # Same host (including www/apex) or allowed subdomain.
        if not self._port_ok(parsed):
            return "different_port"

        if rel == "same" and not self.crawl_entire_domain and self._start.prefix_path:
            prefix = self._start.prefix_path
            cand = parsed.prefix_path
            if cand != prefix and not cand.startswith(prefix + "/"):
                return "outside_path"

        if self._is_start_identity(parsed):
            return None

        return self._pattern_reason(parsed)


# --- Internal runtime state ---

@dataclass
class _OriginState:
    robots_delay: float = 0.0
    expires_at: float = 0.0
    capped: bool = False
    fetching: bool = False
    noted_jobs: set[str] = field(default_factory=set)


@dataclass
class _HostState:
    limit: int
    in_flight: int = 0
    next_allowed_at: float = 0.0
    delay_pending: bool = False
    backoff_delay: float = 0.0
    rate_limit_streak: int = 0
    success_streak: int = 0
    connect_failures: int = 0
    circuit_open_until: float = 0.0
    circuit_opens: int = 0
    circuit_probing: bool = False


@dataclass
class _JobState:
    job_id: str
    request: CrawlRequest
    scope: CompiledScope
    policy: UrlPolicy
    concurrency_limit: int
    in_flight: int = 0
    next_allowed_at: float = 0.0
    needs_sitemap: bool = False
    sitemap_task: asyncio.Task[None] | None = None
    pages_since_snapshot: int = 0
    pages_at_snapshot: int = 0
    snapshot_pages: int = 0
    last_snapshot_at: float = 0.0
    cancelled: bool = False
    limit_noted: bool = False
    sitemap_lastmod: OrderedDict[str, str] = field(default_factory=OrderedDict)
    retry_ready_heap: list[float] = field(default_factory=list)
    aborted_hosts: set[str] = field(default_factory=set)
    circuit_noted_hosts: set[str] = field(default_factory=set)
    robots_noted_origins: set[str] = field(default_factory=set)
    store_errors: int = 0
    last_error_code: str | None = None
    workers: set[asyncio.Task[None]] = field(default_factory=set)
    had_reused_or_skipped_unchanged: bool = False
    extraction: JobExtraction | ExtractJob | None = None
    answering: int = 0


def _json_safe(value: Any, *, depth: int = 0) -> Any:
    if depth > 8:
        return None
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if isinstance(k, str):
                out[k] = _json_safe(v, depth=depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [_json_safe(item, depth=depth + 1) for item in value]
    return None


def _doc_byte_size(doc: Mapping[str, Any]) -> int:
    return len(json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _truncate_utf8_chars(text: str, max_bytes: int) -> str:
    if max_bytes <= 0:
        return ""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


def _coerce_validators(raw: Any) -> Validators | None:
    if raw is None:
        return None
    if isinstance(raw, Validators):
        return raw
    if isinstance(raw, Mapping):
        return Validators(
            etag=raw.get("etag") if isinstance(raw.get("etag"), str) else None,
            last_modified=raw.get("last_modified")
            if isinstance(raw.get("last_modified"), str)
            else None,
            sitemap_lastmod=raw.get("sitemap_lastmod")
            if isinstance(raw.get("sitemap_lastmod"), str)
            else None,
            content_sha256=raw.get("content_sha256")
            if isinstance(raw.get("content_sha256"), str)
            else None,
            fetched_at=float(raw["fetched_at"])
            if type(raw.get("fetched_at")) in (int, float)
            and math.isfinite(float(raw["fetched_at"]))
            else None,
        )
    return None


def _lazy_default_policy_factory(request: CrawlRequest) -> UrlPolicy:
    from .crawl_dedupe import PageUrlPolicy

    return PageUrlPolicy(
        ignore_query_parameters=request.ignore_query_parameters,
        deduplicate_similar=request.deduplicate_similar,
    )


def _stored_page(doc: Mapping[str, Any]) -> PageRead | None:
    """What the duplicate policy needs of a stored result."""
    meta = doc.get("metadata")
    if not isinstance(meta, Mapping):
        return None
    local = meta.get("localCrawler")
    url, final_url = meta.get("sourceURL"), meta.get("url")
    if not isinstance(url, str) or not isinstance(final_url, str):
        return None
    canonical = local.get("canonicalUrl") if isinstance(local, Mapping) else None
    title, markdown = meta.get("title"), doc.get("markdown")
    source = local.get("extractionSourceSha256") if isinstance(local, Mapping) else None
    return PageRead(
        url, final_url, 200,
        title=title if isinstance(title, str) else "",
        markdown=markdown if isinstance(markdown, str) else "",
        canonical_url=canonical if isinstance(canonical, str) else None,
        extraction_source_sha256=source if isinstance(source, str) else "",
    )


def _lazy_default_revisit() -> Callable[..., Any] | None:
    try:
        from .recrawl import plan_revisit  # type: ignore[import-not-found]
    except ImportError:
        return None
    return plan_revisit if callable(plan_revisit) else None


def _search_tokens(text: str) -> list[str]:
    norm = unicodedata.normalize("NFC", text).casefold()
    seen: set[str] = set()
    out: list[str] = []
    for tok in _TOKEN_RE.findall(norm):
        if tok not in seen:
            seen.add(tok)
            out.append(tok)
            if len(out) >= _MAX_SEARCH_TOKENS:
                break
    return out


def _score_discover_entry(entry: Mapping[str, Any], query: str, tokens: list[str]) -> int:
    if not tokens:
        return 0
    title = unicodedata.normalize("NFC", str(entry.get("title") or "")).casefold()
    desc = unicodedata.normalize("NFC", str(entry.get("description") or "")).casefold()
    raw_url = str(entry.get("url") or "")
    url_decoded = unicodedata.normalize("NFC", unquote(raw_url, errors="replace")).casefold()
    path_part = urlsplit(url_decoded).path
    title_toks = set(_TOKEN_RE.findall(title))
    desc_toks = set(_TOKEN_RE.findall(desc))
    url_toks = set(_TOKEN_RE.findall(url_decoded))
    path_toks = set(_TOKEN_RE.findall(path_part))

    matched_tokens = 0
    detail = 0
    for tok in tokens:
        tok_hit = False
        if tok in title_toks:
            tok_hit = True
            detail += 40
        elif len(tok) >= 2 and tok in title:
            tok_hit = True
            detail += 25
        if tok in path_toks:
            tok_hit = True
            detail += 35
        elif len(tok) >= 2 and tok in path_part:
            tok_hit = True
            detail += 20
        elif tok in url_toks:
            tok_hit = True
            detail += 15
        elif len(tok) >= 2 and tok in url_decoded:
            tok_hit = True
            detail += 10
        if tok in desc_toks:
            tok_hit = True
            detail += 12
        elif len(tok) >= 2 and tok in desc:
            tok_hit = True
            detail += 6
        if tok_hit:
            matched_tokens += 1

    if matched_tokens == 0:
        return 0
    phrase = query.casefold()
    bonus = 0
    if len(phrase) >= 2:
        if phrase in title:
            bonus += 50
        if phrase in path_part:
            bonus += 40
        elif phrase in url_decoded:
            bonus += 20
        if phrase in desc:
            bonus += 15
    return matched_tokens * 100 + detail + bonus


def _clean_reason(value: Any, fallback: str) -> str:
    if isinstance(value, str):
        cleaned = value.strip()[:_MAX_REASON_LEN]
        if cleaned:
            return cleaned
    return fallback


class _TimedFetch:
    """A sitemap function that takes timeout_seconds and then returns what it has.

    It may also take `enough(url)`, asked about each listed address: after True it reads no further.
    """


class CrawlEngine:
    """Schedules crawl and batch jobs across hosts with politeness and crash recovery."""

    def __init__(
        self,
        store: JobStore,
        reader: PageReader,
        *,
        policy_factory: Callable[[CrawlRequest], UrlPolicy] | None = None,
        revisit: Callable[..., Any] | None = None,
        sitemap_fetch: Callable[[str], Any] | None = None,
        validators_lookup: Callable[[str], Any] | None = None,
        document_by_hash: Callable[[str], Any] | None = None,
        locks: Any = None,
        close_store: Callable[[], None] | None = None,
        model=None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rng: random.Random | None = None,
        owner: str | None = None,
        max_concurrency: int = 12,
        per_host: int = 2,
        max_active_jobs: int = 8,
        lease_seconds: float = 120.0,
        max_attempts: int = 3,
        max_robots_delay: float = 60.0,
        max_retry_after: float = 300.0,
        circuit_threshold: int = 5,
        circuit_base_cooldown: float = 30.0,
        circuit_max_cooldown: float = 300.0,
        circuit_max_opens: int = 3,
        snapshot_every: int = 20,
        snapshot_interval: float = 10.0,
        close_timeout: float = 5.0,
    ) -> None:
        if max_concurrency < 1 or per_host < 1 or max_active_jobs < 1 or max_attempts < 1:
            raise ValueError("동시성 및 재시도 한도는 1 이상이어야 합니다.")
        for name, value in (
            ("lease_seconds", lease_seconds),
            ("max_robots_delay", max_robots_delay),
            ("max_retry_after", max_retry_after),
            ("circuit_base_cooldown", circuit_base_cooldown),
            ("circuit_max_cooldown", circuit_max_cooldown),
            ("snapshot_interval", snapshot_interval),
            ("close_timeout", close_timeout),
        ):
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name}는 0보다 큰 유한한 숫자여야 합니다.")
        if circuit_threshold < 1 or circuit_max_opens < 1 or snapshot_every < 1:
            raise ValueError("circuit/snapshot 한도는 1 이상이어야 합니다.")

        self._store = store
        self._close_store = close_store  # Only a factory owning the store should supply this.
        self._reader = reader
        self._model = model
        self._policy_factory = policy_factory or _lazy_default_policy_factory
        self._revisit = revisit
        self._revisit_resolved = revisit is not None
        self._sitemap_fetch = sitemap_fetch
        self._validators_lookup = validators_lookup
        self._document_by_hash = document_by_hash
        # acquire(job_id) -> bool / release(job_id): one process at a time runs a job.
        self._locks = locks
        self._clock = clock
        self._wall_clock = wall_clock if wall_clock is not None else (
            time.time if clock is time.monotonic else clock
        )
        self._sleep = sleep
        self._rng = rng if rng is not None else random.Random()
        self._owner = owner or f"engine-{os.getpid()}-{uuid.uuid4().hex[:8]}"

        self._max_concurrency = max_concurrency
        self._per_host = per_host
        self._max_active_jobs = max_active_jobs
        self._lease_seconds = lease_seconds
        self._max_attempts = max_attempts
        self._max_robots_delay = max_robots_delay
        self._max_retry_after = max_retry_after
        self._circuit_threshold = circuit_threshold
        self._circuit_base_cooldown = circuit_base_cooldown
        self._circuit_max_cooldown = circuit_max_cooldown
        self._circuit_max_opens = circuit_max_opens
        self._snapshot_every = snapshot_every
        self._snapshot_interval = snapshot_interval
        self._close_timeout = close_timeout

        self._jobs: dict[str, _JobState] = {}
        self._running_jobs: deque[str] = deque()
        self._pending_jobs: deque[str] = deque()
        self._done_events: dict[str, asyncio.Event] = {}
        self._hosts: OrderedDict[str, _HostState] = OrderedDict()
        self._origins: OrderedDict[str, _OriginState] = OrderedDict()
        self._global_in_flight = 0
        self._scheduler_task: asyncio.Task[None] | None = None
        self._wake: asyncio.Event | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._closed = False
        self._closing = False

    def _ensure_loop_objects(self) -> asyncio.Event:
        loop = asyncio.get_running_loop()
        if self._loop is not loop or self._wake is None:
            self._loop = loop
            self._wake = asyncio.Event()
        return self._wake

    def _signal(self) -> None:
        if self._wake is not None:
            self._wake.set()

    def _ensure_scheduler(self) -> None:
        if self._closed:
            return
        self._ensure_loop_objects()
        if self._scheduler_task is None or self._scheduler_task.done():
            self._scheduler_task = asyncio.create_task(
                self._scheduler_loop(), name=f"crawl-scheduler-{self._owner}"
            )

    def _get_host_state(self, host: str) -> _HostState:
        key = host.lower().rstrip(".")
        state = self._hosts.get(key)
        if state is not None:
            self._hosts.move_to_end(key)
            return state
        if len(self._hosts) >= _MAX_TRACKED_HOSTS:
            now = self._clock()
            for candidate_key, candidate in list(self._hosts.items()):
                if (
                    candidate.in_flight == 0
                    and not candidate.delay_pending
                    and not candidate.circuit_probing
                    and candidate.next_allowed_at <= now
                    and candidate.circuit_open_until <= now
                ):
                    del self._hosts[candidate_key]
                    break
        state = _HostState(limit=self._per_host)
        self._hosts[key] = state
        return state

    def _get_origin_state(self, origin: str) -> _OriginState:
        state = self._origins.get(origin)
        if state is not None:
            self._origins.move_to_end(origin)
            return state
        if len(self._origins) >= _MAX_CACHED_ORIGINS:
            for candidate_key, candidate in list(self._origins.items()):
                if not candidate.fetching:
                    del self._origins[candidate_key]
                    break
        state = _OriginState()
        self._origins[origin] = state
        return state

    def _origin_of_url(self, url: str) -> str:
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        host = (parts.hostname or "").lower().rstrip(".")
        port = parts.port
        default_port = 443 if scheme == "https" else 80
        netloc_host = f"[{host}]" if ":" in host else host
        if port is None or port == default_port:
            return f"{scheme}://{netloc_host}"
        return f"{scheme}://{netloc_host}:{port}"

    def _effective_job_concurrency(self, request: CrawlRequest) -> int:
        # delay_seconds forces sequential execution for the job.
        if request.delay_seconds is not None:
            return 1
        if request.max_concurrency is not None:
            return max(1, min(request.max_concurrency, self._max_concurrency))
        return self._max_concurrency

    def _safe_note(self, job_id: str, reason: str, count: int = 1) -> None:
        if count <= 0:
            return
        try:
            self._store.note(job_id, _clean_reason(reason, "unknown"), count)
        except Exception:
            pass

    def _resolve_revisit(self) -> Callable[..., Any] | None:
        if not self._revisit_resolved:
            self._revisit_resolved = True
            self._revisit = _lazy_default_revisit()
        return self._revisit

    def _lookup_validators(self, url: str) -> Validators | None:
        cb = self._validators_lookup
        if cb is None:
            for attr in ("get_validators", "validators", "validators_for", "last_validators"):
                maybe = getattr(self._store, attr, None)
                if callable(maybe):
                    cb = maybe
                    break
        if cb is None:
            return None
        return _coerce_validators(cb(url))

    def _lookup_document_by_hash(self, content_sha256: str) -> Mapping[str, Any] | None:
        if not content_sha256:
            return None
        cb = self._document_by_hash
        if cb is None:
            for attr in ("document_by_hash", "get_by_hash", "find_by_hash", "by_hash"):
                maybe = getattr(self._store, attr, None)
                if callable(maybe):
                    cb = maybe
                    break
        if cb is None:
            return None
        doc = cb(content_sha256)
        return doc if isinstance(doc, Mapping) and not is_private(doc) else None

    async def _read_public(self, url: str, options: ReadOptions, **context: Any) -> PageRead:
        """Check the mark before link discovery, validator reuse, extraction or storage."""
        page = await self._reader.read(url, options, **context)
        if is_private(page):
            raise ReadProblem("로그인한 페이지는 공개 수집에 사용할 수 없습니다.", code="login")
        return page

    def _extraction(self, request, record):
        if request.kind != "extract" and not request.read.keep_tree:
            return None
        budget = JobBudget(self._model, record.notes, lambda: self._safe_note(record.id, "model_budget"))
        if request.kind == "extract":
            return ExtractJob(record, budget, self._store)
        # Only jobs with v2 formats need the HTTP option parser, including on CLI resume.
        from .api_v2 import prepare_job_formats

        return prepare_job_formats(request.extra["scrapeOptions"], budget)

    def _seed_initial_urls(self, job: _JobState) -> None:
        if job.request.kind == "crawl":
            if job.request.sitemap == "only":
                return
            key = job.policy.key(job.scope.start_url)
            self._store.add(job.job_id, [(job.scope.start_url, key, 0)], discovered_from=None)
            return

        # Batch: queue all explicitly provided URLs, deduplicating by policy key.
        seen: set[str] = set()
        batch_items: list[tuple[str, str, int]] = []
        dup_count = 0
        for url in job.scope.seed_urls:
            key = job.policy.key(url)
            if key in seen:
                dup_count += 1
                continue
            seen.add(key)
            batch_items.append((url, key, 0))
        if dup_count:
            self._safe_note(job.job_id, "duplicate_url", dup_count)
        if len(batch_items) > job.request.limit:
            self._safe_note(job.job_id, "limit_reached", len(batch_items) - job.request.limit)
            job.limit_noted = True
            batch_items = batch_items[: job.request.limit]
        if batch_items:
            self._store.add(job.job_id, batch_items, discovered_from=None)

    # --- Public CrawlManager methods ---

    async def start(self, request: CrawlRequest) -> JobRecord:
        """Validate, store, and schedule a job without waiting for network reads."""
        if self._closed:
            raise RuntimeError("CrawlEngine이 이미 종료되었습니다.")
        scope = CompiledScope(request)
        policy = self._policy_factory(request)
        # Validate seed keys up front so malformed policy keys fail before creating a job.
        for seed in scope.seed_urls:
            key = policy.key(seed)
            if not isinstance(key, str) or not key:
                raise ValueError(f"올바르지 않은 URL 키가 생성되었습니다: {seed!r}")

        record = self._store.create(
            request.kind,
            request.to_json(),
            ttl_seconds=request.ttl_seconds,
            max_pages=request.limit,
        )
        for note in scope.notes:
            self._safe_note(record.id, note)

        if self._locks is not None and not self._locks.acquire(record.id):
            return self._store.get(record.id) or record     # another process already picked it up
        try:
            extraction = self._extraction(request, record)
        except Exception:
            self._store.finish(record.id, "failed", error="작업의 추출 설정을 읽을 수 없습니다.")
            self._forget(record.id)
            raise
        job = _JobState(
            job_id=record.id,
            request=request,
            scope=scope,
            policy=policy,
            concurrency_limit=self._effective_job_concurrency(request),
            extraction=extraction,
            needs_sitemap=(
                request.kind == "crawl"
                and request.sitemap in ("include", "only")
                and self._sitemap_fetch is not None
            ),
        )
        if request.kind == "crawl" and request.sitemap == "only" and self._sitemap_fetch is None:
            self._safe_note(record.id, "sitemap_unavailable")

        self._seed_initial_urls(job)
        self._ensure_loop_objects()
        self._jobs[record.id] = job
        self._enqueue_job(record.id)
        self._done_events[record.id] = asyncio.Event()
        self._ensure_scheduler()
        self._signal()
        return self._store.get(record.id) or record

    async def status(self, job_id: str) -> JobRecord | None:
        return self._store.get(job_id)

    async def results(self, job_id: str, *, after: int = 0, limit: int = 100) -> ResultPage:
        if type(after) is not int or after < 0:
            raise ValueError("after는 0 이상의 정수여야 합니다.")
        if type(limit) is not int or limit < 1:
            raise ValueError("limit는 1 이상의 정수여야 합니다.")
        return self._store.results(job_id, after=after, limit=limit)

    async def errors(self, job_id: str) -> list[TaskError]:
        return self._store.errors(job_id)

    async def active(self) -> list[JobRecord]:
        return self._store.list(statuses=ACTIVE)

    async def cancel(self, job_id: str) -> JobRecord | None:
        """Cancel a job promptly; in-flight reads are abandoned and results so far remain."""
        record = self._store.get(job_id)
        if record is None:
            return None
        if record.status not in ACTIVE:
            return record

        job = self._jobs.pop(job_id, None)
        self._remove_from_order(job_id)
        to_cancel: list[asyncio.Task[Any]] = []
        if job is not None:
            job.cancelled = True
            if job.sitemap_task is not None and not job.sitemap_task.done():
                job.sitemap_task.cancel()
                to_cancel.append(job.sitemap_task)
            for worker in list(job.workers):
                if not worker.done():
                    worker.cancel()
                    to_cancel.append(worker)

        self._store.finish(job_id, "cancelled")
        self._forget(job_id)
        self._signal()

        if to_cancel:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*to_cancel, return_exceptions=True),
                    timeout=self._close_timeout,
                )
            except TimeoutError:
                pass
        return self._store.get(job_id)

    async def wait(self, job_id: str, timeout_seconds: float) -> JobRecord | None:
        if (
            type(timeout_seconds) not in (int, float)
            or not math.isfinite(timeout_seconds)
            or timeout_seconds < 0
        ):
            raise ValueError("timeout_seconds는 0 이상의 유한한 숫자여야 합니다.")
        record = self._store.get(job_id)
        if record is None or record.status not in ACTIVE:
            return record
        if timeout_seconds == 0:
            return record

        event = self._done_events.get(job_id)
        if event is not None:
            try:
                await asyncio.wait_for(event.wait(), timeout=timeout_seconds)
            except TimeoutError:
                pass
            return self._store.get(job_id)

        # Job is active in store but not managed by this engine instance; poll lightly.
        deadline = self._clock() + timeout_seconds
        while True:
            record = self._store.get(job_id)
            if record is None or record.status not in ACTIVE:
                return record
            remaining = deadline - self._clock()
            if remaining <= 0:
                return record
            await self._sleep(min(remaining, _LEASE_POLL_INTERVAL))

    async def recent(self, limit: int = 100) -> list[JobRecord]:
        return self._store.list(limit=limit)

    async def purge_expired(self) -> int:
        removed = await asyncio.to_thread(self._store.purge_expired, self._wall_clock())
        if self._locks is not None:
            self._locks.sweep(lambda: {job.id for job in self._store.list(limit=10_000)})
        return removed

    async def resume_interrupted(self, job_id: str | None = None) -> int:
        """Resume active jobs left behind by a previous process. Returns count resumed."""
        if self._closed:
            raise RuntimeError("CrawlEngine이 이미 종료되었습니다.")
        if job_id is None:
            records = self._store.list(statuses=ACTIVE, limit=1000)
        else:
            record = self._store.get(job_id)
            records = [record] if record is not None and record.status in ACTIVE else []
        resumed = 0
        self._ensure_loop_objects()
        for record in records:
            if record.id in self._jobs:
                continue
            if self._locks is not None and not self._locks.acquire(record.id):
                continue                    # alive in another process
            resume = getattr(self._store, "resume", None)
            if self._locks is not None and callable(resume):
                resume(record.id)
            # The lock may have been waited for: another process can have changed or ended the job.
            locked_id = record.id
            record = self._store.get(locked_id)
            if record is None or record.status not in ACTIVE:
                if self._locks is not None:
                    self._locks.release(locked_id)
                continue
            try:
                request = CrawlRequest.from_json(record.request)
                scope = CompiledScope(request)
                policy = self._policy_factory(request)
                extraction = self._extraction(request, record)
            except Exception:
                self._store.finish(
                    record.id, "failed", error="저장된 작업 요청을 복원할 수 없습니다."
                )
                self._forget(record.id)
                continue

            if request.kind != "extract":
                await self._restore_policy(record, scope, policy, request.deduplicate_similar)

            # Without the mark the former process died before the list was stored; adding again is harmless.
            needs_sitemap = (
                request.kind == "crawl"
                and request.sitemap in ("include", "only")
                and self._sitemap_fetch is not None
                and not record.notes.get(_SITEMAP_READ)
            )

            job = _JobState(
                job_id=record.id,
                request=request,
                scope=scope,
                policy=policy,
                concurrency_limit=self._effective_job_concurrency(request),
                needs_sitemap=needs_sitemap,
                extraction=extraction,
            )
            if request.sitemap != "only" and record.counts.total < (
                1 if request.kind == "crawl" else len(scope.seed_urls)
            ):
                # Process died between create() and seeding initial URLs. Known keys are ignored.
                self._seed_initial_urls(job)

            self._jobs[record.id] = job
            self._enqueue_job(record.id)
            self._done_events.setdefault(record.id, asyncio.Event())
            resumed += 1

        if resumed:
            self._ensure_scheduler()
            self._signal()
        return resumed

    async def _restore_policy(
        self, record: JobRecord, scope: CompiledScope, policy: UrlPolicy, deduplicate: bool
    ) -> None:
        """Load the last snapshot, then replay the pages stored after it."""
        stored = 0
        raw_state = self._store.state(record.id)
        if raw_state:
            try:
                (stored,) = _STATE_HEADER.unpack_from(raw_state)
                policy.restore(raw_state[_STATE_HEADER.size:])
            except Exception:
                self._safe_note(record.id, "policy_restore_failed")
                stored = 0
        after: int | None = stored
        while after is not None:
            page = self._store.results(record.id, after=after, limit=50)
            for doc in page.documents:
                read = _stored_page(doc) if deduplicate else None
                try:
                    if read is not None:
                        policy.duplicate_of(read)
                    if record.kind == "crawl":
                        for link in doc.get("links") or ():
                            if isinstance(link, str) and scope.reason(link) is None:
                                policy.trap(link, 1)        # counts filter and sort variants again
                except Exception:
                    pass
            after = page.next_after
            await asyncio.sleep(0)

    def _forget(self, job_id: str) -> None:
        """This engine no longer runs the job: wake its waiters and let other processes have it."""
        self._jobs.pop(job_id, None)
        self._remove_from_order(job_id)
        event = self._done_events.pop(job_id, None)
        if event is not None:
            event.set()
        if self._locks is not None:
            self._locks.release(job_id)

    def _more_pages_than(self, cap: int, request: CrawlRequest, scope: CompiledScope) -> Callable[[str], bool]:
        """Whether the sitemap addresses seen name more than `cap` pages, counted as discover() counts them."""
        policy = self._policy_factory(request)       # its own instance: trap() remembers what it has seen
        keys: set[str] = set()

        def enough(url: str) -> bool:
            if scope.reason(url) is None:
                try:
                    if (key := policy.key(url)) not in keys and policy.trap(url, 0) is None:
                        keys.add(key)
                except Exception:
                    pass                             # discover() counts it as omitted
            return len(keys) > cap

        return enough

    async def discover(
        self, request: CrawlRequest, *, search: str | None = None
    ) -> tuple[list[dict[str, Any]], list[str]]:
        """Map a site using sitemap plus start-page links, deduplicated and optionally ranked."""
        scope = CompiledScope(request)
        if scope.kind != "crawl":
            raise ValueError("discover는 단일 시작 URL의 crawl 요청에서만 지원됩니다.")
        policy = self._policy_factory(request)
        warnings: list[str] = []
        omission_counts: dict[str, int] = {}
        entries_by_key: dict[str, dict[str, Any]] = {}
        order: list[str] = []
        scan_count = 0
        scan_truncated = False

        def add_warning(msg: str) -> None:
            if len(warnings) < _MAX_DISCOVER_WARNINGS and msg not in warnings:
                warnings.append(msg)

        def record_candidate(
            raw_url: Any,
            *,
            depth: int,
            title: Any = None,
            description: Any = None,
            lastmod: Any = None,
            is_start: bool = False,
        ) -> None:
            nonlocal scan_count, scan_truncated
            if not isinstance(raw_url, str) or not raw_url:
                return
            if scan_count >= _MAX_DISCOVER_SCAN:
                scan_truncated = True
                return
            scan_count += 1
            if not is_start:
                s_reason = scope.reason(raw_url)
                if s_reason is not None:
                    omission_counts[s_reason] = omission_counts.get(s_reason, 0) + 1
                    return
                try:
                    t_reason = policy.trap(raw_url, depth)
                except Exception:
                    t_reason = "trap"
                if t_reason is not None:
                    reason = _clean_reason(t_reason, "trap")
                    omission_counts[reason] = omission_counts.get(reason, 0) + 1
                    return
            try:
                key = policy.key(raw_url)
            except Exception:
                omission_counts["invalid_url"] = omission_counts.get("invalid_url", 0) + 1
                return
            if not isinstance(key, str) or not key:
                omission_counts["invalid_url"] = omission_counts.get("invalid_url", 0) + 1
                return
            existing = entries_by_key.get(key)
            if existing is None:
                item: dict[str, Any] = {"url": raw_url}
                if isinstance(title, str) and title.strip():
                    item["title"] = title.strip()
                if isinstance(description, str) and description.strip():
                    item["description"] = description.strip()
                if isinstance(lastmod, str) and lastmod.strip():
                    item["lastmod"] = lastmod.strip()
                entries_by_key[key] = item
                order.append(key)
            else:
                if "title" not in existing and isinstance(title, str) and title.strip():
                    existing["title"] = title.strip()
                if (
                    "description" not in existing
                    and isinstance(description, str)
                    and description.strip()
                ):
                    existing["description"] = description.strip()
                if "lastmod" not in existing and isinstance(lastmod, str) and lastmod.strip():
                    existing["lastmod"] = lastmod.strip()

        timeout = min(60.0, request.read.timeout_seconds)
        cap = min(request.limit, MAX_JOB_PAGES)

        async def read_sitemaps() -> Sequence[Any]:
            if request.sitemap == "skip":
                return ()
            if self._sitemap_fetch is None:
                if request.sitemap == "only":
                    add_warning("사이트맵 조회기가 설정되지 않았습니다.")
                return ()
            try:
                # End a little earlier than our own limit, so that a large site gives a partial list.
                partial: dict[str, Any] = {}
                if isinstance(self._sitemap_fetch, _TimedFetch):
                    partial["timeout_seconds"] = timeout * 0.85
                    if search is None:          # a search ranks every address; a plain map takes the first ones
                        partial["enough"] = self._more_pages_than(cap, request, scope)
                fetched = self._sitemap_fetch(scope.start_origin, **partial)
                if inspect.isawaitable(fetched):
                    fetched = await asyncio.wait_for(fetched, timeout=timeout)
                entries, sm_warnings = fetched
            except TimeoutError:
                add_warning("사이트맵 조회 시간이 초과되었습니다.")
            except Exception:
                add_warning("사이트맵을 가져오지 못했습니다.")
            else:
                for w in sm_warnings or ():
                    if isinstance(w, str) and w.strip():
                        add_warning(w.strip())
                return entries or ()
            return ()

        async def read_start() -> tuple[PageRead | None, Sequence[str], frozenset[str]] | None:
            """The start page, its links and robots directives. A page of menus only still has links."""
            if request.sitemap == "only":
                return None
            try:
                page = await asyncio.wait_for(
                    self._read_public(scope.start_url, request.read, scope=scope), timeout=timeout)
            except ReadProblem as exc:
                add_warning(f"시작 페이지를 읽지 못했습니다 ({exc.code}).")
                return (None, exc.links, exc.robots_directives) if exc.code == "empty" else None
            except TimeoutError:
                add_warning("시작 페이지 읽기 시간이 초과되었습니다.")
            except Exception:
                add_warning("시작 페이지를 읽는 중 내부 오류가 발생했습니다.")
            else:
                return page, page.links, page.robots_directives
            return None

        sitemap_entries, start = await asyncio.gather(read_sitemaps(), read_start())

        # The start page and what it links to come first: a large sitemap must not push them over the limit.
        if start is not None:
            page, links, robots_directives = start
            desc = page.metadata.get("description") if page and isinstance(page.metadata, Mapping) else None
            record_candidate(scope.start_url, depth=0, title=page.title if page else None, description=desc, is_start=True)
            if {"nofollow", "none"} & {d.lower() for d in robots_directives}:
                if links:
                    add_warning("시작 페이지에 nofollow 지시어가 있어 링크를 제외했습니다.")
                links = ()
            if len(links) > MAX_LINKS_PER_PAGE:
                add_warning(f"시작 페이지 링크가 최대치({MAX_LINKS_PER_PAGE})를 초과해 일부만 처리했습니다.")
            for link in links[:MAX_LINKS_PER_PAGE]:
                if scan_truncated:
                    break
                record_candidate(link, depth=1)

        linked = {entry["url"] for entry in entries_by_key.values()}

        def scan_sitemaps() -> None:
            for item in sitemap_entries:
                if scan_truncated or self._closing:
                    break
                if not isinstance(item, Mapping) or not isinstance(url := item.get("url"), str):
                    continue
                # Without a search the first `cap` addresses are the answer, and one more tells that it was cut.
                # Later entries can only add a date to what the start page links to.
                if search is None and len(order) > cap and url not in linked:
                    continue
                record_candidate(url, depth=0, title=item.get("title"),
                                 description=item.get("description"), lastmod=item.get("lastmod"))

        # Checking 100,000 addresses takes seconds: other requests must go on meanwhile.
        try:
            await asyncio.to_thread(scan_sitemaps)
        except asyncio.CancelledError:
            scan_truncated = True               # the thread ends at its next address
            raise

        if scan_truncated:
            add_warning("탐색 후보가 최대 검사 한도를 초과해 일부가 생략되었습니다.")
        for reason, count in sorted(omission_counts.items()):
            add_warning(f"제외됨 ({reason}): {count}건")

        results = [entries_by_key[k] for k in order]
        if search is not None:
            query = unicodedata.normalize("NFC", search.strip()[:_MAX_SEARCH_LENGTH])
            if query:
                tokens = _search_tokens(query)
                scored: list[tuple[int, int, dict[str, Any]]] = []
                for idx, entry in enumerate(results):
                    score = _score_discover_entry(entry, query, tokens)
                    if score > 0:
                        scored.append((score, idx, entry))
                scored.sort(key=lambda item: (-item[0], item[1]))
                results = [item[2] for item in scored]

        if len(results) > cap:
            add_warning(f"결과가 limit({cap})에 따라 잘렸습니다.")
            results = results[:cap]
        return results, warnings

    async def aclose(self) -> None:
        """Stop all scheduling and in-flight reads promptly, leaving active jobs resumable."""
        if self._closed:
            return
        self._closed = True
        self._closing = True
        self._signal()

        tasks: list[asyncio.Task[Any]] = []
        if self._scheduler_task is not None and not self._scheduler_task.done():
            self._scheduler_task.cancel()
            tasks.append(self._scheduler_task)
        for job in list(self._jobs.values()):
            if job.sitemap_task is not None and not job.sitemap_task.done():
                job.sitemap_task.cancel()
                tasks.append(job.sitemap_task)
            for worker in list(job.workers):
                if not worker.done():
                    worker.cancel()
                    tasks.append(worker)

        if tasks:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*tasks, return_exceptions=True),
                    timeout=self._close_timeout,
                )
            except TimeoutError:
                pass

        # JobStore.finish() marks a final status; use optional pause() if the store offers it,
        # otherwise leave active jobs in their existing active status so they remain resumable.
        pause_fn = getattr(self._store, "pause", None)
        for job_id in list(self._jobs):
            record = None
            try:
                record = self._store.get(job_id)
            except Exception:
                pass
            if record is not None and record.status in ACTIVE and callable(pause_fn):
                try:
                    pause_fn(job_id)
                except Exception:
                    pass
            self._forget(job_id)
        self._jobs.clear()
        self._running_jobs.clear()
        self._pending_jobs.clear()
        if self._close_store is not None:
            await asyncio.to_thread(self._close_store)

    # --- Scheduler internals ---

    def _enqueue_job(self, job_id: str) -> None:
        if len(self._running_jobs) < self._max_active_jobs:
            self._running_jobs.append(job_id)
        else:
            self._pending_jobs.append(job_id)

    def _promote_pending(self) -> None:
        while self._pending_jobs and len(self._running_jobs) < self._max_active_jobs:
            candidate = self._pending_jobs.popleft()
            job = self._jobs.get(candidate)
            if job is not None and not job.cancelled:
                self._running_jobs.append(candidate)

    def _remove_from_order(self, job_id: str) -> None:
        try:
            self._running_jobs.remove(job_id)
        except ValueError:
            pass
        try:
            self._pending_jobs.remove(job_id)
        except ValueError:
            pass
        self._promote_pending()

    def _active_window_jobs(self) -> list[_JobState]:
        # Keep a stable running window of up to max_active_jobs; rotate only inside it.
        self._promote_pending()
        window: list[_JobState] = []
        for job_id in list(self._running_jobs):
            job = self._jobs.get(job_id)
            if job is None or job.cancelled:
                self._remove_from_order(job_id)
                continue
            window.append(job)
        return window

    def _excluded_hosts(self, now: float) -> tuple[list[str], float | None]:
        """Return hosts temporarily ineligible for dispatch and earliest retry time."""
        excluded: list[str] = []
        earliest: float | None = None

        def consider(ts: float) -> None:
            nonlocal earliest
            if ts > now and (earliest is None or ts < earliest):
                earliest = ts

        for host, state in self._hosts.items():
            blocked = False
            if state.in_flight >= state.limit or state.delay_pending or state.circuit_probing:
                blocked = True
            if now < state.next_allowed_at:
                blocked = True
                consider(state.next_allowed_at)
            if now < state.circuit_open_until:
                blocked = True
                consider(state.circuit_open_until)
            if blocked:
                excluded.append(host)
        return excluded, earliest

    def _pop_due_retries(self, job: _JobState, now: float) -> float | None:
        while job.retry_ready_heap and job.retry_ready_heap[0] <= now:
            heapq.heappop(job.retry_ready_heap)
        return job.retry_ready_heap[0] if job.retry_ready_heap else None

    def _start_sitemap_if_needed(self, job: _JobState) -> None:
        if not job.needs_sitemap or job.sitemap_task is not None or self._sitemap_fetch is None:
            return
        job.sitemap_task = asyncio.create_task(
            self._run_sitemap_discovery(job), name=f"crawl-sitemap-{job.job_id}"
        )

    async def _run_sitemap_discovery(self, job: _JobState) -> None:
        omissions: dict[str, int] = {}
        try:
            assert self._sitemap_fetch is not None
            timeout = _SITEMAP_TIMEOUT
            fetched = self._sitemap_fetch(job.scope.start_origin)
            if inspect.isawaitable(fetched):
                raw_entries, sm_warnings = await asyncio.wait_for(fetched, timeout=timeout)
            else:
                raw_entries, sm_warnings = fetched
        except asyncio.CancelledError:
            raise
        except Exception:
            if not job.cancelled and not self._closing:
                self._safe_note(job.job_id, "sitemap_fetch_failed")
        else:
            if job.cancelled or self._closing:
                return
            warn_count = sum(1 for w in (sm_warnings or ()) if isinstance(w, str) and w.strip())
            if warn_count:
                self._safe_note(job.job_id, "sitemap_warning", min(warn_count, 1000))
            seen: set[str] = set()
            to_add: list[tuple[str, str, int]] = []
            for idx, item in enumerate(raw_entries or ()):
                if idx >= _MAX_SITEMAP_ENTRIES:
                    omissions["sitemap_truncated"] = len(raw_entries) - _MAX_SITEMAP_ENTRIES
                    break
                if not isinstance(item, Mapping):
                    omissions["invalid_url"] = omissions.get("invalid_url", 0) + 1
                    continue
                url = item.get("url")
                if not isinstance(url, str) or not url:
                    omissions["invalid_url"] = omissions.get("invalid_url", 0) + 1
                    continue
                s_reason = job.scope.reason(url)
                if s_reason is not None:
                    omissions[s_reason] = omissions.get(s_reason, 0) + 1
                    continue
                try:
                    t_reason = job.policy.trap(url, 0)
                except Exception:
                    t_reason = "trap"
                if t_reason is not None:
                    reason = _clean_reason(t_reason, "trap")
                    omissions[reason] = omissions.get(reason, 0) + 1
                    continue
                try:
                    key = job.policy.key(url)
                except Exception:
                    omissions["invalid_url"] = omissions.get("invalid_url", 0) + 1
                    continue
                if not isinstance(key, str) or not key:
                    omissions["invalid_url"] = omissions.get("invalid_url", 0) + 1
                    continue
                if key in seen:
                    omissions["duplicate_url"] = omissions.get("duplicate_url", 0) + 1
                    continue
                seen.add(key)
                lastmod = item.get("lastmod")
                if isinstance(lastmod, str) and lastmod.strip():
                    if len(job.sitemap_lastmod) >= _MAX_SITEMAP_LASTMOD:
                        job.sitemap_lastmod.popitem(last=False)
                    job.sitemap_lastmod[key] = lastmod.strip()[:128]
                to_add.append((url, key, 0))
                if len(to_add) >= job.request.limit:
                    remaining = max(0, len(raw_entries) - idx - 1) if hasattr(
                        raw_entries, "__len__"
                    ) else 0
                    if remaining:
                        omissions["limit_reached"] = omissions.get("limit_reached", 0) + remaining
                        job.limit_noted = True
                    break
            if to_add:
                try:
                    before = self._store.get(job.job_id)
                    added = self._store.add(job.job_id, to_add, discovered_from=None)
                    skipped = len(to_add) - added
                    if skipped > 0:
                        after = self._store.get(job.job_id)
                        if after is not None and after.counts.total >= job.request.limit:
                            if not job.limit_noted:
                                omissions["limit_reached"] = (
                                    omissions.get("limit_reached", 0) + skipped
                                )
                                job.limit_noted = True
                        elif before is not None:
                            omissions["duplicate_url"] = (
                                omissions.get("duplicate_url", 0) + skipped
                            )
                except Exception:
                    self._safe_note(job.job_id, "sitemap_fetch_failed")
            elif job.request.sitemap == "only":
                self._safe_note(job.job_id, "sitemap_empty")
            for reason, count in omissions.items():
                self._safe_note(job.job_id, reason, count)
            self._safe_note(job.job_id, _SITEMAP_READ)
        finally:
            job.needs_sitemap = False
            job.sitemap_task = None
            self._signal()

    async def _sleep_or_wake(self, delay: float) -> None:
        wake = self._ensure_loop_objects()
        if wake.is_set():
            wake.clear()
            return
        sleep_task = asyncio.create_task(self._sleep(delay))
        wake_task = asyncio.create_task(wake.wait())
        try:
            done, pending = await asyncio.wait(
                (sleep_task, wake_task), return_when=asyncio.FIRST_COMPLETED
            )
            for p in pending:
                p.cancel()
            for p in pending:
                try:
                    await p
                except asyncio.CancelledError:
                    pass
            # Re-raise unexpected sleep failure if wake didn't complete.
            if sleep_task in done and not sleep_task.cancelled():
                sleep_task.result()
            if wake.is_set():
                wake.clear()
        except asyncio.CancelledError:
            for t in (sleep_task, wake_task):
                if not t.done():
                    t.cancel()
            await asyncio.gather(sleep_task, wake_task, return_exceptions=True)
            raise

    async def _merge_extraction(self, job: _JobState) -> None:
        try:
            try:
                error = await asyncio.to_thread(job.extraction.finish)
            except Exception:
                error = "저장된 페이지의 추출 결과를 합치지 못했습니다."
            if not job.cancelled and not self._closing:
                self._store.finish(job.job_id, "failed" if error else "completed", error=error)
        finally:
            job.answering -= 1
            self._signal()

    def _finish_job_if_done(self, job: _JobState) -> bool:
        if job.cancelled:
            self._forget(job.job_id)
            return True
        if job.needs_sitemap or job.sitemap_task is not None or job.in_flight or job.answering:
            return False
        record = self._store.get(job.job_id)
        if record is None or record.status not in ACTIVE:
            self._forget(job.job_id)
            return True
        counts = record.counts
        if counts.queued > 0 or counts.leased > 0:
            return False

        error_msg: str | None = None
        if counts.total == 0:
            final_status = "failed"
            error_msg = "크롤링할 URL을 찾지 못했습니다."
        elif counts.completed == 0 and counts.failed > 0 and not job.had_reused_or_skipped_unchanged:
            final_status = "failed"
            detail = f" ({job.last_error_code})" if job.last_error_code else ""
            error_msg = f"모든 페이지 읽기에 실패했습니다{detail}."
        elif job.request.kind == "extract":
            job.answering += 1
            worker = asyncio.create_task(self._merge_extraction(job))
            job.workers.add(worker)
            worker.add_done_callback(job.workers.discard)
            return False
        else:
            final_status = "completed"

        self._store.finish(job.job_id, final_status, error=error_msg)
        self._forget(job.job_id)
        return True

    def _fail_aborted_task(self, job: _JobState, task: Task) -> None:
        now_wall = self._wall_clock()
        err = TaskError(
            url=task.url,
            code="network",
            message="반복된 연결 실패로 호스트 회로 차단기가 열려 건너뛰었습니다.",
            at=now_wall,
            status_code=None,
            attempts=task.attempts,
        )
        self._store.fail(task, err)
        self._safe_note(job.job_id, "host_circuit_aborted")
        job.last_error_code = "network"

    def _dispatch_task(self, job: _JobState, task: Task) -> None:
        host_key = task.host.lower().rstrip(".")
        host_state = self._get_host_state(host_key)
        now = self._clock()
        if host_state.circuit_open_until > 0 and now >= host_state.circuit_open_until:
            host_state.circuit_probing = True

        origin = self._origin_of_url(task.url)
        origin_state = self._get_origin_state(origin)
        need_robots_delay = now >= origin_state.expires_at and not origin_state.fetching
        if need_robots_delay:
            origin_state.fetching = True
            host_state.delay_pending = True

        host_state.in_flight += 1
        job.in_flight += 1
        self._global_in_flight += 1

        worker = asyncio.create_task(
            self._run_task(job, task, host_key, host_state, origin, origin_state, need_robots_delay),
            name=f"crawl-task-{job.job_id}-{task.seq}",
        )
        job.workers.add(worker)
        worker.add_done_callback(job.workers.discard)

    async def _scheduler_loop(self) -> None:
        try:
            while not self._closing:
                if not self._jobs:
                    return
                if self._wake is not None and self._wake.is_set():
                    self._wake.clear()

                now = self._clock()
                window = self._active_window_jobs()
                if not window:
                    return

                next_wake: float | None = None

                def consider(ts: float | None) -> None:
                    nonlocal next_wake
                    if ts is not None and ts > now and (next_wake is None or ts < next_wake):
                        next_wake = ts

                dispatched_any = False
                for job in window:
                    if self._closing:
                        return
                    if self._finish_job_if_done(job):
                        dispatched_any = True
                        continue
                    self._start_sitemap_if_needed(job)
                    if self._global_in_flight >= self._max_concurrency:
                        break
                    # Keep a bounded queue of trees while the model works. Other jobs can still read.
                    if job.in_flight >= job.concurrency_limit or job.answering >= 4:
                        continue
                    if now < job.next_allowed_at:
                        consider(job.next_allowed_at)
                        continue

                    excluded, host_wake = self._excluded_hosts(now)
                    # Do not hide aborted dead hosts from lease: fail their queued URLs immediately.
                    lease_excluded = [h for h in excluded if h not in job.aborted_hosts]
                    try:
                        tasks = self._store.lease(
                            job.job_id,
                            owner=self._owner,
                            limit=1,
                            seconds=self._lease_seconds,
                            exclude_hosts=lease_excluded,
                        )
                        job.store_errors = 0
                    except Exception:
                        job.store_errors += 1
                        if job.store_errors >= 3:
                            self._store.finish(
                                job.job_id, "failed", error="작업 저장소 오류로 중단되었습니다."
                            )
                            self._forget(job.job_id)
                        continue

                    if not tasks:
                        consider(host_wake)
                        consider(self._pop_due_retries(job, now))
                        # If queued URLs still exist or leases are in flight from a prior run, poll.
                        record = self._store.get(job.job_id)
                        if record is not None and record.status in ACTIVE:
                            counts = record.counts
                            if counts.queued == 0 and counts.leased == 0:
                                self._finish_job_if_done(job)
                            elif job.in_flight == 0 and next_wake is None:
                                consider(now + _LEASE_POLL_INTERVAL)
                        continue

                    task = tasks[0]
                    host_key = task.host.lower().rstrip(".")
                    if host_key in job.aborted_hosts:
                        self._fail_aborted_task(job, task)
                        dispatched_any = True
                        continue

                    self._dispatch_task(job, task)
                    # Rotate only within the running window for strict fairness & admission control.
                    if job.job_id in self._running_jobs:
                        self._running_jobs.remove(job.job_id)
                        self._running_jobs.append(job.job_id)
                    dispatched_any = True
                    break

                if dispatched_any:
                    await asyncio.sleep(0)
                    continue

                if not self._jobs:
                    return

                if next_wake is not None:
                    delay = max(0.0, min(next_wake - self._clock(), 60.0))
                else:
                    delay = _RETRY_POLL_INTERVAL
                await self._sleep_or_wake(delay)
        except asyncio.CancelledError:
            raise
        except Exception:
            # Never silently kill active jobs if an unexpected scheduler error occurs.
            for job_id in list(self._jobs):
                try:
                    self._store.finish(
                        job_id, "failed", error="크롤링 엔진 내부 오류가 발생했습니다."
                    )
                except Exception:
                    pass
                self._forget(job_id)
            self._jobs.clear()
            self._running_jobs.clear()
            self._pending_jobs.clear()

    # --- Task execution, renewal, discovery & persistence ---

    async def _renew_loop(self, task: Task, target: asyncio.Task[Any]) -> None:
        interval = max(0.05, self._lease_seconds / 3.0)
        try:
            while True:
                await self._sleep(interval)
                try:
                    alive = self._store.renew(task, self._lease_seconds)
                except Exception:
                    return
                if not alive:
                    target.cancel()
                    return
        except asyncio.CancelledError:
            return

    async def _fetch_robots_delay(
        self, job: _JobState, task: Task, origin: str, origin_state: _OriginState
    ) -> None:
        try:
            raw_delay = await self._reader.crawl_delay(task.url)
        except asyncio.CancelledError:
            origin_state.expires_at = 0.0
            raise
        except Exception:
            origin_state.robots_delay = 0.0
            origin_state.capped = False
            origin_state.expires_at = self._clock() + _ROBOTS_ERROR_TTL
            return

        now = self._clock()
        origin_state.expires_at = now + _ROBOTS_CACHE_TTL
        origin_state.capped = False
        if raw_delay is None or type(raw_delay) not in (int, float):
            origin_state.robots_delay = 0.0
        elif math.isnan(raw_delay) or raw_delay < 0:
            origin_state.robots_delay = 0.0
        elif not math.isfinite(raw_delay) or raw_delay > self._max_robots_delay:
            origin_state.robots_delay = self._max_robots_delay
            origin_state.capped = True
        else:
            origin_state.robots_delay = float(raw_delay)

    async def _run_task(
        self,
        job: _JobState,
        task: Task,
        host_key: str,
        host_state: _HostState,
        origin: str,
        origin_state: _OriginState,
        need_robots_delay: bool,
    ) -> None:
        deadline = time.monotonic() + job.request.read.timeout_seconds
        current = asyncio.current_task()
        assert current is not None
        renew_task = asyncio.create_task(
            self._renew_loop(task, current), name=f"crawl-renew-{job.job_id}-{task.seq}"
        )
        answering = False

        def release_read():
            host_state.in_flight -= 1
            job.in_flight -= 1
            self._global_in_flight -= 1
            if host_state.circuit_probing and host_state.in_flight == 0:
                host_state.circuit_probing = False
            self._signal()

        try:
            if need_robots_delay:
                try:
                    await self._fetch_robots_delay(job, task, origin, origin_state)
                finally:
                    origin_state.fetching = False
                    host_state.delay_pending = False
                    self._signal()

            if origin_state.capped and origin not in job.robots_noted_origins:
                job.robots_noted_origins.add(origin)
                self._safe_note(job.job_id, "robots_crawl_delay_capped")

            if job.cancelled or self._closing:
                return

            # Wait if another request or an earlier response moved the host/job deadline forward.
            while True:
                now = self._clock()
                target_at = max(host_state.next_allowed_at, job.next_allowed_at)
                if now >= target_at:
                    break
                await self._sleep(target_at - now)

            if job.cancelled or self._closing:
                return

            # Reserve the politeness interval right as the read begins.
            launch_now = self._clock()
            req_gap = job.request.delay_seconds or 0.0
            host_gap = max(req_gap, origin_state.robots_delay, host_state.backoff_delay)
            if host_gap > 0:
                host_state.next_allowed_at = max(host_state.next_allowed_at, launch_now + host_gap)
            if req_gap > 0:
                job.next_allowed_at = max(job.next_allowed_at, launch_now + req_gap)

            read = await self._execute_read(job, task, host_key, host_state)
            if read is not None:
                page, prior, reused = read
                if job.extraction:
                    # Keep renewing this lease, without holding a network slot or a host's permit.
                    answering = True
                    job.answering += 1
                    release_read()
                await self._complete_page(job, task, page, prior_validators=prior, reused_doc=reused, deadline=deadline)
        except asyncio.CancelledError:
            # Cancelled by cancel(), aclose(), or lost lease: do not touch the store.
            return
        except Exception:
            if not job.cancelled and not self._closing:
                self._record_internal_failure(job, task)
        finally:
            if need_robots_delay and not answering:
                origin_state.fetching = False
                host_state.delay_pending = False
            renew_task.cancel()
            try:
                await renew_task
            except asyncio.CancelledError:
                pass
            if answering:
                job.answering -= 1
                self._signal()
            else:
                release_read()

    async def _plan_incremental(
        self, job: _JobState, task: Task
    ) -> tuple[str, Validators | None]:
        if not job.request.incremental:
            return "full", None
        lastmod = job.sitemap_lastmod.get(task.key)
        prior: Validators | None = None
        try:
            prior = self._lookup_validators(task.url)
        except Exception:
            self._safe_note(job.job_id, "store_lookup_error")
        saved = prior                       # as it was: the listed date is compared with it
        if prior is None and lastmod is not None:
            prior = Validators(sitemap_lastmod=lastmod)
        elif prior is not None and lastmod is not None and prior.sitemap_lastmod != lastmod:
            prior = Validators(
                etag=prior.etag,
                last_modified=prior.last_modified,
                sitemap_lastmod=lastmod,
                content_sha256=prior.content_sha256,
                fetched_at=prior.fetched_at,
            )
        revisit_fn = self._resolve_revisit()
        if revisit_fn is None:
            self._safe_note(job.job_id, "incremental_unavailable")
            return "full", prior
        try:
            decision = revisit_fn(
                task.url, saved, now=self._wall_clock(), listed_lastmod=lastmod
            )
            if inspect.isawaitable(decision):
                decision = await decision
        except Exception:
            self._safe_note(job.job_id, "revisit_error")
            return "full", prior
        if decision not in ("skip", "conditional", "full"):
            return "full", prior
        return decision, prior

    async def _execute_read(
        self, job: _JobState, task: Task, host_key: str, host_state: _HostState
    ) -> tuple[PageRead, Validators | None, Mapping | None] | None:
        scope = job.scope.traversal(task.url) or job.scope
        decision, prior_validators = await self._plan_incremental(job, task)
        if decision == "skip":
            # The page is not read again, but the pages it links to still belong to the job.
            sha = prior_validators.content_sha256 if prior_validators else None
            saved_doc = self._lookup_document_by_hash(sha) if sha else None
            if saved_doc is not None:
                job.had_reused_or_skipped_unchanged = True
                self._queue_links(job, task, self._links_of(job, task, saved_doc))
                self._store.skip(task, "unchanged")
                return
            decision = "full"

        cond_validators = prior_validators if decision == "conditional" else None
        if cond_validators is None and task.key in job.sitemap_lastmod:
            # Nothing to ask the server; the reader keeps the date with the saved copy.
            cond_validators = Validators(sitemap_lastmod=job.sitemap_lastmod[task.key])
        try:
            page = await self._read_public(
                task.url, job.request.read, scope=scope, validators=cond_validators
            )
        except asyncio.CancelledError:
            raise
        except ReadProblem as problem:
            self._handle_read_problem(job, task, host_key, host_state, problem)
            return
        except Exception:
            # A bug in the reader marks this page internal-failed without stopping the job.
            self._record_internal_failure(job, task)
            return

        # Handle 304 Not Modified: reuse stored document by content hash, or re-read in full.
        reused_doc: Mapping[str, Any] | None = None
        if page.not_modified:
            target_hash = (
                (prior_validators.content_sha256 if prior_validators else None)
                or page.validators.content_sha256
                or page.content_sha256
            )
            if target_hash:
                try:
                    reused_doc = self._lookup_document_by_hash(target_hash)
                except Exception:
                    self._safe_note(job.job_id, "store_lookup_error")
                    reused_doc = None
            if reused_doc is None:
                try:
                    page = await self._read_public(
                        task.url, job.request.read, scope=scope, validators=None
                    )
                except asyncio.CancelledError:
                    raise
                except ReadProblem as problem:
                    self._handle_read_problem(job, task, host_key, host_state, problem)
                    return
                except Exception:
                    self._record_internal_failure(job, task)
                    return

        # Defense in depth: verify final_url stays inside scope even for buggy readers.
        final_reason = scope.reason(page.final_url)
        if final_reason is not None:
            self._handle_read_problem(
                job,
                task,
                host_key,
                host_state,
                ReadProblem(
                    f"리다이렉트 목적지가 허용 범위를 벗어났습니다 ({final_reason}).",
                    code="out_of_scope",
                    status_code=page.status_code,
                    retryable=False,
                ),
            )
            return

        self._record_host_success(host_state)
        return page, prior_validators, reused_doc

    def _record_host_success(self, host_state: _HostState) -> None:
        host_state.connect_failures = 0
        host_state.circuit_opens = 0
        host_state.circuit_open_until = 0.0
        host_state.circuit_probing = False
        host_state.rate_limit_streak = 0
        host_state.success_streak += 1
        # Slow recovery of backoff delay and concurrency after sustained successes.
        if host_state.success_streak >= 5:
            host_state.success_streak = 0
            if host_state.backoff_delay > 0:
                host_state.backoff_delay *= 0.5
                if host_state.backoff_delay < 0.1:
                    host_state.backoff_delay = 0.0
            if host_state.limit < self._per_host:
                host_state.limit += 1

    def _handle_read_problem(
        self,
        job: _JobState,
        task: Task,
        host_key: str,
        host_state: _HostState,
        problem: ReadProblem,
    ) -> None:
        links = getattr(problem, "links", ())
        if links and not problem.retryable:
            # A page of links without text has nothing to store, but the crawl goes on through it.
            page = PageRead(task.url, getattr(problem, "final_url", None) or task.url, 200, links=tuple(links),
                            robots_directives=frozenset(getattr(problem, "robots_directives", ())))
            self._queue_links(job, task, self._extract_discovered(job, task, page, reused_doc=None))
        now = self._clock()
        now_wall = self._wall_clock()
        delay_for_retry = 0.0
        is_rate_limit = problem.status_code in (429, 503)
        is_connect_fail = problem.code in _CONNECT_FAILURE_CODES

        if is_rate_limit:
            host_state.rate_limit_streak += 1
            host_state.success_streak = 0
            host_state.limit = max(1, host_state.limit // 2)
            ra = problem.retry_after
            if ra is not None and type(ra) in (int, float) and math.isfinite(ra) and ra >= 0:
                if ra > self._max_retry_after:
                    wait = self._max_retry_after
                    self._safe_note(job.job_id, "retry_after_capped")
                else:
                    wait = float(ra)
                host_state.next_allowed_at = max(host_state.next_allowed_at, now + wait)
                delay_for_retry = wait
            else:
                base = min(60.0, 1.0 * (2 ** min(host_state.rate_limit_streak - 1, 6)))
                jitter = base * 0.25 * self._rng.random()
                wait = base + jitter
                host_state.backoff_delay = max(host_state.backoff_delay, wait)
                host_state.next_allowed_at = max(host_state.next_allowed_at, now + wait)
                delay_for_retry = wait
        elif is_connect_fail:
            host_state.connect_failures += 1
            host_state.success_streak = 0
            if host_state.circuit_probing or host_state.connect_failures >= self._circuit_threshold:
                cooldown = min(
                    self._circuit_max_cooldown,
                    self._circuit_base_cooldown * (2 ** min(host_state.circuit_opens, 4)),
                )
                host_state.circuit_open_until = now + cooldown
                host_state.circuit_opens += 1
                host_state.circuit_probing = False
                host_state.limit = 1
                delay_for_retry = cooldown
                if host_key not in job.circuit_noted_hosts:
                    job.circuit_noted_hosts.add(host_key)
                    self._safe_note(job.job_id, "host_circuit_opened")
                if host_state.circuit_opens >= self._circuit_max_opens:
                    job.aborted_hosts.add(host_key)
            else:
                base = min(30.0, 1.0 * (2 ** min(task.attempts - 1, 5)))
                delay_for_retry = base + base * 0.25 * self._rng.random()
        else:
            host_state.circuit_probing = False
            if (
                problem.status_code is not None
                and 400 <= problem.status_code < 500
                and problem.status_code != 429
            ):
                # A 4xx reply proves the host is reachable, so reset reachability failures.
                host_state.connect_failures = 0
                host_state.circuit_opens = 0
                host_state.circuit_open_until = 0.0
            if problem.code == "out_of_scope":
                self._safe_note(job.job_id, "redirect_out_of_scope")
            elif problem.code == "robots_denied":
                self._safe_note(job.job_id, "robots_denied")
            base = min(30.0, 1.0 * (2 ** min(task.attempts - 1, 5)))
            delay_for_retry = base + base * 0.25 * self._rng.random()
            ra = problem.retry_after
            if ra is not None and type(ra) in (int, float) and math.isfinite(ra) and ra >= 0:
                if ra > self._max_retry_after:
                    self._safe_note(job.job_id, "retry_after_capped")
                delay_for_retry = max(delay_for_retry, min(float(ra), self._max_retry_after))

        err = TaskError(
            url=task.url,
            code=problem.code,
            message=str(problem) or problem.code,
            at=now_wall,
            status_code=problem.status_code,
            attempts=task.attempts,
        )
        if problem.retryable and task.attempts < self._max_attempts and host_key not in job.aborted_hosts:
            if self._store.retry(task, err, delay_seconds=delay_for_retry):
                heapq.heappush(job.retry_ready_heap, now + delay_for_retry)
        else:
            if self._store.fail(task, err):
                job.last_error_code = problem.code

    def _record_internal_failure(self, job: _JobState, task: Task) -> None:
        err = TaskError(
            url=task.url,
            code="internal",
            message="페이지를 읽는 중 내부 오류가 발생했습니다.",
            at=self._wall_clock(),
            status_code=None,
            attempts=task.attempts,
        )
        if self._store.fail(task, err):
            job.last_error_code = "internal"

    def _build_document(
        self,
        job: _JobState,
        task: Task,
        page: PageRead,
        *,
        validators: Validators,
        change_status: str | None,
        reused_doc: Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        if reused_doc is not None:
            doc = dict(_json_safe(reused_doc) or {})
            meta = dict(doc.get("metadata") or {}) if isinstance(doc.get("metadata"), Mapping) else {}
            local = (
                dict(meta.get("localCrawler") or {})
                if isinstance(meta.get("localCrawler"), Mapping)
                else {}
            )
            meta["sourceURL"] = task.url
            meta["url"] = page.final_url
            meta["statusCode"] = int(page.status_code)
            local.update(
                reusedFromHash=True,
                depth=task.depth,
                discoveredFrom=task.discovered_from,
                attempts=task.attempts,
                validators={
                    "etag": validators.etag,
                    "last_modified": validators.last_modified,
                    "sitemap_lastmod": validators.sitemap_lastmod,
                    "content_sha256": validators.content_sha256,
                    "fetched_at": validators.fetched_at,
                },
            )
            meta["localCrawler"] = local
            doc["metadata"] = meta
            if change_status is not None:
                doc["changeStatus"] = change_status
            if page.warnings:
                doc["warning"] = "; ".join(page.warnings)
            return self._bound_document_size(doc)

        raw_meta = _json_safe(page.metadata) if isinstance(page.metadata, Mapping) else {}
        meta: dict[str, Any] = dict(raw_meta) if isinstance(raw_meta, Mapping) else {}
        # Never let untrusted page metadata spoof internal fields.
        meta.pop("localCrawler", None)
        directives = sorted({d.lower() for d in page.robots_directives})
        meta["title"] = page.title or (meta.get("title") if isinstance(meta.get("title"), str) else "")
        meta["description"] = (
            meta.get("description") if isinstance(meta.get("description"), str) else ""
        )
        if "language" not in meta:
            meta["language"] = None
        meta["sourceURL"] = task.url
        meta["url"] = page.final_url
        meta["statusCode"] = int(page.status_code)
        meta["contentType"] = page.content_type
        if directives:
            meta["robots"] = ", ".join(directives)
        if "noindex" in directives or "none" in directives:
            meta["noindex"] = True

        sha = page.content_sha256 or hashlib.sha256(page.markdown.encode("utf-8")).hexdigest()
        meta["localCrawler"] = {
            "contentSha256": sha,
            "canonicalUrl": page.canonical_url,
            "robotsDirectives": directives,
            "rendered": bool(page.rendered),
            "bytesDownloaded": int(page.bytes_downloaded),
            "warnings": list(page.warnings),
            "depth": task.depth,
            "discoveredFrom": task.discovered_from,
            "attempts": task.attempts,
            "reusedFromHash": False,
            "validators": {
                "etag": validators.etag,
                "last_modified": validators.last_modified,
                "sitemap_lastmod": validators.sitemap_lastmod,
                "content_sha256": validators.content_sha256,
                "fetched_at": validators.fetched_at,
            },
        }

        if page.extraction_source_sha256:
            meta["localCrawler"]["extractionSourceSha256"] = page.extraction_source_sha256
        doc: dict[str, Any] = {
            "markdown": page.markdown,
            "links": list(page.links[:MAX_LINKS_PER_PAGE]),
            "images": list(page.images[:MAX_LINKS_PER_PAGE]),
            "metadata": meta,
        }
        if page.html is not None:
            doc["html"] = page.html
        if page.raw_html is not None:
            doc["rawHtml"] = page.raw_html
        if page.screenshot_png is not None:
            encoded = base64.b64encode(page.screenshot_png).decode("ascii")
            doc["screenshot"] = f"data:image/png;base64,{encoded}"
        if page.warnings:
            doc["warning"] = "; ".join(page.warnings)
        if change_status is not None:
            doc["changeStatus"] = change_status
        return self._bound_document_size(doc)

    def _bound_document_size(self, doc: dict[str, Any]) -> dict[str, Any]:
        if _doc_byte_size(doc) <= MAX_RESULT_BYTES:
            return doc
        notes: list[str] = []
        for field_name, warning in (
            ("screenshot", "screenshot_dropped_size_limit"),
            ("rawHtml", "raw_html_dropped_size_limit"),
            ("html", "html_dropped_size_limit"),
        ):
            if field_name in doc:
                doc.pop(field_name, None)
                notes.append(warning)
                if _doc_byte_size(doc) <= MAX_RESULT_BYTES:
                    break
        if _doc_byte_size(doc) > MAX_RESULT_BYTES:
            doc["links"] = []
            doc["images"] = []
            notes.append("links_dropped_size_limit")
        if _doc_byte_size(doc) > MAX_RESULT_BYTES:
            markdown = str(doc.get("markdown") or "")
            doc["markdown"] = ""
            overhead = _doc_byte_size(doc) + 512
            budget = max(0, MAX_RESULT_BYTES - overhead)
            doc["markdown"] = _truncate_utf8_chars(markdown, budget)
            notes.append("markdown_truncated_size_limit")
        meta = doc.get("metadata")
        if isinstance(meta, dict):
            local = meta.get("localCrawler")
            if isinstance(local, dict):
                local["truncated"] = True
        existing_warn = doc.get("warning")
        combined = ([existing_warn] if existing_warn else []) + notes
        if combined:
            doc["warning"] = "; ".join(combined)
        return doc

    def _links_of(
        self, job: _JobState, task: Task, doc: Mapping[str, Any]
    ) -> list[tuple[str, str, int]]:
        page = PageRead(task.url, task.url, 200)
        return self._extract_discovered(job, task, page, reused_doc=doc)

    def _queue_links(
        self, job: _JobState, task: Task, discovered: list[tuple[str, str, int]]
    ) -> None:
        """Queue links of a page that gets no result. A repeat after a crash changes nothing."""
        if discovered:
            self._store.add(job.job_id, discovered, discovered_from=task.url)

    def _extract_discovered(
        self,
        job: _JobState,
        task: Task,
        page: PageRead,
        *,
        reused_doc: Mapping[str, Any] | None,
    ) -> list[tuple[str, str, int]]:
        scope = job.scope.traversal(task.url)
        if scope is None or job.request.sitemap == "only":
            return []

        if reused_doc is not None:
            raw_links = reused_doc.get("links") or ()
            links: Sequence[Any] = raw_links if isinstance(raw_links, (list, tuple)) else ()
            reused_meta = reused_doc.get("metadata")
            reused_local = (
                reused_meta.get("localCrawler") if isinstance(reused_meta, Mapping) else None
            )
            reused_dirs = (
                reused_local.get("robotsDirectives") if isinstance(reused_local, Mapping) else ()
            )
            directives = {d.lower() for d in reused_dirs if isinstance(d, str)}
        else:
            links = page.links
            directives = {d.lower() for d in page.robots_directives}

        if not links:
            return []
        if scope.is_external(page.final_url) or scope.is_external(task.url):
            self._safe_note(job.job_id, "external_links_not_followed", len(links))
            return []
        if "nofollow" in directives or "none" in directives:
            self._safe_note(job.job_id, "nofollow", len(links))
            return []

        next_depth = task.depth + 1
        max_depth = job.request.max_discovery_depth
        if next_depth > MAX_DISCOVERY_DEPTH or (max_depth is not None and next_depth > max_depth):
            self._safe_note(job.job_id, "max_depth", len(links))
            return []

        if len(links) > MAX_LINKS_PER_PAGE:
            self._safe_note(job.job_id, "links_truncated", len(links) - MAX_LINKS_PER_PAGE)
            links = links[:MAX_LINKS_PER_PAGE]

        omissions: dict[str, int] = {}
        seen_keys: set[str] = set()
        discovered: list[tuple[str, str, int]] = []
        for link in links:
            if not isinstance(link, str) or not link:
                omissions["invalid_url"] = omissions.get("invalid_url", 0) + 1
                continue
            s_reason = scope.reason(link)
            if s_reason is not None:
                omissions[s_reason] = omissions.get(s_reason, 0) + 1
                continue
            try:
                t_reason = job.policy.trap(link, next_depth)
            except Exception:
                t_reason = "trap"
            if t_reason is not None:
                reason = _clean_reason(t_reason, "trap")
                omissions[reason] = omissions.get(reason, 0) + 1
                continue
            try:
                key = job.policy.key(link)
            except Exception:
                omissions["invalid_url"] = omissions.get("invalid_url", 0) + 1
                continue
            if not isinstance(key, str) or not key:
                omissions["invalid_url"] = omissions.get("invalid_url", 0) + 1
                continue
            if key in seen_keys:
                omissions["duplicate_in_page"] = omissions.get("duplicate_in_page", 0) + 1
                continue
            seen_keys.add(key)
            discovered.append((link, key, next_depth))

        for reason, count in omissions.items():
            self._safe_note(job.job_id, reason, count)
        return discovered

    def _maybe_snapshot(self, job: _JobState, now: float) -> bytes | None:
        # Pages stored after the last snapshot are replayed on resume, so snapshots only bound that
        # work. Their size grows with the job; so does the distance between them.
        due = max(self._snapshot_every, job.pages_at_snapshot // 10)
        if job.last_snapshot_at > 0 and (
            job.pages_since_snapshot < self._snapshot_every
            and (now - job.last_snapshot_at) < self._snapshot_interval
            or job.pages_since_snapshot < due and job.pages_at_snapshot > 10 * self._snapshot_every
        ):
            return None
        record = self._store.get(job.job_id)
        if record is None:
            return None
        # This page is stored in the same transaction as the snapshot that already knows it.
        job.snapshot_pages = record.counts.completed + 1
        job.last_snapshot_at = now
        job.pages_since_snapshot = 0
        job.pages_at_snapshot = job.snapshot_pages
        try:
            snap = job.policy.snapshot()
        except Exception:
            self._safe_note(job.job_id, "policy_snapshot_failed")
            return None
        if not isinstance(snap, (bytes, bytearray)):
            self._safe_note(job.job_id, "policy_snapshot_failed")
            return None
        if len(snap) > _MAX_SNAPSHOT_BYTES:
            self._safe_note(job.job_id, "policy_snapshot_too_large")
            return None
        return _STATE_HEADER.pack(job.snapshot_pages) + bytes(snap)

    async def _complete_page(
        self,
        job: _JobState,
        task: Task,
        page: PageRead,
        *,
        prior_validators: Validators | None,
        reused_doc: Mapping[str, Any] | None,
        deadline: float,
    ) -> None:
        if reused_doc is None:
            directives = {d.lower() for d in page.robots_directives}
            if "noindex" in directives or "none" in directives:
                self._safe_note(job.job_id, "noindex")
            if job.request.deduplicate_similar:
                if job.extraction and page.document is not None:
                    page = replace(page, extraction_source_sha256=hashlib.sha256(page.document.raw).hexdigest())
                try:
                    dup_of = job.policy.duplicate_of(page)
                except Exception:
                    dup_of = None
                if dup_of is not None:
                    self._store.skip(task, "duplicate_content")
                    return

        sha = (
            (prior_validators.content_sha256 if reused_doc is not None and prior_validators else None)
            or page.content_sha256
            or hashlib.sha256(page.markdown.encode("utf-8")).hexdigest()
        )
        validators = Validators(
            etag=page.validators.etag or (prior_validators.etag if reused_doc and prior_validators else None),
            last_modified=(
                page.validators.last_modified
                or (prior_validators.last_modified if reused_doc and prior_validators else None)
            ),
            sitemap_lastmod=(
                page.validators.sitemap_lastmod
                or job.sitemap_lastmod.get(task.key)
                or (prior_validators.sitemap_lastmod if prior_validators else None)
            ),
            content_sha256=sha,
            fetched_at=(
                page.validators.fetched_at
                if page.validators.fetched_at is not None
                else self._wall_clock()
            ),
        )

        change_status: str | None = None
        if job.request.incremental:
            if reused_doc is not None:
                change_status = "same"
            elif prior_validators is not None and prior_validators.content_sha256:
                change_status = "same" if prior_validators.content_sha256 == sha else "changed"
            else:
                change_status = "new"

        if job.request.kind == "extract":
            doc = {"url": page.final_url, "order": task.seq}
        else:
            doc = self._build_document(job, task, page, validators=validators, change_status=change_status,
                                       reused_doc=reused_doc)
        if job.extraction:
            await job.extraction.add(doc, page, deadline)
            if job.cancelled or self._closing:
                return
            if job.request.kind != "extract":
                doc = self._bound_document_size(doc)
            if _doc_byte_size(doc) > MAX_RESULT_BYTES:
                warning = "추출 결과가 저장 한도를 넘었습니다. 필드를 나눠 요청하세요."
                if job.request.kind == "extract":
                    doc = {"url": page.final_url, "order": task.seq, "warning": warning}
                else:
                    doc = self._build_document(job, task, page, validators=validators, change_status=change_status,
                                               reused_doc=reused_doc)
                    doc.update({fmt.key: None for fmt in job.extraction.formats}, warning=warning)
                    doc = self._bound_document_size(doc)

        discovered = self._extract_discovered(job, task, page, reused_doc=reused_doc)
        # An in-flight model call may own a deduplication key but no committed page yet.
        state_bytes = None if job.extraction else self._maybe_snapshot(job, self._clock())
        before_total = None
        if discovered and not job.limit_noted:
            rec = self._store.get(job.job_id)
            before_total = rec.counts.total if rec is not None else None

        saved = self._store.complete(task, doc, discovered, state=state_bytes)
        if not saved:
            return
        if reused_doc is not None:
            job.had_reused_or_skipped_unchanged = True
        if state_bytes is None:
            job.pages_since_snapshot += 1

        if discovered and not job.limit_noted and before_total is not None:
            after = self._store.get(job.job_id)
            if after is not None:
                added = after.counts.total - before_total
                if after.counts.total >= job.request.limit and added < len(discovered):
                    job.limit_noted = True
                    self._safe_note(job.job_id, "limit_reached", len(discovered) - added)
