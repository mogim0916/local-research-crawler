"""Small metadata-only arXiv searches through the official Atom API.

API: https://info.arxiv.org/help/api/user-manual.html
Limits: https://info.arxiv.org/help/api/tou.html
The fixed /api/query endpoint is an officially documented programmatic API,
although export.arxiv.org's robots.txt disallows general web crawling. This API
client follows the API terms instead of applying website indexing rules. Its
fetcher still enforces public IPs, request limits, and transport validation.
The shared gate serializes this process's API calls. Run one shared server when
using several clients; independent processes/machines cannot share this gate.
"""

from __future__ import annotations

import asyncio
import re
import shlex
import threading
import time
import xml.etree.ElementTree as ET
from contextlib import asynccontextmanager
from typing import Any, Awaitable, Callable, Protocol
from urllib.parse import urlencode, urlsplit


ARXIV_API_URL = "https://export.arxiv.org/api/query"
ARXIV_ATTRIBUTION = "Thank you to arXiv for use of its open access interoperability."
_ATOM = "{http://www.w3.org/2005/Atom}"
_ARXIV = "{http://arxiv.org/schemas/atom}"
_QUERY_FIELD = re.compile(r"(?:^|[\s(])(?:all|ti|au|abs|co|jr|cat|rn|id|submittedDate):")
_PAPER_ID = re.compile(r"(?:\d{4}\.\d{4,5}|[A-Za-z][A-Za-z0-9.-]*/\d{7})(?:v[1-9]\d*)?")
_SORTS = {"relevance", "lastUpdatedDate", "submittedDate"}


class ArxivSearchError(RuntimeError):
    """The upstream API returned an error or an unusable response."""


class _FetchResponse(Protocol):
    content: bytes


class _Fetcher(Protocol):
    async def fetch(self, url: str, *, respect_robots: bool = True) -> _FetchResponse: ...


class _RequestGate:
    """One request at a time, with three seconds after each completed attempt.

    A thread lock avoids binding the global gate to a particular asyncio loop.
    Nonblocking acquisition keeps event loops responsive and cancellation safe.
    The injected clock/sleep are for deterministic tests, not configuration.
    """

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._lock = threading.Lock()
        self._clock = clock
        self._sleep = sleep
        self._next_allowed = 0.0

    @asynccontextmanager
    async def turn(self):
        while not self._lock.acquire(blocking=False):
            await self._sleep(0.05)
        try:
            remaining = self._next_allowed - self._clock()
            while remaining > 0:
                await self._sleep(remaining)
                remaining = self._next_allowed - self._clock()
            yield
        finally:
            self._next_allowed = self._clock() + 3.0
            self._lock.release()


_API_GATE = _RequestGate()


def _prepare_query(query: str) -> str:
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 500:
        raise ValueError("query must contain 1 to 500 characters.")
    query = query.strip()
    if any(ord(char) < 32 and not char.isspace() for char in query):
        raise ValueError("query must not contain control characters.")
    if _QUERY_FIELD.search(query):
        return query
    try:
        terms = shlex.split(query)
    except ValueError as exc:
        raise ValueError("query contains an unmatched quotation mark.") from exc
    if not terms or any(not term for term in terms):
        raise ValueError("query must contain a search term.")
    # Plain terms mean all terms in any field; quoted phrases stay together.
    escaped = [term.replace("\\", "\\\\").replace('"', '\\"') for term in terms]
    return " AND ".join(f'all:"{term}"' for term in escaped)


def _text(element: ET.Element, tag: str) -> str:
    node = element.find(tag)
    return " ".join("".join(node.itertext()).split()) if node is not None else ""


def _paper_id(raw_id: str) -> str:
    parsed = urlsplit(raw_id)
    if (
        parsed.scheme not in {"http", "https"}
        or parsed.netloc not in {"arxiv.org", "export.arxiv.org"}
        or parsed.query
        or parsed.fragment
        or not parsed.path.startswith("/abs/")
    ):
        raise ValueError("entry has an invalid arXiv identifier URL")
    identifier = parsed.path.removeprefix("/abs/")
    if not _PAPER_ID.fullmatch(identifier):
        raise ValueError("entry has an invalid arXiv identifier")
    return identifier


