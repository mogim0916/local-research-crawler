"""Provider records linked to captures: what a search said about a work, kept as a claim beside the page itself."""

from __future__ import annotations

import copy
import json
import re
import threading
import time
from collections import OrderedDict
from pathlib import Path
from urllib.parse import urlsplit

from .network import normalize_url
from .scholarly import canonical_doi

_CITATION_TTL_SECONDS = 300
_CITATION_MAX_URLS = 256
_CITATION_MAX_BYTES = 64 * 1024
_BIBLIOGRAPHIC_FIELDS = (
    "id", "title", "authors", "authors_truncated", "year", "published_at", "date_precision",
    "identifiers", "doi", "source_engine", "sources", "provenance", "issuing_agencies", "landing_url",
    "authors_display",
)


def bibliographic_snapshot(record: dict) -> dict:
    snapshot = {key: copy.deepcopy(record[key]) for key in _BIBLIOGRAPHIC_FIELDS if key in record}
    # Compact author display strings are not complete, structured author lists.
    if isinstance(snapshot.get("authors"), str):
        snapshot["authors_display"] = snapshot.pop("authors")
    return snapshot


def _bibliographic_fingerprint(record: dict) -> str:
    return json.dumps({key: record.get(key) for key in
                       ("id", "title", "authors", "authors_display", "authors_truncated", "year",
                        "published_at", "identifiers", "doi")}, sort_keys=True, ensure_ascii=False)


def _identity_claims(record: dict) -> dict[str, set]:
    ids = {key: {str(value)} for key, value in (record.get("identifiers") or {}).items() if value}
    dois = [record.get("doi"), (record.get("identifiers") or {}).get("doi")]
    dois.extend(item.get("raw") for item in record.get("doi_observations") or []
                if isinstance(item, dict))
    identifier = record.get("id") or ""
    if isinstance(identifier, str) and ":" in identifier:
        kind, value = identifier.split(":", 1)
        if kind == "doi":
            dois.append(value)
        elif kind in {"pmid", "pmcid", "arxiv"}:
            ids.setdefault(kind, set()).add(value)
    # Replace the raw DOI entry rather than considering equivalent resolver URLs
    # and bare DOI strings conflicting claims. Other stable identifiers stay exact.
    if any(isinstance(value, str) and value for value in dois):
        normalized_dois = set()
        for value in dois:
            if isinstance(value, str) and value:
                try:
                    normalized_dois.add(canonical_doi(value))
                except ValueError:
                    normalized_dois.add(value)
        ids["doi"] = normalized_dois
    return ids


def _identity_conflicts(left: dict, right: dict) -> bool:
    a, b = _identity_claims(left), _identity_claims(right)
    return (bool(left.get("doi_ambiguous") or right.get("doi_ambiguous"))
            or any(len(values) > 1 for values in (*a.values(), *b.values()))
            or any(a[key] != b[key] for key in a.keys() & b.keys()))


_BIBLIOGRAPHIC_PROVENANCE = {
    "title": "title_provenance", "authors": "author_provenance", "year": "year_provenance",
    "identifiers": "identity_provenance", "published_at": "date_provenance",
    "document_date": "date_provenance",
}


def inject_bibliographic_field(page: dict, field: str, value, provenance) -> None:
    """Remember exactly what was added and what it replaced, across sessions."""
    provenance_field = _BIBLIOGRAPHIC_PROVENANCE[field]
    tracked = [field, provenance_field]
    if field == "authors":
        tracked.append("authors_truncated")
    elif field == "published_at":
        tracked.append("date_precision")
    page.setdefault("bibliographic_injections", {})[field] = {
        "value": copy.deepcopy(value),
        "previous": {key: {"present": key in page, "value": copy.deepcopy(page.get(key))}
                     for key in tracked},
    }
    page[field] = copy.deepcopy(value)
    page[provenance_field] = copy.deepcopy(provenance)


