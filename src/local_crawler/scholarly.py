"""Bounded, transparent scholarly metadata search across independent providers.

No query-language model or subject classifier is used. Routing follows the caller's
explicit sources or discipline plus two stated, mechanical signals: Hangul in the
query (adds KCI; drops arXiv, Semantic Scholar and ERIC) and a short fixed list of clinical terms (adds Europe PMC
and PubMed). The routing reason always says which signal applied.
Full-text locations are discovery metadata, never a claim that content was read.
"""

from __future__ import annotations

import asyncio
import copy
import json
import re
import time
import unicodedata
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from itertools import zip_longest
from typing import Any
from urllib.parse import unquote, urlsplit

from . import ranking
from .book_reviews import annotate_book_reviews
from .metadata_cache import MetadataCache
from .research import ArxivSearch, _prepare_query


KNOWN_SOURCES = ("crossref", "openalex", "europepmc", "arxiv", "pubmed", "semanticscholar", "eric", "kci")
_DEFAULT_SOURCES = ("crossref", "openalex", "semanticscholar")
_STEM = {"computer_science", "mathematics", "physics", "statistics", "engineering", "chemistry",
         "natural_sciences", "stem"}
# STEM fields whose literature lives on arXiv / in life-science indexes.
_ARXIV_FIELDS = _STEM - {"chemistry"}
_STEM_LIFE_SCIENCE = {"chemistry", "natural_sciences", "stem"}
_BIOMEDICAL = {"medicine", "biomedicine", "biomedical", "biology", "health", "life_sciences"}
# Whole-word clinical vocabulary that adds Europe PMC and PubMed to broad routing.
_CLINICAL_TERMS = frozenset({
    "patient", "patients", "clinical", "clinic", "disease", "diseases", "cancer", "tumor", "tumour",
    "therapy", "therapeutic", "trial", "trials", "randomized", "randomised", "vaccine", "vaccines",
    "vaccination", "drug", "drugs", "dose", "diagnosis", "diagnostic", "syndrome", "mortality",
    "surgery", "infection", "infections", "covid", "sars-cov-2", "diabetes", "hypertension",
    "alzheimer", "dementia", "stroke", "pharmacological", "epidemiology", "epidemiological",
    "cohort", "symptoms", "disorder", "psychiatric", "neuroimaging", "fmri", "gene", "genes",
    "genome", "genomic", "protein", "proteins", "cell", "cells", "antibody", "antibodies",
})
# Sources dropped from default routing for Hangul queries (explicit `sources` still win).
_HANGUL_DROPPED = ("arxiv", "semanticscholar", "eric")
_HANGUL = re.compile(r"[\u1100-\u11ff\u3130-\u318f\ua960-\ua97f\uac00-\ud7af\ud7b0-\ud7ff]")
# Providers that take an optional key and the Settings attribute that holds it.
_KEY_SETTINGS = {"openalex": "openalex_api_key", "semanticscholar": "semantic_scholar_api_key",
                 "kci": "kci_api_key"}
_BROAD = {"auto", "general", "multidisciplinary", "social_sciences", "humanities",
          "education", "philosophy", "psychology", "economics", "linguistics", "writing_language"}
_LIFE_SCIENCE_BROAD = {"psychology"}
_DISCIPLINE_ALIASES = {
    "psychology_and_cognitive_science": "psychology",
    "mathematics_and_statistics": "mathematics",
    "computer_science_and_ai": "computer_science",
    "social_sciences_and_economics": "social_sciences",
    "writing_and_language": "writing_language",
    "writing_language_literature": "writing_language",
    "philosophy_ethics": "philosophy",
    # Fields without their own routing use the closest broad route (v0.4 W1-1).
    "history": "humanities", "classics": "humanities", "religion": "humanities",
    "religious_studies": "humanities", "theology": "humanities", "literature": "humanities",
    "art_history": "humanities", "area_studies": "humanities", "asian_studies": "humanities",
    "anthropology": "social_sciences", "sociology": "social_sciences",
    "political_science": "social_sciences", "politics": "social_sciences",
    "law": "social_sciences", "geography": "social_sciences",
    "cognitive_science": "psychology", "neuroscience": "psychology",
    "cognitive_neuroscience": "psychology",
    "math": "mathematics", "maths": "mathematics", "cs": "computer_science",
    "ai": "computer_science", "artificial_intelligence": "computer_science",
    "machine_learning": "computer_science", "data_science": "computer_science",
}
# Provider-declared fragments only. A title mentioning a table/figure or a
# substantive book chapter/report is not enough to exclude a scholarly work.
_COMPONENT_TYPES = {"component", "report-component", "figure", "table",
                    "supplementary-material", "supplementary-materials", "supplemental-material",
                    "paratext"}
# v0.4 W3-2 (CRAWLER_RANKING_V04): provider-declared containers are not papers either.
# Crossref type ids checked at https://api.crossref.org/types on 2026-12-04.
_CONTAINER_TYPES = {"journal", "journal-issue", "journal-volume", "issue", "proceedings",
                    "proceedings-series", "book-series", "report-series", "book-set"}
# The one title rule, and a deliberate exception to "provider-declared only": indexes often type
# a journal's front matter or contents list as an article (W3-1 evidence: "Front Matter" passed
# a 1919 query). Only an exact match of the whole normalized title counts, so "Contents of
# Consciousness" or "Index of Suspicion" stay.
_FRONT_MATTER_TITLES = frozenset({
    "front matter", "back matter", "issue information", "table of contents", "contents",
    "masthead", "editorial board", "cover", "index", "title page", "copyright page"})
_EXCLUSION_REASONS = {
    "component": "provider-declared component, not a standalone paper",
    "container": "provider-declared journal/issue/volume/series container, not a paper",
    "front_matter_title": "title is exactly a front/back-matter or contents label",
}
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
_DOI = re.compile(r"10\.\d{4,9}/[^\s\x00-\x1f\x7f]+")
_ARXIV = re.compile(r"(?:\d{4}\.\d{4,5}|[A-Za-z][A-Za-z0-9.-]*/\d{7})(?:v[1-9]\d*)?")
_PMID = re.compile(r"[1-9]\d{0,11}")
_PMCID = re.compile(r"PMC[1-9]\d{0,11}(?:\.[1-9]\d*)?", re.IGNORECASE)
_OPENALEX = re.compile(r"W[1-9]\d{0,15}", re.IGNORECASE)
_RESOLVE_SOURCES = {
    "doi": ("crossref", "openalex", "europepmc", "pubmed"),
    "pmid": ("pubmed", "europepmc"),
    "pmcid": ("europepmc", "pubmed"),
    "arxiv": ("arxiv",),
    "openalex": ("openalex",),
}


def _url(value: Any) -> str | None:
    if not isinstance(value, str) or not value or len(value) > 8192:
        return None
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        return None
    try:
        parsed = urlsplit(value)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or "\\" in parsed.netloc or parsed.port not in {None, 80, 443}):
            return None
    except ValueError:
        return None
    return value


def canonical_doi(value: str) -> str:
    """Normalize resolver URLs and ASCII case without changing DOI punctuation.

    Raw DOI percent characters and Unicode are preserved; URL paths are decoded
    once. DOI Handbook section 4.3.4 specifies ASCII case insensitivity.
    """
    value = value.strip()
    if value.lower().startswith("doi:"):
        value = value[4:].strip()
    if value.startswith(("http://", "https://")):
        if not _url(value):
            raise ValueError("Invalid DOI resolver URL.")
        parsed = urlsplit(value)
        if parsed.hostname not in {"doi.org", "dx.doi.org", "www.doi.org"}:
            raise ValueError("Expected a doi.org resolver URL.")
        if re.search(r"%(?![0-9a-fA-F]{2})", parsed.path):
            raise ValueError("DOI URL has malformed percent escaping.")
        value = unquote(parsed.path.lstrip("/"))
    if not _DOI.fullmatch(value):
        raise ValueError("Invalid DOI.")
    return value.translate(_ASCII_LOWER)


