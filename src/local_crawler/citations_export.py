"""Bounded citation rendering without network access or guessed bibliography.

The optional acquisition wrapper accepts application callbacks. This module
never fetches arbitrary URLs, opens archive files, or imports the service.
"""

from __future__ import annotations

import calendar
import copy
import hashlib
import inspect
import json
import re
from collections import Counter
from datetime import datetime

MAX_ITEMS = 50
MAX_BYTES = 256 * 1024
_MIME = {"bibtex": "application/x-bibtex", "ris": "application/x-research-info-systems",
         "csl_json": "application/vnd.citationstyles.csl+json"}


def _text(value):
    return " ".join(value.split()) if isinstance(value, str) else ""


def _date(record):
    value = record.get("published_at")
    if isinstance(value, str) and re.match(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T", value):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00")).date().isoformat()
        except ValueError:
            value = None
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}(?:-[0-9]{2}){0,2}", value):
        parts = [int(part) for part in value.split("-")]
        if (1 <= parts[0] <= 9999 and (len(parts) < 2 or 1 <= parts[1] <= 12)
                and (len(parts) < 3 or 1 <= parts[2] <= calendar.monthrange(*parts[:2])[1])):
            precision = record.get("date_precision")
            return parts[:1] if precision == "year" else parts[:2] if precision == "month" else parts
    year = record.get("year")
    return [year] if isinstance(year, int) and not isinstance(year, bool) and 1 <= year <= 9999 else []


def _doi(record):
    from .scholarly import canonical_doi
    identifiers = record.get("identifiers")
    raw_doi = identifiers.get("doi") if isinstance(identifiers, dict) else None
    values = [record.get("doi"), *(raw_doi if isinstance(raw_doi, list) else [raw_doi])]
    found = set()
    for value in values:
        if isinstance(value, str) and value:
            try:
                found.add(canonical_doi(value))
            except ValueError:
                pass
    return found


def _identities(record):
    from .scholarly import normalize_identifier
    found = {"doi": _doi(record)}
    ids = record.get("identifiers")
    if isinstance(ids, dict):
        for kind, value in ids.items():
            if kind == "doi":
                continue
            values = value if isinstance(value, list) else [value]
            for offered in values:
                try:
                    normalized = normalize_identifier(f"{kind}:{offered}")
                    actual, identifier = normalized.split(":", 1)
                    found.setdefault(actual, set()).add(identifier)
                except (ValueError, TypeError):
                    pass
    # Original page DOI observations may contain more than one stable identity.
    for value in record.get("dois", []) if isinstance(record.get("dois"), list) else []:
        found["doi"].update(_doi({"doi": value}))
    for observation in record.get("doi_observations") or []:
        if isinstance(observation, dict):
            found["doi"].update(_doi({"doi": observation.get("raw")}))
    identifier = record.get("id")
    if isinstance(identifier, str) and ":" in identifier:
        try:
            kind, value = normalize_identifier(identifier).split(":", 1)
            found.setdefault(kind, set()).add(value)
        except ValueError:
            pass
    return {key: value for key, value in found.items() if value}


def _conflicting(left, right):
    a, b = _identities(left), _identities(right)
    return (any(len(values) > 1 for values in (*a.values(), *b.values()))
            or any(a[key].isdisjoint(b[key]) for key in a.keys() & b.keys()))


def ambiguous(record):
    """Conservative identity guard; author spelling alone is not identity evidence."""
    if not isinstance(record, dict):
        return True
    link = record.get("bibliographic_link")
    link_status = link.get("status") if isinstance(link, dict) else link
    if (record.get("identity_conflict") or record.get("ambiguous_url") or record.get("doi_ambiguous")
            or record.get("status") in {"ambiguous", "identity_conflict", "ambiguous_url"}
            or link_status in {
                "identity_conflict", "ambiguous_url"}):
        return True
    if _conflicting(record, record):
        return True
    source = record.get("bibliographic_source")
    if isinstance(source, dict):
        if _conflicting(record, source):
            return True
    if link_status == "conflicting_session_metadata":
        # A rejected old claim for another work must not be promoted. A shared
        # stable identity can, however, support mere author/title spelling drift.
        if not isinstance(source, dict) or not (_identities(record).keys() & _identities(source).keys()):
            return True
    return False


