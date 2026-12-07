"""Bounded, keyless HAL metadata search; no document download exception.

HAL explicitly offers open REST metadata APIs (CC0):
https://about.hal.science/principles/
https://api.archives-ouvertes.fr/docs/search

Only the fixed /search/ API uses respect_robots=False. Main-file URLs remain
unverified candidates and MUST use the ordinary robots-respecting fetch path.
fileMain_s does not prove access or a reuse licence; openAccess_bool describes
external OA links and must not be used to certify the HAL file itself.
The one-second serial gate is our client policy, not a published HAL quota.
"""

from __future__ import annotations

import calendar
import json
import re
from datetime import datetime, timezone
from urllib.parse import urlencode, urlsplit

from .providers.pubmed import _plain, _RequestGate

HAL_SEARCH = "https://api.archives-ouvertes.fr/search/"
_HAL_GATE = _RequestGate(1.0)
_MAX_METADATA_BYTES = 5 * 1024 * 1024
_FIELDS = (
    "docid,halId_s,title_s,abstract_s,uri_s,fileMain_s,doiId_s,domain_s,"
    "docType_s,language_s,authFullName_s,publisher_s,journalPublisher_s,"
    "journalTitle_s,publicationDateY_i,publicationDate_s,producedDateY_i,"
    "producedDate_s,openAccess_bool,licence_s,submitType_s"
)


def normalize_hal_identifier(value: str) -> str:
    """Accept a HAL deposit ID or an exact HTTPS deposit URL, retaining version."""
    if not isinstance(value, str) or len(value) > 2048:
        raise ValueError("Invalid HAL identifier.")
    value = value.removeprefix("hal:")
    if value.startswith("https://"):
        if not _hal_url(value):
            raise ValueError("Invalid HAL deposit URL.")
        value = urlsplit(value).path.strip("/")
    if not re.fullmatch(r"[a-z][a-z0-9-]*-[0-9]{5,12}(?:v[1-9][0-9]{0,5})?", value):
        raise ValueError("Invalid HAL deposit identifier.")
    return value


class HALProviderError(RuntimeError):
    def __init__(self, code: str, *, status_code: int | None = None):
        self.provider = "hal"
        self.code = code
        self.status_code = status_code
        self.retryable = code in {"rate_limited", "upstream_unavailable", "network_error"}
        super().__init__(f"hal: {code}" + (f" (HTTP {status_code})" if status_code else ""))

    def as_dict(self) -> dict:
        return {"provider": self.provider, "code": self.code,
                "status_code": self.status_code, "retryable": self.retryable}


def _strings(value) -> list[str]:
    values = value if isinstance(value, list) else [value]
    return list(dict.fromkeys(text for item in values if (text := _plain(item))))


def _first(value) -> str:
    return next(iter(_strings(value)), "")


def _hal_url(value) -> str | None:
    if not isinstance(value, str) or len(value) > 4096 or any(ord(c) < 33 for c in value):
        return None
    try:
        parts = urlsplit(value)
        host = parts.hostname or ""
        valid_host = (host == "hal.science" or host.endswith(".hal.science")
                      or host == "hal.archives-ouvertes.fr"
                      or host.endswith(".archives-ouvertes.fr"))
        if (parts.scheme != "https" or not valid_host or parts.port not in {None, 443}
                or parts.username is not None or parts.password is not None
                or parts.query or parts.fragment or "\\" in value):
            return None
    except ValueError:
        return None
    return value


def _year(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and 1500 <= value <= 2100:
        return value
    return None


def _date(value) -> str | None:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}(?:-\d{2})?(?:-\d{2})?", value):
        return None
    parts = [int(part) for part in value.split("-")]
    if not _year(parts[0]) or (len(parts) > 1 and not 1 <= parts[1] <= 12):
        return None
    if len(parts) == 3 and not 1 <= parts[2] <= calendar.monthrange(*parts[:2])[1]:
        return None
    return value