def normalize_identifier(identifier: str) -> str:
    """Return a typed identifier, accepting only known canonical identifier URLs.

    Bare positive integers mean PMID. Unknown publisher URLs are deliberately
    not fetched or converted to guessed identifiers.
    """
    if (not isinstance(identifier, str) or not 1 <= len(identifier.strip()) <= 2048
            or any(ord(char) < 32 or ord(char) == 127 for char in identifier)):
        raise ValueError("identifier must contain 1 to 2048 printable characters.")
    value = identifier.strip()
    if value.startswith(("http://", "https://")):
        if not _url(value):
            raise ValueError("Invalid identifier URL.")
        parsed = urlsplit(value)
        host = parsed.hostname
        if host in {"doi.org", "dx.doi.org", "www.doi.org"}:
            return f"doi:{canonical_doi(value)}"
        if re.search(r"%(?![0-9a-fA-F]{2})", parsed.path):
            raise ValueError("Identifier URL has malformed percent escaping.")
        path = unquote(parsed.path).strip("/")
        if host in {"arxiv.org", "www.arxiv.org", "export.arxiv.org"}:
            match = re.fullmatch(r"(?:abs|pdf|html)/(.+)", path)
            if match:
                return normalize_identifier("arxiv:" + match[1].removesuffix(".pdf"))
        elif host == "pubmed.ncbi.nlm.nih.gov" and _PMID.fullmatch(path):
            return f"pmid:{path}"
        elif host in {"pmc.ncbi.nlm.nih.gov", "www.ncbi.nlm.nih.gov"}:
            match = re.fullmatch(r"(?:pmc/)?articles/(PMC\d+(?:\.\d+)?)", path, re.I)
            if match:
                return normalize_identifier("pmcid:" + match[1])
        elif host == "europepmc.org":
            match = re.fullmatch(r"article/(MED|PMC)/([^/]+)", path, re.I)
            if match:
                return normalize_identifier(("pmid:" if match[1].upper() == "MED" else "pmcid:")
                                            + match[2])
        elif host in {"openalex.org", "api.openalex.org"}:
            candidate = path.removeprefix("works/")
            if _OPENALEX.fullmatch(candidate):
                return "openalex:" + candidate.upper()
        raise ValueError("Use a DOI, PMID, PMCID, arXiv/OpenAlex ID, or its canonical identifier URL.")

    kind, separator, candidate = value.partition(":")
    if separator and kind.lower() in _RESOLVE_SOURCES:
        kind, value = kind.lower(), candidate.strip()
    else:
        kind = ""
    if kind == "doi" or (not kind and value.startswith("10.")):
        return "doi:" + canonical_doi(value)
    if kind == "pmid" or (not kind and _PMID.fullmatch(value)):
        if _PMID.fullmatch(value):
            return "pmid:" + value
    elif kind == "pmcid" or (not kind and _PMCID.fullmatch(value)):
        if _PMCID.fullmatch(value):
            return "pmcid:" + value.upper()
    elif kind == "openalex" or (not kind and _OPENALEX.fullmatch(value)):
        if _OPENALEX.fullmatch(value):
            return "openalex:" + value.upper()
    elif kind == "arxiv" or (not kind and _ARXIV.fullmatch(value)):
        if _ARXIV.fullmatch(value):
            return "arxiv:" + value
    raise ValueError("Unrecognized scholarly identifier.")


def _work_value(kind: str, value: str) -> str:
    if kind == "arxiv":
        return re.sub(r"v[1-9]\d*$", "", value).translate(_ASCII_LOWER)
    if kind == "pmcid":
        return re.sub(r"\.[1-9]\d*$", "", value)
    return value


def _identifier_values(record: dict) -> dict[str, set[str]]:
    values = {}
    for kind, aliases in record["identifier_aliases"].items():
        values[kind] = {_work_value(kind, value) for value in aliases}
    return values


def _keys(record: dict) -> set[tuple[str, str]]:
    return {(kind, value) for kind, values in _identifier_values(record).items() for value in values}


def _matches_identifier(record: dict, identifier: str) -> bool:
    kind, value = identifier.split(":", 1)
    candidates = record["identifier_aliases"].get(kind, [])
    if kind == "arxiv":
        if not re.search(r"v[1-9]\d*$", value):
            return any(_work_value(kind, candidate) == _work_value(kind, value)
                       for candidate in candidates)
        return any(candidate.lower() == value.lower() for candidate in candidates)
    return value in candidates


def _compatible(records: list[dict]) -> bool:
    groups: dict[str, list[set[str]]] = {}
    for record in records:
        for kind, values in _identifier_values(record).items():
            groups.setdefault(kind, []).append(values)
    # Explicit aliases supplied by a provider may connect multiple DOI values.
    # Merely sharing a different namespace (e.g. PMID) cannot resolve a DOI clash.
    for values in groups.values():
        components: list[set[str]] = []
        for value_set in values:
            joined = set(value_set)
            for component in list(components):
                if component & joined:
                    joined.update(component)
                    components.remove(component)
            components.append(joined)
        if len(components) > 1:
            return False
    return True


def _unique(items: list) -> list:
    result, seen = [], set()
    for item in items:
        key = json.dumps(item, ensure_ascii=False, sort_keys=True, default=str)
        if key not in seen:
            seen.add(key)
            result.append(item)
    return result


def _normalize_record(raw: dict, source: str) -> dict:
    record = copy.deepcopy(raw)
    title = record.get("title")
    if not isinstance(title, str) or not title.strip():
        raise ValueError("Provider record has no title.")
    work_type = record.get("work_type")
    work_type = work_type.strip().lower() if isinstance(work_type, str) and work_type.strip() else None
    ids: dict[str, str] = {}
    offered = dict(record.get("identifiers") or {})
    if record.get("doi") and source != "arxiv":
        offered.setdefault("doi", record["doi"])
    if source == "arxiv":
        offered.setdefault("arxiv", record.get("id"))
        # arXiv's DOI metadata field is explicitly for an OTHER version of the
        # work (e.g. a journal publication), not the arXiv-assigned DOI.
        # https://info.arxiv.org/help/prep.html#doi
        offered.pop("doi", None)
    elif source == "openalex" and record.get("id"):
        offered.setdefault("openalex", record["id"])
    for kind, value in offered.items():
        if kind not in _RESOLVE_SOURCES or not isinstance(value, str) or not value:
            continue
        try:
            normalized = normalize_identifier(value if value.startswith(("http://", "https://"))
                                              or value.lower().startswith(kind + ":")
                                              else f"{kind}:{value}")
            actual_kind, actual_value = normalized.split(":", 1)
            if actual_kind == kind:
                ids[kind] = actual_value
        except ValueError:
            continue
    aliases = {kind: [value] for kind, value in ids.items()}
    for kind, values in (record.get("identifier_aliases") or {}).items():
        if kind not in _RESOLVE_SOURCES or not isinstance(values, list):
            continue
        for value in values[:30]:
            if not isinstance(value, str):
                continue
            try:
                normalized = normalize_identifier(value if value.startswith(("http://", "https://"))
                                                  or value.lower().startswith(kind + ":")
                                                  else f"{kind}:{value}")
                actual_kind, actual_value = normalized.split(":", 1)
                if actual_kind == kind:
                    aliases.setdefault(kind, []).append(actual_value)
                    ids.setdefault(kind, actual_value)
            except ValueError:
                continue
    if source == "arxiv" and "arxiv" in ids:
        # This reserved DOI namespace always resolves the latest arXiv version.
        # It is not substituted for an explicitly versioned citation URL.
        ids["doi"] = "10.48550/arxiv." + _work_value("arxiv", ids["arxiv"])
        aliases["doi"] = [ids["doi"]]
        record["reported_doi"] = raw.get("doi")
        related = []
        for reported in str(raw.get("doi") or "").split():
            try:
                related.append(canonical_doi(reported))
            except ValueError:
                pass
        record["related_dois"] = _unique(related)
        record["doi_relation"] = "Canonical arXiv DOI resolves latest; reported_doi describes another version."
    authors = record.get("authors") or []
    if not isinstance(authors, list):
        authors = []
    authors = [name.strip() for name in authors if isinstance(name, str) and name.strip()]
    year = record.get("year")
    if isinstance(year, str) and year.isdecimal():
        year = int(year)
    if isinstance(year, bool) or not isinstance(year, int) or not 1000 <= year <= 9999:
        published = record.get("published_at")
        year = int(published[:4]) if (isinstance(published, str)
                                     and re.match(r"^\d{4}(?:-|$)", published)) else None
    cited_by = record.get("cited_by")
    cited_by = (cited_by if isinstance(cited_by, int) and not isinstance(cited_by, bool)
                and 0 <= cited_by < 10**9 else None)
    venue = record.get("venue")
    venue = " ".join(venue.split())[:300] if isinstance(venue, str) and venue.strip() else None
    rank_group = record.pop("rank_group", None)
    rank_group = rank_group if isinstance(rank_group, str) and re.fullmatch(r"[a-z]{1,20}", rank_group) else ""
    locations = []
    for location in record.get("fulltext_urls") or []:
        if not isinstance(location, dict) or not _url(location.get("url")):
            continue
        location = copy.deepcopy(location)
        location.setdefault("source", source)
        location.setdefault("format", "unknown")
        location["access"] = "open" if location.get("access") == "open" else "unknown"
        locations.append(location)
    if source == "arxiv" and _url(record.get("pdf_url")):
        locations.append({"url": record["pdf_url"], "format": "pdf", "source": "arxiv",
                          "access": "open"})
    landing = _url(record.get("landing_url") or record.get("abstract_url") or record.get("url"))
    provenance = record.get("provenance") or []
    if isinstance(provenance, dict):
        provenance = [provenance]
    provenance = [p for p in provenance if isinstance(p, dict)]
    evidence = {"source_engine": source, "record_id": record.get("id"), "title": title,
                "identifiers": ids, "landing_url": landing, "year": year,
                "published_at": record.get("published_at"), "authors": authors,
                "work_type": work_type}
    if not provenance:
        provenance = [evidence]
    else:
        provenance = [dict(evidence) | p for p in provenance]
    record.update({
        "title": title.strip(), "authors": authors, "abstract": record.get("abstract") or "",
        "work_type": work_type, "work_types": [work_type] if work_type else [],
        "is_component": work_type in _COMPONENT_TYPES,
        "published_at": record.get("published_at"), "year": year,
        "doi": ids.get("doi"), "identifiers": ids,
        "identifier_aliases": {kind: _unique(values) for kind, values in aliases.items()},
        "landing_url": landing, "fulltext_urls": _unique(locations),
        "source_engine": source, "sources": [source], "provenance": provenance,
        "merged_record_count": 1, "_rank_group": rank_group,
        "open_access": (True if record.get("open_access") is True
                        or any(p["access"] == "open" for p in locations)
                        else False if record.get("open_access") is False else None),
    })
    for field, value in (("cited_by", cited_by), ("venue", venue)):
        if value is not None:
            record[field] = value
        else:
            record.pop(field, None)
    return record


