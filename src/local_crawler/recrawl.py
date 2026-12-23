"""Decide how much of a page seen before must be read again, and what a new read changed. No I/O.

A wrong "skip" silently keeps stale text, while a wrong read only costs a request, so every doubt
resolves towards reading.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import math
import re
from typing import Literal, NamedTuple

from .crawl_contract import PageRead, ReadProblem, Validators

__all__ = ["DateSpan", "classify_change", "conditional_headers", "parse_date", "plan_revisit"]

SKEW_SECONDS = 300.0                 # tolerated difference between our clock and a server's
RECENT_SECONDS = 24 * 3600.0         # a copy this young may be kept on an unchanged sitemap lastmod alone
MAX_TRUST_SECONDS = 30 * 24 * 3600.0
_UNKNOWN_ZONE = timedelta(hours=14)  # the widest real UTC offset

# "W/" marks a weak validator. No spaces, controls or non-ASCII: the value goes into a header.
_ETAG = re.compile(r'(?:W/)?"[\x21\x23-\x7e]{0,1024}"')
_W3C = re.compile(r"(\d{4})(?:-(\d\d)(?:-(\d\d)(?:[Tt ](\d\d:\d\d(?::\d\d(?:\.\d{1,9})?)?)"
                  r" ?([Zz]|[+-]\d\d(?::?\d\d)?)?)?)?)?", re.ASCII)


class DateSpan(NamedTuple):
    """The earliest and latest instant (epoch seconds) a written date can mean."""
    start: float
    end: float


def parse_date(value: str | None) -> DateSpan | None:
    """W3C datetime or HTTP date. A missing time or zone widens the span instead of being guessed."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > 64 or not text.isascii() or not text.isprintable():
        return None
    try:
        match = _W3C.fullmatch(text)
        if match:
            year, month, day, clock, zone = match.groups()
            first = datetime(int(year), int(month or 1), int(day or 1), tzinfo=timezone.utc)
            if clock is None:
                if day:
                    last = first + timedelta(days=1)
                elif month:
                    last = (first + timedelta(days=32)).replace(day=1)
                else:
                    last = first.replace(year=first.year + 1)
                return _span(first - _UNKNOWN_ZONE, last + _UNKNOWN_ZONE)
            zone = "+00:00" if zone in ("Z", "z") else zone
            if zone and len(zone) == 3:
                zone += ":00"
            moment = datetime.fromisoformat(f"{year}-{month}-{day}T{clock}{zone or ''}")
        else:
            moment = parsedate_to_datetime(text)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
            return _span(moment - _UNKNOWN_ZONE, moment + _UNKNOWN_ZONE)
        return _span(moment, moment)
    except (ValueError, TypeError, OverflowError, IndexError):
        return None


def _span(first: datetime, last: datetime) -> DateSpan | None:
    # Years outside this range are placeholders or broken clocks.
    if not 1990 <= (first + timedelta(days=1)).year <= 2100:
        return None
    return DateSpan(first.timestamp(), last.timestamp())


def _finite(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def conditional_headers(saved: Validators | None) -> dict[str, str]:
    """If-None-Match, else If-Modified-Since. Empty when nothing safe can be sent."""
    if saved is None:
        return {}
    if isinstance(saved.etag, str):
        etag = saved.etag.strip(" \t")
        if _ETAG.fullmatch(etag):
            return {"If-None-Match": etag}
    if isinstance(saved.last_modified, str):
        text = saved.last_modified.strip(" \t")
        span = parse_date(text)
        # Only the HTTP date forms (they contain a space and start with a weekday name).
        if span and text[:3].isalpha() and " " in text:
            # A date after our own read would make the server answer 304 to every later change.
            if not _finite(saved.fetched_at) or span.start <= saved.fetched_at + RECENT_SECONDS:
                return {"If-Modified-Since": text}
    return {}


def plan_revisit(url: str, saved: Validators | None, *, now: float, listed_lastmod: str | None = None,
                 min_age_seconds: float = 0,
                 max_trust_seconds: float = MAX_TRUST_SECONDS) -> Literal["skip", "conditional", "full"]:
    """"skip": keep the saved copy. "conditional": ask with validators. "full": read again.

    A sitemap lastmod alone is often wrong (build time on every page, never updated, date only, local
    time labelled UTC). It can always force a read, but it allows a skip only when all of these hold:
    it is the value seen at the last read, it is not in the future, it ends before our copy was made,
    and either the copy is younger than a day or the server has a track record: at the last read its
    own Last-Modified header agreed with that sitemap value.

    min_age_seconds is the caller's own "a copy this young is good enough"; only an announced change
    overrides it. A copy older than max_trust_seconds is read in full, so that a server which wrongly
    keeps answering 304 cannot freeze a page for ever. url is accepted for per-URL rules; none yet.
    """
    if saved is None or not _finite(now) or not _finite(saved.fetched_at):
        return "full"
    fetched = float(saved.fetched_at)
    ask = "conditional" if conditional_headers(saved) else "full"
    if fetched > now + SKEW_SECONDS:        # the copy claims to be from the future: its age is unknown
        return ask
    age = max(0.0, now - fetched)
    listed = parse_date(listed_lastmod)
    before = parse_date(saved.sitemap_lastmod)
    future = listed is not None and listed.start > now + RECENT_SECONDS
    if listed is not None:
        announced = listed != before if before is not None else (not future and listed.start > fetched + SKEW_SECONDS)
        if announced:
            return ask if _finite(max_trust_seconds) and age <= max_trust_seconds else "full"
    if _finite(min_age_seconds) and age < min_age_seconds:
        return "skip"
    if not _finite(max_trust_seconds) or age > max_trust_seconds:
        return "full"
    if listed is not None and listed == before and not future and listed.end < fetched - SKEW_SECONDS:
        if age <= RECENT_SECONDS or _agrees(parse_date(saved.last_modified), listed):
            return "skip"
    return ask


def _agrees(header: DateSpan | None, listed: DateSpan) -> bool:
    return header is not None and listed.start - 3600 <= header.start and header.end <= listed.end + 3600


def classify_change(before: Validators | PageRead | None,
                    after: PageRead | Validators | ReadProblem | None) -> Literal["new", "same", "changed", "removed"]:
    """Compare the saved version with the outcome of a new read.

    404/410 (or after=None, the URL is gone) is "removed". "same" needs a 304 or an equal content
    hash; without both hashes the page counts as "changed". Any other failure says nothing about the
    page, so it raises ValueError instead of being reported as a change.
    """
    if after is None:
        return "removed"
    status = getattr(after, "status_code", None)
    if status in (404, 410):
        return "removed"
    if isinstance(after, ReadProblem) or (status is not None and status >= 400):
        raise ValueError("읽기에 실패해 변경 여부를 판단할 수 없습니다.")
    if before is None:
        return "new"
    if status == 304 or getattr(after, "not_modified", False):
        return "same"
    old, new = _hash(before), _hash(after)
    return "same" if old and old == new else "changed"


def _hash(value: Validators | PageRead) -> str:
    digest = getattr(value, "content_sha256", None)
    if not digest and isinstance(value, PageRead):
        digest = value.validators.content_sha256
    return digest.lower() if isinstance(digest, str) else ""