def _normalize(item: dict) -> dict | None:
    docid = item.get("docid")
    if isinstance(docid, bool) or not re.fullmatch(r"[1-9][0-9]*", str(docid)):
        return None
    hal_id = _first(item.get("halId_s"))
    title = _first(item.get("title_s"))
    if not title or not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]*-[0-9]+(?:v[1-9][0-9]*)?", hal_id):
        return None
    landing = _hal_url(item.get("uri_s"))
    main_file = _hal_url(item.get("fileMain_s"))
    # Reject a mismatched HAL identifier or URL path instead of manufacturing a
    # document URL. Real fileMain_s values use /<HAL id>/document or /file/....
    if main_file:
        path = urlsplit(main_file).path
        match = re.fullmatch(r"/([^/]+)/(?:document|file/[^?#]+)", path)
        base_id = re.sub(r"v[1-9][0-9]*$", "", hal_id)
        if not match or re.sub(r"v[1-9][0-9]*$", "", match[1]) != base_id:
            main_file = None
    fulltext_urls = []
    licence = _first(item.get("licence_s"))
    if main_file and item.get("submitType_s") == "file":
        location = {"url": main_file, "format": "pdf" if urlsplit(main_file).path.lower().endswith(".pdf") else "unknown",
                    "source": "hal", "access": "unknown", "requires_robots": True}
        if licence:
            location["license"] = licence
        fulltext_urls.append(location)
    publication_date = _date(item.get("publicationDate_s"))
    produced_date = _date(item.get("producedDate_s"))
    published_at = publication_date or produced_date
    year = (_year(item.get("publicationDateY_i")) or _year(item.get("producedDateY_i"))
            or (int(published_at[:4]) if published_at else None))
    publishers = _strings(item.get("publisher_s"))
    doi = _first(item.get("doiId_s"))
    if not re.fullmatch(r"10\.[0-9]{4,9}/[^\s<>\"]+", doi, re.IGNORECASE):
        doi = None
    return {
        "id": f"hal:{docid}", "title": title, "authors": _strings(item.get("authFullName_s")),
        "abstract": "\n\n".join(_strings(item.get("abstract_s"))),
        "published_at": published_at, "year": year, "doi": doi,
        "identifiers": {"hal": hal_id, "hal_docid": str(docid), **({"doi": doi} if doi else {})},
        "landing_url": landing, "fulltext_urls": fulltext_urls,
        "open_access": None, "publisher": "; ".join(publishers) or None,
        "publishers": publishers, "journal_publisher": _first(item.get("journalPublisher_s")) or None,
        "journal": _first(item.get("journalTitle_s")) or None,
        "language": _strings(item.get("language_s")), "domains": _strings(item.get("domain_s")),
        "document_type": _first(item.get("docType_s")) or None, "source_engine": "hal",
        "provenance": {
            "provider": "hal", "endpoint": HAL_SEARCH, "metadata_license": "CC0",
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "date_field": "publicationDate_s" if publication_date else "producedDate_s" if produced_date else None,
            # HAL's publicationDate is system-calculated for searching. It may
            # fall back to production, a conference date, or a deposit date.
            "date_semantics": "hal_calculated_search_date" if publication_date else "hal_produced_date" if produced_date else None,
            "publication_date_verified": False,
            "openAccess_bool": item.get("openAccess_bool") if isinstance(item.get("openAccess_bool"), bool) else None,
            "fulltext_access_verified": False, "file_license": licence or None,
        },
    }