def _merge(first: dict, others: list[dict]) -> dict:
    result = copy.deepcopy(first)
    for record in others:
        for field in ("title", "authors", "abstract", "published_at", "year", "landing_url", "doi",
                      "venue", "page_range"):
            if not result.get(field) and record.get(field):
                result[field] = copy.deepcopy(record[field])
        if isinstance(record.get("cited_by"), int):
            result["cited_by"] = max(record["cited_by"], result.get("cited_by") or 0)
        ranks = dict(result.get("_ranks") or {})
        for name, rank in (record.get("_ranks") or {}).items():
            ranks[name] = min(rank, ranks.get(name, rank))
        if ranks:
            result["_ranks"] = ranks
        if "_order" in record:
            result["_order"] = min(record["_order"], result.get("_order", record["_order"]))
        for kind, value in record["identifiers"].items():
            result["identifiers"].setdefault(kind, value)
            result["identifier_aliases"].setdefault(kind, [])
            result["identifier_aliases"][kind] = _unique(
                result["identifier_aliases"][kind] + record["identifier_aliases"][kind])
        result["provenance"] = _unique(result["provenance"] + record["provenance"])
        for field in ("work_relationships", "related_dois", "publication_status_claims",
                      "publication_update_relations"):
            if record.get(field):
                result[field] = _unique((result.get(field) or []) + record[field])
        result["sources"] = _unique(result["sources"] + record["sources"])
        result["work_types"] = _unique(result["work_types"] + record["work_types"])
        result["is_component"] = result["is_component"] or record["is_component"]
        # Different access/license evidence stays attached to its original source.
        result["fulltext_urls"] = _unique(result["fulltext_urls"] + record["fulltext_urls"])
        result["merged_record_count"] += record["merged_record_count"]
        result["authors_truncated"] = (result.get("authors_truncated") is True
                                       or record.get("authors_truncated") is True)
        if record.get("open_access") is True:
            result["open_access"] = True
        elif result.get("open_access") is None:
            result["open_access"] = record.get("open_access")
    return result


# DOI prefixes of preprint servers and repositories: a record there is a version of another work.
_PREPRINT_PREFIXES = frozenset({
    "10.48550", "10.2139", "10.20944", "10.21203", "10.31219", "10.31234", "10.31235", "10.31222",
    "10.31224", "10.31223", "10.1101", "10.26434", "10.22541", "10.5281", "10.17605", "10.36227",
    "10.7287", "10.31224", "10.31730", "10.32942", "10.31124",
})
# Aggregators that mint a second DOI for the same article, and journals that mint one per version.
_MIRROR_PREFIXES = frozenset({"10.2307", "10.12688"})
_PREPRINT_TYPES = frozenset({"posted-content", "preprint", "repository"})
_HARD_ID_KINDS = ("pmid", "pmcid", "arxiv")
_SOFT_ID_KINDS = ("doi", "openalex", "europepmc")


def _prefix(doi: str) -> str:
    return doi.split("/", 1)[0].lower()


def _is_preprint(record: dict) -> bool:
    doi = record.get("doi")
    if doi and _prefix(doi) in _PREPRINT_PREFIXES:
        return True
    if any(kind in _PREPRINT_TYPES for kind in record.get("work_types") or []):
        return True
    ids = record["identifiers"]
    return (not doi and "arxiv" in ids) or str(ids.get("europepmc", "")).startswith("PPR:")


def _is_mirror(record: dict) -> bool:
    return any(_prefix(doi) in _MIRROR_PREFIXES
               for doi in record["identifier_aliases"].get("doi", []))


def _family_name(name: str) -> str:
    """Last token of the family part: "Smith, John" and "John Smith" agree; no initials needed."""
    family = name.split(",", 1)[0] if "," in name else name
    tokens = _metadata_text_key(ranking.fold(family)).split()
    return tokens[-1] if tokens else ""


def _version_title_key(record: dict) -> str | None:
    """Exact normalized title, only when it is specific enough to identify a work."""
    key = _metadata_text_key(ranking.fold(record["title"]))
    tokens = key.split()
    cjk = sum(1 for ch in key if ranking.is_cjk(ch))
    if (key in ranking.GENERIC_TITLES or record.get("is_component")
            or ranking.type_penalty(record, ranking.Query("")) > 0):
        return None
    if cjk >= 6 or (len(tokens) >= 2 and len(key) >= 12 and cjk == 0):
        return key
    return None


def _related_doi_link(left: dict, right: dict) -> bool:
    """An explicit DOI assertion by either record (arXiv doi field, Crossref relation)."""
    def targets(record):
        found = set(record.get("related_dois") or [])
        found.update(entry.get("target_doi") for entry in record.get("work_relationships") or []
                     if isinstance(entry, dict) and entry.get("target_doi"))
        return found
    return bool(targets(left) & set(right["identifier_aliases"].get("doi", []))
                or targets(right) & set(left["identifier_aliases"].get("doi", [])))


def _versions_of_one_work(left: dict, right: dict) -> bool:
    """Same work in two records without a shared identifier: preprint/aggregator copy and version of record.

    Needs an exact normalized specific title (or an explicit related-DOI assertion), the same first
    author and nearby years. Conflicting PMID/PMCID/arXiv ids never merge. Conflicting DOI/OpenAlex
    ids merge only when one record is a preprint-server or aggregator record or a DOI relation says so;
    two ordinary journal-article DOIs stay separate.
    """
    linked = _related_doi_link(left, right)
    left_key, right_key = _version_title_key(left), _version_title_key(right)
    if not linked and not (left_key and left_key == right_key):
        return False
    if left.get("is_component") or right.get("is_component"):
        return False
    if left.get("likely_book_review") or right.get("likely_book_review"):
        return False  # a review is never the reviewed work, whatever title it carries
    left_authors, right_authors = left.get("authors") or [], right.get("authors") or []
    if not left_authors or not right_authors:
        return False
    first = _family_name(left_authors[0]), _family_name(right_authors[0])
    if not first[0] or first[0] != first[1]:
        return False
    for kind in _HARD_ID_KINDS:
        a, b = _identifier_values(left).get(kind), _identifier_values(right).get(kind)
        if a and b and not a & b:
            return False
    preprint = _is_preprint(left) or _is_preprint(right)
    mirror = _is_mirror(left) or _is_mirror(right)
    soft_conflict = any(
        (a := _identifier_values(left).get(kind)) and (b := _identifier_values(right).get(kind))
        and not a & b for kind in _SOFT_ID_KINDS)
    if soft_conflict and not (preprint or mirror or linked):
        return False
    years = left.get("year"), right.get("year")
    if not all(isinstance(year, int) for year in years):
        return False
    allowed = 6 if linked else 4 if preprint else 1
    return abs(years[0] - years[1]) <= allowed