def _withdraw_bibliographic_injections(page: dict) -> dict:
    """Withdraw only unchanged injected values; intrinsic or edited values stay.

    Older caches predate the marker. Their provenance and retained provider
    claim must both agree before considering a field provider-injected.
    """
    page = copy.deepcopy(page)
    markers = page.get("bibliographic_injections") or {}
    prior = page.get("bibliographic_source") or {}
    for field, provenance_field in _BIBLIOGRAPHIC_PROVENANCE.items():
        marker = markers.get(field)
        if marker:
            if marker.get("withdrawn") or field not in page or page[field] != marker.get("value"):
                continue
            for key, previous in marker["previous"].items():
                if previous["present"]:
                    page[key] = copy.deepcopy(previous["value"])
                else:
                    page.pop(key, None)
            marker["withdrawn"] = True
        else:
            provenance = page.get(provenance_field)
            structured = (isinstance(provenance, dict)
                          and provenance.get("basis") in {"exact_url", "resolved_identifier"})
            legacy_title = (field == "title" and isinstance(provenance, str)
                            and re.fullmatch(r"Resolved scholarly metadata(?: \([^\r\n)]{1,200}\))?", provenance))
            if not structured and not legacy_title:
                continue
            claim = prior.get(field)
            if field == "identifiers":
                claim = dict(claim or {})
                if prior.get("doi"):
                    claim.setdefault("doi", prior["doi"])
            elif field == "year" and not claim and re.fullmatch(r"\d{4}", str(prior.get("published_at"))):
                claim = int(prior["published_at"])
            elif field == "document_date":
                claim = prior.get("published_at")
            if claim in (None, [], {}, "") or page.get(field) != claim:
                continue
            if field in {"published_at", "document_date"}:
                semantics = provenance.get("date_semantics") if structured else None
                if (field == "document_date") != (semantics == "document_date"):
                    continue
            if field == "title":
                page[field] = page.get("title_before_bibliographic_link")
            elif field == "authors":
                page[field] = []
                if page.get("authors_truncated") == prior.get("authors_truncated"):
                    page.pop("authors_truncated", None)
            elif field == "published_at":
                page[field] = None
                if page.get("date_precision") == prior.get("date_precision"):
                    page.pop("date_precision", None)
            else:
                page.pop(field, None)
            page.pop(provenance_field, None)
        if field == "title" and not page.get("title"):
            final_url = page.get("final_url") or page.get("url") or ""
            page["title"] = Path(urlsplit(final_url).path).name or final_url
            page["title_provenance"] = "url_filename_fallback"
    return page


