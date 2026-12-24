"""Met public collection records and bounded, metadata-only ID discovery.

Official contract: https://metmuseum.github.io/ (observed 2026-12-08).
The keyless API's terms apply; object public-domain flags are observations,
not blanket license declarations. Search uses the current paginated v1.1 route.
No image, external context, object-page or object-record fetch is inferred here.
"""

from __future__ import annotations

import json
import math
import re
from urllib.parse import parse_qsl, urlencode, urlsplit

from .errors import CrawlerError
from .network import CrawlerNetworkError

MET_ORIGIN = "https://collectionapi.metmuseum.org"
MET_OBJECT_PREFIX = MET_ORIGIN + "/public/collection/v1/objects/"
MET_SEARCH_URL = MET_ORIGIN + "/public/collection/v1.1/search"
MAX_INPUT_BYTES = 2 * 1024 * 1024
MAX_SEARCH_BYTES = 1024 * 1024
MAX_DEPTH = 16
MAX_NODES = 20_000
MAX_OUTPUT_BYTES = 256 * 1024

_STRINGS = frozenset("""
accessionNumber accessionYear department objectName title culture period dynasty
reign portfolio artistRole artistPrefix artistDisplayName artistDisplayBio
artistSuffix artistAlphaSort artistNationality artistBeginDate artistEndDate
artistGender artistWikidata_URL artistULAN_URL objectDate medium dimensions
creditLine geographyType city state county country region subregion locale locus
excavation river classification rightsAndReproduction linkResource metadataDate
repository objectURL objectWikidata_URL GalleryNumber primaryImage primaryImageSmall
""".split())
_INTEGERS = frozenset({"objectID", "objectBeginDate", "objectEndDate"})
_BOOLEANS = frozenset({"isHighlight", "isPublicDomain", "isTimelineWork"})
_ARRAYS = frozenset({"constituents", "measurements", "tags", "additionalImages",
                     "dimensionsParsed"})
_FIELDS = _STRINGS | _INTEGERS | _BOOLEANS | _ARRAYS
_SCHEMA_FIELDS = frozenset({"objectName", "department", "objectDate", "accessionNumber"})
_LIMITATIONS = [
    "structured_public_record_not_article_full_text",
    "selected_source_fields_only",
    "object_date_and_begin_end_bounds_are_separate_source_values",
    "public_domain_flag_is_object_source_observation_only",
    "source_completeness_and_text_fidelity_not_verified",
]


class HeritageRecordError(CrawlerError):
    """Unrecognized, ambiguous or unsafe public-record input (reason code only)."""


def is_heritage_record_url(url: str) -> bool:
    """Accept the exact HTTPS object-record namespace, never HTML/search URLs."""
    if (not isinstance(url, str) or len(url) > 2048 or "?" in url or "#" in url
            or any(ord(char) <= 32 or ord(char) == 127 for char in url)):
        return False
    try:
        parts = urlsplit(url)
        return (parts.scheme == "https" and parts.netloc in {
            "collectionapi.metmuseum.org", "collectionapi.metmuseum.org:443",
        } and not parts.query and not parts.fragment and bool(re.fullmatch(
            r"/public/collection/v1/objects/[1-9][0-9]*", parts.path)))
    except (ValueError, TypeError):
        return False


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise HeritageRecordError(diagnostic="heritage_duplicate_key", code="unsupported_format")
        result[key] = value
    return result


def _reject_constant(value):
    raise HeritageRecordError(diagnostic="heritage_nonfinite_number", code="unsupported_format")


def _check_tree(value):
    # Iterator frames avoid allocating a second huge stack for a wide input.
    frames = [(iter((value,)), 0)]
    count = 0
    while frames:
        children, depth = frames[-1]
        try:
            current = next(children)
        except StopIteration:
            frames.pop()
            continue
        count += 1
        if count > MAX_NODES or depth > MAX_DEPTH:
            raise HeritageRecordError(diagnostic="heritage_structure_limit", code="parser_limit")
        if isinstance(current, str):
            try:
                current.encode("utf-8")
            except UnicodeEncodeError as exc:
                raise HeritageRecordError(diagnostic="heritage_invalid_unicode", code="unsupported_format") from exc
        elif isinstance(current, float) and not math.isfinite(current):
            raise HeritageRecordError(diagnostic="heritage_nonfinite_number", code="unsupported_format")
        elif isinstance(current, dict):
            frames.append((iter(item for pair in current.items() for item in pair), depth + 1))
        elif isinstance(current, list):
            frames.append((iter(current), depth + 1))