def _version_entry(record: dict) -> dict:
    entry = {"kind": "preprint" if _is_preprint(record) else "mirror" if _is_mirror(record)
             else "published"}
    ids = record["identifiers"]
    for kind in ("doi", "arxiv", "pmid", "openalex"):
        if ids.get(kind):
            entry[kind] = ids[kind]
            break
    if record.get("year"):
        entry["year"] = record["year"]
    return entry


def _preference(record: dict) -> tuple:
    """Version of record first: not a preprint, not an aggregator copy, journal article, has abstract."""
    return (_is_preprint(record), _is_mirror(record), record.get("work_type") not in (None, "journal-article"),
            not record.get("abstract"), record.get("_order", 0))


def _merge_versions(clusters: list[dict]) -> list[dict]:
    pools: list[list[int]] = []
    for index, record in enumerate(clusters):
        for pool in pools:
            if all(_versions_of_one_work(clusters[j], record) for j in pool):
                pool.append(index)
                break
        else:
            pools.append([index])
    replaced: dict[int, dict] = {}
    dropped: set[int] = set()
    for pool in pools:
        if len(pool) < 2:
            continue
        members = [clusters[j] for j in pool]
        primary = min(members, key=_preference)
        rest = [m for m in members if m is not primary]
        merged = _merge(primary, rest)
        merged["versions"] = _unique([_version_entry(m) for m in sorted(members, key=_preference)])
        replaced[pool[0]] = merged
        dropped.update(pool[1:])
    return [replaced.get(i, record) for i, record in enumerate(clusters) if i not in dropped]


def deduplicate_records(records: list[dict], *, merge_versions: bool = True) -> tuple[list[dict], list[str]]:
    """Merge compatible identifier bridges; ambiguous identifiers cannot join clusters.

    With ``merge_versions`` records without a shared identifier are also joined when they are
    versions of one work (see ``_versions_of_one_work``); the version of record's metadata wins
    and every identifier and full-text candidate is kept.
    """
    clusters: list[dict] = []
    ambiguous: set[tuple[str, str]] = set()
    conflicts = 0
    for record in records:
        keys = _keys(record) - ambiguous
        matches = [index for index, cluster in enumerate(clusters)
                   if keys & (_keys(cluster) - ambiguous)]
        if not matches:
            clusters.append(record)
            continue
        selected = [clusters[index] for index in matches] + [record]
        if not _compatible(selected):
            conflicts += 1
            for old in selected[:-1]:
                ambiguous.update(_keys(old) & _keys(record))
            clusters.append(record)
            continue
        first = matches[0]
        clusters[first] = _merge(clusters[first], [clusters[i] for i in matches[1:]] + [record])
        for index in reversed(matches[1:]):
            del clusters[index]
    if merge_versions:
        clusters = _merge_versions(clusters)
    warnings = ([f"Kept {conflicts} conflicting identifier record(s) separate; "
                 "only exact-title version matches with a preprint/aggregator DOI are merged."]
                if conflicts else [])
    return clusters, warnings


def non_paper_reason(record: dict, *, v04: bool = False) -> str | None:
    """Why a search result is not a standalone paper (a key of ``_EXCLUSION_REASONS``), or None."""
    if record.get("is_component"):
        return "component"
    if not v04:
        return None
    if {str(kind).lower() for kind in record.get("work_types") or []} & _CONTAINER_TYPES:
        return "container"
    if _metadata_text_key(str(record.get("title") or "")) in _FRONT_MATTER_TITLES:
        return "front_matter_title"
    return None


def _metadata_text_key(value: str) -> str:
    """Exact normalized text comparison, with no token similarity or edit distance."""
    value = unicodedata.normalize("NFKC", value).casefold()
    value = "".join(" " if unicodedata.category(char)[0] in {"P", "Z"} else char
                    for char in value)
    return " ".join(value.split())


def annotate_related_work(records: list[dict]) -> list[dict]:
    """Expose related-publication candidates without merging IDs or changing rank.

    An arXiv external DOI is evidence of another version, not identity. Exact
    normalized title and complete, ordered author agreement add support. With
    no explicit DOI relationship the annotation remains metadata overlap only;
    it can also be a reprint/edition and is not an independent-paper count.
    """
    groups = {}
    signatures = {}
    for index, record in enumerate(records):
        authors = record.get("authors") or []
        if not authors or record.get("authors_truncated") is True or record.get("is_component"):
            continue
        title_key = _metadata_text_key(record["title"])
        author_key = tuple(_metadata_text_key(author) for author in authors)
        if not title_key or not all(author_key):
            continue
        signature = (title_key, author_key)
        signatures[index] = signature
        groups.setdefault(signature, []).append(index)

    pairs = []
    for left_index, signature in signatures.items():
        left = records[left_index]
        for right_index in groups[signature]:
            if right_index <= left_index:
                continue
            right = records[right_index]
            if _keys(left) & _keys(right):
                # A failed identifier merge denotes a conflict, not a version hint.
                continue
            matched_dois = sorted(
                (set(left.get("related_dois", []))
                 & set(right["identifier_aliases"].get("doi", [])))
                | (set(right.get("related_dois", []))
                   & set(left["identifier_aliases"].get("doi", [])))
            )
            relation = ("reported_other_version_candidate" if matched_dois
                        else "metadata_overlap_candidate")
            evidence = {"title_match": "exact_after_case_whitespace_punctuation_normalization",
                        "authors_match": "exact_ordered_complete_lists",
                        "author_count": len(signature[1]), "reported_doi_matches": matched_dois}
            note = ("Explicit external DOI plus matching metadata supports a related-publication candidate; records remain separate."
                    if matched_dois else
                    "Matching metadata only; no explicit version link. This may be a version, reprint, edition, or another record; not merged.")
            pair = {"left_rank": left_index + 1, "right_rank": right_index + 1,
                    "left_identifiers": copy.deepcopy(left["identifiers"]),
                    "right_identifiers": copy.deepcopy(right["identifiers"]),
                    "relation": relation, "evidence": evidence, "note": note, "merged": False}
            pairs.append(pair)
            for current, other, rank in ((left, right, right_index + 1), (right, left, left_index + 1)):
                current.setdefault("related_work", []).append({
                    "target_rank": rank, "target_identifiers": copy.deepcopy(other["identifiers"]),
                    "relation": relation, "evidence": copy.deepcopy(evidence),
                    "note": note, "merged": False,
                })
    return pairs


# Largest candidate pool each provider is asked for in one request.
_POOL_MAX = {"arxiv": 30, "crossref": 100, "openalex": 100, "europepmc": 100, "pubmed": 100}
_POOL_MAX_DEFAULT = 50
_POOL_MIN = 25
_CLASSICS = 10
# v0.4 W3-4: works co-cited by the top OpenAlex results (docs/IMPROVEMENT_PLAN.md B2).
FOUNDATIONAL_SEEDS = 10
FOUNDATIONAL_MAX = 5
FOUNDATIONAL_MIN_CO_CITED = 2
_FOUNDATIONAL_BASIS = ("Works listed in the OpenAlex reference lists of at least two of the top "
                       "OpenAlex results; not matched to the query, not filtered by year or access.")


def _pool_size(limit: int, source: str) -> int:
    return min(max(3 * limit, _POOL_MIN), _POOL_MAX.get(source, _POOL_MAX_DEFAULT))