def _with_bibliography(page: dict, record: dict | None, *, link_status: str = "exact_url") -> dict:
    if not record:
        if link_status in {"ambiguous_url", "identity_conflict"}:
            return dict(_withdraw_bibliographic_injections(page),
                        bibliographic_link={"status": link_status, "verified": False})
        return page
    page = copy.deepcopy(page)
    snapshot = bibliographic_snapshot(record)
    prior = page.get("bibliographic_source")
    # Intrinsic identity outranks a provider claim that this capture rejected.
    # Reuse the marker/legacy withdrawal rules to exclude provider-injected IDs
    # without discarding original DOI observations or explicit document IDs.
    withdrawn = _withdraw_bibliographic_injections(page)
    intrinsic = dict(withdrawn)
    identity_source = page.get("identity_provenance")
    if (isinstance(identity_source, dict)
            and identity_source.get("basis") in {"exact_url", "resolved_identifier"}):
        # Edited provider fields are preserved for display, but they are not
        # promoted to intrinsic evidence merely because their value changed.
        intrinsic.pop("identifiers", None)
    intrinsic_conflict = _identity_conflicts(intrinsic, record)
    intrinsic_match = (bool(_identity_claims(intrinsic).keys() & _identity_claims(record).keys())
                       and not intrinsic_conflict)
    provider_conflict = (_identity_conflicts(page, record)
                         or bool(prior and _identity_conflicts(prior, record)))
    identity_conflict = intrinsic_conflict or (provider_conflict and not intrinsic_match)
    if intrinsic_match and provider_conflict:
        # Keep old claims as evidence, but retire any unchanged injected values
        # that disagree with the identity now explicitly established by the body.
        page = withdrawn
    if prior and _bibliographic_fingerprint(prior) != _bibliographic_fingerprint(snapshot):
        page["bibliographic_link"] = {"status": "identity_conflict" if identity_conflict
                                     else "conflicting_session_metadata", "verified": False}
        conflict = {"field": "bibliographic_source", "document": prior, "provider": snapshot}
        if conflict not in page.setdefault("bibliographic_conflicts", []):
            page["bibliographic_conflicts"].append(conflict)
        if identity_conflict:
            page = _withdraw_bibliographic_injections(page)
        return page
    page["bibliographic_source"] = snapshot
    page["bibliographic_link"] = {"status": link_status, "verified": False}
    conflicts = list(page.get("bibliographic_conflicts") or [])
    provenance = record.get("provenance") or []
    provenance = [provenance] if isinstance(provenance, dict) else provenance
    provenance = [item for item in provenance if isinstance(item, dict)]
    date_semantics = next((item["date_semantics"] for item in provenance
                           if item.get("date_semantics")), "publication_date")
    source = {"source_engine": record.get("source_engine"), "sources": record.get("sources", []),
              "basis": link_status, "verified": False}
    ids = dict(record.get("identifiers") or {})
    if record.get("doi"):
        ids.setdefault("doi", record["doi"])
    values = {"title": record.get("title"), "authors": snapshot.get("authors"),
              "year": record.get("year"), "identifiers": ids}
    published = record.get("published_at")
    year_only = isinstance(published, str) and bool(re.fullmatch(r"\d{4}", published))
    if year_only:
        values["year"] = values["year"] or int(published)
    elif date_semantics == "document_date":
        values["document_date"] = record.get("published_at")
    else:
        values["published_at"] = record.get("published_at")
    for field, value in values.items():
        if value in (None, [], {}, ""):
            continue
        if field == "authors" and (not isinstance(value, list)
                                    or not all(isinstance(name, str) for name in value)):
            continue
        claims = [item[field] for item in provenance if item.get(field) not in (None, [], {}, "")]
        if any(claim != value for claim in claims):
            conflict = {"field": field, "provider": value, "provider_claims": claims}
            if conflict not in conflicts:
                conflicts.append(conflict)
            # Keep the resolver's selected claim, with all disagreeing provider claims.
            # This does not equate or merge names (e.g. initials versus full names).
        current = page.get(field)
        if field == "title" and not identity_conflict:
            final_url = page.get("final_url") or page.get("url") or ""
            placeholder = (current in {page.get("url"), final_url}
                           or page.get("title_provenance") in (
                               "url_filename_fallback", "document_number_display_label")
                           or (not page.get("title_provenance")
                               and current == Path(urlsplit(final_url).path).name))
            if current and placeholder:
                page["title_before_bibliographic_link"] = current
                current = None
        if field == "year" and not current and isinstance(page.get("published_at"), str):
            match = re.match(r"^(\d{4})(?:-|$)", page["published_at"])
            if match and int(match[1]) != value:
                current = int(match[1])
        equivalent_ids = (field == "identifiers" and isinstance(current, dict)
                          and _identity_claims({"identifiers": current})
                          == _identity_claims({"identifiers": value}))
        if current not in (None, [], {}, "") and current != value and not equivalent_ids:
            conflict = {"field": field, "document": current, "provider": value}
            if conflict not in conflicts:
                conflicts.append(conflict)
        elif not identity_conflict and current in (None, [], {}, ""):
            inject_bibliographic_field(page, field, value, source | ({"date_semantics": date_semantics,
                                               "date_precision": "year" if field == "year" else
                                               record.get("date_precision")}
                                             if field in {"year", "published_at", "document_date"} else {}))
            if field == "authors" and record.get("authors_truncated") is True:
                page["authors_truncated"] = True
            if field == "published_at" and record.get("date_precision"):
                page["date_precision"] = record["date_precision"]
    if identity_conflict:
        page = _withdraw_bibliographic_injections(page)
        page["bibliographic_link"]["status"] = "identity_conflict"
    if conflicts:
        page["bibliographic_conflicts"] = conflicts
    # Provider metadata is a claim, never a manual verification of the capture.
    if not isinstance(page.get("quality"), dict):
        page["quality"] = {}
    if page["quality"].get("bibliographic_metadata_verified") is True:
        page["quality"]["bibliographic_metadata_verified_before_link"] = True
    page["quality"]["bibliographic_metadata_verified"] = False
    return page


