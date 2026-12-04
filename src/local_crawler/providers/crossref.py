"""Keyless Crossref bibliographic search and DOI resolution.

Official API and current limits:
https://www.crossref.org/documentation/retrieve-metadata/rest-api/
https://www.crossref.org/documentation/retrieve-metadata/rest-api/tips-for-using-the-crossref-rest-api/
https://www.crossref.org/documentation/crossmark/version-control-corrections-and-retractions/

Crossref full-text links include subscription and TDM-only locations. A link is
never treated as proof of open access; current deposited license evidence is
kept separately, including which content version it covers.
"""

from __future__ import annotations

import asyncio
import json
import re
import threading
import time
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from html.parser import HTMLParser
from urllib.parse import quote, unquote, urlencode, urlsplit

from ..network import CrawlerNetworkError, normalize_url

API_URL = "https://api.crossref.org/works"
SOURCE = "crossref"
_DOI = re.compile(r"10\.\d{4,9}/[^\s]+", flags=re.ASCII)
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
_CC_PATH = re.compile(
    r"/licenses/(?:by|by-sa|by-nc|by-nd|by-nc-sa|by-nc-nd)/[1-4]\.0(?:/[a-z-]+)?/?$"
)
_WORK_RELATIONS = (
    "is-identical-to", "is-preprint-of", "has-preprint", "is-version-of", "has-version",
)
# Search asks only for the fields _record() reads: full items carry long reference lists.
_SEARCH_FIELDS = ",".join((
    "DOI", "title", "author", "published", "published-online", "published-print", "issued", "license",
    "link", "type", "URL", "abstract", "relation", "update-to", "container-title",
    "is-referenced-by-count", "page",
))
_MAX_ROWS = 100
_UPDATE_TYPES = {
    "addendum", "clarification", "correction", "corrigendum", "erratum", "expression_of_concern",
    "new_edition", "new_version", "partial_retraction", "removal", "retraction", "withdrawal",
}


class _Gate:
    """Crossref public-pool requests: serial, at least one second apart.

    A process-wide thread lock also works when tests/clients use several loops.
    Independent server processes still need an operator's shared rate policy.
    """

    def __init__(self):
        self.lock = threading.Lock()
        self.next_at = 0.0

    @asynccontextmanager
    async def turn(self):
        while not self.lock.acquire(blocking=False):
            await asyncio.sleep(0.05)
        try:
            await asyncio.sleep(max(0.0, self.next_at - time.monotonic()))
            yield
        finally:
            self.next_at = time.monotonic() + 1.0
            self.lock.release()


_API_GATE = _Gate()


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag.split(":")[-1] in {"script", "style"}:
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag.split(":")[-1] in {"script", "style"} and self.hidden:
            self.hidden -= 1

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def _text(value, max_chars=20000) -> str:
    if not isinstance(value, str):
        return ""
    parser = _Text()
    parser.feed(value[:100000])
    return " ".join(" ".join(parser.parts).split())[:max_chars]


def canonical_doi(identifier: str) -> str:
    """Accept explicit DOI forms without normalizing Unicode or suffix punctuation."""
    if not isinstance(identifier, str):
        raise ValueError("Crossref requires a DOI identifier.")
    raw = identifier.strip()
    if raw[:4].lower() == "doi:":
        raw = raw[4:]
    elif raw.lower().startswith(("http://", "https://")):
        parsed = urlsplit(raw)
        if (
            parsed.hostname not in {"doi.org", "dx.doi.org"}
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port is not None
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("Only an exact DOI resolver URL is accepted.")
        if re.search(r"%(?![0-9a-fA-F]{2})", parsed.path):
            raise ValueError("Malformed DOI URL escape.")
        raw = unquote(parsed.path.lstrip("/"))
    if (
        not 7 <= len(raw) <= 512
        or not _DOI.fullmatch(raw)
        or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in raw)
    ):
        raise ValueError("Crossref requires a valid DOI (10.xxxx/suffix).")
    return raw.translate(_ASCII_LOWER)


def _url(value) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return normalize_url(value)
    except ValueError:
        return None