def _candidate_cap(source: str, options: Mapping[str, Any]) -> int:
    """Most records accepted from one provider call: its pool plus any most-cited extras."""
    requested = options.get("limit")
    pool = requested if isinstance(requested, int) and requested > 0 else _POOL_MAX.get(source, _POOL_MAX_DEFAULT)
    extra = options.get("classics")
    return pool + (extra if isinstance(extra, int) and extra > 0 else 0)


class _ArxivProvider:
    def __init__(self, fetcher):
        self.client = ArxivSearch(fetcher)

    async def search(self, query, limit=10, year_from=None, year_to=None, **_):
        if year_from is not None or year_to is not None:
            query = (f"({_prepare_query(query)}) AND submittedDate:"
                     f"[{year_from or 1000}01010000 TO {year_to or 9999}12312359]")
        return await self.client.search(query, limit=min(limit, _POOL_MAX["arxiv"]),
                                        sort_by="relevance", max_limit=_POOL_MAX["arxiv"])

    async def resolve(self, identifier):
        return await self.client.resolve(identifier)


class ScholarlySearch:
    """Combine metadata results with source-specific status and cross-source relevance ranking.

    Use concise technical terms, normally English, for international indexes.
    Queries are passed to providers; this class does not translate or infer topics.
    A successful search retrieves metadata, not full-text papers.
    """

    def __init__(self, fetcher, settings, *, providers: Mapping[str, Any] | None = None):
        self.settings = settings
        self.providers = dict(providers) if providers is not None else self._default_providers(fetcher)
        self._cache = MetadataCache(max_entry_bytes=2 * 1024 * 1024, max_bytes=16 * 1024 * 1024)

    async def aclose(self) -> None:
        await self._cache.aclose()

    @property
    def _v04(self) -> bool:
        return getattr(self.settings, "ranking_v04", False) is True

    def _default_providers(self, fetcher):
        from .providers.crossref import CrossrefProvider
        from .providers.eric import EricProvider
        from .providers.kci import KciProvider
        from .providers.openalex import OpenAlexProvider
        from .providers.pubmed import EuropePMCProvider, PubMedProvider
        from .providers.semantic_scholar import SemanticScholarProvider

        email = getattr(self.settings, "scholarly_contact_email", "")
        return {
            "arxiv": _ArxivProvider(fetcher),
            "crossref": CrossrefProvider(fetcher, contact_email=email),
            "openalex": OpenAlexProvider(fetcher, api_key=getattr(self.settings, "openalex_api_key", "")),
            "europepmc": EuropePMCProvider(fetcher),
            "pubmed": PubMedProvider(fetcher, email=email),
            "semanticscholar": SemanticScholarProvider(
                fetcher, api_key=getattr(self.settings, "semantic_scholar_api_key", "")),
            "eric": EricProvider(fetcher),
            "kci": KciProvider(fetcher, api_key=getattr(self.settings, "kci_api_key", "")),
        }

    @staticmethod
    def _source_names(sources: Sequence[str] | None) -> list[str] | None:
        if sources is None:
            return None
        if isinstance(sources, (str, bytes)) or not isinstance(sources, Sequence) or not sources:
            raise ValueError("sources must be a nonempty list of source names.")
        names = []
        for source in sources:
            if not isinstance(source, str) or source.lower() not in KNOWN_SOURCES:
                raise ValueError(f"sources must use: {', '.join(KNOWN_SOURCES)}.")
            if source.lower() not in names:
                names.append(source.lower())
        return names

    def _routing(self, sources, discipline, query: str | None = None):
        requested_discipline = discipline
        if not isinstance(discipline, str):
            raise ValueError("discipline must be a string such as auto, history or psychology.")
        discipline_note, fallback = "", False
        key = re.sub(r"[\s-]+", "_", discipline.strip().lower())
        discipline = _DISCIPLINE_ALIASES.get(key, key)
        if discipline not in _BROAD | _STEM | _BIOMEDICAL:
            # Fields are optional hints: an unknown value searches broadly instead of failing.
            shown = requested_discipline.strip()[:60] or "(empty)"
            discipline_note = f"Discipline {shown!r} has no dedicated routing; used auto. "
            discipline, fallback = "auto", True
        elif key != discipline:
            discipline_note = f"Discipline {key!r} routed as {discipline}. "
        explicit = self._source_names(sources)
        hangul = bool(query and _HANGUL.search(query))
        inferred = False
        clinical = sorted({word for word in re.findall(r"[a-z][a-z0-9-]*", (query or "").lower())
                           if word in _CLINICAL_TERMS})
        if explicit is not None:
            selected = explicit
            reason = "Explicit source order supplied by caller."
        elif discipline in _BIOMEDICAL:
            selected = ["pubmed", "europepmc", "crossref", "openalex", "semanticscholar"]
            reason = "Caller-selected biomedical discipline prioritizes PubMed and Europe PMC."
        elif discipline in _STEM:
            selected = ["arxiv"] if discipline in _ARXIV_FIELDS else []
            selected += ["crossref", "openalex", "semanticscholar"]
            reason = ("Caller-selected STEM discipline adds arXiv; broad indexes remain included."
                      if selected[0] == "arxiv" else
                      "Caller-selected STEM discipline; broad indexes searched.")
            if discipline in _STEM_LIFE_SCIENCE:
                selected += ["europepmc"]
                reason += " Europe PMC added for life-science overlap."
        else:
            selected = list(_DEFAULT_SOURCES)
            reason = "Broad coverage: Crossref, OpenAlex and Semantic Scholar."
            if discipline in _LIFE_SCIENCE_BROAD:
                selected += ["europepmc", "pubmed"]
                reason += " Psychology adds Europe PMC and PubMed."
            elif clinical:
                inferred = True
                selected += ["europepmc", "pubmed"]
                reason += (" Clinical terms in the query ("
                           + ", ".join(clinical[:4]) + ") add Europe PMC and PubMed.")
            if discipline == "education":
                selected += ["eric"]
                reason += " Education adds ERIC."
        if explicit is None and hangul:
            before = list(selected)
            selected = [name for name in selected if name not in _HANGUL_DROPPED]
            selected = ["kci"] + [name for name in selected if name != "kci"]
            dropped = [name for name in _HANGUL_DROPPED if name in before]
            kci_key = getattr(self.settings, "kci_api_key", "")
            reason += (" Korean (Hangul) query: KCI first"
                       + ("" if kci_key else " (unconfigured: no KCI_API_KEY, so it is reported but not searched)")
                       + ("; " + ", ".join(dropped) + " dropped (little or no Korean coverage)" if dropped else "")
                       + "; Crossref and OpenAlex kept.")
        return {"discipline": discipline, "requested_discipline": requested_discipline,
                "discipline_fallback": fallback,
                "selected_sources": selected,
                "mode": "explicit" if explicit is not None else "broad" if discipline in _BROAD else "discipline",
                "reason": discipline_note + reason, "keyword_inference": inferred,
                "language_signal": "hangul" if explicit is None and hangul else None,
                "ranking": "blended: relevance + influential works (on-topic only)"}

    def _safe_error(self, exc: Exception) -> str:
        text = str(exc)
        for attr in ("openalex_api_key", "semantic_scholar_api_key", "kci_api_key",
                     "scholarly_contact_email", "bearer_token"):
            value = getattr(self.settings, attr, "")
            if value:
                text = text.replace(value, "[redacted]")
        text = re.sub(r"(?i)([?&](?:api_key|apikey|key|token|email)=)[^&\s]+", r"\1[redacted]", text)
        return text[:500]

    def _safe_detail(self, value):
        if isinstance(value, dict):
            return {str(key): self._safe_detail(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self._safe_detail(item) for item in value[:10]]
        if isinstance(value, str):
            return self._safe_error(ValueError(value))
        return value if value is None or isinstance(value, (int, float, bool)) else str(value)

    async def _call(self, source, operation, query, *, options=None, supported=True, refresh=False):
        status = {"source": source, "attempted": False, "status": "unsupported",
                  "result_count": 0, "accepted_count": 0}
        if source in _KEY_SETTINGS:
            configured = bool(getattr(self.settings, _KEY_SETTINGS[source], ""))
            declared = getattr(self.providers.get(source), "auth_mode", None)
            fallback = "api_key" if configured else "unconfigured" if source == "kci" else "anonymous"
            status.update(configured=configured,
                          auth_mode=declared if isinstance(declared, str) else fallback)
        elif isinstance(getattr(self.providers.get(source), "auth_mode", None), str):
            status["auth_mode"] = self.providers[source].auth_mode
        if not supported:
            status["message"] = "This provider does not resolve the supplied identifier type."
            return [], status, []
        provider = self.providers.get(source)
        if provider is None:
            status.update(status="unavailable", message="Provider is not available in this installation.")
            return [], status, [f"{source}: provider unavailable."]
        method = getattr(provider, operation, None)
        if method is None:
            status["message"] = f"Provider does not implement {operation}."
            return [], status, []
        options = options or {}
        key = (source, operation, query, tuple(sorted(options.items())))

        def cacheable(value):
            records, result_status, warnings = value
            return (result_status["status"] == "ok" and bool(records) and not warnings and
                    (operation == "search" or all(_matches_identifier(record, query) for record in records)))

        started = time.monotonic()
        result, state, age = await self._cache.get(
            key, lambda: self._run_provider(source, method, query, options, status),
            cacheable=cacheable, refresh=refresh,
        )
        records, status, warnings = result
        status.update(cache_state=state, elapsed_seconds=round(time.monotonic() - started, 3))
        if state in {"hit", "coalesced"}:
            status["attempted"] = False
        if age is not None:
            status["cache_age_seconds"] = round(age, 3)
        return records, status, warnings

    def _timeout(self, method) -> float:
        """Searches use the configured per-provider bound; identifier lookups keep 60 s."""
        if getattr(method, "__name__", "") != "search":
            return 60.0
        value = getattr(self.settings, "provider_timeout_seconds", 60)
        return float(value) if isinstance(value, (int, float)) and value > 0 else 60.0

    async def _run_provider(self, source, method, query, options, status):
        status["attempted"] = True
        try:
            response = await asyncio.wait_for(method(query, **options), timeout=self._timeout(method))
            if not isinstance(response, dict) or not isinstance(response.get("results"), list):
                raise ValueError("Provider returned an invalid result envelope.")
            # ``info_warnings`` lists provider warnings that are informational (the results are
            # complete); they stay in the output but do not downgrade the source to partial.
            informational = {str(w) for w in response.get("info_warnings") or []}
            warnings = [f"{source}: {self._safe_error(ValueError(str(warning)))}"
                        for warning in response.get("warnings", [])]
            actionable = [w for w in response.get("warnings", []) if str(w) not in informational]
            raw = response["results"][:_candidate_cap(source, options)]
            status["result_count"] = len(raw)
            records = []
            invalid = 0
            for record in raw:
                try:
                    if not isinstance(record, dict):
                        raise ValueError("Invalid provider record.")
                    records.append(_normalize_record(record, source))
                except (ValueError, TypeError, AttributeError):
                    invalid += 1
            if invalid:
                warnings.append(f"{source}: skipped {invalid} malformed metadata record(s).")
                actionable.append("malformed records")
            status["accepted_count"] = len(records)
            provided_status = response.get("status")
            if response.get("errors"):
                status["errors"] = self._safe_detail(response["errors"])
                if provided_status not in {"unconfigured", "not_configured"}:
                    provided_status = "error"
            if provided_status in {"unconfigured", "not_configured", "unavailable", "error", "partial"}:
                status["status"] = "partial" if records else provided_status
                if provided_status in {"unconfigured", "not_configured"} and not records:
                    status["attempted"] = False  # the provider made no request
                    hint = response.get("error") or (warnings[0].split(": ", 1)[-1] if warnings else "")
                    if hint:
                        status["message"] = self._safe_error(ValueError(str(hint)))
                if response.get("error"):
                    status["error"] = self._safe_error(ValueError(str(response["error"])))
                if isinstance(response.get("error_code"), str):
                    status["error_code"] = response["error_code"][:40]
                else:
                    first = next((e for e in status.get("errors", []) if isinstance(e, dict)
                                  and isinstance(e.get("code"), str)), None)
                    if first:
                        status["error_code"] = first["code"][:40]
            else:
                status["status"] = "partial" if records and actionable else "ok" if records else "empty"
            if response.get("attribution"):
                status["attribution"] = response["attribution"]
            return records, status, warnings
        except asyncio.TimeoutError:
            seconds = self._timeout(method)
            status.update(status="timeout", error_code="timeout",
                          error=f"No response within {seconds:g} s; other sources were used.")
            return [], status, [f"{source}: timed out after {seconds:g} s."]
        except Exception as exc:
            status.update(status="error", error=self._safe_error(exc), error_type=type(exc).__name__)
            if callable(getattr(exc, "as_dict", None)):
                status["details"] = self._safe_detail(exc.as_dict())
            return [], status, [f"{source}: {status['error'] or type(exc).__name__}"]

    @staticmethod
    def _assemble(parts, limit, routing, *, year_from=None, year_to=None, open_access_only=False,
                  exclude_components=False, query=None, v04=False):
        """Merge provider lists. With a ``query`` the pool is de-duplicated across versions and
        re-ranked by relevance; without one (exact identifier lookup) sources stay in round-robin order."""
        source_lists = [part[0] for part in parts]
        warnings = [warning for part in parts for warning in part[2]]
        flattened = [record for row in zip_longest(*source_lists) for record in row if record is not None]
        pool_size = max((len(records) for records in source_lists), default=0)
        for order, record in enumerate(flattened):
            record["_order"] = order
        if query is not None:
            counters: dict[str, int] = {}
            for records in source_lists:
                for record in records:
                    name = record["source_engine"] + (":" + record["_rank_group"] if record["_rank_group"] else "")
                    counters[name] = counters.get(name, 0) + 1
                    record["_ranks"] = {name: counters[name]}
        annotate_book_reviews(flattened)  # before merging, so a review never joins the reviewed book
        records, conflicts = deduplicate_records(flattened, merge_versions=query is not None)
        annotate_book_reviews(records)  # again on the merged records and their combined fields
        warnings.extend(conflicts)
        merged = len(flattened) - len(records)
        version_merged = sum(len(r["versions"]) - 1 for r in records if r.get("versions"))
        accepted, filtered_year, filtered_oa, filtered_components = [], 0, 0, 0
        excluded = []
        by_reason: dict[str, int] = {}
        for record in records:
            reason = non_paper_reason(record, v04=v04) if exclude_components else None
            if reason:
                filtered_components += 1
                by_reason[reason] = by_reason.get(reason, 0) + 1
                entry = {"id": record.get("id"), "doi": record.get("doi"),
                         "work_types": record["work_types"], "sources": record["sources"],
                         "reason": _EXCLUSION_REASONS[reason]}
                if reason == "front_matter_title":
                    entry["title"] = record.get("title")
                excluded.append(entry)
                continue
            year = record.get("year")
            if ((year_from is not None or year_to is not None)
                    and (year is None or (year_from is not None and year < year_from)
                         or (year_to is not None and year > year_to))):
                filtered_year += 1
                continue
            if open_access_only and record.get("open_access") is not True:
                filtered_oa += 1
                continue
            accepted.append(record)
        if filtered_year:
            warnings.append(f"Excluded {filtered_year} record(s) with unknown or out-of-range publication year.")
        if filtered_oa:
            warnings.append(f"Excluded {filtered_oa} record(s) without explicit open-access evidence.")
        if set(by_reason) == {"component"}:
            warnings.append(f"Excluded {filtered_components} provider-declared component/table/figure record(s); exact identifier resolution remains available.")
        elif by_reason:
            labels = {"component": "component/table/figure", "container": "journal/issue/volume container",
                      "front_matter_title": "front/back-matter or contents title"}
            detail = ", ".join(f"{count} {labels[reason]}" for reason, count in by_reason.items())
            warnings.append(f"Excluded {filtered_components} non-paper record(s) ({detail}); "
                            "exact identifier resolution remains available.")
        if query is not None:
            now_year = datetime.now(timezone.utc).year
            scored = ranking.rank_records(accepted, query, limit=limit, year_from=year_from,
                                          now_year=now_year, v04=v04)
            accepted = [entry["record"] for entry in scored]
            for entry in scored:
                entry["record"]["relevance_score"] = round(entry["score"], 3)
            demoted = sum(1 for e in scored if e["demoted"])
            uncovered = sum(1 for e in scored if not e["covered"])
            below_gate = sum(1 for e in scored if not e["on_topic"])
            recency = year_from is not None or ranking.Query(query).wants_recent
            classics = any(r.get("_ranks") and any(k.endswith(":classics") for k in r["_ranks"])
                           for r in accepted)
            routing = dict(routing, ranking=ranking.describe_ranking(
                pool=pool_size, merged=merged, versions=version_merged, demoted=demoted,
                uncovered=uncovered, recency=recency, classics=classics,
                below_gate=below_gate,
                ignored_numbers=ranking.Query(query, ignore_numbers=True).numbers if v04 else ()),
                pool_size_per_source=pool_size)
        statuses = [part[1] for part in parts]
        has_error = any(s["status"] in {"error", "unconfigured", "not_configured", "unavailable"}
                        for s in statuses)
        has_partial = any(s["status"] == "partial" for s in statuses)
        returned = accepted[:limit]
        for record in returned:
            for internal in ("_order", "_ranks", "_rank_group"):
                record.pop(internal, None)
        related_pairs = annotate_related_work(returned)
        return {"results": returned, "warnings": _unique(warnings), "sources": statuses,
                "routing": routing, "deduplicated_count": merged,
                "related_work_candidate_count": len(related_pairs), "related_work_pairs": related_pairs,
                "candidate_count": len(flattened),
                "filtered_count": filtered_year + filtered_oa + filtered_components,
                "excluded_component_count": filtered_components, "excluded_components": excluded,
                "excluded_by_reason": by_reason,
                "status": "partial" if (has_error or has_partial) and accepted
                else "error" if has_error else "partial" if has_partial else "ok",
                "coverage": "Bounded metadata search, not an exhaustive literature review; full texts have not been read."}

    async def search(self, query: str, sources: list[str] | None = None, limit: int = 10,
                     year_from: int | None = None, year_to: int | None = None,
                     open_access_only: bool = False, discipline: str = "auto",
                     *, refresh: bool = False, detail: str = "full",
                     foundational: bool | None = None) -> dict:
        if detail not in {"compact", "full"}:
            raise ValueError("detail must be 'compact' or 'full'.")
        if foundational is not None and not isinstance(foundational, bool):
            raise ValueError("foundational must be true, false or omitted.")
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 500:
            raise ValueError("query must contain 1 to 500 characters.")
        if any(ord(char) < 32 and not char.isspace() for char in query):
            raise ValueError("query contains control characters.")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
            raise ValueError("limit must be an integer between 1 and 50.")
        for name, year in (("year_from", year_from), ("year_to", year_to)):
            if year is not None and (isinstance(year, bool) or not isinstance(year, int)
                                     or not 1000 <= year <= datetime.now(timezone.utc).year + 1):
                raise ValueError(f"{name} must be a valid publication year.")
        if year_from is not None and year_to is not None and year_from > year_to:
            raise ValueError("year_from must not be later than year_to.")
        if not isinstance(open_access_only, bool):
            raise ValueError("open_access_only must be a boolean.")
        if not isinstance(refresh, bool):
            raise ValueError("refresh must be a boolean.")
        routing = self._routing(sources, discipline, query.strip())
        base = {"year_from": year_from, "year_to": year_to, "open_access_only": open_access_only}

        def options(source):
            # Every provider fills a larger candidate pool than the caller's limit so that the
            # relevance re-ranking has something to choose from; OpenAlex also adds its most-cited matches.
            extra = {"classics": _CLASSICS} if source == "openalex" else {}
            return {"limit": _pool_size(limit, source), **base, **extra}

        parts = await asyncio.gather(*(self._call(source, "search", query.strip(),
                                                 options=options(source), refresh=refresh)
                                       for source in routing["selected_sources"]))
        result = self._assemble(parts, limit, routing, year_from=year_from, year_to=year_to,
                                open_access_only=open_access_only, exclude_components=True,
                                query=query.strip(), v04=self._v04)
        if self._v04 if foundational is None else foundational:
            result.update(await self._foundational(result, routing))
        return ranking.compact_result(result) if detail == "compact" else result

    async def _direct(self, source: str, operation: str, *args, **kwargs) -> tuple[dict | None, dict]:
        """One provider call outside the search cache, bounded and reported like a search call."""
        status = {"source": source, "operation": operation, "attempted": False}
        provider = self.providers.get(source)
        method = getattr(provider, operation, None)
        if method is None:
            status.update(status="unavailable", message=f"{source} does not support {operation}.")
            return None, status
        status["attempted"] = True
        started = time.monotonic()
        try:
            seconds = getattr(self.settings, "provider_timeout_seconds", 60)
            seconds = float(seconds) if isinstance(seconds, (int, float)) and seconds > 0 else 60.0
            response = await asyncio.wait_for(method(*args, **kwargs), timeout=seconds)
        except asyncio.TimeoutError:
            status.update(status="timeout", error_code="timeout")
            return None, status
        except ValueError:
            raise
        except Exception as exc:
            status.update(status="error", error=self._safe_error(exc), error_type=type(exc).__name__)
            return None, status
        finally:
            status["elapsed_seconds"] = round(time.monotonic() - started, 3)
        if not isinstance(response, dict):
            status.update(status="error", error="Provider returned an invalid result envelope.")
            return None, status
        status["status"] = "error" if response.get("status") == "error" else "ok"
        if response.get("warnings"):
            status["warnings"] = [self._safe_error(ValueError(str(w))) for w in response["warnings"][:5]]
        return response, status

    async def _foundational(self, result: dict, routing: dict) -> dict:
        """Up to five works co-cited by the top OpenAlex results, in a separate list (two requests at most)."""
        out = {"foundational": [], "foundational_basis": _FOUNDATIONAL_BASIS}
        if "openalex" not in routing["selected_sources"]:
            return out | {"foundational_status": "unavailable",
                          "foundational_note": "OpenAlex was not among the searched sources."}
        seeds = [r["identifiers"]["openalex"] for r in result["results"]
                 if (r.get("identifiers") or {}).get("openalex")][:FOUNDATIONAL_SEEDS]
        known = {alias for r in result["results"]
                 for alias in (r.get("identifier_aliases") or {}).get("openalex", [])
                 + [(r.get("identifiers") or {}).get("openalex")] if alias}
        if len(seeds) < FOUNDATIONAL_MIN_CO_CITED:
            return out | {"foundational_status": "insufficient_references",
                          "foundational_note": "Fewer than two results carry an OpenAlex id."}
        response, status = await self._direct("openalex", "references_of", seeds)
        out["foundational_sources"] = [status]
        if response is None or status["status"] != "ok":
            return out | {"foundational_status": "error"}
        references = response.get("references") or {}
        listing = [refs for refs in references.values() if refs]
        if len(listing) < FOUNDATIONAL_MIN_CO_CITED:
            # Book-centred fields often have no reference lists in OpenAlex; nothing is invented.
            return out | {"foundational_status": "insufficient_references", "foundational_seed_count": len(seeds),
                          "foundational_note": f"Only {len(listing)} of {len(seeds)} top OpenAlex results "
                                               "list references."}
        counts: dict[str, int] = {}
        for refs in listing:
            for ref in refs:
                counts[ref] = counts.get(ref, 0) + 1
        order = {ref: index for index, ref in enumerate(counts)}
        chosen = sorted((ref for ref, n in counts.items()
                         if n >= FOUNDATIONAL_MIN_CO_CITED and ref not in known),
                        key=lambda ref: (-counts[ref], order[ref]))[:FOUNDATIONAL_MAX]
        out["foundational_seed_count"] = len(seeds)
        if not chosen:
            return out | {"foundational_status": "no_shared_references",
                          "foundational_note": "No work outside the results is cited by two or more of them."}
        response, status = await self._direct("openalex", "works_by_ids", chosen)
        out["foundational_sources"].append(status)
        if response is None or status["status"] != "ok":
            return out | {"foundational_status": "error"}
        records = []
        for raw in response.get("results") or []:
            try:
                record = _normalize_record(raw, "openalex")
            except (ValueError, TypeError, AttributeError):
                continue
            record["co_cited_by"] = counts.get(record["identifiers"].get("openalex"), 0)
            for internal in ("_rank_group",):
                record.pop(internal, None)
            records.append(record)
        annotate_book_reviews(records)
        records.sort(key=lambda r: (-r["co_cited_by"], order.get(r["identifiers"].get("openalex"), 0)))
        return out | {"foundational": records, "foundational_status": "ok"}

    async def explore_citations(self, identifier: str, direction: str = "both", limit: int = 20,
                                sort: str = "cited_by_count", year_from: int | None = None,
                                year_to: int | None = None) -> dict:
        """References and citing works of one paper from OpenAlex (v0.4 W3-5)."""
        if not isinstance(identifier, str) or not 1 <= len(identifier.strip()) <= 500:
            raise ValueError("identifier must contain 1 to 500 characters.")
        if any(ord(char) < 32 for char in identifier):
            raise ValueError("identifier contains control characters.")
        if direction not in {"references", "cited_by", "both"}:
            raise ValueError("direction must be references, cited_by or both.")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
            raise ValueError("limit must be an integer between 1 and 50.")
        if sort not in {"cited_by_count", "year"}:
            raise ValueError("sort must be cited_by_count or year.")
        for name, year in (("year_from", year_from), ("year_to", year_to)):
            if year is not None and (isinstance(year, bool) or not isinstance(year, int)
                                     or not 1000 <= year <= datetime.now(timezone.utc).year + 1):
                raise ValueError(f"{name} must be a valid publication year.")
        if year_from is not None and year_to is not None and year_from > year_to:
            raise ValueError("year_from must not be later than year_to.")
        identifier = identifier.strip()
        out: dict[str, Any] = {"identifier": identifier, "direction": direction, "sort": sort,
                               "sources": [], "warnings": [],
                               "note": "OpenAlex citation links as indexed; they can be incomplete, "
                                       "especially for books and older work. Metadata only."}
        target, candidates = await self._citation_target(identifier, out)
        if target is None:
            if candidates is not None:
                out.update(status="ambiguous", candidates=candidates,
                           hint="Call again with the DOI or OpenAlex id of the intended work.")
            return out
        response, status = await self._direct("openalex", "work_with_references", target)
        out["sources"].append(status)
        if response is None or status["status"] != "ok":
            out["status"] = "error"
            return out
        if not response.get("results"):
            out["status"] = "not_indexed"
            out["warnings"].append("OpenAlex has no work for this identifier.")
            return out
        seed_raw = response["results"][0]
        listed = list(seed_raw.pop("referenced_works", None) or [])
        listed_count = seed_raw.pop("referenced_works_count", len(listed))
        seed = _normalize_record(seed_raw, "openalex")
        work_id = seed["identifiers"]["openalex"]
        years = {"year_from": year_from, "year_to": year_to}
        calls = {}
        if direction in {"references", "both"} and listed:
            ids = listed[:100]
            calls["references"] = self._direct("openalex", "works_by_ids", ids, sort=sort,
                                               limit=min(limit, len(ids)), **years)
            if len(listed) > 100:
                out["warnings"].append(f"References were ranked among the first 100 of {len(listed)} listed.")
        if direction in {"cited_by", "both"}:
            calls["cited_by"] = self._direct("openalex", "citing_works", work_id, limit=limit, sort=sort, **years)
        answers = dict(zip(calls, await asyncio.gather(*calls.values())))
        pool, totals, failed = [seed], {}, 0
        if direction in {"references", "both"}:
            totals["references"] = listed_count
            out["references"] = []
            if not listed:
                out["references_status"] = "none_listed"
        if direction in {"cited_by", "both"}:
            out["cited_by"] = []
        for name, (answer, call_status) in answers.items():
            call_status["direction"] = name
            out["sources"].append(call_status)
            if answer is None or call_status["status"] != "ok":
                failed += 1
                out[f"{name}_status"] = "error"
                continue
            records = []
            for raw in answer.get("results") or []:
                try:
                    records.append(_normalize_record(raw, "openalex"))
                except (ValueError, TypeError, AttributeError):
                    continue
            pool.extend(records)
            out[name] = records
            if name == "cited_by":
                totals["cited_by"] = answer.get("total_available")
        annotate_book_reviews(pool)
        for name in ("references", "cited_by"):
            if name in out:
                out[name] = [ranking.compact_record(r) for r in out[name]]
        out["seed"] = ranking.compact_record(seed) | {"references_listed": listed_count}
        out["total_available"] = totals
        out["status"] = ("error" if calls and failed == len(calls) else "partial" if failed else "ok")
        return out

    async def _citation_target(self, identifier: str, out: dict) -> tuple[str | None, list | None]:
        """The OpenAlex lookup key for an identifier, or (None, candidates) for an unclear title."""
        try:
            normalized = normalize_identifier(identifier)
        except ValueError:
            normalized = None
        if normalized:
            kind, value = normalized.split(":", 1)
            if kind == "openalex":
                return value, None
            if kind in {"doi", "pmid", "pmcid"}:
                return f"{kind}:{value}", None
            if kind == "arxiv":  # arXiv DOIs name the work without a version
                return "doi:10.48550/arxiv." + re.sub(r"v[1-9]\d*$", "", value).lower(), None
            out.update(status="unsupported", warnings=[f"OpenAlex cannot look up {kind} identifiers."])
            return None, None
        if identifier.startswith(("http://", "https://")):
            out.update(status="unsupported",
                       warnings=["Unknown URLs are not fetched; give a DOI, OpenAlex id or title."])
            return None, None
        found = await self.search(identifier, sources=["openalex"], limit=5, foundational=False)
        out["sources"].extend(found["sources"])
        candidates = [r for r in found["results"] if (r.get("identifiers") or {}).get("openalex")]
        key = _metadata_text_key(ranking.fold(identifier))
        exact = [r for r in candidates if _metadata_text_key(ranking.fold(r["title"])) == key]
        if len(exact) > 1:
            exact = [r for r in exact if not r.get("likely_book_review")] or exact
        if len(exact) == 1:
            out["resolved_by"] = "exact title match in OpenAlex search"
            return exact[0]["identifiers"]["openalex"], None
        if not candidates:
            out["status"] = "error" if found["status"] == "error" else "not_indexed"
            if out["status"] == "not_indexed":
                out["warnings"].append("OpenAlex search found no work for this title.")
            return None, None
        return None, [ranking.compact_record(r) for r in candidates]

    async def resolve(self, identifier: str, sources: list[str] | None = None,
                      *, refresh: bool = False) -> dict:
        if not isinstance(refresh, bool):
            raise ValueError("refresh must be a boolean.")
        explicit = self._source_names(sources)
        try:
            normalized = normalize_identifier(identifier)
        except ValueError as exc:
            if isinstance(identifier, str) and identifier.startswith(("http://", "https://")):
                return {"results": [], "warnings": [str(exc)], "sources": [],
                        "normalized_identifier": None, "status": "unsupported",
                        "routing": {"mode": "identifier", "selected_sources": [],
                                    "reason": "Unknown URLs are not fetched or converted to guessed identifiers."}}
            raise
        kind, value = normalized.split(":", 1)
        arxiv_doi_id = None
        if kind == "doi" and value.startswith("10.48550/arxiv."):
            candidate = value.removeprefix("10.48550/arxiv.")
            if _ARXIV.fullmatch(candidate) and not re.search(r"v[1-9]\d*$", candidate):
                arxiv_doi_id = candidate
        supported = (("arxiv",) + _RESOLVE_SOURCES[kind]
                     if arxiv_doi_id else _RESOLVE_SOURCES[kind])
        selected = explicit or list(supported)
        routing = {"mode": "identifier", "selected_sources": selected, "keyword_inference": False,
                   "reason": f"Exact {kind} lookup using documented provider metadata endpoints.",
                   "ranking": "source-order round robin"}
        parts = await asyncio.gather(*(self._call(source, "resolve",
                                                 f"arxiv:{arxiv_doi_id}"
                                                 if source == "arxiv" and arxiv_doi_id else normalized,
                                                 supported=source in supported, refresh=refresh)
                                       for source in selected))
        checked = []
        for records, status, warnings in parts:
            matching = []
            for record in records:
                if _matches_identifier(record, normalized):
                    record["matched_identifier"] = normalized
                    matching.append(record)
            if len(matching) < len(records):
                warnings.append(f"{status['source']}: excluded metadata not matching the requested identifier.")
                if status["status"] != "partial":
                    status["status"] = "partial" if matching else "empty"
            status["accepted_count"] = len(matching)
            checked.append((matching, status, warnings))
        result = self._assemble(checked, 20, routing)
        result["normalized_identifier"] = normalized
        if arxiv_doi_id:
            result["resolution_relation"] = "Canonical arXiv DOI resolves the latest version, not a fixed version."
        return result