def _parse_feed(content: bytes, limit: int) -> tuple[list[dict[str, Any]], list[str]]:
    if not isinstance(content, bytes):
        raise ArxivSearchError("arXiv API returned an invalid response body.")
    if re.search(br"<!\s*(?:DOCTYPE|ENTITY)\b", content, re.IGNORECASE):
        raise ArxivSearchError("arXiv API returned unsupported XML declarations.")
    try:
        root = ET.fromstring(content)
    except ET.ParseError as exc:
        raise ArxivSearchError("arXiv API returned malformed XML.") from exc
    if root.tag != f"{_ATOM}feed":
        raise ArxivSearchError("arXiv API did not return an Atom feed.")

    results: list[dict[str, Any]] = []
    warnings: list[str] = []
    seen: set[str] = set()
    for entry in root.findall(f"{_ATOM}entry"):
        raw_id = _text(entry, f"{_ATOM}id")
        title = _text(entry, f"{_ATOM}title")
        if re.match(r"https?://(?:export\.)?arxiv\.org/api/errors(?:#|$)", raw_id):
            detail = _text(entry, f"{_ATOM}summary") or "Unknown API error"
            raise ArxivSearchError(f"arXiv API error: {detail}")
        try:
            identifier = _paper_id(raw_id)
            if not title:
                raise ValueError("entry has no title")
        except ValueError as exc:
            warnings.append(f"Skipped an invalid arXiv entry: {exc}.")
            continue
        if identifier in seen:
            continue
        seen.add(identifier)
        categories = list(dict.fromkeys(
            category.attrib["term"]
            for category in entry.findall(f"{_ATOM}category")
            if category.attrib.get("term")
        ))
        pdf_url = None
        for link in entry.findall(f"{_ATOM}link"):
            if link.get("title") != "pdf" and link.get("type") != "application/pdf":
                continue
            try:
                link_parts = urlsplit(link.get("href", ""))
                if (link_parts.scheme not in {"http", "https"}
                        or link_parts.netloc not in {"arxiv.org", "export.arxiv.org"}
                        or link_parts.query or link_parts.fragment
                        or not link_parts.path.startswith("/pdf/")):
                    continue
                pdf_id = link_parts.path.removeprefix("/pdf/").removesuffix(".pdf")
                same_work = (re.sub(r"v[1-9]\d*$", "", pdf_id).lower()
                             == re.sub(r"v[1-9]\d*$", "", identifier).lower())
                same_version = not re.search(r"v[1-9]\d*$", identifier) or pdf_id.lower() == identifier.lower()
                if _PAPER_ID.fullmatch(pdf_id) and same_work and same_version:
                    pdf_url = f"https://arxiv.org/pdf/{pdf_id}"
                    break
            except ValueError:
                continue
        if pdf_url is None:
            warnings.append(f"No valid downloadable PDF link was provided for arXiv {identifier}.")
        results.append({
            "id": identifier,
            "title": title,
            "authors": [
                name for author in entry.findall(f"{_ATOM}author")
                if (name := _text(author, f"{_ATOM}name"))
            ],
            "abstract": _text(entry, f"{_ATOM}summary"),
            "published_at": _text(entry, f"{_ATOM}published") or None,
            "updated_at": _text(entry, f"{_ATOM}updated") or None,
            "categories": categories,
            "abstract_url": f"https://arxiv.org/abs/{identifier}",
            "pdf_url": pdf_url,
            "source_engine": "arxiv",
            "doi": _text(entry, f"{_ARXIV}doi") or None,
        })
    return results[:limit], warnings


class ArxivSearch:
    """Search metadata; never fetch paper PDFs as part of search.

    Explicit field queries (e.g. ``all:transformer AND cat:cs.CL``) are passed
    through. Plain words are joined with AND in the all field; double-quoted
    phrases are preserved. Only the fixed, documented API endpoint uses the API
    policy; generic page/PDF crawling elsewhere continues to honor robots.txt.
    """

    def __init__(self, fetcher: _Fetcher) -> None:
        self.fetcher = fetcher

    async def search(
        self, query: str, limit: int = 5, sort_by: str = "submittedDate", *, start: int = 0,
        max_limit: int = 20,
    ) -> dict[str, Any]:
        prepared_query = _prepare_query(query)
        if (isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= max_limit
                or not 20 <= max_limit <= 50):
            raise ValueError(f"limit must be an integer between 1 and {max_limit}.")
        if sort_by not in _SORTS:
            raise ValueError("sort_by must be relevance, lastUpdatedDate, or submittedDate.")
        if (isinstance(start, bool) or not isinstance(start, int)
                or start < 0 or start + limit > 30000):
            raise ValueError("start must be nonnegative and start + limit must not exceed 30000.")
        params = urlencode({
            'search_query': prepared_query,
            'start': start,
            'max_results': limit,
            'sortBy': sort_by,
            'sortOrder': 'descending',
        })
        url = f"{ARXIV_API_URL}?{params}"
        async with _API_GATE.turn():
            # Explicit API access: https://info.arxiv.org/help/api/basics.html
            # Callers can change query values but cannot choose an endpoint.
            response = await self.fetcher.fetch(url, respect_robots=False)
        results, warnings = _parse_feed(response.content, limit)
        return {
            "results": results,
            "warnings": warnings,
            "source_engine": "arxiv",
            "source_url": ARXIV_API_URL,
            "attribution": ARXIV_ATTRIBUTION,
            "pagination": {"start": start, "returned": len(results),
                           "next_start": start + limit
                           if len(results) == limit and start + limit < 30000 else None},
        }

    async def resolve(self, identifier: str) -> dict[str, Any]:
        """Resolve one exact arXiv ID through the documented id_list API parameter.

        Explicit version suffixes are preserved; a different version is never
        silently substituted. This downloads metadata only, not paper content.
        """
        value = identifier.strip()
        if value.lower().startswith("arxiv:"):
            value = value[6:]
        if value.startswith(("https://", "http://")):
            value = _paper_id(value)
        if not _PAPER_ID.fullmatch(value):
            raise ValueError("An arXiv identifier is required.")
        params = urlencode({"id_list": value, "max_results": 1})
        async with _API_GATE.turn():
            response = await self.fetcher.fetch(f"{ARXIV_API_URL}?{params}", respect_robots=False)
        results, warnings = _parse_feed(response.content, 1)
        exact_version = re.search(r"v[1-9]\d*$", value) is not None
        matched = [paper for paper in results if (
            paper["id"].lower() == value.lower() if exact_version else
            re.sub(r"v[1-9]\d*$", "", paper["id"]).lower() == value.lower()
        )]
        if results and not matched:
            warnings.append("The API returned a different arXiv identifier/version; it was excluded.")
        return {"results": matched, "warnings": warnings, "source_engine": "arxiv",
                "source_url": ARXIV_API_URL, "attribution": ARXIV_ATTRIBUTION}
