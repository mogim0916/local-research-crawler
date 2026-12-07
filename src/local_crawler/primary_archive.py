"""Keyless, bounded Internet Archive text-item metadata discovery.

Official contracts checked 2026-12-07:
https://archive.org/help/aboutsearch.htm
https://archive.org/advancedsearch.php (date ranges and Lucene-like query syntax)
https://archive.org/help/json.php
Only advancedsearch.php uses the documented API access policy. Metadata links
and returned landing pages do not certify readable files, rights, or provenance.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import math
import re
import unicodedata
from urllib.parse import urlencode

from .network import CrawlerNetworkError
from .providers.pubmed import _GateCoolingDown, _RequestGate
from .public_documents import _count, _date, _text, _url

ARCHIVE_API = "https://archive.org/advancedsearch.php"
# Conservative client pacing, not a claim of an official per-second quota.
_ARCHIVE_GATE = _RequestGate(1.0, cooldown=60.0)
_MAX_JSON_BYTES = 5 * 1024 * 1024
_FIELDS = ("identifier", "title", "creator", "date", "description", "language", "mediatype",
           "rights", "licenseurl", "collection", "access-restricted-item")
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")
_RESERVED = re.compile(r'([+\-!(){}\[\]^"~*?:\\/&|])')
_BLOCKED = re.compile(rb"captcha|access\s+denied|unusual\s+traffic|challenge", re.I)
_LANGUAGES = {
    "arabic": ("ara", "ar", "arabic"), "chinese": ("chi", "zho", "zh", "chinese"),
    "english": ("eng", "en", "english"), "french": ("fre", "fra", "fr", "french"),
    "german": ("ger", "deu", "de", "german"), "italian": ("ita", "it", "italian"),
    "japanese": ("jpn", "ja", "japanese"), "korean": ("kor", "ko", "korean"),
    "portuguese": ("por", "pt", "portuguese"), "russian": ("rus", "ru", "russian"),
    "spanish": ("spa", "es", "spanish"), "dutch": ("dut", "nld", "nl", "dutch"),
    "latin": ("lat", "la", "latin"), "greek": ("gre", "ell", "el", "greek"),
    "hebrew": ("heb", "he", "hebrew"), "hindi": ("hin", "hi", "hindi"),
    "polish": ("pol", "pl", "polish"), "swedish": ("swe", "sv", "swedish"),
    "turkish": ("tur", "tr", "turkish"), "ukrainian": ("ukr", "uk", "ukrainian"),
    "vietnamese": ("vie", "vi", "vietnamese"), "persian": ("per", "fas", "fa", "persian"),
    "danish": ("dan", "da", "danish"), "finnish": ("fin", "fi", "finnish"),
    "hungarian": ("hun", "hu", "hungarian"), "norwegian": ("nor", "no", "norwegian"),
    "thai": ("tha", "th", "thai"),
}
_LANGUAGE_ALIASES = {alias: name for name, aliases in _LANGUAGES.items() for alias in aliases}
_LANGUAGE_ALIASES.update({"한국어": "korean", "영어": "english", "일본어": "japanese", "중국어": "chinese"})
_UNSUPPORTED_MATERIALS = {"manuscript", "mixed material", "manuscript/mixed material",
                          "newspaper", "map", "photo", "photograph", "photo/print/drawing",
                          "photo, print, drawing", "audio", "audio recording", "sound recording"}


def _filter_string(value, name):
    if value is None:
        return None
    if not isinstance(value, str) or not 1 <= len(value) <= 80:
        raise ValueError(f"{name} must select a supported filter value.")
    return unicodedata.normalize("NFC", value).strip().casefold()


def _strings(value, limit=2000):
    values = value if isinstance(value, list) else [value]
    return list(dict.fromkeys(text for item in values[:100] if (text := _text(item, limit))))


def _literal_query(query):
    # Every user token is a quoted literal, including OR/NOT, field names,
    # wildcards, quotes and slashes. No user advanced-search syntax is executed.
    return " AND ".join('"' + _RESERVED.sub(r"\\\1", term) + '"' for term in query.split())


def _record(item):
    identifier = item.get("identifier")
    title = _text(item.get("title"), 4000)
    if (not isinstance(identifier, str) or not _IDENTIFIER.fullmatch(identifier)
            or identifier in {".", ".."} or not title or item.get("mediatype") != "texts"):
        return None
    raw_date = _text(item.get("date"), 200) or None
    parsed = _date(raw_date)
    year = int(parsed[:4]) if parsed else None
    precision = "day" if parsed else None
    if raw_date and re.fullmatch(r"[1-9][0-9]{3}", raw_date):
        year, precision = int(raw_date), "year"
    restricted = item.get("access-restricted-item")
    if isinstance(restricted, str) and restricted.casefold() in {"true", "false"}:
        restricted = restricted.casefold() == "true"
    elif type(restricted) is not bool:
        restricted = None
    # Preserve validated links as provider metadata, never as a license verdict.
    licenseurls = [url for value in _strings(item.get("licenseurl"), 4096)
                   if (url := _url(value, {"creativecommons.org", "rightsstatements.org", "archive.org"}))]
    return {
        "id": "internetarchive:" + identifier, "identifiers": {"internetarchive": identifier},
        "title": title, "description": _strings(item.get("description")),
        "contributors": _strings(item.get("creator"), 500), "date": raw_date,
        "year": year, "date_precision": precision,
        "language": _strings(item.get("language"), 100), "original_format": ["texts"],
        "online_format": [], "mediatype": "texts", "collection": _strings(item.get("collection"), 200),
        "access_restricted": restricted, "rights": _strings(item.get("rights")),
        "licenseurl": licenseurls, "license": None, "open_access": None,
        "landing_url": "https://archive.org/details/" + identifier,
        "metadata_url": "https://archive.org/metadata/" + identifier,
        "fulltext_urls": [], "metadata_only": True, "full_text_read": False,
        "primary_source_verified": False, "source_engine": "internetarchive",
        "repository": "Internet Archive",
        "provenance": {
            "endpoint": ARCHIVE_API, "record_id": identifier,
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "date_field": "date", "date_semantics": "provider_item_date",
            "publication_date_verified": False, "fulltext_access_verified": False,
            "license_verified": False,
        },
    }


def _error(result, code, status=None, remaining=None):
    result["status"] = "error"
    error = {"provider": "internetarchive", "code": code, "status_code": status,
             "retryable": code in {"rate_limited", "cooling_down", "blocked_by_source", "network_error"}
             or status is not None and status >= 500}
    if remaining is not None:
        error["retry_after_seconds"] = math.ceil(remaining)
    result["errors"].append(error)
    result["warnings"].append("The metadata source could not be read; this is not an empty result set.")


async def _json(fetcher, params, result):
    url = ARCHIVE_API + "?" + urlencode(params)
    result["request_url"] = url
    try:
        async with _ARCHIVE_GATE.turn(refuse_while_cooling=True):
            try:
                response = await fetcher.fetch(url, respect_robots=False, scope_prefix=ARCHIVE_API)
                status = getattr(response, "status_code", 200)
                if type(status) is not int:
                    raise ValueError("Invalid HTTP status")
                if not 200 <= status < 300:
                    raise CrawlerNetworkError("Metadata API HTTP error", status_code=status)
                content = response.content
                if not isinstance(content, bytes) or not 1 <= len(content) <= _MAX_JSON_BYTES:
                    raise ValueError("Invalid metadata response size")
                if content.lstrip().startswith(b"<") and _BLOCKED.search(content[:65536]):
                    _ARCHIVE_GATE.start_cooldown()
                    _error(result, "blocked_by_source", status, _ARCHIVE_GATE.cooldown_remaining())
                    return None
                payload = json.loads(content)
                if not isinstance(payload, dict):
                    raise ValueError("Expected a JSON object")
                return payload
            except CrawlerNetworkError as exc:
                status = exc.status_code if type(exc.status_code) is int else None
                if status == 429:
                    _ARCHIVE_GATE.start_cooldown()
                _error(result, "rate_limited" if status == 429 else "http_error" if status else "network_error",
                       status, _ARCHIVE_GATE.cooldown_remaining() if status == 429 else None)
            except (ValueError, UnicodeError, TypeError, AttributeError, RecursionError):
                _error(result, "invalid_response")
    except _GateCoolingDown as exc:
        _error(result, "cooling_down", remaining=exc.remaining)
    return None


class InternetArchive:
    """Search a single relevance-ordered text-metadata page; never infer files."""

    def __init__(self, fetcher):
        self.fetcher = fetcher

    async def search(self, query: str, limit: int = 10, language: str | None = None,
                     material_type: str | None = None, year_from: int | None = None,
                     year_to: int | None = None) -> dict:
        if (not isinstance(query, str) or not 1 <= len(query.strip()) <= 500
                or any(ord(char) < 32 or ord(char) == 127 for char in query)):
            raise ValueError("query must contain 1 to 500 printable characters.")
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("limit must be an integer from 1 to 20.")
        for year in (year_from, year_to):
            if year is not None and (type(year) is not int or not 1000 <= year <= 2100):
                raise ValueError("Year bounds must be integers from 1000 to 2100.")
        if year_from is not None and year_to is not None and year_from > year_to:
            raise ValueError("year_from must not exceed year_to.")
        language = _filter_string(language, "language")
        if language is not None:
            language = _LANGUAGE_ALIASES.get(language)
            if language is None:
                raise ValueError("language must select a supported filter value.")
        material_type = _filter_string(material_type, "material_type")
        if material_type not in {None, "text", "texts", "book"} | _UNSUPPORTED_MATERIALS:
            raise ValueError("material_type must select a supported filter value.")
        query = unicodedata.normalize("NFC", query).strip()
        result = {
            "source_engine": "internetarchive", "source_url": ARCHIVE_API, "query": query,
            "status": "ok", "results": [], "errors": [], "metadata_only": True,
            "full_text_read": False, "page": 1, "next_page": None,
            "language": language, "material_type": material_type,
            "total_reported": None, "has_more": None, "pagination_known": False,
            "coverage": "One bounded metadata page of Internet Archive texts; not exhaustive or curated primary sources.",
            "warnings": [
                "Item metadata does not certify primary-source status, copyright freedom, or readable full text.",
                "Borrowing, account, or other restrictions may apply; file URLs and OCR are not inferred or fetched.",
                "Language filters use provider metadata aliases; original queries are not translated.",
                "Query terms are literal AND terms; user advanced-search syntax is not executed.",
            ],
        }
        if material_type in _UNSUPPORTED_MATERIALS:
            result.update(status="unsupported_filter")
            result["errors"].append({"provider": "internetarchive", "code": "unsupported_filter",
                                     "status_code": None, "retryable": False})
            result["warnings"].append("This adapter supports broad text items, not the requested material classification.")
            return result
        if material_type == "book":
            result["warnings"].append("The book filter selects broad mediatype:texts; book classification is not verified.")
        clauses = ["(" + _literal_query(query) + ")", "mediatype:texts"]
        if language:
            clauses.append("(" + " OR ".join("language:" + alias for alias in _LANGUAGES[language]) + ")")
        if year_from is not None or year_to is not None:
            start = year_from if year_from is not None else 1000
            end = year_to if year_to is not None else 2100
            # Follow the official date-only example. The live API interprets
            # unescaped timestamp colons as field separators in this query.
            clauses.append(f"date:[{start:04d}-01-01 TO {end:04d}-12-31]")
        params = [("q", " AND ".join(clauses)), ("rows", limit), ("page", 1), ("output", "json")]
        params.extend(("fl[]", field) for field in _FIELDS)
        payload = await _json(self.fetcher, params, result)
        if payload is None:
            return result
        # This API can reject a query with HTTP 200 and a JSON error string.
        # Never reflect that string: it can contain upstream/user query data.
        if "error" in payload:
            _error(result, "request_rejected")
            return result
        response = payload.get("response")
        header = payload.get("responseHeader")
        if header is not None and (not isinstance(header, dict) or type(header.get("status")) is not int
                                   or header["status"] != 0):
            _error(result, "invalid_response")
            return result
        if not isinstance(response, dict) or not isinstance(response.get("docs"), list):
            _error(result, "invalid_records")
            return result
        rows = response["docs"]
        total, start = _count(response.get("numFound")), _count(response.get("start"))
        known = total is not None and start == 0 and len(rows) == min(total, limit)
        result.update(total_reported=total, returned_records=len(rows), pagination_known=known,
                      has_more=total > len(rows) if known else None)
        if not known:
            result["status"] = "partial"
            result["warnings"].append("Pagination is missing or inconsistent; end of results is unknown.")
        if len(rows) > limit:
            result["warnings"].append("The API exceeded the requested page size; extra records were not returned.")
        seen, invalid = set(), 0
        for row in rows[:limit]:
            record = _record(row) if isinstance(row, dict) else None
            if record is None:
                invalid += 1
            elif record["id"] not in seen:
                seen.add(record["id"])
                result["results"].append(record)
        if invalid:
            result["status"] = "partial"
            result["warnings"].append(f"Skipped {invalid} malformed text metadata record(s).")
        if known and not rows:
            result["status"] = "empty"
        return result
