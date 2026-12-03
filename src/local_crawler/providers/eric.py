"""Bounded metadata search through the official ERIC API (US Dept. of Education, IES).

Official documentation checked 2026-12-03:
https://eric.ed.gov/?api  (Swagger UI; machine-readable spec https://eric.ed.gov/api/eric-api.yaml)
https://eric.ed.gov/?advanced  (field search tips)
https://eric.ed.gov/?faq and https://eric.ed.gov/?copyright

One GET endpoint, https://api.ies.ed.gov/eric/, takes ``search`` (Solr syntax:
plain terms search title/author/source/subject/description with OR semantics,
``field:value``, quoted phrases, ``AND`` in capitals, ``[a TO b]`` ranges),
``format`` (xml default, json), ``start``, ``rows`` (1..2000) and ``fields``.
No key, no published rate limit; requests here are spaced one second apart and
paused for a cooldown after a failure. Query syntax errors come back as HTTP 200
with an ``error`` object; they are reported without echoing the parser message.
The API host serves no robots.txt (HTTP 403), so this fixed documented API URL
is fetched with respect_robots=False; SafeFetcher still enforces public
addresses, redirect scope and size bounds.

Record semantics: ``e_fulltextauth`` = 1 means ERIC has permission to display
the full text, which is then served from
https://files.eric.ed.gov/fulltext/<ERIC id>.pdf. Only then is a full-text
candidate offered; it is never downloaded here (the later fetch of the files
host honours robots.txt). ``url`` is the publisher link and appears mostly on
records without ERIC-hosted full text (often a doi.org URL, the only DOI source).
ERIC does not hold copyright to indexed works (https://eric.ed.gov/?copyright):
free display is not a reuse license. Text fields arrive HTML-entity escaped
(&quot; &apos;) and are decoded.
"""

from __future__ import annotations

import asyncio
import html
import json
import re
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote, unquote, urlencode, urlsplit

from ..network import normalize_url

SOURCE = "eric"
ERIC_API_URL = "https://api.ies.ed.gov/eric/"
ERIC_RECORD_URL = "https://eric.ed.gov/?id="
ERIC_FILES_URL = "https://files.eric.ed.gov/fulltext/"
_FIELDS = ",".join((
    "id", "title", "author", "publicationdateyear", "source", "sourceid", "description",
    "peerreviewed", "e_fulltextauth", "url", "publicationtype", "language", "issn", "isbn",
))
_MAX_BYTES = 10 * 1024 * 1024
_MAX_AUTHORS = 20
_COOLDOWN_FAILURE = 30.0
_ERIC_ID = re.compile(r"(?:ED|EJ)[0-9]{5,8}", re.IGNORECASE)
_DOI = re.compile(r"10\.[0-9]{4,9}/\S+", re.IGNORECASE)
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
_SYNTAX_CHARS = re.compile(r'[:"()\[\]{}*?+~^\\/!]|\b(?:AND|OR|NOT)\b')


def _text(value: Any, limit: int = 2000) -> str | None:
    if not isinstance(value, str):
        return None
    value = " ".join(html.unescape(value).split())[:limit]
    return value or None