class HALProvider:
    """Metadata pages with opaque cursor continuation; never downloads bodies."""

    def __init__(self, fetcher):
        self.fetcher = fetcher

    async def search(self, query, limit=100, year_from=None, year_to=None, *, cursor_mark="*", files_only=True, _relevant=False, _filters=()):
        if (not isinstance(query, str) or not 1 <= len(query.strip()) <= 1000
                or any(ord(char) < 32 for char in query)):
            raise ValueError("query must contain 1 to 1000 printable characters.")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer between 1 and 100.")
        if not isinstance(files_only, bool):
            raise ValueError("files_only must be boolean.")
        for year in (year_from, year_to):
            if year is not None and _year(year) is None:
                raise ValueError("year filters must be integers between 1500 and 2100.")
        if year_from is not None and year_to is not None and year_from > year_to:
            raise ValueError("year_from must not exceed year_to.")
        if (not isinstance(cursor_mark, str) or not 1 <= len(cursor_mark) <= 4096
                or any(ord(char) < 33 or ord(char) > 126 for char in cursor_mark)):
            raise ValueError("cursor_mark must be a nonempty printable ASCII cursor.")
        params = [("q", query.strip()), ("rows", str(limit)), ("fl", _FIELDS), ("wt", "json"),
                  ("sort", "docid asc"), ("cursorMark", cursor_mark)]
        if _relevant:
            params = [(key, value) for key, value in params if key not in {"sort", "cursorMark", "fl"}]
            params.extend([("sort", "score desc"), ("start", "0"), ("fl", _FIELDS + ",version_i")])
        params.extend(("fq", value) for value in _filters)
        if files_only:
            params.extend([("fq", "submitType_s:file"), ("fq", "fileMain_s:[* TO *]")])
        if year_from is not None or year_to is not None:
            params.append(("fq", f"publicationDateY_i:[{year_from or '*'} TO {year_to or '*'}]"))
        try:
            async with _HAL_GATE.turn():
                response = await self.fetcher.fetch(HAL_SEARCH + "?" + urlencode(params),
                                                    respect_robots=False, scope_prefix=HAL_SEARCH)
        except Exception as error:
            status = getattr(error, "status_code", None)
            code = ("rate_limited" if status == 429 else "upstream_unavailable" if status and status >= 500
                    else "upstream_error" if status else "network_error")
            raise HALProviderError(code, status_code=status) from None
        if response.status_code != 200:
            code = "rate_limited" if response.status_code == 429 else "upstream_unavailable" if response.status_code >= 500 else "upstream_error"
            raise HALProviderError(code, status_code=response.status_code)
        if len(response.content) > _MAX_METADATA_BYTES:
            raise HALProviderError("response_too_large")
        try:
            payload = json.loads(response.content)
            page = payload["response"]
            docs = page["docs"]
            if not isinstance(docs, list) or len(docs) > limit or not all(isinstance(item, dict) for item in docs):
                raise ValueError
            results = [record for item in docs if (record := _normalize(item))]
            if _relevant:
                versions = {str(item.get("docid")): item.get("version_i") for item in docs}
                for record in results:
                    version = versions.get(record["identifiers"]["hal_docid"])
                    if isinstance(version, int) and not isinstance(version, bool) and 1 <= version <= 999999:
                        record["hal_version"] = version
            if files_only:
                results = [record for record in results if record["fulltext_urls"]]
            cursor = payload.get("nextCursorMark")
            if cursor is not None and (not isinstance(cursor, str) or not 1 <= len(cursor) <= 4096
                                       or any(ord(c) < 33 or ord(c) > 126 for c in cursor)):
                raise ValueError
        except (ValueError, TypeError, KeyError, AttributeError):
            raise HALProviderError("invalid_response") from None
        warnings = ["HAL file URLs are candidates; access and file reuse terms remain unverified. Fetch bodies with robots enabled."]
        if len(results) < len(docs):
            warnings.append("Some records lacked valid identity or an eligible primary HAL file URL and were omitted.")
        count = page.get("numFound")
        return {"results": results, "warnings": warnings, "source_engine": "hal",
                "total": count if isinstance(count, int) and not isinstance(count, bool) and count >= 0 else None,
                "cursor_mark": cursor_mark, "next_cursor_mark": cursor,
                "has_more": bool(docs and cursor and cursor != cursor_mark)}

    async def search_relevant(self, query, limit=10, year_from=None, year_to=None, open_access_only=False):
        result = await HALProvider.search(self, query, limit, year_from, year_to,
                                          files_only=False, _relevant=True)
        return self._scholarly_result(result)

    @staticmethod
    def _scholarly_result(result):
        valid = []
        for record in result["results"]:
            identifier = record["identifiers"]["hal"]
            try:
                landing_id = normalize_hal_identifier(record.get("landing_url"))
                landing_base = re.sub(r"v[1-9][0-9]*$", "", landing_id)
                identifier_base = re.sub(r"v[1-9][0-9]*$", "", identifier)
                if landing_base != identifier_base:
                    continue
                version_match = re.search(r"v([1-9][0-9]*)$", landing_id)
                declared_version = re.search(r"v([1-9][0-9]*)$", identifier)
                version = int(version_match[1]) if version_match else None
                if ((version and record.get("hal_version") and version != record["hal_version"])
                        or (version and declared_version and version != int(declared_version[1]))):
                    continue
                if landing_base == identifier:
                    identifier = landing_id
            except ValueError:
                pass
            if not re.search(r"v[1-9][0-9]*$", identifier) and record.get("hal_version"):
                identifier += "v" + str(record["hal_version"])
            record["identifiers"]["hal"] = identifier
            record["id"] = "hal:" + identifier
            record["venue"] = record.get("journal")
            for location in record["fulltext_urls"]:
                location["host_type"] = "repository"
                # /document is HAL's primary file endpoint, not a landing page.
                location["format"] = "pdf" if location["url"].endswith("/document") else location["format"]
            # Bind a latest-version file link to this explicit deposit version.
            # HAL's versioned deposit paths are documented in its principles.
            if re.search(r"v[1-9][0-9]*$", identifier):
                bound = []
                for location in record["fulltext_urls"]:
                    parts = urlsplit(location["url"])
                    file_id = parts.path.split("/")[1]
                    if file_id == identifier:
                        bound.append(location)
                    elif file_id == re.sub(r"v[1-9][0-9]*$", "", identifier):
                        location["provider_url"] = location["url"]
                        location["url"] = parts._replace(path=parts.path.replace("/" + file_id + "/", "/" + identifier + "/", 1)).geturl()
                        location["version_basis"] = "HAL versioned deposit path; file identity still requires fetch verification"
                        bound.append(location)
                record["fulltext_urls"] = bound
            valid.append(record)
        if len(valid) != len(result["results"]):
            result["warnings"].append("HAL records with conflicting deposit or version identities were omitted.")
        result["results"] = valid
        warnings = result.get("warnings", [])
        result["info_warnings"] = warnings[:1]
        result["status"] = "partial" if len(warnings) > 1 else "ok"
        return result

    async def resolve(self, identifier):
        requested = normalize_hal_identifier(identifier)
        match = re.fullmatch(r"(.+?)(?:v([1-9][0-9]*))?", requested)
        base, version = match.groups()
        result = await HALProvider.search(self, f'halId_s:"{base}"', limit=10,
                                          files_only=False, _relevant=True,
                                          _filters=(f"version_i:{version}",) if version else ())
        result = self._scholarly_result(result)
        result["results"] = [r for r in result["results"] if (
            r["identifiers"]["hal"] == requested if version else
            re.sub(r"v[1-9][0-9]*$", "", r["identifiers"]["hal"]) == base)]
        return result


class ScholarlyHALProvider(HALProvider):
    """Interactive adapter; the harvest client's cursor search stays unchanged."""

    async def search(self, query, limit=10, year_from=None, year_to=None, open_access_only=False):
        return await self.search_relevant(query, limit, year_from, year_to, open_access_only)