def _monotonic() -> float:
    return time.monotonic()


class CitationRegistry(OrderedDict):
    """Records by the exact address a search gave for them: {url: (expires, record, or None when they disagree)}.

    Process-local handoff only: a bare URL in another service proves no bibliography. Pages are linked in
    worker threads while searches add records.
    """

    def __init__(self, *args):
        self._lock = threading.RLock()
        super().__init__(*args)

    def remember(self, results: list[dict]) -> None:
        with self._lock:
            now = _monotonic()
            for url in [url for url, (expires, _) in self.items() if expires <= now]:
                del self[url]
            for record in results:
                if isinstance(record, dict):
                    self._add(record, now + _CITATION_TTL_SECONDS)

    def _add(self, record: dict, expires: float) -> None:
        snapshot = bibliographic_snapshot(record)
        if len(json.dumps(snapshot, ensure_ascii=False).encode("utf-8")) > _CITATION_MAX_BYTES:
            return
        urls = [record.get("landing_url"), record.get("fulltext_url"), record.get("url")]
        urls.extend(item.get("url") for item in record.get("fulltext_urls") or [] if isinstance(item, dict))
        for url in urls:
            if not isinstance(url, str) or len(url) > 4096:
                continue
            try:
                normalize_url(url)  # Validation only; registry matching remains exact.
            except ValueError:
                continue
            previous = self.get(url)
            if previous and (previous[1] is None or _bibliographic_fingerprint(previous[1])
                             != _bibliographic_fingerprint(snapshot)):
                self[url] = expires, None  # Ambiguous until expiry, never inferred across works.
            else:
                self[url] = expires, copy.deepcopy(snapshot)
            self.move_to_end(url)
            while len(self) > _CITATION_MAX_URLS:
                self.popitem(last=False)

    def find(self, url: str) -> tuple[dict | None, str]:
        with self._lock:
            entry = self.get(url)
            if entry is None:
                return None, "unlinked"
            if entry[0] <= _monotonic():
                del self[url]
                return None, "unlinked"
            return copy.deepcopy(entry[1]), "exact_url" if entry[1] is not None else "ambiguous_url"

    def link(self, page: dict, record: dict | None, status: str) -> dict:
        """The page with the requested address's record, unless the final address belongs to another work."""
        final_url = page.get("final_url")
        if final_url and final_url != page.get("url"):
            final_record, final_status = self.find(final_url)
            requested_record = record or page.get("bibliographic_source")
            conflict = requested_record and final_record and _identity_conflicts(requested_record, final_record)
            if final_status == "ambiguous_url" or conflict:
                status = "ambiguous_url" if final_status == "ambiguous_url" else "identity_conflict"
                page = copy.deepcopy(page)
                conflicts = page.setdefault("bibliographic_conflicts", [])
                evidence = {"field": "redirect_identity", "final_url": final_url,
                            "requested": bibliographic_snapshot(requested_record) if requested_record else None,
                            "final": final_record, "final_status": final_status}
                if evidence not in conflicts:
                    conflicts.append(evidence)
                return _with_bibliography(page, None, link_status=status)
        return _with_bibliography(page, record, link_status=status)