def _bib_escape(value):
    escaped = {"\\": r"\textbackslash{}", "{": r"\{", "}": r"\}", "%": r"\%",
               "&": r"\&", "#": r"\#", "_": r"\_", "$": r"\$", "~": r"\textasciitilde{}",
               "^": r"\textasciicircum{}"}
    return "".join(escaped.get(char, char) for char in _text(value))


def _authors(record):
    result = []
    authors = record.get("authors")
    for author in authors if isinstance(authors, list) else []:
        if isinstance(author, str) and _text(author):
            result.append({"literal": _text(author)})
        elif isinstance(author, dict):
            # Structured names are copied only when the source explicitly gives them.
            fields = {key: _text(author[key]) for key in ("literal", "family", "given", "suffix",
                      "dropping-particle", "non-dropping-particle") if _text(author.get(key))}
            if fields.get("literal") or fields.get("family"):
                result.append(fields)
    return result


def _literal(author):
    return author.get("literal") or " ".join(author.get(k, "") for k in ("given", "family", "suffix")).strip()


def _claims(record):
    provenance = record.get("provenance") or []
    if isinstance(provenance, dict):
        provenance = [provenance]
    return [claim for claim in provenance if isinstance(claim, dict)] if isinstance(provenance, list) else []


def _metadata_conflicts(record, *additional):
    """Keep selected values and exact nonempty claims, as the linking service does."""
    conflicts = []
    for source in (record, *additional):
        if not isinstance(source, dict):
            continue
        for key in ("bibliographic_conflicts", "conflicts"):
            raw = source.get(key)
            for conflict in raw if isinstance(raw, list) else [raw] if raw else []:
                if conflict not in conflicts:
                    conflicts.append(copy.deepcopy(conflict))
    for field in ("title", "authors", "year", "published_at", "landing_url", "work_type", "venue"):
        values = []
        for claim in _claims(record):
            value = (claim.get("venue") or claim.get("journal")) if field == "venue" else claim.get(field)
            if value not in (None, [], {}, ""):
                values.append(value)
        selected = (record.get("venue") or record.get("journal")) if field == "venue" else record.get(field)
        if any(value != selected for value in values):
            conflict = {"field": field, "provider": selected, "provider_claims": values}
            if conflict not in conflicts:
                conflicts.append(copy.deepcopy(conflict))
    return conflicts


def _claim_source(claim):
    return {key: copy.deepcopy(claim[key]) for key in (
        "source_engine", "record_id", "id", "identifiers", "doi", "landing_url") if claim.get(key)}


def _venue(record, report):
    """A merged venue needs an explicit DOI-matched claim, never guessed attribution."""
    venue = _text(record.get("venue") or record.get("journal"))
    if not venue:
        return ""
    dois = _doi(record)
    claims = _claims(record)
    sources = [_claim_source(claim) for claim in claims
               if _text(claim.get("venue") or claim.get("journal")) == venue
               and len(dois) == 1 and _doi(claim) == dois]
    basis = "provenance_claim"
    if not sources:
        # A single provider record itself is a claim. Normalized provenance may
        # omit venue; this fallback must never attribute fields on merged records.
        merged = (len(claims) > 1 or (record.get("merged_record_count") or 1) > 1
                  or len(record.get("sources") or []) > 1)
        same_provider = not claims or (
            _doi(claims[0]) == dois and not (claims[0].get("venue") or claims[0].get("journal"))
            and claims[0].get("source_engine") == record.get("source_engine")
            and claims[0].get("landing_url") == record.get("landing_url"))
        if len(dois) == 1 and not merged and same_provider:
            sources = [_claim_source(record)]
            basis = "single_provider_record"
    if sources:
        report["venue"] = {"status": "exported", "value": venue, "basis": basis, "sources": sources}
        return venue
    report["venue"] = {"status": "omitted", "value": venue,
                       "reason": "No DOI-matched source claim supplies this venue."}
    return ""