def _date_parts(value) -> tuple[str | None, int | None]:
    if not isinstance(value, dict):
        return None, None
    groups = value.get("date-parts")
    if not isinstance(groups, list) or not groups or not isinstance(groups[0], list):
        return None, None
    parts = groups[0]
    if not 1 <= len(parts) <= 3 or any(type(part) is not int for part in parts):
        return None, None
    year = parts[0]
    if not 1 <= year <= 9999:
        return None, None
    try:
        date(year, parts[1] if len(parts) > 1 else 1, parts[2] if len(parts) > 2 else 1)
    except ValueError:
        return None, None
    return "-".join(
        f"{part:04d}" if index == 0 else f"{part:02d}" for index, part in enumerate(parts)
    ), year


def _open_license(url: str) -> bool:
    parsed = urlsplit(url)
    return (
        parsed.hostname in {"creativecommons.org", "www.creativecommons.org"}
        and parsed.port in {None, 80, 443}
        and bool(
            _CC_PATH.fullmatch(parsed.path.lower())
            or parsed.path.lower().rstrip("/")
            in {"/publicdomain/zero/1.0", "/publicdomain/mark/1.0"}
        )
    )


def _licenses(item: dict) -> list[dict]:
    licenses = item.get("license")
    if not isinstance(licenses, list):
        return []
    results = []
    now = datetime.now(UTC)
    for entry in licenses[:100]:
        if not isinstance(entry, dict) or not (url := _url(entry.get("URL"))):
            continue
        effective = True
        start = entry.get("start")
        if start is not None:
            effective = False
            if isinstance(start, dict):
                try:
                    if isinstance(start.get("date-time"), str):
                        parsed = datetime.fromisoformat(start["date-time"].replace("Z", "+00:00"))
                        if parsed.tzinfo is None:
                            parsed = parsed.replace(tzinfo=UTC)
                        effective = parsed <= now
                    else:
                        value, _ = _date_parts(start)
                        # License start dates must be complete; a year/month alone
                        # does not establish when an embargo actually ended.
                        effective = bool(
                            value and len(value) == 10 and date.fromisoformat(value) <= now.date()
                        )
                except (ValueError, TypeError, OverflowError):
                    pass
        version = entry.get("content-version") or "unspecified"
        results.append(
            {
                "url": url,
                "content_version": str(version)[:40],
                "effective_now": effective,
                "recognized_open_license": _open_license(url),
            }
        )
    return results


def work_relationships(item: dict, source_doi: str) -> list[dict]:
    """Keep exact DOI assertions separate from the identifiers of this record."""
    relations = item.get("relation")
    if not isinstance(relations, dict):
        return []
    evidence = []
    for relation in _WORK_RELATIONS:
        entries = relations.get(relation)
        if not isinstance(entries, list):
            continue
        for entry in entries[:100]:
            if not isinstance(entry, dict) or entry.get("id-type") != "doi":
                continue
            try:
                target = canonical_doi(entry.get("id"))
            except ValueError:
                continue
            asserted_by = entry.get("asserted-by")
            if target != source_doi and asserted_by in ("subject", "object"):
                evidence.append({"provider": SOURCE, "type": relation, "source_doi": source_doi,
                                 "target_doi": target, "asserted_by": asserted_by})
    return evidence


def _publication_updates(item, doi, endpoint, retrieved_at):
    updates = item.get("update-to")
    if not isinstance(updates, list):
        return [], []
    relations, unresolved = [], []
    for entry in updates[:100]:
        if not isinstance(entry, dict):
            continue
        update_type = _text(entry.get("type"), 100)
        if update_type not in _UPDATE_TYPES:
            continue
        try:
            target = canonical_doi(entry.get("DOI"))
        except ValueError:
            continue
        evidence = {
            "provider": SOURCE, "record_id": f"doi:{doi}", "metadata_endpoint": endpoint,
            "retrieved_at": retrieved_at, "field": "update-to", "type": update_type,
        }
        updated, _ = _date_parts(entry.get("updated"))
        if updated:
            evidence["update_published_at"] = updated
        for original, output in (("source", "asserted_by"), ("label", "label")):
            if value := _text(entry.get(original), 100):
                evidence[output] = value
        if type(entry.get("record-id")) is int:
            evidence["assertion_record_id"] = entry["record-id"]
        if target == doi:
            # Some Retraction Watch assertions repeat the record's own DOI.
            # Preserve the claim without assigning a role or creating an edge.
            unresolved.append(evidence | {"assertion_status": "unresolved_self_reference",
                                          "reported_doi": target})
        else:
            relations.append(evidence | {"relationship": "updates",
                                         "source_identifiers": {"doi": doi},
                                         "target_identifiers": {"doi": target}})
    return relations, unresolved


