"""Bounded discovery through the official, keyless Library of Congress API.

Official contract (checked 2026-12-07): https://www.loc.gov/apis/json-and-yaml/
Only the fixed metadata endpoint uses the documented API access policy.
Returned files retain normal robots, public-address and download protections.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
import json
import math
import re
import unicodedata
from urllib.parse import urlencode

from .network import CrawlerNetworkError
from .providers.pubmed import _GateCoolingDown, _RequestGate
from .public_documents import _count, _location, _text, _url

LOC_API = "https://www.loc.gov/search/"
# LoC documents 20 requests/minute and a one-hour block after exceeding it.
# This gate is shared by all instances and event loops in this process.
_LOC_GATE = _RequestGate(3.1, cooldown=3600.0)
_MAX_JSON_BYTES = 5 * 1024 * 1024
_LANGUAGES = {
    "arabic", "chinese", "danish", "dutch", "english", "finnish", "french",
    "german", "greek", "hebrew", "hindi", "hungarian", "italian", "japanese",
    "korean", "latin", "norwegian", "persian", "polish", "portuguese", "russian",
    "spanish", "swedish", "thai", "turkish", "ukrainian", "vietnamese",
}
_LANGUAGE_ALIASES = {
    "ar": "arabic", "zh": "chinese", "en": "english", "fr": "french",
    "de": "german", "it": "italian", "ja": "japanese", "ko": "korean",
    "pt": "portuguese", "ru": "russian", "es": "spanish", "한국어": "korean",
    "영어": "english", "일본어": "japanese", "중국어": "chinese",
}
_MATERIALS = {"manuscript/mixed material", "book", "map", "newspaper",
              "photo, print, drawing", "sound recording"}
_MATERIAL_ALIASES = {
    "manuscript": "manuscript/mixed material", "mixed material": "manuscript/mixed material",
    "photo": "photo, print, drawing", "photograph": "photo, print, drawing",
    "photo/print/drawing": "photo, print, drawing", "audio": "sound recording",
    "audio recording": "sound recording", "text": "book",
}
_BLOCKED = re.compile(rb"captcha|access\s+denied|rate\s+limit|unusual\s+traffic|blocked|challenge", re.I)


def _filter(value, allowed, aliases, name):
    if value is None:
        return None
    if not isinstance(value, str) or not 1 <= len(value) <= 80:
        raise ValueError(f"{name} must select a supported filter value.")
    value = unicodedata.normalize("NFC", value).strip().casefold()
    value = aliases.get(value, value)
    if value not in allowed:
        raise ValueError(f"{name} must select a supported filter value.")
    return value


def _strings(value, *, names=False, limit=2000):
    values = value if isinstance(value, list) else [value]
    result = []
    for item in values[:100]:
        # Faceting URLs in contributor dictionaries are not contributor names.
        parts = list(item)[:100] if names and isinstance(item, dict) else [item]
        for part in parts:
            if (text := _text(part, limit)) and text not in result:
                result.append(text)
    return result


def _official_url(value):
    # LoC documents scheme-relative catalogue/file URLs as well as HTTP IDs.
    if isinstance(value, str) and value.startswith("//"):
        value = "https:" + value
    return _url(value, {"loc.gov"})


def _date_fields(value):
    raw = _text(value, 200) or None
    if not raw or not re.fullmatch(r"\d{4}(?:-\d{2}(?:-\d{2})?)?", raw):
        return raw, None, None
    try:
        date.fromisoformat(raw + ("-01-01" if len(raw) == 4 else "-01" if len(raw) == 7 else ""))
    except ValueError:
        return raw, None, None
    return raw, int(raw[:4]), {4: "year", 7: "month", 10: "day"}[len(raw)]


def _record(item):
    title = _text(item.get("title"), 4000)
    identifier = _official_url(item.get("id"))
    if not title or not identifier:
        return None
    landing = _official_url(item.get("url")) or identifier
    restricted = item.get("access_restricted")
    restricted = restricted if type(restricted) is bool else None
    contributors = _strings(item.get("contributor"), names=True, limit=500)
    contributors += [name for name in _strings(item.get("contributors"), names=True, limit=500)
                     if name not in contributors]
    locations, seen = [], set()
    resources = item.get("resources")
    for index, resource in enumerate(resources[:100] if isinstance(resources, list) else []):
        if not isinstance(resource, dict):
            continue
        # Do not synthesize downloads from an online_format, resource landing
        # page, image_url, image, icon, IIIF info, or thumbnail.
        for field, kind in (("pdf", "pdf"), ("fulltext_file", "text"),
                            ("djvu_text_file", "text")):
            url = _official_url(resource.get(field))
            if not url or url in seen:
                continue
            seen.add(url)
            location = _location(url, kind, "loc", f"resources[{index}].{field}")
            location.update(access="restricted" if restricted is True else "unknown",
                            access_restricted=restricted,
                            download_restricted=resource.get("download_restricted")
                            if type(resource.get("download_restricted")) is bool else None)
            locations.append(location)
    raw_date, year, precision = _date_fields(item.get("date"))
    return {
        "id": "loc:" + identifier, "identifiers": {"loc": identifier},
        "title": title, "description": _strings(item.get("description")),
        "date": raw_date, "year": year, "date_precision": precision,
        "contributors": contributors, "language": _strings(item.get("language"), limit=100),
        "original_format": _strings(item.get("original_format"), limit=200),
        "online_format": _strings(item.get("online_format"), limit=200),
        "access_restricted": restricted, "rights": _strings(item.get("rights")),
        "rights_advisory": _strings(item.get("rights_advisory")),
        "landing_url": landing, "fulltext_urls": locations,
        "source_engine": "loc", "repository": "Library of Congress",
        "metadata_only": True, "full_text_read": False,
        "primary_source_verified": False, "open_access": None, "license": None,
        "provenance": {
            "endpoint": LOC_API, "record_id": identifier,
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "date_field": "date", "date_semantics": "item_creation_date",
            "publication_date_verified": False, "fulltext_access_verified": False,
        },
    }


def _error(result, code, *, status=None, remaining=None):
    result["status"] = "error"
    error = {"provider": "loc", "code": code, "status_code": status,
             "retryable": code in {"cooling_down", "rate_limited", "blocked_by_source", "network_error"}
             or status is not None and status >= 500}
    if remaining is not None:
        error["retry_after_seconds"] = math.ceil(remaining)
    result["errors"].append(error)
    result["warnings"].append("The metadata source could not be read; this is not an empty result set.")


async def _json(fetcher, params, result):
    url = LOC_API + "?" + urlencode(params)
    result["request_url"] = url
    try:
        async with _LOC_GATE.turn(refuse_while_cooling=True):
            try:
                response = await fetcher.fetch(url, respect_robots=False, scope_prefix=LOC_API)
                status = getattr(response, "status_code", 200)
                if type(status) is not int:
                    raise ValueError("Invalid HTTP status")
                content = response.content
                # Inspect only a bounded prefix, including on HTTP 403. LoC can
                # return an HTML CAPTCHA with HTTP 200 instead of a JSON error.
                html = isinstance(content, bytes) and content.lstrip().startswith(b"<")
                if html and _BLOCKED.search(content[:65536]):
                    _LOC_GATE.start_cooldown()
                    _error(result, "blocked_by_source", status=status,
                           remaining=_LOC_GATE.cooldown_remaining())
                    return None
                if not 200 <= status < 300:
                    raise CrawlerNetworkError("Metadata API HTTP error", status_code=status)
                if not isinstance(content, bytes) or not 1 <= len(content) <= _MAX_JSON_BYTES:
                    raise ValueError("Invalid metadata response size")
                payload = json.loads(content)
                if not isinstance(payload, dict):
                    raise ValueError("Expected a JSON object")
                return payload
            except CrawlerNetworkError as exc:
                status = exc.status_code if type(exc.status_code) is int else None
                if status == 429:
                    _LOC_GATE.start_cooldown()
                _error(result, "rate_limited" if status == 429 else "http_error" if status else "network_error",
                       status=status, remaining=_LOC_GATE.cooldown_remaining() if status == 429 else None)
            except (ValueError, UnicodeError, TypeError, AttributeError, RecursionError):
                _error(result, "invalid_response")
    except _GateCoolingDown as exc:
        _error(result, "cooling_down", remaining=exc.remaining)
    return None


def _pagination(payload, count, limit):
    pagination = payload.get("pagination")
    if not isinstance(pagination, dict):
        return None, None, False
    total = _count(pagination.get("of"))
    pages = _count(pagination.get("total"))
    valid = (total is not None and pages is not None
             and type(pagination.get("current")) is int and pagination["current"] == 1
             and type(pagination.get("perpage")) is int and pagination["perpage"] == limit
             and count <= limit)
    if valid:
        valid = count == min(total, limit) and (pages == math.ceil(total / limit)
                                              or total == 0 and pages == 1)
        if "from" in pagination:
            start = _count(pagination["from"])
            valid = valid and (start == 1 if count else start in {0, 1})
        if "to" in pagination:
            valid = valid and _count(pagination["to"]) == count
        # A next URL is never followed, but its presence must agree with totals.
        if "next" in pagination:
            valid = valid and bool(pagination["next"]) == (total > count)
        if pagination.get("previous"):
            valid = False
    return total, pages, bool(valid)


class LibraryOfCongress:
    """Discover one metadata page; search does not fetch or interpret originals."""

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
        language = _filter(language, _LANGUAGES, _LANGUAGE_ALIASES, "language")
        material_type = _filter(material_type, _MATERIALS, _MATERIAL_ALIASES, "material_type")
        query = unicodedata.normalize("NFC", query).strip()
        params = {"fo": "json", "q": query, "c": limit, "sp": 1, "at": "results,pagination"}
        facets = []
        if language:
            facets.append("language:" + language)
        if material_type:
            facets.append("original-format:" + material_type)
        if facets:
            params["fa"] = "|".join(facets)
        if year_from is not None or year_to is not None:
            params["dates"] = f"{year_from if year_from is not None else 1000}/{year_to if year_to is not None else 2100}"
        result = {
            "source_engine": "loc", "source_url": LOC_API, "query": query,
            "status": "ok", "results": [], "errors": [], "metadata_only": True,
            "full_text_read": False, "page": 1, "next_page": None,
            "language": language, "material_type": material_type,
            "total_reported": None, "has_more": None, "pagination_known": False,
            "coverage": "One bounded metadata page; not the complete Library of Congress catalogue.",
            "warnings": [
                "Search metadata does not certify primary-source status, copyright freedom, or full-text access.",
                "Images, audio, and video are discovery metadata; this tool performs no OCR or transcription.",
                "Language filters describe item metadata; queries are not automatically translated.",
            ],
        }
        payload = await _json(self.fetcher, params, result)
        if payload is None:
            return result
        rows = payload.get("results")
        if not isinstance(rows, list):
            _error(result, "invalid_records")
            return result
        total, pages, known = _pagination(payload, len(rows), limit)
        result.update(total_reported=total, total_pages_reported=pages,
                      returned_records=len(rows), pagination_known=known,
                      has_more=total > len(rows) if known else None)
        seen, invalid = set(), 0
        for row in rows[:limit]:
            record = _record(row) if isinstance(row, dict) else None
            if record is None:
                invalid += 1
            elif record["id"] not in seen:
                seen.add(record["id"])
                result["results"].append(record)
        if not known:
            result["status"] = "partial"
            result["warnings"].append("Pagination is missing or inconsistent; end of results is unknown.")
        if len(rows) > limit:
            result["warnings"].append("The API exceeded the requested page size; extra records were not returned.")
        if invalid:
            result["status"] = "partial"
            result["warnings"].append(f"Skipped {invalid} malformed metadata record(s).")
        if known and not rows:
            result["status"] = "empty"
        return result