def _suffix(index):
    result = ""
    while True:
        result = chr(97 + index % 26) + result
        index = index // 26 - 1
        if index < 0:
            return result


def render_citations(records, format="bibtex"):
    if format not in _MIME:
        raise ValueError("format must be bibtex, ris, or csl_json.")
    if not isinstance(records, list) or not 1 <= len(records) <= MAX_ITEMS:
        raise ValueError("items must contain 1 to 50 records.")
    prepared, reports = [], []
    for index, raw in enumerate(records):
        report = {"index": index, "status": "ambiguous" if ambiguous(raw) else "empty",
                  "provenance": copy.deepcopy(raw.get("provenance", [])) if isinstance(raw, dict) else [],
                  "conflicts": _metadata_conflicts(raw) if isinstance(raw, dict) else []}
        if isinstance(raw, dict):
            report["source"] = {key: copy.deepcopy(raw[key]) for key in (
                "id", "url", "final_url", "landing_url", "fetched_at", "retrieved_at", "content_sha256", "sha256") if raw.get(key)}
            if raw.get("acquisition_warnings"):
                report["acquisition_warnings"] = list(raw["acquisition_warnings"])
        reports.append(report)
        if report["status"] == "ambiguous" or not _text(raw.get("title")):
            continue
        record = copy.deepcopy(raw)
        basis = record.get("metadata_basis", "page_extracted_unverified")
        date, authors = _date(record), _authors(record)
        doi = next(iter(_doi(record)), "")
        identity = doi or _text(record.get("id")) or _text(record.get("landing_url") or record.get("url"))
        identity = identity or _text(record.get("title"))
        key = "ref" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:12]
        report.update(status="exported", metadata_basis=basis,
                      provenance=copy.deepcopy(record.get("provenance", [])))
        if record.get("authors_truncated") or record.get("authors_display"):
            report["authors_incomplete"] = True
        prepared.append((record, report, date, authors, doi, key))
    counts = Counter(row[-1] for row in prepared)
    used = Counter()
    chunks, csl = [], []
    for record, report, date, authors, doi, base in prepared:
        key = base + (_suffix(used[base]) if counts[base] > 1 else "")
        used[base] += 1
        report["citation_key"] = key
        unverified = report["metadata_basis"] == "page_extracted_unverified"
        work_type = record.get("work_type") or record.get("document_type")
        article = not unverified and work_type in {"article", "journal-article", "ART"}
        title = _text(record.get("title"))
        venue = _venue(record, report)
        url = _text(record.get("landing_url") or record.get("url"))
        note = "Metadata basis: " + str(report["metadata_basis"])
        if report.get("authors_incomplete"):
            note += "; author list may be incomplete"
        if report.get("venue", {}).get("status") == "omitted":
            note += "; Venue omitted: " + report["venue"]["reason"]
        if format == "bibtex":
            fields = [("title", title)]
            if authors:
                # Extra braces keep names literal, including organizations and 'and'.
                fields.append(("author", " and ".join("{" + _bib_escape(_literal(a)) + "}" for a in authors)))
            fields += [("year", str(date[0]) if date else ""),
                       ("date", "-".join(f"{v:04d}" if i == 0 else f"{v:02d}" for i, v in enumerate(date))), ("journal", venue),
                       ("doi", doi), ("url", url), ("publisher", _text(record.get("publisher"))),
                       ("note", note)]
            body = ",\n".join("  " + name + " = {" + (value if name == "author" else _bib_escape(value)) + "}"
                               for name, value in fields if value)
            chunks.append("@" + ("article" if article else "misc") + "{" + key + ",\n" + body + "\n}")
        elif format == "ris":
            fields = [("TY", "JOUR" if article else "ELEC" if unverified else "GEN"),
                      ("ID", key), ("TI", title)]
            fields += [("AU", _literal(a)) for a in authors]
            fields += [("PY", "/".join(f"{v:04d}" if i == 0 else f"{v:02d}" for i, v in enumerate(date))),
                       ("JO", venue), ("DO", doi), ("UR", url), ("PB", _text(record.get("publisher"))), ("N1", note)]
            chunks.append("\n".join(tag + "  - " + _text(value) for tag, value in fields if value) + "\nER  -")
        else:
            item = {"id": key, "type": "article-journal" if article else "webpage" if unverified else "article",
                    "title": title, "note": note}
            for name, value in (("author", authors), ("DOI", doi), ("URL", url), ("container-title", venue),
                                ("publisher", _text(record.get("publisher")))):
                if value:
                    item[name] = value
            if date:
                item["issued"] = {"date-parts": [date]}
            csl.append(item)
    content = json.dumps(csl, ensure_ascii=False, indent=2) if format == "csl_json" else "\n\n".join(chunks) + ("\n" if chunks else "")
    if len(content.encode("utf-8")) > MAX_BYTES:
        raise ValueError("Citation output exceeds 256 KiB; export fewer items.")
    exported = len(prepared)
    result = {"status": "ok" if exported == len(records) else "partial" if exported else "empty",
            "format": format, "mime_type": _MIME[format], "content": content, "exported": exported,
            "items": reports, "warnings": ["Citation metadata has not been independently verified against the original publication."]}
    if len(json.dumps(result, ensure_ascii=False).encode("utf-8")) > MAX_BYTES:
        raise ValueError("Citation output including provenance exceeds 256 KiB; export fewer items.")
    return result


