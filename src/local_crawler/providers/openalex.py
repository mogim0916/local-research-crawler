"""Bounded metadata search through the official OpenAlex Works API.

Official documentation checked 2026-11-30:
https://help.openalex.org/api/authentication/
https://help.openalex.org/api/filtering/
https://help.openalex.org/api/get-single-entities/
https://help.openalex.org/data/works/attributes/
https://help.openalex.org/data/works/pulled/
https://help.openalex.org/data/locations/

Basic first-page queries may be anonymous. A configured key is sent only as a
Bearer header; it is never added to URLs or used to retry anonymous on failure.
API calls bypass website robots rules only on the fixed official endpoint;
SafeFetcher still validates public addresses, redirects and resource bounds.
Topic searches inherit OpenAlex's default visibility, which omits pulled works.
"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, date, datetime
from itertools import islice
from typing import Any
from urllib.parse import quote, unquote, urlencode, urlsplit

from ..network import normalize_url

OPENALEX_WORKS_URL = "https://api.openalex.org/works"
_WORK_ID = re.compile(r"W[1-9][0-9]{0,19}", re.IGNORECASE)
_DOI = re.compile(r"10\.[0-9]{4,9}/\S+", re.IGNORECASE)
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
_SELECT = ",".join(
    (
        "id",
        "doi",
        "ids",
        "title",
        "type",
        "is_retracted",
        "authorships",
        "is_authors_truncated",
        "publication_date",
        "publication_year",
        "abstract_inverted_index",
        "primary_location",
        "best_oa_location",
        "locations",
        "open_access",
        "cited_by_count",
        "biblio",
    )
)
_MAX_PER_PAGE = 100
# OpenAlex rejects more than 100 OR-ed values in one filter ("Maximum number of values exceeded
# for ids.openalex. Decrease values to 100 or below", checked 2026-12-04).
MAX_FILTER_VALUES = 100
_SORTS = {"cited_by_count": "cited_by_count:desc", "year": "publication_year:desc"}
_REFERENCE_LIMIT = 2000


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
    if not isinstance(value, str) or len(value) > 1024:
        return None
    raw = value.strip()
    if raw.lower().startswith("doi:"):
        raw = raw[4:].strip()
    if raw.lower().startswith(("https://", "http://")):
        try:
            parts = urlsplit(raw)
            if (parts.hostname or "").lower() not in {"doi.org", "dx.doi.org"}:
                return None
            if (
                parts.username
                or parts.password
                or parts.port is not None
                or parts.query
                or parts.fragment
                or re.search(r"%(?![0-9A-Fa-f]{2})", parts.path)
            ):
                return None
            raw = unquote(parts.path.lstrip("/"))
        except ValueError:
            return None
    if (
        not _DOI.fullmatch(raw)
        or any(ord(char) < 32 or ord(char) == 127 for char in raw)
        or any(part in {".", ".."} for part in raw.replace("\\", "/").split("/"))
    ):
        return None
    # DOI case-insensitivity does not justify Unicode case folding of suffixes.
    return raw.translate(_ASCII_LOWER)


def _work_id(value: Any) -> str | None:
    if not isinstance(value, str) or len(value) > 200:
        return None
    raw = value.strip()
    if raw.lower().startswith("openalex:"):
        raw = raw[9:]
    if raw.lower().startswith(("http://", "https://")):
        try:
            parts = urlsplit(raw)
            if (parts.hostname or "").lower() != "openalex.org":
                return None
            if (
                parts.username
                or parts.password
                or parts.port is not None
                or parts.query
                or parts.fragment
                or re.search(r"%(?![0-9A-Fa-f]{2})", parts.path)
            ):
                return None
            raw = parts.path.strip("/")
        except ValueError:
            return None
    return raw.upper() if _WORK_ID.fullmatch(raw) else None


def _reconstruct_abstract(index: Any) -> tuple[str | None, bool]:
    """Reconstruct a bounded sparse index without allocating by untrusted offsets."""
    if not isinstance(index, dict) or not index:
        return None, False
    positions: dict[int, str] = {}
    incomplete = len(index) > 20000
    checks = 0
    for word, offsets in islice(index.items(), 20000):
        if (
            not isinstance(word, str)
            or not word
            or len(word) > 2048
            or not isinstance(offsets, list)
        ):
            incomplete = True
            continue
        for offset in offsets:
            checks += 1
            if checks > 40000:
                incomplete = True
                break
            if isinstance(offset, bool) or not isinstance(offset, int) or not 0 <= offset <= 20000:
                incomplete = True
                continue
            if offset in positions and positions[offset] != word:
                incomplete = True
                continue
            positions[offset] = word
        if checks > 40000:
            break
    if not positions:
        return None, incomplete
    ordered = sorted(positions)
    if ordered != list(range(ordered[-1] + 1)):
        incomplete = True
    parts = []
    length = 0
    for offset in ordered:
        word = positions[offset]
        remaining = 100000 - length - (1 if parts else 0)
        if remaining <= 0:
            incomplete = True
            break
        parts.append(word[:remaining])
        length += len(parts[-1]) + (1 if len(parts) > 1 else 0)
        if len(word) > remaining:
            incomplete = True
            break
    return " ".join(parts) or None, incomplete


def _publication(item: dict) -> tuple[str | None, int | None]:
    published = item.get("publication_date")
    try:
        parsed = date.fromisoformat(published) if isinstance(published, str) else None
    except ValueError:
        parsed = None
    raw_year = item.get("publication_year")
    year = (
        raw_year
        if isinstance(raw_year, int) and not isinstance(raw_year, bool) and 1 <= raw_year <= 9999
        else None
    )
    return parsed.isoformat() if parsed else None, year if year is not None else (
        parsed.year if parsed else None
    )


def _biomedical_id(value: Any, kind: str) -> str | None:
    """Normalize only recognized NCBI identifier URLs or bare identifiers."""
    if not isinstance(value, str) or len(value) > 500:
        return None
    raw = value.strip()
    if raw.lower().startswith(("http://", "https://")):
        try:
            parts = urlsplit(raw)
            if (
                parts.username
                or parts.password
                or parts.port is not None
                or parts.query
                or parts.fragment
                or re.search(r"%(?![0-9A-Fa-f]{2})", parts.path)
            ):
                return None
            host, path = (parts.hostname or "").lower(), unquote(parts.path).strip("/")
            if kind == "pmid" and host == "pubmed.ncbi.nlm.nih.gov":
                raw = path
            elif (
                kind == "pmid"
                and host in {"www.ncbi.nlm.nih.gov", "ncbi.nlm.nih.gov"}
                and path.startswith("pubmed/")
            ):
                raw = path[7:]
            elif (
                kind == "pmcid" and host == "pmc.ncbi.nlm.nih.gov" and path.startswith("articles/")
            ):
                raw = path[9:]
            elif (
                kind == "pmcid"
                and host in {"www.ncbi.nlm.nih.gov", "ncbi.nlm.nih.gov"}
                and path.startswith("pmc/articles/")
            ):
                raw = path[13:]
            else:
                return None
        except ValueError:
            return None
    pattern = r"[1-9][0-9]{0,11}" if kind == "pmid" else r"PMC[1-9][0-9]{0,11}"
    return raw.upper() if re.fullmatch(pattern, raw, re.IGNORECASE) else None


def _fulltexts(item: dict) -> list[dict]:
    result: list[dict] = []
    seen: set[str] = set()
    locations = [item.get("best_oa_location"), item.get("primary_location")]
    raw_locations = item.get("locations")
    if isinstance(raw_locations, list):
        locations.extend(raw_locations[:100])
    for location in locations:
        if not isinstance(location, dict):
            continue
        is_open = location.get("is_oa") is True
        license_name = _text(location.get("license"), 200)
        # Where the copy lives and which version it is help read_paper order candidates
        # (repository copies and published versions first); they are descriptive only.
        source = location.get("source")
        host_type = (_text(source.get("type"), 40) or "").lower() if isinstance(source, dict) else ""
        version = _text(location.get("version"), 40)
        candidates = [(_safe_url(location.get("pdf_url")), "pdf")]
        # A generic landing page alone is not evidence of a readable full text.
        if is_open:
            candidates.append((_safe_url(location.get("landing_page_url")), "landing-page"))
        for url, file_format in candidates:
            if not url or url in seen:
                continue
            seen.add(url)
            link = {
                "url": url,
                "format": file_format,
                "source": "openalex",
                "access": "open" if is_open else "unknown",
            }
            if license_name:
                link["license"] = license_name
            if host_type:
                link["host_type"] = host_type
            if version:
                link["version"] = version
            result.append(link)
    oa = item.get("open_access")
    if isinstance(oa, dict) and oa.get("is_oa") is True:
        url = _safe_url(oa.get("oa_url"))
        if url and url not in seen:
            result.append(
                {
                    "url": url,
                    "format": "pdf"
                    if urlsplit(url).path.lower().endswith(".pdf")
                    else "landing-page",
                    "source": "openalex",
                    "access": "open",
                }
            )
    return result[:100]


def _record(item: Any, api_url: str, retrieved_at: str) -> dict | None:
    if not isinstance(item, dict):
        return None
    work = _work_id(item.get("id"))
    if not work:
        return None
    canonical = f"https://openalex.org/{work}"
    doi = _doi(item.get("doi"))
    identifiers = {"openalex": work}
    if doi:
        identifiers["doi"] = doi
    ids = item.get("ids")
    if isinstance(ids, dict):
        for key in ("pmid", "pmcid"):
            value = _biomedical_id(ids.get(key), key)
            if value:
                identifiers[key] = value
    authors = []
    authorships = item.get("authorships")
    if isinstance(authorships, list):
        for authorship in authorships[:500]:
            author = authorship.get("author") if isinstance(authorship, dict) else None
            name = _text(author.get("display_name"), 300) if isinstance(author, dict) else None
            if name:
                authors.append(name)
    published, year = _publication(item)
    abstract, abstract_incomplete = _reconstruct_abstract(item.get("abstract_inverted_index"))
    primary = item.get("primary_location")
    landing = _safe_url(primary.get("landing_page_url")) if isinstance(primary, dict) else None
    source = primary.get("source") if isinstance(primary, dict) else None
    venue = _text(source.get("display_name"), 300) if isinstance(source, dict) else None
    cited_by = item.get("cited_by_count")
    oa = item.get("open_access")
    is_open = (
        oa.get("is_oa") if isinstance(oa, dict) and isinstance(oa.get("is_oa"), bool) else None
    )
    record = {
        "id": f"openalex:{work}",
        "title": _text(item.get("title") or item.get("display_name"), 4000) or canonical,
        "work_type": _text(item.get("type"), 100),
        "authors": authors,
        "authors_truncated": item.get("is_authors_truncated") is True
        or (isinstance(authorships, list) and len(authorships) > 500),
        "abstract": abstract,
        "abstract_incomplete": abstract_incomplete,
        "published_at": published,
        "year": year,
        "doi": doi,
        "identifiers": identifiers,
        "landing_url": landing or (f"https://doi.org/{quote(doi, safe='/')}" if doi else canonical),
        "fulltext_urls": _fulltexts(item),
        "open_access": is_open,
        "source_engine": "openalex",
        "provenance": [
            {
                "source_engine": "openalex",
                "record_id": canonical,
                "api_url": api_url,
                "retrieved_at": retrieved_at,
                "work_type_field": "type",
                "access_basis": "OpenAlex location.is_oa/open_access.is_oa metadata; not independently verified",
                "license_basis": "Per-location license metadata; access does not imply a reuse license",
            }
        ],
    }
    if venue:
        record["venue"] = venue
    biblio = item.get("biblio")
    if isinstance(biblio, dict):
        first, last = _text(biblio.get("first_page"), 20), _text(biblio.get("last_page"), 20)
        if first:
            record["page_range"] = f"{first}-{last}" if last and last != first else first
    if isinstance(cited_by, int) and not isinstance(cited_by, bool) and 0 <= cited_by < 10**9:
        record["cited_by"] = cited_by
    # OpenAlex groups a preprint and its published version into one work and lists the
    # DOI of each copy in its locations; keep them as explicit aliases of this work.
    aliases = []
    locations = item.get("locations")
    if doi and isinstance(locations, list):
        for location in locations[:100]:
            alias = _doi(location.get("doi")) if isinstance(location, dict) else None
            if alias and alias != doi and alias not in aliases:
                aliases.append(alias)
    if aliases:
        record["identifier_aliases"] = {"doi": [doi, *aliases[:5]]}
    is_retracted = item.get("is_retracted")
    if isinstance(is_retracted, bool):
        record["publication_status_claims"] = [{
            "provider": "openalex", "record_id": canonical, "metadata_endpoint": api_url,
            "retrieved_at": retrieved_at, "field": "is_retracted", "value": is_retracted,
            "is_retracted": is_retracted,
        }]
    return record


class OpenAlexProvider:
    def __init__(self, fetcher: Any, api_key: str = "") -> None:
        if (
            not isinstance(api_key, str)
            or len(api_key) > 1024
            or any(ord(c) < 33 or ord(c) > 126 for c in api_key)
        ):
            raise ValueError("OpenAlex API key must be an ASCII token without whitespace.")
        self.fetcher = fetcher
        self._api_key = api_key

    @property
    def auth_mode(self) -> str:
        return "api_key" if self._api_key else "anonymous"

    def _envelope(self, results=None, warnings=None, status="ok", info_warnings=None) -> dict:
        envelope = {
            "results": results or [],
            "warnings": warnings or [],
            "source_engine": "openalex",
            "status": status,
            "auth_mode": self.auth_mode,
        }
        if info_warnings:
            # Informational: the results are complete, so callers must not treat the source as partial.
            envelope["warnings"] = [*envelope["warnings"], *info_warnings]
            envelope["info_warnings"] = list(info_warnings)
        return envelope

    async def _fetch(self, api_url: str, *, singleton: bool = False) -> tuple[Any, dict | None]:
        try:
            response = await self.fetcher.fetch_api(
                api_url,
                authorization=f"Bearer {self._api_key}" if self._api_key else None,
            )
            # An injected/test fetcher may not enforce the production byte ceiling.
            if len(response.content) > 10 * 1024 * 1024:
                return None, self._envelope(
                    warnings=["OpenAlex response exceeds the metadata size limit."], status="error"
                )
            return json.loads(response.content), None
        except Exception as exc:
            # Do not render exception strings/URLs: upstream/client errors can
            # contain credentials. Never retry anonymously with a rejected key.
            code = getattr(exc, "status_code", None)
            if code == 404 and singleton:
                return None, self._envelope(warnings=["No matching OpenAlex work was found."])
            suffix = f" (HTTP {code})" if isinstance(code, int) and 100 <= code <= 599 else ""
            return None, self._envelope(
                warnings=[f"OpenAlex request failed{suffix}."], status="error"
            )

    async def search(
        self,
        query: str,
        limit: int = 10,
        year_from: int | None = None,
        year_to: int | None = None,
        open_access_only: bool = False,
        classics: int = 0,
    ) -> dict:
        """Relevance search plus, when ``classics`` > 0, the most-cited title/abstract matches.

        The second request filters on the query in title and abstract and sorts by citation count
        (https://help.openalex.org/api/filtering/); its records are marked ``rank_group: classics``.
        A failed extra request is reported as a warning, not as a failure of the search.
        """
        if (
            not isinstance(query, str)
            or not 1 <= len(query.strip()) <= 500
            or any(ord(c) < 32 for c in query)
        ):
            raise ValueError("query must contain 1 to 500 characters without control characters.")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= _MAX_PER_PAGE:
            raise ValueError(f"limit must be an integer from 1 to {_MAX_PER_PAGE}.")
        if isinstance(classics, bool) or not isinstance(classics, int) or not 0 <= classics <= 25:
            raise ValueError("classics must be an integer from 0 to 25.")
        for year in (year_from, year_to):
            if year is not None and (
                isinstance(year, bool) or not isinstance(year, int) or not 1 <= year <= 9999
            ):
                raise ValueError("year bounds must be integers from 1 to 9999.")
        if year_from is not None and year_to is not None and year_from > year_to:
            raise ValueError("year_from must not exceed year_to.")
        if not isinstance(open_access_only, bool):
            raise ValueError("open_access_only must be a boolean.")
        params = {"search": query.strip(), "per_page": str(limit), "select": _SELECT}
        filters = []
        if year_from is not None:
            filters.append(f"from_publication_date:{year_from:04d}-01-01")
        if year_to is not None:
            filters.append(f"to_publication_date:{year_to:04d}-12-31")
        if open_access_only:
            filters.append("is_oa:true")
        if filters:
            params["filter"] = ",".join(filters)
        api_url = f"{OPENALEX_WORKS_URL}?{urlencode(params)}"
        classic_url = None
        if classics:
            # Commas and pipes separate filters and alternatives in OpenAlex syntax.
            text = " ".join(re.sub(r"[,|]", " ", query).split())
            classic_params = {
                "filter": ",".join([f"title_and_abstract.search:{text}", *filters]),
                "sort": "cited_by_count:desc", "per_page": str(classics), "select": _SELECT,
            }
            classic_url = f"{OPENALEX_WORKS_URL}?{urlencode(classic_params)}"
        fetched = await asyncio.gather(
            self._fetch(api_url), self._fetch(classic_url) if classic_url else self._none()
        )
        (payload, error), (classic_payload, classic_error) = fetched
        retrieved_at = datetime.now(UTC).isoformat()
        skipped = 0
        seen: set[str] = set()

        def collect(body, url, count, group):
            nonlocal skipped
            found = []
            for item in body["results"][:count]:
                record = _record(item, url, retrieved_at)
                if record is None:
                    skipped += 1
                    continue
                if record["id"] in seen:
                    continue
                year = record["year"]
                if (
                    (year_from is not None and (year is None or year < year_from))
                    or (year_to is not None and (year is None or year > year_to))
                    or (open_access_only and record["open_access"] is not True)
                ):
                    skipped += 1
                    continue
                seen.add(record["id"])
                if group:
                    record["rank_group"] = group
                found.append(record)
            return found

        def usable(body):
            return isinstance(body, dict) and isinstance(body.get("results"), list)

        warnings = []
        results = []
        if error is not None:
            warnings.extend(error["warnings"])
        elif not usable(payload):
            warnings.append("OpenAlex returned an invalid result structure.")
        else:
            results = collect(payload, api_url, limit, "")
        extra = []
        if classic_url:
            if classic_error is not None:
                warnings.extend(w.replace("OpenAlex request", "OpenAlex most-cited request")
                                for w in classic_error["warnings"])
            elif not usable(classic_payload):
                warnings.append("OpenAlex most-cited request returned an invalid result structure.")
            else:
                extra = collect(classic_payload, classic_url, classics, "classics")
        if skipped:
            warnings.append(f"OpenAlex omitted {skipped} malformed or filter-mismatched records.")
        if not results and not extra:
            main_failed = error is not None or not usable(payload)
            return self._envelope(warnings=warnings, status="error" if main_failed else "ok")
        info = []
        if any(record["abstract_incomplete"] for record in results + extra):
            info.append("Some OpenAlex abstracts were incomplete or exceeded reconstruction limits.")
        return self._envelope(results + extra, warnings, info_warnings=info)

    @staticmethod
    async def _none() -> tuple[None, None]:
        return None, None

    # ---------------------------------------------------------- citation graph (v0.4 W3-4/W3-5)

    @staticmethod
    def _work_ids(ids: Any) -> list[str]:
        if isinstance(ids, (str, bytes)) or not isinstance(ids, (list, tuple)):
            raise ValueError("ids must be a list of OpenAlex W identifiers.")
        works = []
        for value in ids:
            work = _work_id(value)
            if not work:
                raise ValueError("ids must be OpenAlex W identifiers.")
            if work not in works:
                works.append(work)
        if not 1 <= len(works) <= MAX_FILTER_VALUES:
            raise ValueError(f"ids must hold 1 to {MAX_FILTER_VALUES} OpenAlex works.")
        return works

    @staticmethod
    def _year_filters(year_from: int | None, year_to: int | None) -> list[str]:
        filters = []
        for year in (year_from, year_to):
            if year is not None and (isinstance(year, bool) or not isinstance(year, int)
                                     or not 1 <= year <= 9999):
                raise ValueError("year bounds must be integers from 1 to 9999.")
        if year_from is not None:
            filters.append(f"from_publication_date:{year_from:04d}-01-01")
        if year_to is not None:
            filters.append(f"to_publication_date:{year_to:04d}-12-31")
        return filters

    async def _list(self, filters: list[str], *, per_page: int, sort: str | None,
                    select: str = _SELECT) -> tuple[list[dict], int | None, dict | None]:
        params = {"filter": ",".join(filters), "per_page": str(per_page), "select": select}
        if sort:
            params["sort"] = sort
        api_url = f"{OPENALEX_WORKS_URL}?{urlencode(params)}"
        payload, error = await self._fetch(api_url)
        if error is not None:
            return [], None, error
        if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
            return [], None, self._envelope(warnings=["OpenAlex returned an invalid result structure."],
                                            status="error")
        meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
        count = meta.get("count") if type(meta.get("count")) is int and meta["count"] >= 0 else None
        retrieved_at = datetime.now(UTC).isoformat()
        if select != _SELECT:
            return [item for item in payload["results"] if isinstance(item, dict)], count, None
        records = [r for r in (_record(item, api_url, retrieved_at) for item in payload["results"]) if r]
        return records, count, None

    async def works_by_ids(self, ids: list[str], *, sort: str | None = None, limit: int | None = None,
                           year_from: int | None = None, year_to: int | None = None) -> dict:
        """Metadata of up to 100 works in one request (``ids.openalex`` OR filter).

        ``sort`` is ``cited_by_count`` or ``year``; ``total_available`` counts the matching works.
        """
        works = self._work_ids(ids)
        if sort is not None and sort not in _SORTS:
            raise ValueError("sort must be cited_by_count or year.")
        per_page = len(works) if limit is None else limit
        if isinstance(per_page, bool) or not isinstance(per_page, int) or not 1 <= per_page <= _MAX_PER_PAGE:
            raise ValueError(f"limit must be an integer from 1 to {_MAX_PER_PAGE}.")
        filters = ["ids.openalex:" + "|".join(works), *self._year_filters(year_from, year_to)]
        records, count, error = await self._list(filters, per_page=per_page,
                                                 sort=_SORTS.get(sort or "", None))
        if error is not None:
            return error
        envelope = self._envelope(records)
        envelope["total_available"] = count
        return envelope

    async def works_by_dois(self, dois: list[str]) -> dict:
        """Metadata of up to 100 DOIs in one request (``doi`` OR filter); DOIs with | or , are skipped."""
        if isinstance(dois, (str, bytes)) or not isinstance(dois, (list, tuple)):
            raise ValueError("dois must be a list.")
        usable = list(dict.fromkeys(d for d in (_doi(value) for value in dois) if d and not set(d) & {"|", ","}))
        if not 1 <= len(usable) <= MAX_FILTER_VALUES:
            raise ValueError(f"dois must hold 1 to {MAX_FILTER_VALUES} usable DOIs.")
        records, count, error = await self._list(["doi:" + "|".join(usable)], per_page=len(usable), sort=None)
        if error is not None:
            return error
        envelope = self._envelope(records)
        envelope["total_available"] = count
        return envelope

    async def references_of(self, ids: list[str]) -> dict:
        """The ``referenced_works`` lists of up to 100 works: ``{"references": {W: [W, ...]}}``."""
        works = self._work_ids(ids)
        items, _, error = await self._list(["ids.openalex:" + "|".join(works)], per_page=len(works),
                                           sort=None, select="id,referenced_works")
        if error is not None:
            return {**error, "references": {}}
        references: dict[str, list[str]] = {}
        for item in items:
            work = _work_id(item.get("id"))
            listed = item.get("referenced_works")
            if work in works and isinstance(listed, list):
                references[work] = list(dict.fromkeys(
                    ref for ref in (_work_id(value) for value in listed[:_REFERENCE_LIMIT]) if ref))
        envelope = self._envelope()
        envelope["references"] = references
        return envelope

    async def citing_works(self, work: str, *, limit: int = 20, sort: str = "cited_by_count",
                           year_from: int | None = None, year_to: int | None = None) -> dict:
        """Works whose reference lists include ``work`` (``cites:`` filter), with the total count."""
        target = _work_id(work)
        if not target:
            raise ValueError("work must be an OpenAlex W identifier.")
        if sort not in _SORTS:
            raise ValueError("sort must be cited_by_count or year.")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= _MAX_PER_PAGE:
            raise ValueError(f"limit must be an integer from 1 to {_MAX_PER_PAGE}.")
        filters = [f"cites:{target}", *self._year_filters(year_from, year_to)]
        records, count, error = await self._list(filters, per_page=limit, sort=_SORTS[sort])
        if error is not None:
            return error
        envelope = self._envelope(records)
        envelope["total_available"] = count
        return envelope

    async def work_with_references(self, target: str) -> dict:
        """One work by ``W…``, ``doi:…``, ``pmid:…`` or ``pmcid:…`` with its reference list."""
        if not isinstance(target, str) or not re.fullmatch(
                r"(?:W[1-9][0-9]{0,19}|doi:10\.[0-9]{4,9}/\S{1,1000}|pmid:[1-9][0-9]{0,11}|pmcid:PMC[1-9][0-9]{0,11})",
                target):
            raise ValueError("target must be an OpenAlex W id or doi:, pmid: or pmcid: identifier.")
        select = _SELECT + ",referenced_works,referenced_works_count"
        api_url = f"{OPENALEX_WORKS_URL}/{quote(target, safe='')}?{urlencode({'select': select})}"
        payload, error = await self._fetch(api_url, singleton=True)
        if error is not None:
            return error
        record = _record(payload, api_url, datetime.now(UTC).isoformat())
        if record is None:
            return self._envelope(warnings=["OpenAlex returned an invalid work structure."], status="error")
        listed = payload.get("referenced_works")
        record["referenced_works"] = list(dict.fromkeys(
            ref for ref in (_work_id(value) for value in (listed if isinstance(listed, list) else [])
                            [:_REFERENCE_LIMIT]) if ref))
        count = payload.get("referenced_works_count")
        record["referenced_works_count"] = (count if type(count) is int and count >= 0
                                            else len(record["referenced_works"]))
        return self._envelope([record])

    async def resolve(self, identifier: str) -> dict:
        work, doi = _work_id(identifier), _doi(identifier)
        if not work and not doi:
            raise ValueError("OpenAlex resolves a DOI or an OpenAlex W identifier.")
        target = work or f"doi:{doi}"
        api_url = f"{OPENALEX_WORKS_URL}/{quote(target, safe='')}?{urlencode({'select': _SELECT})}"
        payload, error = await self._fetch(api_url, singleton=True)
        if error is not None:
            return error
        record = _record(payload, api_url, datetime.now(UTC).isoformat())
        if record is None:
            return self._envelope(
                warnings=["OpenAlex returned an invalid work structure."], status="error"
            )
        if work and record["identifiers"]["openalex"] != work:
            return self._envelope(
                warnings=[
                    "OpenAlex returned a different work ID; the requested identifier may have been merged."
                ],
                status="error",
            )
        if doi:
            # Exact DOI lookup can resolve a preprint to a merged journal work.
            # Keep the primary DOI and record aliases with lookup provenance.
            aliases = [doi]
            if record["doi"]:
                aliases.append(record["doi"])
            locations = payload.get("locations")
            if isinstance(locations, list):
                for location in locations[:100]:
                    alias = _doi(location.get("doi")) if isinstance(location, dict) else None
                    if alias:
                        aliases.append(alias)
            record["identifier_aliases"] = {"doi": list(dict.fromkeys(aliases))}
        record["provenance"][0]["resolved_identifier"] = f"doi:{doi}" if doi else f"openalex:{work}"
        info = (
            ["OpenAlex abstract was incomplete or exceeded reconstruction limits."]
            if record["abstract_incomplete"]
            else []
        )
        return self._envelope([record], info_warnings=info)
