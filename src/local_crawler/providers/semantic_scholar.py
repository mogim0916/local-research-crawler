"""Bounded metadata search and lookup through the Semantic Scholar Graph API.

Official documentation checked 2026-12-03:
https://api.semanticscholar.org/api-docs/graph  (OpenAPI: /graph/v1/swagger.json)
https://www.semanticscholar.org/product/api  (keys and rate limits)
https://www.semanticscholar.org/product/api/tutorial
https://www.semanticscholar.org/product/api/license  (API License Agreement)

Endpoints used: GET /graph/v1/paper/search (relevance search, plain text query,
no query syntax, hyphenated terms match nothing, up to 100 results per call) and
GET /graph/v1/paper/{DOI:|ARXIV:|PMID:|PMCID:...} for exact lookup.

Rate limits: unauthenticated requests share one pool with every other anonymous
user ("1000 requests per second shared among all unauthenticated users") and
are throttled further under load, so HTTP 429 is common without a key. A free
key gets 1 request per second across all endpoints. This provider therefore
spaces its own requests at least one second apart and, after a 429 or a server
failure, refuses further calls for a cooldown instead of retrying.

Terms: the API License Agreement requires attribution to "Semantic Scholar"
wherever its data is shown or published, forbids exceeding or circumventing
rate limits, and may withdraw access at will. Abstracts "may be missing for
legal reasons". openAccessPdf is Semantic Scholar's own open-access finding and
its disclaimer says the license must be verified at the source; no PDF is
downloaded here.

A configured key is sent only in the documented ``x-api-key`` header (never in a
URL, warning, error or provenance record). SafeFetcher.fetch cannot add headers,
so keyed requests use ``fetcher.fetch_api_keyed(url, header_name=,
header_value=, scope_prefix=)``. A fetcher without that method sends the request
anonymously and says so in a warning; the key is never put into the URL instead.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import quote, unquote, urlencode, urlsplit

from ..network import normalize_url

SOURCE = "semanticscholar"
S2_BASE = "https://api.semanticscholar.org/graph/v1/"
S2_SEARCH_URL = S2_BASE + "paper/search"
KEY_URL = "https://www.semanticscholar.org/product/api#api-key-form"
ATTRIBUTION = "Data from Semantic Scholar (https://www.semanticscholar.org); API License Agreement applies."
_RATE_HINT = (
    "Semantic Scholar rate-limited this request. Anonymous use shares one pool; "
    f"add a free key as SEMANTIC_SCHOLAR_API_KEY ({KEY_URL}) or retry later."
)
_FIELDS = ",".join(
    (
        "title", "year", "authors", "venue", "publicationVenue", "journal", "externalIds",
        "citationCount", "abstract", "isOpenAccess", "openAccessPdf", "publicationTypes",
        "publicationDate", "url",
    )
)
_MAX_BYTES = 10 * 1024 * 1024
_MAX_AUTHORS = 10
_COOLDOWN_RATE_LIMIT = 60.0
# Consecutive 429s double the pause (60 s, 120 s, ...) up to ten minutes; a success resets it.
_COOLDOWN_RATE_LIMIT_MAX = 600.0
_COOLDOWN_FAILURE = 30.0
_DOI = re.compile(r"10\.[0-9]{4,9}/\S+", re.IGNORECASE)
_ARXIV = re.compile(r"(?:\d{4}\.\d{4,5}|[A-Za-z][A-Za-z0-9.-]*/\d{7})(?:v[1-9]\d*)?")
_PMID = re.compile(r"[1-9][0-9]{0,11}")
_PMCID = re.compile(r"(?:PMC)?([1-9][0-9]{0,11})", re.IGNORECASE)
_PAPER_ID = re.compile(r"[0-9a-f]{40}")
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
_WORK_TYPES = {
    "journalarticle": "journal-article", "conference": "proceedings-article",
    "review": "review", "book": "book", "booksection": "book-chapter",
    "dataset": "dataset", "editorial": "editorial", "news": "news",
    "casereport": "case-report", "clinicaltrial": "clinical-trial",
    "metaanalysis": "meta-analysis", "lettersandcomments": "letter", "study": "study",
}
# When several types are listed, the most specific scholarly type wins.
_TYPE_PRIORITY = ("booksection", "book", "conference", "review", "metaanalysis", "clinicaltrial",
                  "casereport", "dataset", "editorial", "lettersandcomments", "news", "study",
                  "journalarticle")


def _text(value: Any, limit: int = 2000) -> str | None:
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())[:limit]
    return value or None


def _safe_url(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return normalize_url(value)
    except ValueError:
        return None


def _doi(value: Any) -> str | None:
    """Return a lowercase-ASCII DOI from a bare DOI, ``doi:`` form or doi.org URL."""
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
    if (not _DOI.fullmatch(raw)
            or any(ord(char) < 32 or ord(char) == 127 for char in raw)
            or any(part in {".", ".."} for part in raw.replace("\\", "/").split("/"))):
        return None
    return raw.translate(_ASCII_LOWER)


def _identifiers(external: Any, paper_id: str) -> dict[str, str]:
    ids = {"semanticscholar": paper_id}
    if not isinstance(external, dict):
        return ids
    doi = _doi(external.get("DOI"))
    if doi:
        ids["doi"] = doi
    arxiv = external.get("ArXiv")
    if isinstance(arxiv, str) and _ARXIV.fullmatch(arxiv.strip()):
        ids["arxiv"] = arxiv.strip()
    pmid = external.get("PubMed")
    if isinstance(pmid, (str, int)) and not isinstance(pmid, bool) and _PMID.fullmatch(str(pmid)):
        ids["pmid"] = str(pmid)
    pmc = external.get("PubMedCentral")
    if isinstance(pmc, (str, int)) and not isinstance(pmc, bool):
        match = _PMCID.fullmatch(str(pmc).strip())
        if match:
            ids["pmcid"] = "PMC" + match.group(1)
    return ids


def _work_type(types: Any) -> str | None:
    if not isinstance(types, list):
        return None
    folded = {t.replace(" ", "").lower() for t in types if isinstance(t, str)}
    for name in _TYPE_PRIORITY:
        if name in folded:
            return _WORK_TYPES[name]
    return None


def _publication(item: dict) -> tuple[str | None, int | None]:
    published = item.get("publicationDate")
    try:
        parsed = date.fromisoformat(published) if isinstance(published, str) else None
    except ValueError:
        parsed = None
    raw_year = item.get("year")
    year = raw_year if (isinstance(raw_year, int) and not isinstance(raw_year, bool)
                        and 1 <= raw_year <= 9999) else None
    if year is None and parsed is not None:
        year = parsed.year
    return (parsed.isoformat() if parsed else None), year


def _record(item: Any, api_url: str, retrieved_at: str) -> dict | None:
    if not isinstance(item, dict):
        return None
    paper_id = item.get("paperId")
    if not isinstance(paper_id, str) or not _PAPER_ID.fullmatch(paper_id):
        return None
    title = _text(item.get("title"), 4000)
    if not title:
        return None
    identifiers = _identifiers(item.get("externalIds"), paper_id)
    doi = identifiers.get("doi")
    authors, raw_authors = [], item.get("authors")
    if isinstance(raw_authors, list):
        for author in raw_authors[:_MAX_AUTHORS]:
            name = _text(author.get("name"), 300) if isinstance(author, dict) else None
            if name:
                authors.append(name)
    published, year = _publication(item)
    venue = _text(item.get("venue"), 500)
    journal = item.get("journal")
    if not venue and isinstance(journal, dict):
        venue = _text(journal.get("name"), 500)
    pdf = item.get("openAccessPdf")
    pdf_url = _safe_url(pdf.get("url")) if isinstance(pdf, dict) else None
    fulltext = []
    if pdf_url:
        link = {"url": pdf_url, "format": "pdf", "source": SOURCE, "access": "open"}
        license_name = _text(pdf.get("license"), 100)
        if license_name:
            link["license"] = license_name
        status = _text(pdf.get("status"), 50)
        if status:
            link["oa_status"] = status.lower()
        fulltext.append(link)
    is_open = item.get("isOpenAccess")
    page = _safe_url(item.get("url")) or f"https://www.semanticscholar.org/paper/{paper_id}"
    record = {
        "id": f"{SOURCE}:{paper_id}",
        "title": title,
        "work_type": _work_type(item.get("publicationTypes")),
        "authors": authors,
        "authors_truncated": isinstance(raw_authors, list) and len(raw_authors) > _MAX_AUTHORS,
        "abstract": _text(item.get("abstract"), 30000),
        "published_at": published,
        "year": year,
        "doi": doi,
        "identifiers": identifiers,
        "landing_url": f"https://doi.org/{quote(doi, safe='/')}" if doi else page,
        "semantic_scholar_url": page,
        "fulltext_urls": fulltext,
        "open_access": (is_open if isinstance(is_open, bool) else (True if pdf_url else None)),
        "venue": venue,
        "source_engine": SOURCE,
        "provenance": [{
            "source_engine": SOURCE,
            "record_id": paper_id,
            "api_url": api_url,
            "retrieved_at": retrieved_at,
            "access_basis": "Semantic Scholar isOpenAccess/openAccessPdf; not independently verified",
            "license_basis": "openAccessPdf.license when given; access does not imply a reuse license",
        }],
    }
    types = item.get("publicationTypes")
    if isinstance(types, list):
        record["publication_types"] = [t for t in types if isinstance(t, str)][:5]
    count = item.get("citationCount")
    if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
        record["citation_count"] = count
        record["citation_count_source"] = "semanticscholar"
    return record


class SemanticScholarProvider:
    def __init__(self, fetcher: Any, api_key: str = "", *, min_interval: float = 1.0,
                 clock=time.monotonic, sleep=asyncio.sleep) -> None:
        if (not isinstance(api_key, str) or len(api_key) > 1024
                or any(ord(c) < 33 or ord(c) > 126 for c in api_key)):
            raise ValueError("Semantic Scholar API key must be an ASCII token without whitespace.")
        self.fetcher = fetcher
        self._api_key = api_key
        self._min_interval = float(min_interval)
        self._clock = clock
        self._sleep = sleep
        self._lock = asyncio.Lock()
        self._next_allowed = 0.0
        self._cooling_until = 0.0
        self._rate_limit_strikes = 0

    @property
    def auth_mode(self) -> str:
        return "api_key" if self._api_key else "anonymous"

    def _envelope(self, results=None, warnings=None, status="ok", **extra) -> dict:
        return {"results": results or [], "warnings": warnings or [], "source_engine": SOURCE,
                "status": status, "auth_mode": self.auth_mode, "attribution": ATTRIBUTION, **extra}

    def _error(self, code: str, *, status_code: int | None = None,
               retry_after: int | None = None) -> dict:
        retryable = code in {"rate_limited", "upstream_unavailable", "network_error", "cooling_down"}
        hint = _RATE_HINT if code in {"rate_limited", "cooling_down"} and not self._api_key else None
        if code == "invalid_key":
            hint = "Semantic Scholar rejected the configured SEMANTIC_SCHOLAR_API_KEY."
        detail = {"provider": SOURCE, "code": code, "status_code": status_code,
                  "retryable": retryable}
        if retry_after is not None:
            detail["retry_after_seconds"] = retry_after
        if hint:
            detail["hint"] = hint
        suffix = f" (HTTP {status_code})" if status_code else ""
        message = f"Semantic Scholar request failed: {code}{suffix}."
        return self._envelope(warnings=[hint or message], status="error", errors=[detail],
                              error=hint or message)

    def _start_cooldown(self, seconds: float) -> None:
        self._cooling_until = max(self._cooling_until, self._clock() + seconds)

    async def _fetch(self, url: str, *, singleton: bool = False) -> tuple[Any, dict | None, list]:
        """Return (payload, error envelope, warnings). Never exposes exception text."""
        warnings: list[str] = []
        if (left := self._cooling_until - self._clock()) > 0:
            return None, self._error("cooling_down", retry_after=max(1, int(left + 0.999))), warnings
        keyed = self._api_key and callable(getattr(self.fetcher, "fetch_api_keyed", None))
        if self._api_key and not keyed:
            warnings.append(
                "Semantic Scholar key is configured but this fetcher cannot send the x-api-key "
                "header; the request was sent anonymously."
            )
        try:
            async with self._lock:
                wait = self._next_allowed - self._clock()
                if wait > 0:
                    await self._sleep(wait)
                try:
                    if keyed:
                        response = await self.fetcher.fetch_api_keyed(
                            url, header_name="x-api-key", header_value=self._api_key,
                            scope_prefix=S2_BASE)
                    else:
                        response = await self.fetcher.fetch(
                            url, respect_robots=False, scope_prefix=S2_BASE)
                finally:
                    self._next_allowed = self._clock() + self._min_interval
            content = response.content
        except Exception as exc:  # noqa: BLE001 - classified below; text is never rendered
            code = getattr(exc, "status_code", None)
        else:
            self._rate_limit_strikes = 0
            if not isinstance(content, bytes) or len(content) > _MAX_BYTES:
                return None, self._error("invalid_or_oversized_response"), warnings
            try:
                return json.loads(content), None, warnings
            except (ValueError, UnicodeError, RecursionError):
                return None, self._error("invalid_response"), warnings
        if code == 404 and singleton:
            return None, self._envelope(
                warnings=warnings + ["No matching Semantic Scholar paper was found."]), warnings
        if code == 429:
            pause = min(_COOLDOWN_RATE_LIMIT * 2 ** self._rate_limit_strikes, _COOLDOWN_RATE_LIMIT_MAX)
            self._rate_limit_strikes += 1
            self._start_cooldown(pause)
            return None, self._error("rate_limited", status_code=429, retry_after=int(pause)), warnings
        if code in {401, 403}:
            return None, self._error("invalid_key" if self._api_key else "forbidden",
                                     status_code=code), warnings
        if isinstance(code, int) and code >= 500:
            self._start_cooldown(_COOLDOWN_FAILURE)
            return None, self._error("upstream_unavailable", status_code=code), warnings
        if isinstance(code, int):
            return None, self._error("request_rejected", status_code=code), warnings
        self._start_cooldown(_COOLDOWN_FAILURE)
        return None, self._error("network_error"), warnings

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
        # Documented quirk: hyphenated query terms yield no matches, so use a space.
        text = re.sub(r"(?<=\w)-(?=\w)", " ", query.strip())
        params = {"query": text, "limit": str(limit), "fields": _FIELDS}
        if year_from is not None or year_to is not None:
            # Documented forms: 2019, 2016-2020, 2010-, -2015.
            params["year"] = (str(year_from) if year_from == year_to
                              else f"{year_from or ''}-{year_to or ''}")
        api_url = f"{S2_SEARCH_URL}?{urlencode(params)}" + ("&openAccessPdf" if open_access_only else "")
        payload, error, warnings = await self._fetch(api_url)
        if error is not None:
            return error
        if not isinstance(payload, dict) or not isinstance(payload.get("data", []), list):
            return self._envelope(warnings=["Semantic Scholar returned an invalid result structure."],
                                  status="error")
        retrieved_at = datetime.now(UTC).isoformat()
        results, skipped, seen = [], 0, set()
        for item in payload.get("data", [])[:limit]:
            record = _record(item, api_url, retrieved_at)
            if record is None:
                skipped += 1
                continue
            if record["id"] in seen:
                continue
            year = record["year"]
            if ((year_from is not None and (year is None or year < year_from))
                    or (year_to is not None and (year is None or year > year_to))
                    or (open_access_only and record["open_access"] is not True)):
                skipped += 1
                continue
            seen.add(record["id"])
            results.append(record)
        if skipped:
            warnings.append(f"Semantic Scholar omitted {skipped} malformed or filter-mismatched records.")
        total = payload.get("total")
        extra = {"total_matches": total} if isinstance(total, int) and not isinstance(total, bool) else {}
        return self._envelope(results, warnings, **extra)

    @staticmethod
    def _lookup_key(identifier: str) -> tuple[str, str]:
        if not isinstance(identifier, str) or not 1 <= len(identifier.strip()) <= 1100:
            raise ValueError("identifier must contain 1 to 1100 characters.")
        value = identifier.strip()
        kind, colon, rest = value.partition(":")
        if colon and kind.lower() in {"doi", "arxiv", "pmid", "pmcid", "semanticscholar"}:
            kind, value = kind.lower(), rest.strip()
        else:
            kind = ("doi" if _doi(value) else "pmcid" if value.upper().startswith("PMC")
                    else "pmid" if _PMID.fullmatch(value) else "arxiv" if _ARXIV.fullmatch(value)
                    else "semanticscholar" if _PAPER_ID.fullmatch(value) else "")
        if kind == "doi" and (doi := _doi(value)):
            return "DOI", doi
        if kind == "arxiv" and _ARXIV.fullmatch(value):
            return "ARXIV", re.sub(r"v[1-9]\d*$", "", value)
        if kind == "pmid" and _PMID.fullmatch(value):
            return "PMID", value
        if kind == "pmcid" and (match := _PMCID.fullmatch(value)):
            return "PMCID", match.group(1)
        if kind == "semanticscholar" and _PAPER_ID.fullmatch(value.lower()):
            return "", value.lower()
        raise ValueError("Semantic Scholar resolves a DOI, arXiv ID, PMID, PMCID or paper ID.")

    async def resolve(self, identifier: str) -> dict:
        prefix, value = self._lookup_key(identifier)
        target = f"{prefix}:{value}" if prefix else value
        api_url = f"{S2_BASE}paper/{quote(target, safe='/:')}?{urlencode({'fields': _FIELDS})}"
        payload, error, warnings = await self._fetch(api_url, singleton=True)
        if error is not None:
            return error
        record = _record(payload, api_url, datetime.now(UTC).isoformat())
        if record is None:
            return self._envelope(warnings=["Semantic Scholar returned an invalid paper structure."],
                                  status="error")
        record["provenance"][0]["resolved_identifier"] = target
        return self._envelope([record], warnings)

    async def aclose(self) -> None:
        return None