async def export_citations(items, format="bibtex", resolve=True, *, resolve_item=None, archive_item=None):
    """Callbacks return one verified-selection record (resolver) or page (archive).

    Resolver may be async; archive callback may be sync. No raw callback error
    text is exposed, because it can contain paths, credentials or request URLs.
    """
    if not isinstance(resolve, bool):
        raise ValueError("resolve must be boolean.")
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_ITEMS:
        raise ValueError("items must contain 1 to 50 entries.")
    if format not in _MIME:
        raise ValueError("format must be bibtex, ris, or csl_json.")
    records = []
    for item in items:
        page, resolved = None, None
        acquisition_warnings = []
        if archive_item:
            try:
                page = archive_item(item)
                if inspect.isawaitable(page):
                    page = await page
            except Exception:
                page = None
                acquisition_warnings.append("Archive metadata lookup failed.")
        if isinstance(page, dict) and ambiguous(page):
            records.append(dict(page, identity_conflict=True))
            continue
        if resolve and resolve_item:
            try:
                resolved = resolve_item(item)
                if inspect.isawaitable(resolved):
                    resolved = await resolved
            except Exception:
                resolved = None
                acquisition_warnings.append("Provider metadata resolution failed.")
        if isinstance(resolved, dict):
            if isinstance(page, dict) and _conflicting(page, resolved):
                records.append(dict(page, identity_conflict=True))
            else:
                metadata = dict(resolved, metadata_basis="resolved_provider")
                metadata["bibliographic_conflicts"] = _metadata_conflicts(metadata, page)
                records.append(metadata)
        elif isinstance(page, dict):
            claim = page.get("bibliographic_source")
            if isinstance(claim, dict) and not ambiguous(claim):
                metadata = dict(claim, metadata_basis="archived_bibliographic_source")
                conflicts = _metadata_conflicts(metadata, page)
                if conflicts:
                    metadata["bibliographic_conflicts"] = conflicts
                records.append(metadata)
            else:
                records.append(dict(page, metadata_basis="page_extracted_unverified"))
        else:
            records.append({})
        if acquisition_warnings:
            records[-1]["acquisition_warnings"] = acquisition_warnings
    return render_citations(records, format)