def _record(item: dict, endpoint: str) -> dict | None:
    try:
        doi = canonical_doi(item.get("DOI"))
    except ValueError:
        return None
    title_values = item.get("title")
    title = _text(title_values[0], 2000) if isinstance(title_values, list) and title_values else ""
    if not title:
        return None
    authors = []
    author_values = item.get("author") if isinstance(item.get("author"), list) else []
    for author in author_values[:200]:
        if not isinstance(author, dict):
            continue
        full_name = " ".join(str(author.get(key) or "") for key in ("given", "family"))
        name = _text(full_name.strip() or author.get("name") or author.get("literal"), 500)
        if name:
            authors.append(name)
    published_at, year = None, None
    date_source = None
    for field in ("published", "published-online", "published-print", "issued"):
        published_at, year = _date_parts(item.get(field))
        if published_at:
            date_source = field
            break
    license_evidence = _licenses(item)
    active_open = [
        entry
        for entry in license_evidence
        if entry["effective_now"]
        and entry["recognized_open_license"]
        and entry["content_version"] in {"vor", "am", "unspecified"}
    ]
    fulltext = []
    seen = set()
    links = item.get("link") if isinstance(item.get("link"), list) else []
    for link in links[:100]:
        if not isinstance(link, dict) or not (url := _url(link.get("URL"))) or url in seen:
            continue
        seen.add(url)
        mime = str(link.get("content-type") or "").lower()
        format_name = (
            "pdf"
            if mime == "application/pdf"
            else "xml"
            if "xml" in mime
            else "html"
            if mime == "text/html"
            else "unknown"
        )
        version = _text(link.get("content-version"), 40) or "unspecified"
        compatible = next(
            (
                entry
                for entry in active_open
                if entry["content_version"] == "unspecified" or entry["content_version"] == version
            ),
            None,
        )
        location = {
            "url": url,
            "format": format_name,
            "source": SOURCE,
            "access": "open" if compatible else "unknown",
            "content_version": version,
            "intended_application": _text(link.get("intended-application"), 100) or None,
        }
        if compatible:
            location["license"] = compatible["url"]
        fulltext.append(location)
    identifiers = {"doi": doi}
    retrieved_at = datetime.now(UTC).isoformat()
    venue_values = item.get("container-title")
    venue = (_text(venue_values[0], 300) if isinstance(venue_values, list) and venue_values
             and isinstance(venue_values[0], str) else "")
    cited_by = item.get("is-referenced-by-count")
    result = {
        "id": f"doi:{doi}",
        "title": title,
        "work_type": _text(item.get("type"), 100) or None,
        "authors": authors,
        "authors_truncated": len(author_values) > 200,
        "abstract": _text(item.get("abstract")) or None,
        "published_at": published_at,
        "year": year,
        "doi": doi,
        "identifiers": identifiers,
        "landing_url": _url(item.get("URL")) or f"https://doi.org/{quote(doi, safe='/')}",
        "fulltext_urls": fulltext,
        "open_access": True if active_open else None,
        "source_engine": SOURCE,
        "provenance": {
            "source": SOURCE,
            "record_id": doi,
            "endpoint": endpoint,
            "retrieved_at": retrieved_at,
            "publication_date_field": date_source,
            "work_type_field": "type",
            "license_evidence": license_evidence,
            "access_basis": "Deposited license metadata; full-text availability was not fetched or verified.",
        },
    }
    if venue:
        result["venue"] = venue
    if page := _text(item.get("page"), 40):
        result["page_range"] = page
    if type(cited_by) is int and 0 <= cited_by < 10**9:
        result["cited_by"] = cited_by
    if relationships := work_relationships(item, doi):
        result["work_relationships"] = relationships
    updates, unresolved_updates = _publication_updates(item, doi, endpoint, retrieved_at)
    if updates:
        result["publication_update_relations"] = updates
    if unresolved_updates:
        result["publication_status_claims"] = unresolved_updates
    return result