def _safe_url(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return normalize_url(value)
    except ValueError:
        return None


def _doi_from_url(value: Any) -> str | None:
    """ERIC exposes a DOI only inside the publisher ``url`` (usually dx.doi.org)."""
    if not isinstance(value, str) or len(value) > 1024:
        return None
    raw = value.strip()
    if raw.lower().startswith("doi:"):
        raw = raw[4:].strip()
    if raw.lower().startswith(("https://", "http://")):
        try:
            parts = urlsplit(raw)
            if (parts.hostname or "").lower() not in {"doi.org", "dx.doi.org", "www.doi.org"}:
                return None
            if (parts.username or parts.password or parts.port is not None or parts.query
                    or parts.fragment or re.search(r"%(?![0-9A-Fa-f]{2})", parts.path)):
                return None
            raw = unquote(parts.path.lstrip("/"))
        except ValueError:
            return None
    if (not _DOI.fullmatch(raw) or any(ord(c) < 32 or ord(c) == 127 for c in raw)
            or any(part in {".", ".."} for part in raw.replace("\\", "/").split("/"))):
        return None
    return raw.translate(_ASCII_LOWER)


def _work_type(types: list[str]) -> str | None:
    folded = [t.lower() for t in types]
    if "journal articles" in folded:
        return "journal-article"
    if any(t.startswith("reports") for t in folded):
        return "report"
    if "dissertations/theses" in folded or any(t.startswith("dissertations") for t in folded):
        return "dissertation"
    if any(t.startswith("books") for t in folded):
        return "book"
    if any("meeting papers" in t or "speeches" in t for t in folded):
        return "proceedings-article"
    return None


def _string_list(value: Any, limit: int, size: int = 300) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    return [t for t in (_text(v, size) for v in value[:limit]) if t]


def _record(item: Any, api_url: str, retrieved_at: str) -> dict | None:
    if not isinstance(item, dict):
        return None
    raw_id = item.get("id")
    if not isinstance(raw_id, str) or not _ERIC_ID.fullmatch(raw_id.strip()):
        return None
    eric_id = raw_id.strip().upper()
    title = _text(item.get("title"), 4000)
    if not title:
        return None
    raw_authors = item.get("author")
    authors = _string_list(raw_authors, _MAX_AUTHORS)
    authors_truncated = isinstance(raw_authors, list) and len(raw_authors) > _MAX_AUTHORS
    year = item.get("publicationdateyear")
    year = year if isinstance(year, int) and not isinstance(year, bool) and 1 <= year <= 9999 else None
    publisher_url = _safe_url(item.get("url"))
    doi = _doi_from_url(item.get("url"))
    identifiers = {"eric": eric_id}
    if doi:
        identifiers["doi"] = doi
    full_text = item.get("e_fulltextauth") in {1, "1"}
    types = _string_list(item.get("publicationtype"), 5, 100)
    peer = item.get("peerreviewed")
    eric_url = ERIC_RECORD_URL + eric_id
    record = {
        "id": f"{SOURCE}:{eric_id}",
        "title": title,
        "work_type": _work_type(types),
        "authors": authors,
        "authors_truncated": authors_truncated,
        "abstract": _text(item.get("description"), 30000),
        "published_at": None,
        "year": year,
        "doi": doi,
        "identifiers": identifiers,
        "landing_url": (f"https://doi.org/{quote(doi, safe='/')}" if doi else publisher_url or eric_url),
        "eric_url": eric_url,
        "fulltext_urls": [],
        "open_access": True if full_text else None,
        "venue": _text(item.get("source"), 500),
        "citation": _text(item.get("sourceid"), 300),
        "publication_types": types,
        "peer_reviewed": True if peer == "T" else False if peer == "F" else None,
        "source_engine": SOURCE,
        "provenance": [{
            "source_engine": SOURCE,
            "record_id": eric_id,
            "api_url": api_url,
            "retrieved_at": retrieved_at,
            "year_basis": "publicationdateyear (ERIC; falls back to processing year when undated)",
            "access_basis": "ERIC e_fulltextauth=1 (permission to display); not independently verified",
            "license_basis": "ERIC does not hold copyright; free display is not a reuse license",
        }],
    }
    if full_text:
        record["fulltext_urls"].append({
            "url": f"{ERIC_FILES_URL}{eric_id}.pdf", "format": "pdf", "source": SOURCE,
            "access": "open",
        })
    return record


def _search_expression(query: str) -> str:
    """AND-join plain terms (the API ORs them); pass explicit Solr syntax through."""
    text = query.strip()
    if _SYNTAX_CHARS.search(text):
        return text
    return " AND ".join(text.split())


def _simplified(query: str) -> str | None:
    words = re.findall(r"[\w]+", query, re.UNICODE)
    words = [w for w in words if w not in {"AND", "OR", "NOT"}][:20]
    return " AND ".join(words) or None


class EricProvider:
    def __init__(self, fetcher: Any, *, min_interval: float = 1.0, clock=time.monotonic,
                 sleep=asyncio.sleep) -> None:
        self.fetcher = fetcher
        self._min_interval = float(min_interval)
        self._clock = clock
        self._sleep = sleep
        self._lock = asyncio.Lock()
        self._next_allowed = 0.0
        self._cooling_until = 0.0

    auth_mode = "anonymous"

    def _envelope(self, results=None, warnings=None, status="ok", **extra) -> dict:
        return {"results": results or [], "warnings": warnings or [], "source_engine": SOURCE,
                "status": status, "auth_mode": self.auth_mode,
                "attribution": "Metadata from ERIC (eric.ed.gov), Institute of Education Sciences.",
                **extra}

    def _error(self, code: str, *, status_code: int | None = None,
               retry_after: int | None = None) -> dict:
        retryable = code in {"rate_limited", "upstream_unavailable", "network_error", "cooling_down"}
        detail = {"provider": SOURCE, "code": code, "status_code": status_code,
                  "retryable": retryable}
        if retry_after is not None:
            detail["retry_after_seconds"] = retry_after
        suffix = f" (HTTP {status_code})" if status_code else ""
        message = f"ERIC request failed: {code}{suffix}."
        return self._envelope(warnings=[message], status="error", errors=[detail], error=message)

    async def _fetch(self, url: str) -> tuple[Any, dict | None]:
        """Return (payload, error envelope). A syntax error is returned as payload ``"syntax"``."""
        if (left := self._cooling_until - self._clock()) > 0:
            return None, self._error("cooling_down", retry_after=max(1, int(left + 0.999)))
        try:
            async with self._lock:
                wait = self._next_allowed - self._clock()
                if wait > 0:
                    await self._sleep(wait)
                try:
                    response = await self.fetcher.fetch(
                        url, respect_robots=False, scope_prefix=ERIC_API_URL)
                finally:
                    self._next_allowed = self._clock() + self._min_interval
            content = response.content
        except Exception as exc:  # noqa: BLE001 - classified below; text is never rendered
            code = getattr(exc, "status_code", None)
            if code == 400:
                return "syntax", None
            if code == 429:
                self._cooling_until = self._clock() + 60.0
                return None, self._error("rate_limited", status_code=429)
            if isinstance(code, int) and code >= 500:
                self._cooling_until = self._clock() + _COOLDOWN_FAILURE
                return None, self._error("upstream_unavailable", status_code=code)
            if isinstance(code, int):
                return None, self._error("request_rejected", status_code=code)
            self._cooling_until = self._clock() + _COOLDOWN_FAILURE
            return None, self._error("network_error")
        if not isinstance(content, bytes) or len(content) > _MAX_BYTES:
            return None, self._error("invalid_or_oversized_response")
        try:
            payload = json.loads(content)
        except (ValueError, UnicodeError, RecursionError):
            return None, self._error("invalid_response")
        if isinstance(payload, dict) and "error" in payload:
            return "syntax", None
        return payload, None

    async def _query(self, expression: str, rows: int) -> tuple[Any, dict | None, str, list[str]]:
        warnings: list[str] = []
        params = {"search": expression, "format": "json", "rows": str(rows), "fields": _FIELDS}
        api_url = f"{ERIC_API_URL}?{urlencode(params)}"
        payload, error = await self._fetch(api_url)
        if payload == "syntax":
            simple = _simplified(expression)
            if simple and simple != expression:
                warnings.append("ERIC could not parse the query syntax; searched the plain words instead.")
                params["search"] = simple
                api_url = f"{ERIC_API_URL}?{urlencode(params)}"
                payload, error = await self._fetch(api_url)
            if payload == "syntax":
                return None, self._error("invalid_query", status_code=None), api_url, warnings
        return payload, error, api_url, warnings

    def _parse(self, payload: Any, api_url: str, limit: int) -> tuple[list[dict], int, int | None] | None:
        response = payload.get("response") if isinstance(payload, dict) else None
        docs = response.get("docs") if isinstance(response, dict) else None
        if not isinstance(docs, list):
            return None
        retrieved_at = datetime.now(UTC).isoformat()
        results, skipped, seen = [], 0, set()
        for item in docs[:limit]:
            record = _record(item, api_url, retrieved_at)
            if record is None:
                skipped += 1
            elif record["id"] not in seen:
                seen.add(record["id"])
                results.append(record)
        found = response.get("numFound")
        return results, skipped, found if isinstance(found, int) and not isinstance(found, bool) else None

    async def search(
        self,
        query: str,
        limit: int = 10,
        year_from: int | None = None,
        year_to: int | None = None,
        open_access_only: bool = False,
    ) -> dict:
        if (not isinstance(query, str) or not 1 <= len(query.strip()) <= 500
                or any(ord(c) < 32 for c in query)):
            raise ValueError("query must contain 1 to 500 characters without control characters.")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
            raise ValueError("limit must be an integer from 1 to 50.")
        for year in (year_from, year_to):
            if year is not None and (isinstance(year, bool) or not isinstance(year, int)
                                     or not 1 <= year <= 9999):
                raise ValueError("year bounds must be integers from 1 to 9999.")
        if year_from is not None and year_to is not None and year_from > year_to:
            raise ValueError("year_from must not exceed year_to.")
        if not isinstance(open_access_only, bool):
            raise ValueError("open_access_only must be a boolean.")
        expression = _search_expression(query)
        clauses = []
        if year_from is not None or year_to is not None:
            clauses.append(f"publicationdateyear:[{year_from if year_from is not None else '*'} "
                           f"TO {year_to if year_to is not None else '*'}]")
        if open_access_only:
            clauses.append("e_fulltextauth:1")
        if clauses:
            expression = f"({expression}) AND " + " AND ".join(clauses)
        payload, error, api_url, warnings = await self._query(expression, limit)
        if error is not None:
            return error
        parsed = self._parse(payload, api_url, limit)
        if parsed is None:
            return self._envelope(warnings=["ERIC returned an invalid result structure."],
                                  status="error")
        results, skipped, found = parsed
        kept = []
        for record in results:
            year = record["year"]
            if ((year_from is not None and (year is None or year < year_from))
                    or (year_to is not None and (year is None or year > year_to))
                    or (open_access_only and record["open_access"] is not True)):
                skipped += 1
            else:
                kept.append(record)
        if skipped:
            warnings.append(f"ERIC omitted {skipped} malformed or filter-mismatched records.")
        return self._envelope(kept, warnings, **({"total_matches": found} if found is not None else {}))

    async def resolve(self, identifier: str) -> dict:
        if not isinstance(identifier, str) or not 1 <= len(identifier.strip()) <= 1100:
            raise ValueError("identifier must contain 1 to 1100 characters.")
        value = identifier.strip()
        kind, colon, rest = value.partition(":")
        if colon and kind.lower() in {"eric", "doi"}:
            kind, value = kind.lower(), rest.strip()
        else:
            kind = "eric" if _ERIC_ID.fullmatch(value) else "doi"
        if kind == "eric" and _ERIC_ID.fullmatch(value):
            target = value.upper()
            expression = f"id:{target}"
        elif (doi := _doi_from_url(value)) is not None:
            target = doi
            expression = f'url:"{doi}"'
        else:
            raise ValueError("ERIC resolves an ERIC number (EJ/ED) or a DOI.")
        payload, error, api_url, warnings = await self._query(expression, 5)
        if error is not None:
            return error
        parsed = self._parse(payload, api_url, 5)
        if parsed is None:
            return self._envelope(warnings=["ERIC returned an invalid result structure."],
                                  status="error")
        results = parsed[0]
        if kind == "doi":
            # The url field search is a text match; keep only exact DOI agreement.
            results = [r for r in results if r["doi"] == target]
        else:
            results = [r for r in results if r["identifiers"]["eric"] == target]
        for record in results:
            record["provenance"][0]["resolved_identifier"] = f"{kind}:{target}"
        return self._envelope(results, warnings)

    async def aclose(self) -> None:
        return None
