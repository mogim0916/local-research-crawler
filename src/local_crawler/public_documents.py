"""Official, keyless public-document discovery; metadata is not a fetched body.

Primary API documentation checked 2026-11-30:
https://documents.worldbank.org/en/publication/documents-reports/api
https://www.federalregister.gov/developers/documentation/api/v1
https://www.federalregister.gov/api/v1/documentation.json

Only each fixed metadata endpoint uses its documented API access policy.
Returned PDF/HTML/text URLs must use ordinary robots-respecting fetches. The
serial one-second gates are conservative client limits, not claimed API quotas.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from html.parser import HTMLParser
import json
import re
from urllib.parse import urlencode, urlsplit

from .network import CrawlerNetworkError, normalize_url
from .providers.pubmed import _RequestGate

WORLDBANK_API = "https://search.worldbank.org/api/v3/wds"
FEDERAL_REGISTER_API = "https://www.federalregister.gov/api/v1/documents.json"
_FR_UNBLOCK_HOST = "unblock.federalregister.gov"
_WB_GATE = _RequestGate(1.0)
_FR_GATE = _RequestGate(1.0)
_MAX_JSON_BYTES = 5 * 1024 * 1024
_FR_TYPES = {"RULE", "PRORULE", "NOTICE", "PRESDOCU"}
_FR_FIELDS = ("title", "document_number", "publication_date", "type", "abstract", "agencies",
              "html_url", "pdf_url", "raw_text_url", "body_html_url", "full_text_xml_url",
              "effective_on", "start_page", "end_page", "volume", "citation", "docket_ids",
              "correction_of", "corrections")
_WB_FIELDS = "id,display_title,docdt,docty,lang,pdfurl,txturl,url,authors,abstracts,repnb,guid"


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag.split(":")[-1] in {"script", "style"}:
            self.hidden += 1
        elif tag in {"p", "br", "div"}:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag.split(":")[-1] in {"script", "style"} and self.hidden:
            self.hidden -= 1

    def handle_data(self, value):
        if not self.hidden:
            self.parts.append(value)


def _text(value, limit=20000):
    if not isinstance(value, str):
        return ""
    parser = _Text()
    parser.feed(value[:100000])
    return " ".join("".join(parser.parts).split())[:limit]


def _date(value):
    if not isinstance(value, str):
        return None
    # Both APIs use explicit ISO date/date-time fields, not page-footers or
    # inferred years. Preserve the provider's calendar date without TZ shifting.
    match = re.fullmatch(r"(\d{4}-\d{2}-\d{2})(?:T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2}))?", value)
    if not match:
        return None
    try:
        if "T" in value:
            datetime.fromisoformat(value.replace("Z", "+00:00"))
        return date.fromisoformat(match[1]).isoformat()
    except ValueError:
        return None


def _count(value):
    if type(value) is int and 0 <= value <= 10**10:
        return value
    if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 11:
        integer = int(value)
        return integer if integer <= 10**10 else None
    return None


def _validate(query, limit, year_from, year_to):
    if (not isinstance(query, str) or not 1 <= len(query.strip()) <= 500
            or any(ord(c) < 32 or ord(c) == 127 for c in query)):
        raise ValueError("query must contain 1 to 500 printable characters.")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("limit must be an integer from 1 to 100.")
    for year in (year_from, year_to):
        if year is not None and (type(year) is not int or not 1000 <= year <= 9999):
            raise ValueError("Year bounds must be integers from 1000 to 9999.")
    if year_from is not None and year_to is not None and year_from > year_to:
        raise ValueError("year_from must not exceed year_to.")


def _url(value, hosts):
    if (not isinstance(value, str) or len(value) > 4096 or "\\" in value
            or any(ord(c) < 33 or ord(c) == 127 for c in value)):
        return None
    try:
        parts = urlsplit(value)
        host = parts.hostname or ""
        if (parts.scheme not in {"https", "http"} or parts.port not in {None, 80, 443}
                or parts.username is not None or parts.password is not None
                or not any(host == allowed or host.endswith("." + allowed) for allowed in hosts)):
            return None
        return normalize_url(value)
    except ValueError:
        return None


def _location(url, kind, source, field):
    return {"url": url, "format": kind, "source": source, "access": "unknown",
            "requires_robots": True, "provider_field": field,
            "fulltext_access_verified": False}


def _fr_url(value, hosts, identifier):
    url = _url(value, hosts)
    if not url:
        return None
    path = urlsplit(url).path
    # Validate known official URL identities. Other provider-returned official
    # URL patterns remain candidates, not automatically verified body identity.
    match = re.search(r"/([^/]+)\.(?:pdf|html|txt|xml)$", path)
    if match and match[1].casefold() != identifier.casefold():
        return None
    landing = re.match(r"/documents/\d{4}/\d{2}/\d{2}/([^/]+)(?:/|$)", path)
    if landing and landing[1].casefold() != identifier.casefold():
        return None
    return url


def _fr_related(value):
    """Retain explicit correction relationships, never inferred from title words."""
    items = value if isinstance(value, list) else [value]
    records = []
    for item in items[:100]:
        if isinstance(item, str):
            item = {"document_number": item}
        if not isinstance(item, dict):
            continue
        identifier = item.get("document_number")
        if not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{1,39}", identifier):
            continue
        records.append({"document_number": identifier, "title": _text(item.get("title")) or None,
                        "publication_date": _date(item.get("publication_date")),
                        "url": _fr_url(item.get("html_url"), {"federalregister.gov"}, identifier),
                        "relation_verified": False})
    return records


def _envelope(source, endpoint, query):
    return {"source_engine": source, "source_url": endpoint, "query": query.strip(),
            "status": "ok", "results": [], "warnings": [], "errors": [],
            "metadata_only": True, "full_text_read": False,
            "coverage": "One bounded metadata page, not complete document acquisition."}


async def _json(fetcher, endpoint, params, gate, result):
    url = endpoint + "?" + urlencode(params, doseq=True)
    result["request_url"] = url
    try:
        async with gate.turn():
            response = await fetcher.fetch(url, respect_robots=False, scope_prefix=endpoint)
        status = getattr(response, "status_code", 200)
        if type(status) is int and not 200 <= status < 300:
            raise CrawlerNetworkError("API returned HTTP error.", status_code=status, code="http_error")
        content = response.content
        if not isinstance(content, bytes) or not 1 <= len(content) <= _MAX_JSON_BYTES:
            raise ValueError("Invalid metadata response size")
        payload = json.loads(content)
        if not isinstance(payload, dict):
            raise ValueError("Expected a JSON object")
        return payload
    except CrawlerNetworkError as exc:
        if (urlsplit(exc.url).hostname or "").lower() == _FR_UNBLOCK_HOST:
            # Cloud/datacenter IPs are redirected to the unblock page; say so instead of a scope error.
            result.update(status="error")
            result["errors"].append({"provider": result["source_engine"], "code": "blocked_by_source",
                                     "status_code": None, "retryable": False})
            result["warnings"].append("The source redirected to its unblock page (automated access from "
                                      "this network is blocked); this is not an empty result set.")
            return None
        code = exc.status_code if type(exc.status_code) is int else None
        reason = "rate_limited" if code == 429 else "http_error" if code else "network_error"
        result.update(status="error")
        result["errors"].append({"provider": result["source_engine"], "code": reason,
                                 "status_code": code, "retryable": code == 429 or code is None or code >= 500})
        result["warnings"].append("The metadata source was unavailable; this is not an empty result set.")
    except (ValueError, UnicodeError, TypeError, AttributeError):
        result.update(status="error")
        result["errors"].append({"provider": result["source_engine"], "code": "invalid_response",
                                 "status_code": None, "retryable": False})
        result["warnings"].append("The metadata response could not be safely interpreted.")
    return None


def _wb_record(item):
    identifier = item.get("id")
    if not isinstance(identifier, (int, str)) or isinstance(identifier, bool) or not re.fullmatch(r"[1-9][0-9]{0,19}", str(identifier)):
        return None
    title = _text(item.get("display_title"))
    if not title:
        return None
    authors = item.get("authors", {})
    if isinstance(authors, dict):
        authors = list(authors.values())
    if not isinstance(authors, list):
        authors = []
    names = list(dict.fromkeys(name for author in authors[:500]
                              if (name := _text(author.get("author") if isinstance(author, dict) else author, 500))))
    abstract = item.get("abstracts")
    if isinstance(abstract, dict):
        abstract = abstract.get("cdata!")
    locations = []
    for field, kind in (("pdfurl", "pdf"), ("txturl", "text")):
        if url := _url(item.get(field), {"worldbank.org"}):
            locations.append(_location(url, kind, "worldbank", field))
    published = _date(item.get("docdt"))
    return {"id": f"worldbank:{identifier}", "identifiers": {"worldbank": str(identifier)},
            "title": title, "authors": names, "abstract": _text(abstract),
            "published_at": published, "date_precision": "day" if published else None,
            "year": int(published[:4]) if published else None,
            "document_type": _text(item.get("docty"), 200) or None,
            "language": _text(item.get("lang"), 100) or None,
            "report_number": _text(item.get("repnb"), 200) or None,
            "landing_url": _url(item.get("url"), {"worldbank.org"}),
            "fulltext_urls": locations, "source_engine": "worldbank", "metadata_only": True,
            "publisher": None, "repository": "World Bank Documents & Reports",
            "source_family": "world_bank_repository", "source_family_basis": "repository; publisher not asserted",
            "open_access": None, "license": None,
            "provenance": {"endpoint": WORLDBANK_API, "record_id": str(identifier),
                           "retrieved_at": datetime.now(timezone.utc).isoformat(),
                           "date_field": "docdt", "date_raw": item.get("docdt"),
                           "date_semantics": "document_date", "publication_date_verified": False,
                           "fulltext_access_verified": False,
                           "text_rendition_note": "Provider text may omit original PDF layout and figures."}}


def _fr_record(item):
    identifier = item.get("document_number")
    if not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{1,39}", identifier):
        return None
    title = _text(item.get("title"))
    if not title:
        return None
    agencies = []
    for agency in item.get("agencies", []) if isinstance(item.get("agencies"), list) else []:
        if not isinstance(agency, dict):
            continue
        name = _text(agency.get("name") or agency.get("raw_name"), 500)
        if name:
            agencies.append({"name": name, "id": _count(agency.get("id")),
                             "slug": _text(agency.get("slug"), 200) or None})
    locations = []
    for field, kind, hosts in (("body_html_url", "html", {"federalregister.gov"}),
                               ("pdf_url", "pdf", {"govinfo.gov", "federalregister.gov"}),
                               ("raw_text_url", "text", {"federalregister.gov"})):
        if url := _fr_url(item.get(field), hosts, identifier):
            locations.append(_location(url, kind, "federalregister", field))
    # Federal Register XML is not JATS. Keep it as an external resource instead
    # of sending it to the scholarly XML article parser as a full-text candidate.
    xml = _fr_url(item.get("full_text_xml_url"), {"federalregister.gov"}, identifier)
    published = _date(item.get("publication_date"))
    return {"id": f"federalregister:{identifier}", "identifiers": {"federalregister": identifier},
            "title": title, "authors": [], "issuing_agencies": agencies,
            "abstract": _text(item.get("abstract")), "published_at": published,
            "date_precision": "day" if published else None,
            "year": int(published[:4]) if published else None,
            "effective_on": _date(item.get("effective_on")),
            "document_type": _text(item.get("type"), 200) or None,
            "citation": _text(item.get("citation"), 200) or None,
            "correction_of": _fr_related(item.get("correction_of")),
            "corrections": _fr_related(item.get("corrections")),
            "docket_ids": [_text(value, 500) for value in item.get("docket_ids", [])[:100]
                           if isinstance(value, str)] if isinstance(item.get("docket_ids"), list) else [],
            "start_page": _count(item.get("start_page")), "end_page": _count(item.get("end_page")),
            "volume": _count(item.get("volume")),
            "landing_url": _fr_url(item.get("html_url"), {"federalregister.gov"}, identifier),
            "fulltext_urls": locations,
            "resources": [{"url": xml, "format": "federal_register_xml", "source": "federalregister"}] if xml else [],
            "source_engine": "federalregister", "metadata_only": True,
            "publisher": None, "publication_venue": "Federal Register",
            "source_family": "us_federal_register", "source_family_basis": "publication collection; issuing agencies recorded separately",
            "open_access": None, "license": None,
            "provenance": {"endpoint": FEDERAL_REGISTER_API, "record_id": identifier,
                           "retrieved_at": datetime.now(timezone.utc).isoformat(),
                           "date_field": "publication_date", "date_raw": item.get("publication_date"),
                           "date_semantics": "federal_register_publication_date",
                           "fulltext_access_verified": False,
                           "legal_status_note": "Search metadata is not a legal validity or current-law determination."}}


class WorldBankDocuments:
    """Search the public World Bank D&R v3 API with offset pagination."""
    def __init__(self, fetcher):
        self.fetcher = fetcher

    async def search(self, query: str, limit: int = 10, year_from: int | None = None,
                     year_to: int | None = None, *, offset: int = 0) -> dict:
        _validate(query, limit, year_from, year_to)
        if type(offset) is not int or not 0 <= offset <= 1000000:
            raise ValueError("offset must be an integer from 0 to 1000000.")
        params = {"format": "json", "qterm": query.strip(), "rows": limit, "os": offset, "fl": _WB_FIELDS}
        if year_from is not None:
            params["strdate"] = f"{year_from:04d}-01-01"
        if year_to is not None:
            params["enddate"] = f"{year_to:04d}-12-31"
        result = _envelope("worldbank", WORLDBANK_API, query)
        result.update(offset=offset, next_offset=None, total_reported=None, has_more=False)
        payload = await _json(self.fetcher, WORLDBANK_API, params, _WB_GATE, result)
        if payload is None:
            return result
        documents = payload.get("documents")
        if not isinstance(documents, dict):
            result.update(status="error")
            result["errors"].append({"provider": "worldbank", "code": "invalid_records", "retryable": False})
            return result
        rows = [value for key, value in documents.items() if key != "facets"][:limit]
        seen, invalid = set(), 0
        for row in rows:
            record = _wb_record(row) if isinstance(row, dict) else None
            if record is None:
                invalid += 1
            elif record["id"] not in seen:
                seen.add(record["id"])
                result["results"].append(record)
        total = _count(payload.get("total"))
        has_more = bool(rows) and total is not None and offset + len(rows) < total
        pagination_known = (total is not None and not (not rows and offset < total)
                            and not (rows and offset + len(rows) > total))
        result.update(total_reported=total, has_more=has_more,
                      next_offset=offset + len(rows) if has_more else None,
                      returned_records=len(rows), pagination_known=pagination_known)
        if not pagination_known:
            result.update(has_more=None, status="partial", next_offset=None)
            result["warnings"].append("Pagination totals are missing or inconsistent; end of results is unknown.")
        if has_more and offset + len(rows) > 1000000:
            result.update(next_offset=None, pagination_limit_reached=True)
            result["warnings"].append("Client offset limit reached; additional results may exist.")
        if invalid:
            result["warnings"].append(f"Skipped {invalid} malformed metadata record(s).")
        if not result["results"] and pagination_known:
            result["status"] = "partial" if invalid else "empty"
        elif invalid:
            result["status"] = "partial"
        return result


class FederalRegister:
    """Search official Federal Register document metadata, separately from bodies."""
    def __init__(self, fetcher):
        self.fetcher = fetcher

    async def search(self, query: str, limit: int = 10, year_from: int | None = None,
                     year_to: int | None = None, *, page: int = 1,
                     types: list[str] | None = None) -> dict:
        _validate(query, limit, year_from, year_to)
        if type(page) is not int or not 1 <= page <= 10000:
            raise ValueError("page must be an integer from 1 to 10000.")
        if types is not None and (not isinstance(types, list) or not 1 <= len(types) <= 4
                                  or any(not isinstance(value, str) or value not in _FR_TYPES for value in types)):
            raise ValueError("types must select RULE, PRORULE, NOTICE or PRESDOCU.")
        params = [("conditions[term]", query.strip()), ("per_page", limit), ("page", page),
                  ("order", "relevance"), *[("fields[]", field) for field in _FR_FIELDS]]
        if year_from is not None:
            params.append(("conditions[publication_date][gte]", f"{year_from:04d}-01-01"))
        if year_to is not None:
            params.append(("conditions[publication_date][lte]", f"{year_to:04d}-12-31"))
        if types:
            params.extend(("conditions[type][]", kind) for kind in dict.fromkeys(types))
        result = _envelope("federalregister", FEDERAL_REGISTER_API, query)
        result.update(page=page, next_page=None, total_reported=None, has_more=False)
        payload = await _json(self.fetcher, FEDERAL_REGISTER_API, params, _FR_GATE, result)
        if payload is None:
            return result
        records = payload.get("results")
        if not isinstance(records, list):
            result.update(status="error")
            result["errors"].append({"provider": "federalregister", "code": "invalid_records", "retryable": False})
            return result
        records = records[:limit]
        seen, invalid = set(), 0
        for row in records:
            record = _fr_record(row) if isinstance(row, dict) else None
            if record is None:
                invalid += 1
            elif record["id"] not in seen:
                seen.add(record["id"])
                result["results"].append(record)
        total_pages = _count(payload.get("total_pages"))
        has_more = bool(records) and total_pages is not None and page < total_pages
        pagination_known = (total_pages is not None and not (not records and page <= total_pages)
                            and not (records and (not total_pages or page > total_pages)))
        result.update(total_reported=_count(payload.get("count")), total_pages_reported=total_pages,
                      has_more=has_more, next_page=page + 1 if has_more else None,
                      returned_records=len(records), pagination_known=pagination_known)
        if not pagination_known:
            result.update(has_more=None, status="partial", next_page=None)
            result["warnings"].append("Pagination totals are missing or inconsistent; end of results is unknown.")
        if has_more and page >= 10000:
            result.update(next_page=None, pagination_limit_reached=True)
            result["warnings"].append("Client page limit reached; additional results may exist.")
        if invalid:
            result["warnings"].append(f"Skipped {invalid} malformed metadata record(s).")
        if not result["results"] and pagination_known:
            result["status"] = "partial" if invalid else "empty"
        elif invalid:
            result["status"] = "partial"
        return result