def _validate(query: str, limit: int, year_from: int | None, year_to: int | None):
    if (
        not isinstance(query, str)
        or not 1 <= len(query.strip()) <= 500
        or any(ord(c) < 32 for c in query)
    ):
        raise ValueError("query must contain 1 to 500 characters without control characters.")
    if type(limit) is not int or not 1 <= limit <= _MAX_ROWS:
        raise ValueError(f"limit must be an integer from 1 to {_MAX_ROWS}.")
    for year in (year_from, year_to):
        if year is not None and (type(year) is not int or not 1 <= year <= 9999):
            raise ValueError("year bounds must be integers from 1 to 9999.")
    if year_from is not None and year_to is not None and year_from > year_to:
        raise ValueError("year_from must not exceed year_to.")


class CrossrefProvider:
    def __init__(self, fetcher, contact_email: str = ""):
        self.fetcher = fetcher
        if contact_email and (
            len(contact_email) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", contact_email)
        ):
            raise ValueError("contact_email must be a valid configured email address.")
        self.contact_email = contact_email

    def _envelope(self, results=(), warnings=(), status="ok", **extra):
        return {
            "results": list(results),
            "warnings": list(warnings),
            "source_engine": SOURCE,
            "status": status,
            "auth_mode": "polite" if self.contact_email else "anonymous",
            **extra,
        }

    async def _get(self, url: str):
        try:
            async with _API_GATE.turn():
                response = await self.fetcher.fetch(url, respect_robots=False, scope_prefix=API_URL)
            payload = json.loads(response.content)
            if (
                not isinstance(payload, dict)
                or payload.get("status") != "ok"
                or not isinstance(payload.get("message"), dict)
            ):
                return None, self._envelope(
                    warnings=["Crossref returned an invalid metadata envelope."], status="error"
                )
            return payload["message"], None
        except CrawlerNetworkError as exc:
            code = exc.status_code
            detail = f" (HTTP {code})" if isinstance(code, int) else ""
            return None, self._envelope(
                warnings=[
                    f"Crossref request failed{detail}; other sources may still be available."
                ],
                status="error",
                error_code=f"http_{code}" if code else "network_error",
            )
        except (ValueError, UnicodeError, TypeError):
            return None, self._envelope(
                warnings=["Crossref returned unreadable JSON metadata."], status="error"
            )

    async def search(
        self,
        query: str,
        limit: int = 10,
        year_from: int | None = None,
        year_to: int | None = None,
        open_access_only: bool = False,
    ) -> dict:
        _validate(query, limit, year_from, year_to)
        if not isinstance(open_access_only, bool):
            raise ValueError("open_access_only must be a boolean.")
        params = {"query": query.strip(), "select": _SEARCH_FIELDS,
                  "rows": min(limit * 3, _MAX_ROWS) if open_access_only else limit}
        filters = []
        if year_from is not None:
            filters.append(f"from-pub-date:{year_from:04d}-01-01")
        if year_to is not None:
            filters.append(f"until-pub-date:{year_to:04d}-12-31")
        if open_access_only:
            filters.append("has-license:true")
        if filters:
            params["filter"] = ",".join(filters)
        if self.contact_email:
            params["mailto"] = self.contact_email
        message, error = await self._get(API_URL + "?" + urlencode(params))
        if error:
            return error
        if not isinstance(message.get("items"), list):
            return self._envelope(
                warnings=["Crossref response has no items array."], status="error"
            )
        results = []
        skipped = 0
        for item in message["items"][:_MAX_ROWS]:
            record = _record(item, API_URL) if isinstance(item, dict) else None
            if record is None:
                skipped += 1
                continue
            year = record["year"]
            if (
                (year_from is not None and (year is None or year < year_from))
                or (year_to is not None and (year is None or year > year_to))
                or (open_access_only and record["open_access"] is not True)
            ):
                continue
            results.append(record)
            if len(results) >= limit:
                break
        warnings = [f"Crossref omitted {skipped} malformed records."] if skipped else []
        if open_access_only:
            warnings.append(
                "Crossref open-access filtering uses current recognized deposited licenses; this is incomplete and does not verify full-text availability."
            )
        return self._envelope(results, warnings)

    async def resolve(self, identifier: str) -> dict:
        doi = canonical_doi(identifier)
        endpoint = API_URL + "/" + quote(doi, safe="")
        url = endpoint + (
            "?" + urlencode({"mailto": self.contact_email}) if self.contact_email else ""
        )
        item, error = await self._get(url)
        if error:
            return error
        record = _record(item, endpoint)
        if record is None or record["doi"] != doi:
            return self._envelope(
                warnings=["Crossref did not return the requested DOI record."], status="error"
            )
        return self._envelope([record])