def _decode(content, limit):
    if not isinstance(content, bytes) or not 1 <= len(content) <= limit:
        raise HeritageRecordError(diagnostic="heritage_input_limit", code="parser_limit")
    try:
        value = json.loads(content.decode("utf-8-sig"), object_pairs_hook=_unique_object,
                           parse_constant=_reject_constant)
    except HeritageRecordError:
        raise
    except (ValueError, UnicodeError, RecursionError, OverflowError) as exc:
        raise HeritageRecordError(diagnostic="heritage_invalid_json", code="unsupported_format") from exc
    _check_tree(value)
    return value


def parse_heritage_record(content: bytes, url: str) -> dict:
    """Render selected raw record fields as inert JSON, with pointer provenance.

    Rejected/oversized input raises ``HeritageRecordError``; no partial record
    or apparent successful empty stub is returned. This does not verify the
    meaning, attribution, completeness, image rights or fidelity of the record.
    """
    if not is_heritage_record_url(url):
        raise HeritageRecordError(diagnostic="heritage_unsupported_url", code="unsupported_format")
    root = _decode(content, MAX_INPUT_BYTES)
    if not isinstance(root, dict):
        raise HeritageRecordError(diagnostic="heritage_invalid_record_schema", code="unsupported_format")
    object_id = root.get("objectID")
    if type(object_id) is not int or object_id != int(urlsplit(url).path.rsplit("/", 1)[1]):
        raise HeritageRecordError(diagnostic="heritage_object_id_mismatch", code="unsupported_format")
    title = root.get("title")
    if (not isinstance(title, str) or not title.strip()
            or sum(isinstance(root.get(field), str) for field in _SCHEMA_FIELDS) < 2):
        raise HeritageRecordError(diagnostic="heritage_invalid_record_schema", code="unsupported_format")
    fields = {}
    for key, value in root.items():
        if key not in _FIELDS:
            continue
        valid = (isinstance(value, str) if key in _STRINGS else
                 type(value) is int if key in _INTEGERS else
                 type(value) is bool if key in _BOOLEANS else
                 value is None or isinstance(value, list))
        if not valid:
            raise HeritageRecordError(diagnostic="heritage_invalid_field_type", code="unsupported_format")
        fields[key] = value
    literal = json.dumps(fields, ensure_ascii=False, allow_nan=False, indent=2)
    fence = "`" * max(3, max((len(match) for match in re.findall(r"`+", literal)), default=0) + 1)
    markdown = ("### Structured public record (generated representation of selected source fields)\n\n"
                + fence + "json\n" + literal + "\n" + fence + "\n")
    result = {
        "url": url, "title": title, "markdown": markdown, "engine": "met-public-record",
        "representation": "structured-public-record", "content_kind": "collection_record",
        "full_text": False, "body_evidence": False, "truncated": False,
        "warnings": list(_LIMITATIONS),
        "quality": {"status": "structured_record", "record_read": True,
                    "body_usable": False, "source_completeness_verified": False,
                    "text_fidelity_verified": False, "limitations": list(_LIMITATIONS)},
        "structured_record": {
            "provider": "met", "source_url": url, "fields": fields,
            "observations": [{"json_pointer": "/" + key, "value": value}
                             for key, value in fields.items()],
            "body_evidence": False, "truncated": False,
        },
    }
    if len(json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8")) > MAX_OUTPUT_BYTES:
        raise HeritageRecordError(diagnostic="heritage_output_limit", code="parser_limit")
    return result


def _search_response_url_matches(actual, requested):
    if not isinstance(actual, str):
        return False
    try:
        parts = urlsplit(actual)
        return (parts.scheme == "https" and parts.netloc == "collectionapi.metmuseum.org"
                and parts.path == "/public/collection/v1.1/search" and not parts.fragment
                and sorted(parse_qsl(parts.query, keep_blank_values=True))
                == sorted(parse_qsl(urlsplit(requested).query, keep_blank_values=True)))
    except ValueError:
        return False


class MetCollection:
    """Discover IDs from one current API page; object records remain unread."""

    def __init__(self, fetcher):
        self.fetcher = fetcher

    async def search(self, query: str, limit: int = 3) -> dict:
        if not isinstance(query, str) or not query.strip() or not 1 <= len(query) <= 2000:
            raise ValueError("Met query must contain 1 to 2000 characters.")
        try:
            query.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ValueError("Met query must contain valid Unicode.") from exc
        if type(limit) is not int or not 1 <= limit <= 5:
            raise ValueError("Met limit must be an integer from 1 to 5.")
        request_url = MET_SEARCH_URL + "?" + urlencode({"q": query, "limit": limit, "offset": 0})
        result = {"status": "ok", "results": [], "total": None, "metadata_only": True,
                  "provider": "met", "source_engine": "met", "request_url": request_url,
                  "attempted": True, "errors": [], "warnings": [
                      "Object IDs are discovery metadata; titles, artists, dates and records are unread.",
                      "Only one bounded first page is requested; collection coverage is not exhaustive.",
                  ]}
        try:
            response = await self.fetcher.fetch(request_url, respect_robots=True,
                                                scope_prefix=MET_SEARCH_URL, max_bytes=MAX_SEARCH_BYTES)
            status = getattr(response, "status_code", None)
            if type(status) is not int:
                raise HeritageRecordError(diagnostic="heritage_invalid_http_status", code="unsupported_format")
            if not 200 <= status < 300:
                raise CrawlerNetworkError("Met API HTTP error", code="http_error", status_code=status)
            if not _search_response_url_matches(response.url, request_url):
                raise HeritageRecordError(diagnostic="heritage_unexpected_response_url", code="unsupported_format")
            mime = response.content_type.split(";", 1)[0].strip().lower()
            if mime != "application/json":
                raise HeritageRecordError(diagnostic="heritage_invalid_content_type", code="unsupported_format")
            payload = _decode(response.content, MAX_SEARCH_BYTES)
            if not isinstance(payload, dict) or "error" in payload:
                raise HeritageRecordError(diagnostic="heritage_invalid_search_schema", code="unsupported_format")
            total, ids = payload.get("total"), payload.get("objectIDs")
            if (type(total) is not int or total < 0 or not isinstance(ids, list)
                    or len(ids) > limit or len(ids) > total or total > 0 and not ids
                    or any(type(item) is not int or item <= 0 for item in ids)
                    or len(set(ids)) != len(ids)
                    or any(not is_heritage_record_url(MET_OBJECT_PREFIX + str(item)) for item in ids)):
                raise HeritageRecordError(diagnostic="heritage_invalid_search_schema", code="unsupported_format")
            result["total"] = total
            result["results"] = [
                {"url": MET_OBJECT_PREFIX + str(item), "title": f"Met object {item}",
                 "title_generated": True, "object_id": item, "source_engine": "met",
                 "metadata_only": True, "record_read": False, "full_text_read": False,
                 "representation": "unread-collection-record-candidate"}
                for item in ids
            ]
        except CrawlerNetworkError as exc:
            status = exc.status_code if type(exc.status_code) is int else None
            code = ("rate_limited" if status == 429 else "blocked_by_source" if status in {401, 403}
                    else "http_error" if status else "network_error")
            result["errors"].append({"provider": "met", "code": code, "status_code": status})
        except (HeritageRecordError, ValueError, TypeError, AttributeError, RecursionError):
            result["errors"].append({"provider": "met", "code": "invalid_response", "status_code": None})
        except (TimeoutError, OSError):
            result["errors"].append({"provider": "met", "code": "network_error", "status_code": None})
        if result["errors"]:
            result["status"] = "error"
            result["warnings"].append("The provider failed; this is not a normal empty result set.")
        return result
