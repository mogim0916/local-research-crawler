"""Checkpointed, bounded main-text expansion; production networking/parsing only.

Incoming candidates: data/research-expansion/incoming/*.jsonl (atomic files).
Run --ingest-only first to inventory eligible baseline and populate the queue.
Metadata, index pages, biographies and abstracts never increment full-text totals.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from datetime import datetime, timezone
import hashlib
import inspect
import json
import marshal
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import time
import unicodedata
from urllib.parse import urljoin, urlsplit

from lxml import html

from local_crawler.config import Settings
from local_crawler.document_formats import BY_ENGINE
from local_crawler.network import FetchResult, SafeFetcher, normalize_url, url_in_scope
from local_crawler.work_families import summarize_work_families
from local_crawler.corpus_review_overlay import apply_review_decisions

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data/research-expansion"
DOCS = ROOT / "docs/research/expansion"
DISCIPLINES = ("mathematics", "computer_science", "psychology", "philosophy", "education",
               "natural_sciences", "social_sciences", "writing_language")
ELIGIBILITY_POLICY_VERSION = "expansion-maintext-1.4.1-selector-format-literal-identity-v2"
RESOURCE_BUDGET_REVISION = "resource-budget-v3-parent-authorized-20261130"
MAX_NEW_RAW_BYTES = 6_000_000_000
MAX_NEW_DISK_BYTES = 20_000_000_000
MIN_FREE_DISK_BYTES = 10_000_000_000
DEFAULT_STOP_AT_FULLTEXTS = 7000


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def task_capture_id(url):
    return "exp-" + digest(url.encode("utf-8"))[:20]


def positive_fulltext_target(value):
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise argparse.ArgumentTypeError("Full-text stop target must be a positive integer.")
    try:
        target = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Full-text stop target must be a positive integer.") from exc
    if target <= 0:
        raise argparse.ArgumentTypeError("Full-text stop target must be a positive integer.")
    return target


def read_run_allowlist(path, expected_sha256):
    raw = Path(path).read_bytes()
    if digest(raw) != expected_sha256:
        raise ValueError("Run allowlist SHA256 mismatch.")
    manifest = json.loads(raw)
    ids = manifest.get("capture_ids") if isinstance(manifest, dict) else None
    if (not isinstance(ids, list) or not ids
            or any(not isinstance(item, str) or not re.fullmatch(r"exp-[0-9a-f]{20}", item) for item in ids)
            or len(ids) != len(set(ids))):
        raise ValueError("Run allowlist requires a nonempty list of unique expansion capture IDs.")
    return raw, frozenset(ids)


def body_digest(text):
    """Strong identity preserves Unicode, whitespace and line boundaries exactly."""
    return digest(text.encode("utf-8"))


def legacy_normalized_body_digest(text):
    """Diagnostic only: this lossy fingerprint must never prove identity."""
    normalized = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text)).strip()
    return digest(normalized.encode("utf-8"))


def normalize_doi(value):
    if not value:
        return None
    from local_crawler.providers.crossref import canonical_doi
    try:
        return canonical_doi(str(value))
    except (ValueError, TypeError):
        return None


def scoped_unit(candidate, url):
    """Determine body versus navigation without inheriting the seed's role."""
    prefixes = candidate.get("body_url_prefixes", [])
    fragments = candidate.get("allowed_body_url_patterns", [])
    suffixes = candidate.get("body_url_suffixes", [])
    expression = candidate.get("body_url_path_regex")
    path = urlsplit(url).path
    configured = bool(prefixes or fragments or expression or suffixes)
    allowed = any(url_in_scope(url, prefix) for prefix in prefixes)
    allowed = allowed or any(re.search(fragment, url if "://" in fragment else path) for fragment in fragments)
    allowed = allowed or any(path.lower().endswith(suffix.lower()) for suffix in suffixes)
    if expression:
        allowed = allowed or bool(re.fullmatch(expression, path))
    if configured:
        scopes = candidate.get("scopes", [])
        return allowed and (not scopes or any(url_in_scope(url, scope) for scope in scopes))
    return not (candidate.get("discovery_only") is True or candidate.get("count_as_main_text") is False)


def explicit_budget(candidate):
    if candidate.get("book_id"):
        return "book:" + candidate["book_id"], max(1, min(20, int(candidate.get("book_max_documents", 20))))
    if candidate.get("course_id"):
        return candidate["course_id"], max(1, min(40, int(candidate.get("course_max_documents", 40))))
    if candidate.get("journal_id"):
        return "journal:" + candidate["journal_id"], max(1, min(100, int(candidate.get("max_documents", 100))))
    return None, 40


def normalized_origin(url):
    parts = urlsplit(normalize_url(url))
    return parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)


def seed_guards_supported(candidate):
    # Per-article rights/byline/date selection is intentionally not guessed.
    if any(candidate.get(field) for field in ("required_item_filters", "required_item_metadata",
                                              "required_article_policy_markers", "exclude_article_rights_markers")):
        return False
    selectors = any(candidate.get(field) for field in ("allowed_body_url_patterns", "body_url_prefixes",
                                                       "body_url_path_regex", "body_url_suffixes"))
    if (candidate.get("requires_discovery_guards") or candidate.get("discovery_only")) and not selectors:
        return False
    return True


def work_key(url, candidate=None):
    candidate = candidate or {}
    if candidate.get("work_id"):
        return str(candidate["work_id"])
    ids = candidate.get("identifiers", {})
    if ids.get("pmcid"):
        return "pmcid:" + str(ids["pmcid"]).upper()
    if ids.get("arxiv"):
        return "arxiv:" + re.sub(r"v\d+$", "", str(ids["arxiv"]).lower())
    match = re.search(r"/(?:abs|pdf|html)/(\d{4}\.\d{4,5}|[a-z.-]+/\d{7})(?:v\d+)?", url, re.I)
    if "arxiv.org" in url and match:
        return "arxiv:" + match[1].lower()
    match = re.search(r"/(PMC[1-9][0-9]*)/fullTextXML", url, re.I)
    if match:
        return "pmcid:" + match[1].upper()
    if "see.stanford.edu/materials/" in url and "/transcripts/" in url:
        return "see-transcript:" + re.sub(r"\.(?:pdf|html?)$", "", url.lower())
    return None


RENDITION_HOLD = "alternative_after_primary_success"

def official_rendition_key(url, provider, work_id, identifiers):
    """Group only documented government URL renditions with exact record IDs."""
    if (provider not in {"federalregister", "worldbank"} or not isinstance(url, str)
            or not isinstance(identifiers, dict)):
        return None
    record_id = identifiers.get(provider)
    pattern = r"[A-Za-z0-9][A-Za-z0-9-]{1,39}" if provider == "federalregister" else r"[1-9][0-9]{0,19}"
    if (not isinstance(record_id, str) or not re.fullmatch(pattern, record_id)
            or work_id != f"{provider}:{record_id}"):
        return None
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"}:
        return None
    host = parts.hostname or ""
    if provider == "federalregister":
        if host in {"federalregister.gov", "www.federalregister.gov"}:
            match = re.fullmatch(r"/documents/full_text/(?:html|text)/\d{4}/\d{2}/\d{2}/([^/]+)\.(?:html|txt)", parts.path)
        elif host in {"govinfo.gov", "www.govinfo.gov"}:
            match = re.fullmatch(r"/content/pkg/FR-\d{4}-\d{2}-\d{2}/pdf/([^/]+)\.pdf", parts.path)
        else:
            return None
        if match and match[1].casefold() == record_id.casefold():
            return (work_id, "")
    elif host == "worldbank.org" or host.endswith(".worldbank.org"):
        match = re.fullmatch(r"/curated/[^/]+/([0-9]+)/(?:pdf|text|txt)/[^/]+\.(?:pdf|txt)", parts.path, re.I)
        if match:
            # The repository URL ID must also agree across renditions.
            return (work_id, match[1])
    return None


def matches_official_rendition(row, key):
    return all(official_rendition_key(row.get(field), row.get("provider"), row.get("work_id"),
                                      row.get("identifier_assertions")) == key
               for field in ("original_url", "final_url"))


def government_work_has_identity_conflict(state, work_id):
    return bool(state.db.execute(
        "SELECT 1 FROM inventory WHERE json_extract(result,'$.work_id')=? "
        "AND json_extract(result,'$.bibliographic_identity')='conflict' LIMIT 1", (work_id,)
    ).fetchone())


def government_primary_hold_basis(state, candidate, key):
    indexed_id = state.identity("work", key[0])
    primary_id = indexed_id
    selection = "retained_identity_index_capture"
    suppression = state.work_summary["suppressed_capture_ids"].get(indexed_id, {})
    if suppression.get("reason") == "another_eligible_rendition_of_same_work":
        primary_id = suppression.get("representative_capture_id")
        selection = suppression["reason"]
    primary = state._materialized_by_id.get(primary_id) or {}
    if (primary.get("status") != "success" or primary.get("content_role") != "main_text"
            or primary.get("fulltext_eligible") is not True
            or primary.get("bibliographic_identity") == "conflict"
            or primary_id not in state.work_summary["retained_capture_ids"]
            or not primary.get("raw_sha256") or not primary.get("page_sha256")
            or not primary.get("eligibility_policy_version") or not primary.get("eligibility_policy_sha256")
            or not primary.get("metadata_path") or primary["metadata_path"] != candidate.get("metadata_path")):
        return None
    doi = normalize_doi(candidate.get("doi"))
    if candidate.get("doi") and (not doi or doi != primary.get("doi")):
        return None
    if not matches_official_rendition(primary, key):
        return None
    reviews = [
        {"decision": review["decision"], "applies_to": review["applies_to"],
         "decision_sha256": digest(json.dumps(review, ensure_ascii=False, sort_keys=True,
                                              separators=(",", ":")).encode("utf-8"))}
        for review in primary.get("review_decisions", [])
    ]
    return {
        "work_id": key[0], "primary_doc_id": primary_id,
        "primary_raw_sha256": primary["raw_sha256"], "primary_page_sha256": primary["page_sha256"],
        "primary_metadata_path": primary["metadata_path"],
        "primary_eligibility_policy_version": primary["eligibility_policy_version"],
        "primary_eligibility_policy_sha256": primary["eligibility_policy_sha256"],
        "primary_admission_reason": primary.get("admission_reason"),
        "primary_review_decision_refs": sorted(reviews, key=lambda review: review["decision_sha256"]),
        "representation_basis": {"selection": selection, "identity_index_capture_id": indexed_id},
    }


def hold_government_alternative(state, task_row, candidate, key):
    if (task_row["status"] != "queued" or task_row["raw_meta"] or task_row["result"]
            or candidate.get("review_alternative") is True):
        return False
    basis = government_primary_hold_basis(state, candidate, key)
    if not basis:
        return False
    if government_work_has_identity_conflict(state, key[0]):
        return False
    evidence = basis | {"status": RENDITION_HOLD, "held_at": now(),
                        "reason": "eligible_primary_body_for_exact_official_record"}
    held = state.db.execute(
        "UPDATE tasks SET status=?,result=? WHERE url=? AND status='queued' "
        "AND raw_meta IS NULL AND result IS NULL AND completed_at IS NULL",
        (RENDITION_HOLD, json.dumps(evidence, ensure_ascii=False), task_row["url"]),
    )
    state.db.commit()
    return held.rowcount == 1


def government_hold_evidence(task_row):
    try:
        evidence = json.loads(task_row["result"] or "{}")
    except (ValueError, TypeError):
        return None
    if isinstance(evidence, dict) and evidence.get("status") == RENDITION_HOLD:
        return evidence
    return None


def release_government_alternative(state, task_row, reason):
    if not state.allows_url(task_row["url"]):
        return False
    candidate = json.loads(task_row["payload"])
    prior = government_hold_evidence(task_row)
    if not prior and task_row["status"] == "pdf_priority_hold" and task_row["result"] is None:
        key = official_rendition_key(task_row["url"], candidate.get("provider"), candidate.get("work_id"),
                                     candidate.get("identifiers"))
        if key and candidate.get("document_type") == "pdf":
            prior = {"status": "pdf_priority_hold", "work_id": key[0],
                     "reason": "previous_pdf_priority_policy"}
    if not prior or prior["status"] != task_row["status"]:
        return False
    candidate["review_alternative"] = True
    candidate["rendition_hold_release"] = {"reason": reason, "released_at": now(), "previous_hold": prior}
    changed = state.db.execute(
        "UPDATE tasks SET status='queued',payload=?,result=NULL WHERE url=? AND status=? "
        "AND raw_meta IS NULL AND completed_at IS NULL AND result IS ?",
        (json.dumps(candidate, ensure_ascii=False), task_row["url"], prior["status"], task_row["result"]),
    )
    return changed.rowcount == 1


def released_government_alternative_matches_doi(state, candidate, key, doi, known_id):
    if not key or candidate.get("review_alternative") is not True:
        return False
    release = candidate.get("rendition_hold_release")
    if not isinstance(release, dict) or not release.get("released_at"):
        return False
    prior = release.get("previous_hold")
    if not isinstance(prior, dict) or prior.get("work_id") != key[0]:
        return False
    reason = release.get("reason")
    if prior.get("status") == RENDITION_HOLD:
        allowed = reason in {"explicit_review_request", "primary_evidence_invalidated"}
    elif prior.get("status") == "pdf_priority_hold":
        allowed = reason == "explicit_review_request" and candidate.get("document_type") == "pdf"
    else:
        allowed = False
    if not allowed:
        return False
    known = state._materialized_by_id.get(known_id) or {}
    return (normalize_doi(known.get("doi")) == doi and bool(known.get("raw_sha256"))
            and known.get("bibliographic_identity") != "conflict"
            and matches_official_rendition(known, key)
            and not government_work_has_identity_conflict(state, key[0]))


def revalidate_government_holds(state):
    held = state.db.execute(
        "SELECT * FROM tasks WHERE status=? AND raw_meta IS NULL AND completed_at IS NULL",
        (RENDITION_HOLD,),
    ).fetchall()
    if not held:
        return 0
    conflicts = {row.get("work_id") for row in state._materialized_by_id.values()
                 if row.get("bibliographic_identity") == "conflict"}
    released = 0
    for task in held:
        if not state.allows_url(task["url"]):
            continue
        evidence = government_hold_evidence(task)
        if not evidence:
            continue  # preserve unrecognized hold evidence for explicit inspection
        candidate = json.loads(task["payload"])
        key = official_rendition_key(task["url"], candidate.get("provider"), candidate.get("work_id"),
                                     candidate.get("identifiers"))
        basis = government_primary_hold_basis(state, candidate, key) if key and key[0] not in conflicts else None
        if basis and all(field in evidence and evidence[field] == value for field, value in basis.items()):
            continue
        released += release_government_alternative(state, task, "primary_evidence_invalidated")
    if released:
        state.db.commit()
    return released


def publisher_family(publisher):
    if not publisher:
        return None
    value = str(publisher).casefold()
    if re.sub(r"[\W_]+", "", value) in {"bmc", "biomedcentral", "naturepublishinggroup", "natureportfolio", "palgravemacmillan"}:
        return "publisher:springer_nature"
    aliases = (("elsevier", "elsevier"), ("springer nature", "springer_nature"),
               ("nature portfolio", "springer_nature"), ("biomed central", "springer_nature"),
               ("wiley", "wiley"), ("hindawi", "wiley"), ("taylor", "taylor_francis"),
               ("routledge", "taylor_francis"), ("frontiers", "frontiers"),
               ("public library of science", "plos"), ("plos", "plos"),
               ("mdpi", "mdpi"), ("sage", "sage"), ("oxford university", "oxford_up"),
               ("cambridge university", "cambridge_up"))
    for needle, key in aliases:
        if needle in value:
            return "publisher:" + key
    return "publisher:" + re.sub(r"[\W_]+", "_", value, flags=re.UNICODE).strip("_")


def source_family(candidate):
    if candidate.get("publisher"):
        return publisher_family(candidate["publisher"])
    if candidate.get("provider") == "hal":
        return "hal_unknown"
    if candidate.get("source_family_id") and candidate.get("source_family_basis"):
        return candidate["source_family_id"]
    return family(candidate["url"])


def role(reason):
    if "correction_or_status" in reason:
        return "supplement"
    if "code_or_text" in reason:
        return "code"
    if "abstract" in reason:
        return "abstract"
    if any(x in reason for x in ("index", "listing", "wrapper", "landing")):
        return "course_index" if "course" in reason else "landing_page"
    if any(x in reason for x in ("metadata", "biography", "directory")):
        return "metadata"
    if reason.startswith("needs_review"):
        return "unknown"
    return "main_text"


def family(url):
    host = (urlsplit(url).hostname or "").lower()
    if host.endswith("mit.edu"):
        return "mit_ocw"
    if host.endswith("oyc.yale.edu"):
        return "open_yale"
    if host == "see.stanford.edu":
        return "stanford_see"
    if host == "plato.stanford.edu":
        return "stanford_sep"
    if host.endswith("arxiv.org"):
        return "arxiv"
    if ((host == "www.ebi.ac.uk" and "/europepmc/" in url)
            or (host == "eutils.ncbi.nlm.nih.gov" and "/efetch.fcgi" in url)):
        return "pmc_unknown_publisher"
    if host.endswith("cmu.edu"):
        return "cmu_eberly"
    return host


def course_key(url):
    match = re.search(r"https?://[^/]+/courses/([^/]+)", url)
    if match:
        return "mit:" + match[1]
    match = re.search(r"/(?:[^/]+/)?((?:phil|psyc|engl|phys|econ|socy|hist|chem|eeb|mcdb)-[^/]+)", url)
    if "oyc.yale.edu" in url and match:
        return "yale:" + match[1]
    match = re.search(r"/(?:Course/|materials/)(CS\d+|aimlcs\d+|icspmcs\d+)", url, re.I)
    if match:
        return "see:" + match[1].lower()
    if "cs50.harvard.edu" in url:
        match = re.search(r"/([^/]+)/(20\d\d)/", url)
        return "harvard:cs50:" + ":".join(match.groups()) if match else "harvard:cs50"
    if "online.stat.psu.edu" in url:
        match = re.search(r"/(stat\d+)", url, re.I)
        return "pennstate:" + match[1].lower() if match else None
    return None


def document_type(url, mime="", engine=""):
    path = urlsplit(url).path.lower()
    if engine == "jats":
        return "jats_xml"
    if engine in BY_ENGINE:
        return BY_ENGINE[engine].name
    if "html" in mime:
        return "html"
    if "xml" in mime:
        return "xml"
    if "pdf" in mime or path.endswith(".pdf"):
        return "pdf"
    if "wordprocessingml" in mime or path.endswith(".docx"):
        return "docx"
    if mime.startswith("text/plain") or path.endswith((".txt", ".py")):
        return "plain_text"
    if "transcript" in path or ("oyc.yale.edu" in url and "/lecture-" in path):
        return "lecture_transcript"
    return "html"


def admission(page, url, mime="", candidate=None):
    """Conservative, auditable main-text screen; reviewer quality is separate."""
    candidate = candidate or {}
    text = page.get("markdown", "").strip()
    path = urlsplit(url).path.lower()
    host = (urlsplit(url).hostname or "").lower()
    dtype = document_type(url, mime, page.get("engine", ""))
    if page.get("full_text") is False or page.get("quality", {}).get("body_usable") is False or page.get("content_scope") in {
        "abstract_only", "metadata_only", "body_without_prose", "abstract_metadata_or_references",
        "cover_metadata_only", "suspect_text_extraction"
    }:
        return False, "explicit_non_full_text_scope"
    if not scoped_unit(candidate, url):
        return False, "source_declared_discovery_index"
    if candidate.get("body_url_suffixes") == [".pdf"] and dtype != "pdf":
        return False, "source_expected_pdf_body_not_received"
    if dtype == "xml":
        return False, "non_article_xml_requires_review"
    header = (page.get("title", "") + " " + text[:500]).lower()
    if any(x in header for x in ("access denied", "verify you are human", "just a moment...",
                                  "subscribe to continue", "sign in to continue", "making sure you're not a bot")):
        return False, "interstitial_login_or_challenge"
    if candidate.get("candidate_kind") in {"metadata", "metadata_only", "abstract", "abstract_only"}:
        return False, "candidate_is_metadata_or_abstract"
    if any(x in path for x in ("/aboutus/", "/people/", "/faculty/", "/staff/", "/directory/",
                                "/search", "/browse/", "/quicktabs/", "/external-resources/",
                                "/contact/", "/events/", "/programs/", "/references/", "/bibliography/")):
        return False, "navigation_directory_or_biography"
    if host in {"sapiens.org", "www.sapiens.org"} and path.rstrip("/") == "/culture":
        return False, "source_category_index"
    if host == "ocw.mit.edu" and re.fullmatch(r"/courses/[^/]+/pages/calendar/?", path):
        return False, "course_calendar_index"
    if "arxiv.org" in url and path.startswith("/abs/"):
        return False, "abstract_only"
    if "pubmed.ncbi.nlm.nih.gov" in url or "api.crossref.org" in url or "api.openalex.org" in url:
        return False, "bibliographic_metadata_endpoint"
    if page.get("engine") == "jats":
        article_type = str(page.get("source_provenance", {}).get("article_type", "")).lower()
        if article_type in {"correction", "erratum", "retraction", "expression-of-concern", "addendum"}:
            return False, "correction_or_status_notice_not_independent_main_work"
        if not page.get("full_text"):
            return False, page.get("content_scope", "jats_without_main_body")
        return (True, "jats_structural_main_body") if page.get("body_text_chars", 0) >= 1000 else (False, "jats_body_too_short")
    if "openstax.org/books/" in url:
        return False, "needs_review_chapter_boundary_and_section_assembly"
    if page.get("truncated") or text.count("\ufffd") > 2:
        return False, "needs_review_truncation_or_glyph_loss"
    if dtype in {"pdf", "docx"}:
        return (True, "document_main_text") if len(text) >= 500 else (False, "document_text_too_short")
    if dtype == "plain_text":
        if candidate.get("provider") in {"worldbank", "federalregister"} and candidate.get("work_id") and len(text) >= 1500:
            return True, "official_government_main_text_rendition"
        return False, "standalone_code_or_text_requires_genre_review"
    if path in {"", "/", "/courses", "/courses/", "/node", "/node/"}:
        return False, "institution_home_or_node_listing"
    if "/video_galleries/" in path or "mit-ocw-home" in page.get("engine", ""):
        return False, "course_video_gallery_or_home"
    if re.fullmatch(r"/courses/[^/]+/?", path) or re.fullmatch(r"/(?:[^/]+/)?(?:phil|psyc|engl|phys|econ|socy|hist|chem|eeb|mcdb)-[^/]+/?", path):
        return False, "course_landing_or_syllabus_index"
    if "see.stanford.edu" in url and path.startswith("/course/"):
        return False, "course_material_index"
    if path.endswith(("/readings/", "/resource-index/", "/lecture-slides-code/", "/lecture-notes/")):
        return False, "course_reading_or_download_index"
    if "/resources/" in path and len(text) < 2500:
        return False, "download_or_video_resource_wrapper"
    if dtype == "lecture_transcript":
        return (True, "lecture_transcript_main_text") if len(text) >= 3000 else (False, "lecture_summary_without_transcript")
    if len(text) < 1500:
        return False, "html_main_text_too_short"
    link_chars = sum(len(m[0]) for m in re.finditer(r"\[[^\]]+\]\([^)]*\)", text))
    if link_chars / max(1, len(text)) > 0.50:
        return False, "link_heavy_index_or_listing"
    # Standalone biographies outside known directory paths remain excluded.
    if re.search(r"\b(?:biography|staff profile|faculty profile)\b", page.get("title", ""), re.I):
        return False, "biography"
    return True, "substantive_html_main_text"


class State:
    def __init__(self, *, allowed_capture_ids=None):
        self.run_task_urls = None
        checkpoint = DATA / "checkpoint.sqlite"
        if allowed_capture_ids is not None and not checkpoint.is_file():
            raise ValueError("A bounded run requires an existing checkpoint.")
        self._row_cache = None
        self._inventory_revision = 0
        self._counts_cache_key = None
        self._counts_cache = None
        self.work_summary = None
        self.review_summary = None
        self._materialized_by_id = None
        self.scope_rules = []
        self.canonical_rows = {}
        self.canonical_overlay_provenance = None
        self.configured_reviews = []
        self.configured_work_evidence = None
        self._discovery_seen = {}
        DATA.mkdir(parents=True, exist_ok=True)
        DOCS.mkdir(parents=True, exist_ok=True)
        self.lock_file = (DATA / "collector.lock").open("a+b")
        if self.lock_file.tell() == 0:
            self.lock_file.write(b"0")
            self.lock_file.flush()
        self.lock_file.seek(0)
        try:
            if sys.platform == "win32":
                import msvcrt
                msvcrt.locking(self.lock_file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("Another collector owns the checkpoint writer lock; use read-only snapshots while it runs") from exc
        for part in ("incoming", "raw", "pages", "text"):
            (DATA / part).mkdir(exist_ok=True)
        self.db = sqlite3.connect(checkpoint)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
          PRAGMA journal_mode=WAL;
          CREATE TABLE IF NOT EXISTS tasks(
            url TEXT PRIMARY KEY, payload TEXT NOT NULL, status TEXT NOT NULL,
            raw_meta TEXT, result TEXT, created_at TEXT NOT NULL, completed_at TEXT);
          CREATE TABLE IF NOT EXISTS identities(kind TEXT,value TEXT,doc_id TEXT,origin TEXT,
            PRIMARY KEY(kind,value));
          CREATE TABLE IF NOT EXISTS inventory(id TEXT PRIMARY KEY,baseline INTEGER,
            discipline TEXT,source_family TEXT,course TEXT,eligible INTEGER,result TEXT);
          CREATE TABLE IF NOT EXISTS ingested(path TEXT PRIMARY KEY,sha256 TEXT);
          CREATE TABLE IF NOT EXISTS metadata(id TEXT PRIMARY KEY,payload TEXT);
          CREATE TABLE IF NOT EXISTS discovery_queries(id TEXT PRIMARY KEY,payload TEXT,status TEXT,
            cursor TEXT DEFAULT '*',pages INTEGER DEFAULT 0,hits INTEGER DEFAULT 0,error TEXT);
          CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY,payload TEXT);
        """)
        if allowed_capture_ids is not None:
            matched = {}
            for (url,) in self.db.execute("SELECT url FROM tasks"):
                capture_id = task_capture_id(url)
                if capture_id in allowed_capture_ids:
                    matched[url] = capture_id
            if (not matched or len(matched) != len(allowed_capture_ids) or set(matched.values()) != allowed_capture_ids
                    or len(matched) > self.db.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER)):
                self.db.close()
                self.lock_file.close()
                raise ValueError("Run allowlist must resolve to a unique existing task per capture ID.")
            self.run_task_urls = frozenset(matched)
        interrupted = self.db.execute("SELECT * FROM tasks WHERE status='in_progress'").fetchall()
        for task in interrupted:
            if not self.allows_url(task["url"]):
                continue
            if task["raw_meta"]:
                self.db.execute("UPDATE tasks SET status='fetched' WHERE url=?", (task["url"],))
                continue
            candidate = json.loads(task["payload"])
            row = {"id": "exp-" + digest(task["url"].encode())[:20], "original_url": task["url"],
                   "discipline": candidate["discipline"], "source_family": source_family(candidate),
                   "status": "interrupted", "fulltext_eligible": False,
                   "exclusion_reason": "interrupted_before_complete_raw", "acquisition": "failed",
                   "queued_at": task["created_at"], "interruption_detected_at": now(),
                   "error": "Collector stopped before a complete raw response was committed; no original raw available and no automatic same-URL retry."}
            self.inventory(row)
            self.remember("attempted_url", task["url"], row["id"], "expansion")
            self.db.execute("UPDATE tasks SET status='interrupted',result=? WHERE url=?", (json.dumps(row), task["url"]))
            with (DOCS / "manifest.jsonl").open("a", encoding="utf-8", newline="\n") as stream:
                stream.write(json.dumps(row) + "\n")
        if self.run_task_urls is None:
            self.db.execute("UPDATE discovery_queries SET status='interrupted' WHERE status='running'")
            # Older smoke state stored discovery requests among metadata. Requests
            # are not bibliographic records and must have a separate denominator.
            for entry in self.db.execute("SELECT id,payload FROM metadata").fetchall():
                candidate = json.loads(entry[1])
                if candidate.get("search_query"):
                    self._query(candidate)
                    self.db.execute("DELETE FROM metadata WHERE id=?", (entry[0],))
        self.db.commit()
        self.refresh_scope_rules()
        self.load_canonical_overlay()

    def refresh_scope_rules(self):
        rules = []
        for path in sorted((DATA / "incoming").glob("*.jsonl")):
            try:
                candidates = [json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
            except (ValueError, OSError):
                continue
            for candidate in candidates:
                group, cap = explicit_budget(candidate)
                if not group and candidate.get("candidate_kind") == "seed" and any(candidate.get(field) for field in (
                    "allowed_body_url_patterns", "body_url_prefixes", "body_url_path_regex", "body_url_suffixes"
                )):
                    group = course_key(candidate["url"])
                    if group:
                        cap = 40
                    else:
                        group = "scope:" + digest(candidate.get("seed_url", candidate["url"]).encode())[:20]
                        cap = max(1, min(100, int(candidate.get("max_documents", 100))))
                if group:
                    rules.append((candidate, group, cap))
        rule_hash = digest(json.dumps(rules, ensure_ascii=False, sort_keys=True).encode())
        if rule_hash != getattr(self, "scope_rules_sha256", None):
            self._inventory_revision += 1
            self._scope_match_cache = {}
        self.scope_rules_sha256 = rule_hash
        self.scope_rules = rules
        self._rules_by_origin = {}
        for candidate, group, cap in rules:
            for scope in candidate.get("scopes", [candidate["url"]]):
                self._rules_by_origin.setdefault(normalized_origin(scope), []).append((scope, candidate, group, cap))

    def scope_rule(self, url):
        if url in self._scope_match_cache:
            return self._scope_match_cache[url]
        matches = []
        normalized = normalize_url(url)
        for scope, candidate, group, cap in self._rules_by_origin.get(normalized_origin(normalized), []):
            if url_in_scope(normalized, scope):
                exact_body = (candidate.get("candidate_kind") == "fulltext"
                              and normalize_url(candidate["url"]) == normalized
                              and scoped_unit(candidate, normalized))
                matches.append(((len(scope), exact_body), candidate, group, cap))
        result = max(matches, key=lambda item: item[0])[1:] if matches else None
        self._scope_match_cache[url] = result
        return result

    def budget_for(self, url, candidate=None):
        if candidate:
            group, cap = explicit_budget(candidate)
            if group:
                return group, cap
        rule = self.scope_rule(url)
        return (rule[1], rule[2]) if rule else (course_key(url), 40)

    def load_canonical_overlay(self):
        config_path = DOCS / "canonical-overlay.json"
        if not config_path.exists():
            return
        config = json.loads(config_path.read_text(encoding="utf-8"))
        manifest = ROOT / config["manifest_path"]
        if digest(manifest.read_bytes()) != config["manifest_sha256"]:
            raise ValueError("Canonical overlay manifest hash mismatch")
        checked_raw = {}
        for line in manifest.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if row.get("raw_path") and row.get("raw_sha256"):
                if row["raw_path"] not in checked_raw:
                    checked_raw[row["raw_path"]] = digest((ROOT / row["raw_path"]).read_bytes())
                if checked_raw[row["raw_path"]] != row["raw_sha256"]:
                    raise ValueError("Canonical overlay raw hash mismatch: " + row["id"])
            if row.get("fulltext_eligible") is True:
                text_sha = digest((ROOT / row["text_path"]).read_bytes())
                if not row.get("raw_path") or not row.get("raw_sha256") or text_sha != row.get("literal_body_sha256") or text_sha != row.get("text_sha256"):
                    raise ValueError("Canonical overlay literal text identity mismatch: " + row["id"])
            self.canonical_rows[row["id"]] = row
        self.canonical_overlay_provenance = config
        self.configured_reviews = []
        merged_work = {"schema_version": "expansion-work-evidence-1", "reviewed_relationships": [], "provider_relationships": []}
        for kind in ("review_roots", "work_roots"):
            seen_edges = set()
            for entry in config.get(kind, []):
                path = ROOT / entry["path"]
                raw = path.read_bytes()
                if digest(raw) != entry["sha256"]:
                    raise ValueError("Configured evidence root hash mismatch: " + entry["path"])
                evidence = json.loads(raw)
                if kind == "review_roots":
                    self.configured_reviews.append((path, entry["sha256"], evidence))
                else:
                    for field in ("reviewed_relationships", "provider_relationships"):
                        for edge in evidence.get(field, []):
                            fingerprint = digest(json.dumps(edge, sort_keys=True, ensure_ascii=False).encode())
                            if fingerprint not in seen_edges:
                                merged_work[field].append(edge)
                                seen_edges.add(fingerprint)
        if config.get("work_roots"):
            self.configured_work_evidence = merged_work

    def allows_url(self, url):
        return self.run_task_urls is None or url in self.run_task_urls

    def pending_tasks(self):
        query = "SELECT * FROM tasks WHERE status IN ('queued','fetched')"
        urls = ()
        if self.run_task_urls is not None:
            urls = tuple(sorted(self.run_task_urls))
            query += " AND url IN (" + ",".join("?" for _ in urls) + ")"
        return self.db.execute(query + " ORDER BY created_at LIMIT 16000", urls).fetchall()

    def _query(self, candidate):
        if self.run_task_urls is not None:
            return
        payload = json.dumps(candidate, ensure_ascii=False, sort_keys=True)
        query_id = str(candidate.get("query_id", digest(payload.encode()))) + ":" + candidate.get("provider", "unknown")
        if candidate.get("execution_stage"):
            query_id += ":" + str(candidate["execution_stage"])
        self.db.execute("INSERT OR IGNORE INTO discovery_queries(id,payload,status) VALUES(?,?,'queued')", (query_id, payload))

    def identity(self, kind, value):
        if not value:
            return None
        row = self.db.execute("SELECT doc_id FROM identities WHERE kind=? AND value=?", (kind, value)).fetchone()
        return row[0] if row else None

    def remember(self, kind, value, doc_id, origin):
        if value:
            self.db.execute("INSERT OR IGNORE INTO identities VALUES(?,?,?,?)", (kind, value, doc_id, origin))

    def admitted_doi_owner(self, doi):
        """A stale pre-replay identity must not hide an unfetched alternative."""
        if not doi:
            return None
        self.counts()
        return self._admitted_dois.get(doi)

    def inventory(self, row, baseline=False):
        self.db.execute("INSERT OR REPLACE INTO inventory VALUES(?,?,?,?,?,?,?)", (
            row["id"], baseline, row["discipline"], row["source_family"], row.get("course"),
            bool(row.get("fulltext_eligible")), json.dumps(row, ensure_ascii=False)))
        if self._row_cache is not None:
            self._row_cache[row["id"]] = row
        self._inventory_revision += 1

    def enqueue(self, candidate):
        if candidate.get("candidate_kind") in {"metadata", "metadata_only"} or not candidate.get("url"):
            if self.run_task_urls is not None:
                return
            if candidate.get("search_query"):
                self._query(candidate)
                return
            payload = json.dumps(candidate, ensure_ascii=False, sort_keys=True)
            self.db.execute("INSERT OR IGNORE INTO metadata VALUES(?,?)", (digest(payload.encode()), payload))
            return
        try:
            url = normalize_url(candidate["url"])
        except ValueError:
            return
        if not self.allows_url(url) or candidate.get("discipline") not in DISCIPLINES:
            return
        if candidate.get("review_alternative") is True:
            held = self.db.execute("SELECT * FROM tasks WHERE url=? AND status IN (?,?)",
                                   (url, RENDITION_HOLD, "pdf_priority_hold")).fetchone()
            if held and release_government_alternative(self, held, "explicit_review_request"):
                return
        known = self.identity("attempted_url", url)
        if known:
            if candidate.get("work_id") and candidate.get("attribution_evidence"):
                previous = self.db.execute("SELECT eligible FROM inventory WHERE id=?", (known,)).fetchone()
                if previous and previous[0] and not self.identity("work", candidate["work_id"]):
                    self.remember("work", candidate["work_id"], known, "expansion")
                    with (DOCS / "identity-enrichment.jsonl").open("a", encoding="utf-8", newline="\n") as stream:
                        stream.write(json.dumps({"capture_id": known, "work_id": candidate["work_id"],
                            "attribution_evidence": candidate["attribution_evidence"], "recorded_at": now()}, ensure_ascii=False) + "\n")
            if candidate.get("candidate_kind") == "seed":
                discovery_key = (candidate.get("seed_url", url), url)
                if self._discovery_seen.get(discovery_key, 10**9) <= candidate.get("discovery_depth", 0):
                    return
                previous = self.db.execute("SELECT result FROM inventory WHERE id=?", (known,)).fetchone()
                if previous:
                    row = json.loads(previous[0])
                    path = row.get("page_path")
                    if path and (ROOT / path).is_file():
                        response = None
                        if row.get("raw_path") and (ROOT / row["raw_path"]).is_file():
                            raw = (ROOT / row["raw_path"]).read_bytes()
                            if digest(raw) != row.get("raw_sha256"):
                                raise ValueError("Seed raw SHA256 mismatch; discovery stopped")
                            response = FetchResult(row.get("final_url", url), raw, row.get("content_type", "text/html"), row.get("status_code", 200))
                        discover(self, dict(candidate, url=url), json.loads((ROOT / path).read_text(encoding="utf-8")), response)
            return
        candidate = dict(candidate, url=url)
        candidate.pop("rendition_hold_release", None)  # Only a checkpoint hold release may add this record.
        if candidate.get("candidate_kind") == "seed":
            candidate.setdefault("seed_url", url)
            existing = self.db.execute("SELECT count(*) FROM tasks WHERE json_extract(payload,'$.seed_url')=?", (candidate["seed_url"],)).fetchone()[0]
            if existing >= candidate.get("max_documents", 100):
                return
        host = (urlsplit(url).hostname or "").lower()
        status = "source_policy_hold" if (candidate.get("provider") == "propublica" or host == "propublica.org" or host.endswith(".propublica.org")) else "queued" if seed_guards_supported(candidate) else "seed_policy_hold"
        self.db.execute("INSERT OR IGNORE INTO tasks(url,payload,status,created_at) VALUES(?,?,?,?)",
                        (url, json.dumps(candidate, ensure_ascii=False), status, now()))

    def ingest(self):
        self.refresh_scope_rules()
        # Bounded runs operate on pre-existing tasks. Leave incoming files
        # unconsumed so an ordinary run can still ingest every candidate.
        incoming = sorted((DATA / "incoming").glob("*.jsonl")) if self.run_task_urls is None else ()
        for path in incoming:
            raw = path.read_bytes()
            sha = digest(raw)
            old = self.db.execute("SELECT sha256 FROM ingested WHERE path=?", (str(path),)).fetchone()
            if old and old[0] == sha:
                continue
            try:
                entries = [json.loads(line) for line in raw.decode("utf-8-sig").splitlines() if line.strip()]
            except (ValueError, UnicodeError):
                continue  # producer may still be atomically replacing its input
            for candidate in entries:
                self.enqueue(candidate)
            self.db.execute("INSERT OR REPLACE INTO ingested VALUES(?,?)", (str(path), sha))
        for held in self.db.execute("SELECT url,payload FROM tasks WHERE status='seed_policy_hold'").fetchall():
            if self.allows_url(held["url"]) and seed_guards_supported(json.loads(held["payload"])):
                self.db.execute("UPDATE tasks SET status='queued' WHERE url=? AND status='seed_policy_hold'", (held["url"],))
        self.db.commit()

    def baseline(self):
        policy_hash = digest((inspect.getsource(admission) + inspect.getsource(work_key) + inspect.getsource(body_digest) + ELIGIBILITY_POLICY_VERSION).encode())
        previous = self.db.execute("SELECT payload FROM runs WHERE id='baseline-policy'").fetchone()
        if previous and json.loads(previous[0]).get("sha256") == policy_hash:
            return
        previous_path = DOCS / "baseline-inventory.jsonl"
        if previous_path.exists():
            snapshot = DOCS / f"baseline-inventory-{digest(previous_path.read_bytes())[:16]}.jsonl"
            if not snapshot.exists():
                snapshot.write_bytes(previous_path.read_bytes())
        self.db.execute("DELETE FROM inventory WHERE baseline=1")
        self.db.execute("DELETE FROM identities WHERE origin='baseline'")
        path = ROOT / "docs/research/reparsed-samples.json"
        if not path.exists():
            path = ROOT / "docs/research/crawl-samples.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        for old in data["samples"]:
            original = normalize_url(old["original_url"])
            row = {"id": "baseline:" + old["id"], "discipline": old.get("discipline", "computer_science"),
                   "source_family": family(original), "course": self.budget_for(old.get("final_url", original))[0],
                   "original_url": original, "final_url": old.get("final_url", original),
                   "baseline": True, "fulltext_eligible": False, "status": old["status"],
                   "raw_sha256": old.get("raw_sha256"), "raw_path": old.get("raw_path"),
                   "page_path": old.get("output_path"), "fetched_at": old.get("fetched_at"),
                   "eligibility_policy_version": ELIGIBILITY_POLICY_VERSION,
                   "eligibility_policy_sha256": policy_hash, "work_id": work_key(original),
                   "discovery_provider": "v1_capture", "acquisition_provider": "static_web",
                   "content_host": urlsplit(old.get("final_url", original)).hostname,
                   "source_family_basis": "institution_or_collection_from_host"}
            self.remember("attempted_url", original, row["id"], "baseline")
            if old.get("output_path") and (ROOT / old["output_path"]).is_file() and old["status"] == "success":
                page = json.loads((ROOT / old["output_path"]).read_text(encoding="utf-8"))
                rule = self.scope_rule(row["final_url"])
                eligible, reason = admission(page, row["final_url"], old.get("content_type", ""), rule[0] if rule else None)
                sha = body_digest(page.get("markdown", ""))
                duplicate = (self.identity("work", row["work_id"]) or self.identity("body_literal_utf8_v2", sha)
                             or self.identity("canonical_url", row["final_url"]))
                row.update(fulltext_eligible=eligible, admission_reason=reason,
                           title=page.get("title"), chars=len(page.get("markdown", "")),
                           literal_body_sha256=sha, body_fingerprint_version="literal-markdown-utf8-v2",
                           normalized_body_sha256=legacy_normalized_body_digest(page.get("markdown", "")),
                           normalized_body_fingerprint_version="nfkc-whitespace-v1-diagnostic-only",
                           parser_body_hash_diagnostic=page.get("body_hash"), duplicate_of=duplicate,
                           document_type=document_type(row["final_url"], old.get("content_type", ""), page.get("engine", "")),
                           exclusion_reason=reason if not eligible else None,
                           content_role=role(reason), full_text_eligibility=("needs_review" if reason.startswith("needs_review") else
                               "eligible" if eligible else "ineligible"))
                if row["fulltext_eligible"]:
                    self.remember("body_literal_utf8_v2", sha, row["id"], "baseline")
                    self.remember("canonical_url", row["final_url"], row["id"], "baseline")
                    self.remember("doi", normalize_doi(page.get("doi")), row["id"], "baseline")
                    self.remember("work", row["work_id"], row["id"], "baseline")
            self.inventory(row, True)
        self.db.execute("INSERT OR REPLACE INTO runs VALUES('baseline-policy',?)", (json.dumps({
            "version": ELIGIBILITY_POLICY_VERSION, "sha256": policy_hash,
            "source_manifest_sha256": digest(path.read_bytes()), "assessed_at": now()}),))
        self.db.commit()
        output = DOCS / "baseline-inventory.jsonl"
        with output.open("w", encoding="utf-8", newline="\n") as stream:
            for entry in self.db.execute("SELECT result FROM inventory WHERE baseline=1 ORDER BY id"):
                stream.write(entry[0] + "\n")

    def counts(self):
        evidence_path = DOCS / "optimization/work-evidence.json"
        review_path = DOCS / "optimization/corpus-review-decisions.json"
        evidence_stamp = evidence_path.stat().st_mtime_ns if evidence_path.exists() else 0
        review_stamp = review_path.stat().st_mtime_ns if review_path.exists() else 0
        manual_paths = []  # Only explicitly pinned authoritative evidence is admitted.
        manual_stamps = tuple((str(path), path.stat().st_mtime_ns) for path in manual_paths)
        pdf_review = DOCS / "reviews/pdf-limit-audit-20261130T120655Z/reclassification-required.jsonl"
        pdf_stamp = pdf_review.stat().st_mtime_ns if pdf_review.exists() else 0
        key = (self._inventory_revision, evidence_stamp, review_stamp, pdf_stamp, manual_stamps)
        if key == self._counts_cache_key:
            return self._counts_cache
        if self._row_cache is None:
            self._row_cache = {row["id"]: row for item in self.db.execute("SELECT result FROM inventory")
                               if (row := json.loads(item[0]))}
        evidence = self.configured_work_evidence or (json.loads(evidence_path.read_text(encoding="utf-8")) if evidence_path.exists() else {})
        rows = list(self._row_cache.values())
        derived = []
        for original in rows:
            row = dict(original)
            canonical = self.canonical_rows.get(row["id"])
            if canonical and row.get("raw_sha256") == canonical.get("raw_sha256"):
                row.update(canonical)
                row["derived_replay_overlay"] = self.canonical_overlay_provenance
            if row.get("publisher"):
                row.update(source_family=publisher_family(row["publisher"]), source_family_basis="observed_publisher_concentration_rule_v2")
            elif row.get("provider") == "hal":
                row.update(source_family="hal_unknown", source_family_basis="publisher_unknown_hal_repository_fallback")
            if (urlsplit(row.get("original_url", "")).hostname or "").lower() in {"sapiens.org", "www.sapiens.org"}:
                row["news_currentness"] = "historical_archive"
            current_url = row.get("canonical_url") or row.get("final_url") or row["original_url"]
            rule = self.scope_rule(current_url)
            row["course"] = self.budget_for(current_url, row)[0] or row.get("course")
            if rule and not scoped_unit(rule[0], current_url):
                row.update(fulltext_eligible=False, full_text_eligibility="ineligible", exclusion_reason="source_declared_discovery_index")
            derived.append(row)
        rows = derived
        self.review_summary = {"applied_decisions": [], "pending_decisions": [], "admission_exclusions_applied": 0}
        self.review_evidence_provenance = []
        roots = self.configured_reviews or [(path, digest(path.read_bytes()), json.loads(path.read_bytes()))
                                            for path in ([review_path] if review_path.exists() else []) + manual_paths]
        for path, evidence_sha, review_evidence in roots:
            rows, report = apply_review_decisions(rows, review_evidence)
            self.review_summary["applied_decisions"].extend(report["applied_decisions"])
            self.review_summary["pending_decisions"].extend(report["pending_decisions"])
            self.review_summary["admission_exclusions_applied"] += report["admission_exclusions_applied"]
            try:
                label = path.relative_to(ROOT).as_posix()
            except ValueError:
                label = str(path)
            self.review_evidence_provenance.append({"path": label, "sha256": evidence_sha})
        if pdf_review.exists():
            exclusions = {item["capture_id"]: item for line in pdf_review.read_text(encoding="utf-8").splitlines()
                          if (item := json.loads(line))}
            rows = [dict(row, fulltext_eligible=False, full_text_eligibility="ineligible",
                         exclusion_reason="independent_pdf_audit_parser_limit",
                         derived_exclusion_evidence=pdf_review.relative_to(ROOT).as_posix())
                    if row["id"] in exclusions and row.get("raw_sha256") == exclusions[row["id"]]["raw_sha256"]
                    else row for row in rows]
        self._materialized_by_id = {row["id"]: row for row in rows}
        self.work_summary = summarize_work_families(rows, evidence, replay_identity=True)
        retained_ids = set(self.work_summary["retained_capture_ids"])
        for row in self._materialized_by_id.values():
            row["counted_as_independent_work"] = row["id"] in retained_ids
            row["graph_retained_work_representative"] = row["id"] in retained_ids
        eligible = [self._materialized_by_id[capture_id] for capture_id in self.work_summary["retained_capture_ids"]]
        self._admitted_dois = {doi: row["id"] for row in eligible
                               if (doi := normalize_doi(row.get("doi"))) and row.get("bibliographic_identity") != "conflict"}
        result = {"total": len(eligible), "discipline": Counter(
                      r.get("reviewed_primary_discipline") or r["discipline"] for r in eligible
                      if r.get("reviewed_primary_discipline") or not r.get("discovery_discipline_mismatch")),
                  "family": Counter(r["source_family"] for r in eligible),
                  "course": Counter(r.get("course") for r in eligible if r.get("course")),
                  "reviewed_discipline": Counter(r.get("reviewed_primary_discipline") for r in eligible if r.get("reviewed_primary_discipline"))}
        self._counts_cache_key, self._counts_cache = key, result
        return result

    def summary(self, run_id=None):
        counts = self.counts()
        retained_ids = set((self.work_summary or {}).get("retained_capture_ids", []))
        rows = self.db.execute("SELECT baseline,eligible,result FROM inventory").fetchall()
        outcomes = Counter()
        excluded = Counter()
        raw_bytes = 0
        channels = Counter()
        for item in rows:
            row = json.loads(item[2])
            outcomes[("baseline_" if item[0] else "new_") + row["status"]] += 1
            if not item[1]:
                excluded[row.get("exclusion_reason", row.get("admission_reason", row["status"]))] += 1
            if not item[0]:
                raw_bytes += row.get("fetched_bytes", 0)
            if row["id"] in retained_ids:
                channel = row.get("source_channel") or ("academic" if row["source_family"] == "stanford_sep" else "university")
                channels["academic" if channel == "scholarly" else channel] += 1
        result = {"schema_version": 1, "updated_at": now(), "run_id": run_id,
                  "eligibility_policy_version": ELIGIBILITY_POLICY_VERSION,
                  "target_unique_main_text": 7000, "discipline_targets": dict.fromkeys(DISCIPLINES, 875),
                  "unique_main_text_total": counts["total"],
                  "count_basis": "Known work-family representations/containment materialized without deleting captures; eligibility/topic/family claims remain provisional",
                  "canonical_overlay": self.canonical_overlay_provenance,
                  "review_evidence_provenance": self.review_evidence_provenance,
                  "scope_rules_sha256": self.scope_rules_sha256,
                  "work_family_suppressed_rows": len((self.work_summary or {}).get("suppressed_capture_ids", {})),
                  "work_family_pending_relationships": len((self.work_summary or {}).get("pending_relationships", [])),
                  "review_overlay_applied_decisions": len((self.review_summary or {}).get("applied_decisions", [])),
                  "review_overlay_exclusions": (self.review_summary or {}).get("admission_exclusions_applied", 0),
                  "reviewed_primary_discipline_counts": dict(counts["reviewed_discipline"]),
                  "baseline_eligible": sum(bool(r[0]) and json.loads(r[2])["id"] in retained_ids for r in rows),
                  "new_eligible": sum(not r[0] and json.loads(r[2])["id"] in retained_ids for r in rows),
                  "flat_admitted_representation_rows": sum(bool(r[1]) for r in rows),
                  "by_discipline": dict(counts["discipline"]), "by_source_family": dict(counts["family"]),
                  "discipline_count_status": "primary labels are query/seed intent pending subject-review adjudication; not verified 875-per-discipline attainment",
                  "by_discipline_pending_subject_review": dict(counts["discipline"]),
                  "by_source_channel": dict(channels),
                  "source_channel_soft_targets": {"academic": 4000, "university": 1500, "government": 1000, "news": 500},
                  "source_family_count_status": "Provisional observed metadata taxonomy; unknown/incomplete publisher values remain visible; not an independent 20-percent-diversity certification",
                  "discipline_gaps": {d: max(0, 875 - counts["discipline"][d]) for d in DISCIPLINES},
                  "outcomes": dict(outcomes), "exclusions": dict(excluded),
                  "metadata_only_records": self.db.execute("SELECT count(*) FROM metadata").fetchone()[0],
                  "discovery_query_status": dict(self.db.execute("SELECT status,count(*) FROM discovery_queries GROUP BY status").fetchall()),
                  "metadata_hits_with_repeats": self.db.execute("SELECT coalesce(sum(hits),0) FROM discovery_queries").fetchone()[0],
                  "metadata_count_unit": "Unique provider-record IDs; cross-provider work duplicates remain metadata and do not add full bodies",
                  "queue_status": dict(self.db.execute("SELECT status,count(*) FROM tasks GROUP BY status").fetchall()),
                  "new_raw_bytes": raw_bytes,
                  "limits": {"source_family_max_main_text": 1400, "course_max_main_text": 40,
                             "metadata_provider_records": 16000, "new_body_candidate_attempts": 12000,
                             "run_seconds": 5400, "new_raw_bytes": MAX_NEW_RAW_BYTES,
                             "new_total_disk_bytes": MAX_NEW_DISK_BYTES, "min_free_disk_bytes": MIN_FREE_DISK_BYTES,
                             "resource_budget_revision": RESOURCE_BUDGET_REVISION},
                  "notes": ["Eligibility is a conservative structural screen; subject reviewers decide extraction quality.",
                            "Metadata, abstracts, resource indices and staff biographies are excluded from main-text totals.",
                            "Existing baseline artifacts remain untouched; baseline eligibility is reassessed."]}
        tmp = DOCS / "summary.tmp"
        tmp.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(DOCS / "summary.json")
        return result

    def export(self):
        # Immutable capture events stay in manifest.jsonl; this separate current
        # view can incorporate explicit offline replays and admission changes.
        path = DOCS / "current-inventory.tmp"
        with path.open("w", encoding="utf-8", newline="\n") as stream:
            for row in self.db.execute("SELECT result FROM inventory WHERE baseline=0 ORDER BY rowid"):
                stream.write(row[0] + "\n")
        path.replace(DOCS / "current-inventory.jsonl")
        self.counts()
        materialized = DOCS / "materialized-inventory.tmp"
        with materialized.open("w", encoding="utf-8", newline="\n") as stream:
            for row in self._materialized_by_id.values():
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        materialized.replace(DOCS / "materialized-inventory.jsonl")


class CaptureFetcher:
    def __init__(self, state):
        self.inner = SafeFetcher(concurrency=6, sec_contact_email=Settings.from_env().sec_contact_email)
        self.state = state
        self.context = {}
        self.responses = {}

    async def fetch(self, url, **kwargs):
        task = asyncio.current_task()
        candidate, doc_id, cached = self.context[task]
        if cached:
            raw_path = ROOT / cached["raw_path"]
            raw = raw_path.read_bytes()
            if digest(raw) != cached["raw_sha256"]:
                raise ValueError("Checkpoint raw SHA256 mismatch; original not overwritten")
            response = FetchResult(cached["final_url"], raw, cached["content_type"], cached["status_code"])
        else:
            response = await self.inner.fetch(url, **kwargs)
            extension = ".pdf" if response.content.startswith(b"%PDF-") else ".xml" if "xml" in response.content_type else ".txt" if response.content_type.startswith("text/plain") else ".html"
            path = DATA / "raw" / f"{doc_id}{extension}"
            if path.exists():
                raise ValueError("Raw artifact already exists outside checkpoint; original not overwritten")
            temporary = path.with_suffix(path.suffix + ".tmp")
            temporary.write_bytes(response.content)
            temporary.replace(path)
            cached = {"raw_path": path.relative_to(ROOT).as_posix(), "raw_sha256": digest(response.content),
                      "final_url": response.url, "content_type": response.content_type,
                      "status_code": response.status_code, "fetched_bytes": len(response.content), "fetched_at": now()}
            self.state.db.execute("UPDATE tasks SET status='fetched',raw_meta=? WHERE url=?",
                                  (json.dumps(cached), candidate["url"]))
            self.state.db.commit()
        self.responses[task] = (response, cached)
        return response

    async def aclose(self):
        await self.inner.aclose()


def discover(state, candidate, page, response):
    if getattr(state, "run_task_urls", None) is not None or candidate.get("candidate_kind") != "seed":
        return
    depth = candidate.get("discovery_depth", 0)
    if depth >= candidate.get("max_depth", 3):
        return
    if not hasattr(state, "_discovery_seen"):
        state._discovery_seen = {}
    key = (candidate.get("seed_url", candidate["url"]), candidate["url"])
    if state._discovery_seen.get(key, 10**9) <= depth:
        return
    state._discovery_seen[key] = depth
    scopes = candidate.get("scopes", [candidate.get("seed_url", candidate["url"])])
    links = list(page.get("links", [])) if page else []
    if response and "html" in response.content_type:
        try:
            document = html.fromstring(response.content)
            links.extend(urljoin(response.url, u) for u in document.xpath("//a/@href"))
        except ValueError:
            pass
    links = list(dict.fromkeys(links))
    links.sort(key=lambda link: not scoped_unit(candidate, link))
    for raw_url in links[:1500]:
        try:
            url = normalize_url(raw_url)
        except ValueError:
            continue
        path = urlsplit(url).path.lower()
        if urlsplit(url).query or not any(url_in_scope(url, scope) for scope in scopes):
            continue
        if candidate.get("url_pattern") and not re.fullmatch(candidate["url_pattern"], url):
            continue
        if any(x in path for x in ("/aboutus/", "/people/", "/search", "/external-resources/", "/directory/", "/faculty/")):
            continue
        if "/download" in path and not (
            "/article/download/" in path
            and any(candidate.get(field) for field in ("allowed_body_url_patterns", "body_url_prefixes", "body_url_path_regex", "body_url_suffixes"))
            and scoped_unit(candidate, url)
        ):
            continue
        extension = Path(path).suffix
        if extension and extension not in {".pdf", ".docx", ".html", ".htm", ".txt", ".py", ".php"}:
            continue
        next_candidate = dict(candidate, url=url, seed_url=candidate.get("seed_url", candidate["url"]),
                              discovery_depth=depth + 1, discovery_only=not scoped_unit(candidate, url),
                              count_as_main_text=scoped_unit(candidate, url))
        state.enqueue(next_candidate)


async def run(args):
    stop_at_fulltexts = positive_fulltext_target(getattr(args, "stop_at_fulltexts", DEFAULT_STOP_AT_FULLTEXTS))
    allowlist = getattr(args, "run_allowlist", None)
    allowlist_raw = allowed_capture_ids = None
    if allowlist is not None:
        if args.ingest_only:
            raise ValueError("Run allowlist applies to pre-existing tasks, not --ingest-only.")
        allowlist_raw, allowed_capture_ids = read_run_allowlist(*allowlist)
    state = State(allowed_capture_ids=allowed_capture_ids)
    state.baseline()
    state.ingest()
    state.export()
    if args.ingest_only:
        print(json.dumps(state.summary(), ensure_ascii=False), flush=True)
        return
    from local_crawler.service import CrawlerService
    # Load dynamic adapters before freezing hashes, not midway through a run.
    from local_crawler.hal import HALProvider
    from local_crawler.discovery import WebDiscovery
    from local_crawler.pmc_fulltext import pmc_fulltext_url
    from local_crawler.providers.pubmed import EuropePMCProvider
    from local_crawler.public_documents import WorldBankDocuments, FederalRegister
    from local_crawler.providers.crossref import CrossrefProvider
    from local_crawler.providers.openalex import OpenAlexProvider
    from local_crawler.research import ArxivSearch
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    source_files = sorted(p for p in (ROOT / "src/local_crawler").rglob("*") if p.suffix in {".py", ".json"})
    revisions = {p.relative_to(ROOT).as_posix(): digest(p.read_bytes()) for p in source_files}
    parser_revision = digest(json.dumps(revisions, sort_keys=True).encode())
    eligibility_policy_hash = digest(marshal.dumps(admission.__code__) + marshal.dumps(work_key.__code__))
    loaded_functions = {}
    for module_name, module in list(sys.modules.items()):
        if not module_name.startswith("local_crawler") or module is None:
            continue
        for name, value in vars(module).items():
            if inspect.isfunction(value) and getattr(value, "__module__", None) == module_name:
                loaded_functions[module_name + "." + name] = digest(marshal.dumps(value.__code__))
            elif inspect.isclass(value) and getattr(value, "__module__", None) == module_name:
                for method_name, method in vars(value).items():
                    if inspect.isfunction(method):
                        loaded_functions[module_name + "." + name + "." + method_name] = digest(marshal.dumps(method.__code__))
    loaded_code_hash = digest(json.dumps(loaded_functions, sort_keys=True).encode())
    configuration = {"profile": "lite", "max_input_bytes": 10 * 1024 * 1024,
                     "http_concurrency": 6, "per_host_tasks": 2, "arxiv_tasks": 1,
                     "parse_concurrency": 1, "family_max": 1400, "course_max": 40, "book_max": 20, "journal_acquisition_max": 100,
                     "run_seconds": args.run_seconds, "idle_seconds": args.idle_seconds,
                     "stop_at_fulltexts": stop_at_fulltexts,
                     "eligibility_policy_version": ELIGIBILITY_POLICY_VERSION,
                     "resource_budget_revision": RESOURCE_BUDGET_REVISION,
                     "max_new_raw_bytes": MAX_NEW_RAW_BYTES, "max_new_disk_bytes": MAX_NEW_DISK_BYTES,
                     "min_free_disk_bytes": MIN_FREE_DISK_BYTES,
                     "canonical_overlay": state.canonical_overlay_provenance,
                     "scope_rules_sha256": state.scope_rules_sha256}
    if allowlist_raw is not None:
        configuration["bounded_run"] = {"capture_id_count": len(allowed_capture_ids),
                                        "allowlist_sha256": digest(allowlist_raw),
                                        "discovery_enabled": False}
    configuration_hash = digest(json.dumps(configuration, sort_keys=True).encode())
    run_metadata = {"started_at": now(), "source_hashes": revisions,
                    "loaded_function_hashes": loaded_functions, "loaded_code_sha256": loaded_code_hash,
                    "eligibility_policy_sha256": eligibility_policy_hash,
                    "parser_revision_sha256": parser_revision, "configuration": configuration,
                    "configuration_sha256": configuration_hash,
                    "collection_revision_sha256": digest(Path(__file__).read_bytes())}
    (DOCS / "runs").mkdir(exist_ok=True)
    source_snapshot = DATA / "run-code" / run_id
    for source_file in source_files + [Path(__file__)]:
        relative = source_file.relative_to(ROOT)
        destination = source_snapshot / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(source_file.read_bytes())
    if allowlist_raw is not None:
        (source_snapshot / "run-allowlist.json").write_bytes(allowlist_raw)
    (DOCS / "runs" / f"{run_id}.json").write_text(json.dumps(run_metadata, indent=2), encoding="utf-8")
    state.db.execute("INSERT INTO runs VALUES(?,?)", (run_id, json.dumps(run_metadata)))
    state.db.commit()
    fetcher = CaptureFetcher(state)
    service = CrawlerService(Settings(db_path=DATA / "archive.db"), fetcher=fetcher)
    active = {}
    active_urls = set()
    active_work_ids = set()
    active_hosts = Counter()
    started = time.monotonic()
    completed = 0
    idle_since = None

    async def discovery_worker():
        provider = EuropePMCProvider(fetcher.inner)
        web = WebDiscovery(fetcher.inner)
        hal_provider = HALProvider(fetcher.inner)
        worldbank = WorldBankDocuments(fetcher.inner)
        federalregister = FederalRegister(fetcher.inner)
        crossref = CrossrefProvider(fetcher.inner)
        openalex = OpenAlexProvider(fetcher.inner)
        arxiv = ArxivSearch(fetcher.inner)
        metadata_root = DATA / "metadata" / run_id
        metadata_root.mkdir(parents=True, exist_ok=True)
        while time.monotonic() - started < args.run_seconds:
            state.ingest()
            queries = state.db.execute("SELECT * FROM discovery_queries WHERE status='queued'").fetchall()
            if not queries:
                await asyncio.sleep(2)
                continue
            counts = state.counts()
            queries.sort(key=lambda r: (counts["discipline"][json.loads(r["payload"])["discipline"]], r["pages"], r["hits"]))
            query = queries[0]
            candidate = json.loads(query["payload"])
            provider_name = candidate.get("provider")
            if provider_name not in {"europe_pmc", "europepmc", "hal", "web", "worldbank", "federalregister", "crossref", "openalex", "arxiv"}:
                state.db.execute("UPDATE discovery_queries SET status='provider_not_connected' WHERE id=?", (query["id"],))
                state.db.commit()
                continue
            if state.db.execute("SELECT count(*) FROM metadata").fetchone()[0] >= 16000:
                return
            hosts = {"europe_pmc": "www.ebi.ac.uk", "europepmc": "www.ebi.ac.uk", "hal": "api.archives-ouvertes.fr",
                     "worldbank": "search.worldbank.org", "federalregister": "www.federalregister.gov",
                     "crossref": "api.crossref.org", "openalex": "api.openalex.org", "arxiv": "export.arxiv.org"}
            host = hosts.get(provider_name, "web_metadata")
            if active_hosts[host] >= 2:
                await asyncio.sleep(0.2)
                continue
            active_hosts[host] += 1
            state.db.execute("UPDATE discovery_queries SET status='running' WHERE id=?", (query["id"],))
            state.db.commit()
            try:
                shared_hits = state.db.execute("SELECT coalesce(sum(hits),0) FROM discovery_queries WHERE json_extract(payload,'$.query_id')=?",
                                               (candidate.get("query_id"),)).fetchone()[0]
                remaining = candidate.get("metadata_max_results", 250) - shared_hits
                remaining = min(remaining, 16000 - state.db.execute("SELECT count(*) FROM metadata").fetchone()[0])
                if remaining <= 0:
                    state.db.execute("UPDATE discovery_queries SET status='query_budget_complete' WHERE id=?", (query["id"],))
                    state.db.commit()
                    continue
                if provider_name in {"europe_pmc", "europepmc"}:
                    await asyncio.sleep(2)  # conservative metadata rate during root's benchmark
                    result = await provider.search(candidate["search_query"], limit=min(100, remaining),
                                                   open_access_only=True, cursor_mark=query["cursor"] or "*")
                elif provider_name == "hal":
                    result = await hal_provider.search(candidate["search_query"], limit=min(100, remaining),
                                                       cursor_mark=query["cursor"] or "*", files_only=True)
                elif provider_name == "worldbank":
                    result = await worldbank.search(candidate["search_query"], limit=min(100, remaining), offset=query["hits"])
                    result.update(has_more=result.get("next_offset") is not None, next_cursor_mark=str(result.get("next_offset", "")))
                elif provider_name == "federalregister":
                    result = await federalregister.search(candidate["search_query"], limit=min(100, remaining), page=query["pages"] + 1)
                    result.update(has_more=result.get("next_page") is not None, next_cursor_mark=str(result.get("next_page", "")))
                elif provider_name == "crossref":
                    result = await crossref.search(candidate["search_query"], limit=min(20, remaining), open_access_only=True)
                    result["has_more"] = False
                elif provider_name == "openalex":
                    result = await openalex.search(candidate["search_query"], limit=min(50, remaining), open_access_only=True)
                    result["has_more"] = False
                elif provider_name == "arxiv":
                    raw_result = await arxiv.search(candidate["search_query"], limit=min(20, remaining), sort_by="relevance", start=query["hits"])
                    records = []
                    for paper in raw_result.get("results", raw_result.get("papers", [])):
                        raw_identifier = str(paper.get("id", ""))
                        identifier = re.sub(r"v\d+$", "", raw_identifier.split("/abs/", 1)[-1])
                        locations = [{"url": paper["pdf_url"], "format": "pdf", "access": "open"}] if paper.get("pdf_url") else []
                        records.append({"id": "arxiv:" + identifier, "title": paper.get("title"), "authors": paper.get("authors", []),
                                        "doi": "10.48550/arxiv." + identifier if identifier else None,
                                        "identifiers": {"arxiv": identifier}, "related_publication_doi": paper.get("doi"),
                                        "fulltext_urls": locations, "publication_type": "preprint"})
                    next_start = raw_result.get("pagination", {}).get("next_start")
                    result = {"results": records, "warnings": raw_result.get("warnings", []),
                              "has_more": next_start is not None, "next_cursor_mark": str(next_start) if next_start is not None else None}
                else:
                    result = await web.search(candidate["search_query"], limit=min(20, remaining),
                                              domains=candidate.get("domains"), category=candidate.get("category", "all"))
                    if result.get("status") == "error":
                        raise ValueError(json.dumps(result.get("errors", result.get("warnings", []))))
                    result["results"] = [{"id": r.get("url"), "title": r.get("title"),
                                          "publisher": candidate.get("publisher"),
                                          "fulltext_urls": [{"url": r["url"], "access": "public_candidate", "format": "html"}]}
                                         for r in result.get("results", []) if r.get("url")]
                    result["has_more"] = False
                if result.get("status") == "error":
                    raise ValueError(json.dumps(result.get("errors", result.get("warnings", []))))
                records = result.get("results", [])
                page_id = digest((query["id"] + ":" + str(query["pages"])).encode())[:20]
                path = metadata_root / f"{page_id}.json"
                page = {"query_id": candidate.get("query_id"), "query": candidate["search_query"],
                        "test_mode": "collection_topic_discovery_not_frozen_benchmark",
                        "provider": provider_name, "cursor": query["cursor"], "retrieved_at": now(), "result": result}
                path.write_text(json.dumps(page, ensure_ascii=False, indent=2), encoding="utf-8")
                for rank, record in enumerate(records, start=1):
                    metadata_id = provider_name + ":" + str(record.get("id", digest(json.dumps(record, sort_keys=True).encode())))
                    state.db.execute("INSERT OR IGNORE INTO metadata VALUES(?,?)", (metadata_id, json.dumps(record, ensure_ascii=False)))
                    for location in record.get("fulltext_urls", []):
                        if (location.get("access") not in {"open", "open_access", "public_candidate"}
                                and not (provider_name in {"hal", "worldbank", "federalregister"} and location.get("access") == "unknown")) or not location.get("url"):
                            continue
                        body_url = location["url"]
                        if provider_name in {"europe_pmc", "europepmc"} and record.get("identifiers", {}).get("pmcid"):
                            body_url = pmc_fulltext_url(record["identifiers"]["pmcid"])
                        incoming = {"url": body_url, "discipline": candidate["discipline"],
                                    "source_name": record.get("journal") or candidate.get("source_name") or provider_name,
                                    "provider": provider_name, "query_id": candidate.get("query_id"),
                                    "query_rank": query["hits"] + rank, "candidate_kind": "fulltext",
                                    "document_type": "jats_xml" if "efetch.fcgi" in body_url else location.get("format"), "doi": record.get("doi"),
                                    "publisher": record.get("publisher"), "identifiers": record.get("identifiers", {}),
                                    "expected_title": record.get("title"), "source_channel": candidate.get("source_channel", "academic"),
                                    "metadata_path": path.relative_to(ROOT).as_posix(), "license": location.get("license"),
                                    "access_assertion": location.get("access"),
                                    "publication_type": record.get("publication_type", record.get("document_type")),
                                    "publication_status_claims": record.get("publication_status_claims", []),
                                    "publication_update_relations": record.get("publication_update_relations", []),
                                    "work_type": record.get("work_type"), "work_relationships": record.get("work_relationships", []),
                                    "primary_source_genre": record.get("document_type", "scholarly_preprint" if provider_name == "arxiv" else "unknown"),
                                    "related_publication_doi": record.get("related_publication_doi"),
                                    "policy_note": ("Official EuropePMC isOpenAccess=Y and inEPMC=Y metadata; production fixed endpoint reader owns OA API policy" if provider_name in {"europepmc", "europe_pmc"} else
                                                    "Public URL from bounded metadata discovery; body separately fetched with robots and all production limits"),
                                    "learner_alignment": "robustness_test_only"}
                        if provider_name in {"worldbank", "federalregister"}:
                            incoming.update(work_id=record["id"], source_family_id=record.get("source_family"),
                                            source_family_basis=record.get("source_family_basis"),
                                            source_channel="government", issuing_agencies=record.get("issuing_agencies", []))
                        state.enqueue(incoming)
                next_cursor = result.get("next_cursor_mark")
                has_more = (bool(records) and result.get("has_more") and next_cursor
                            and next_cursor != query["cursor"]
                            and query["hits"] + len(records) < candidate.get("metadata_max_results", 250))
                state.db.execute("UPDATE discovery_queries SET status=?,cursor=?,pages=pages+1,hits=hits+?,error=NULL WHERE id=?",
                                 ("queued" if has_more else "done", next_cursor or query["cursor"], len(records), query["id"]))
                state.db.commit()
                print(json.dumps({"discovery_page": candidate.get("query_id"), "records": len(records),
                                  "has_more": bool(has_more), "metadata_unique": state.db.execute("SELECT count(*) FROM metadata").fetchone()[0]}), flush=True)
            except Exception as exc:
                if "429" in str(exc):
                    state.db.execute("UPDATE discovery_queries SET status='rate_limited_hold',error=? WHERE status='queued' AND json_extract(payload,'$.provider')=?", ("durable provider hold after HTTP 429; manual release after review", provider_name))
                state.db.execute("UPDATE discovery_queries SET status='failed',error=? WHERE id=?", (str(exc), query["id"]))
                state.db.commit()
                print(json.dumps({"discovery_failed": candidate.get("query_id"), "error": str(exc)}), flush=True)
            finally:
                active_hosts[host] -= 1

    async def collect(task_row):
        candidate = json.loads(task_row["payload"])
        url = candidate["url"]
        doc_id = "exp-" + digest(url.encode())[:20]
        cached = json.loads(task_row["raw_meta"]) if task_row["raw_meta"] else None
        fetcher.context[asyncio.current_task()] = (candidate, doc_id, cached)
        row = {"schema_version": 1, "id": doc_id, "discipline": candidate["discipline"],
               "provider": candidate.get("provider", "static_web"),
               "source_name": candidate.get("source_name", candidate.get("name", family(url))),
               "source_family": family(url), "source_seed": candidate.get("seed_url", url),
               "query_id": candidate.get("query_id"), "original_url": url, "course": state.budget_for(url, candidate)[0],
               "doi": normalize_doi(candidate.get("doi")), "attempted_at": now(), "run_id": run_id,
               "fulltext_eligible": False, "policy": candidate.get("policy_note", "production SafeFetcher robots, DNS, redirect and size limits"),
               "learner_alignment": candidate.get("learner_alignment", "robustness_test_only"),
               "work_id": work_key(url, candidate), "publisher": candidate.get("publisher"),
               "discovery_provider": candidate.get("provider", "direct_known_source"),
               "acquisition_provider": "production_service", "content_host": urlsplit(url).hostname,
               "source_family_basis": "provider_asserted_publisher" if candidate.get("publisher") else "publisher_unknown_hal_repository_fallback" if candidate.get("provider") == "hal" else "institution_or_collection_from_host",
               "eligibility_policy_version": ELIGIBILITY_POLICY_VERSION,
               "source_reviewed": False, "scientific_claim_verification": "not_assessed"}
        row["source_family"] = source_family(candidate)
        if candidate.get("source_family_basis") and not candidate.get("publisher"):
            row["source_family_basis"] = candidate["source_family_basis"]
        row.update(source_channel=candidate.get("source_channel", "academic"),
                   primary_source_genre=candidate.get("primary_source_genre", candidate.get("document_type", "unknown")),
                   publication_type=candidate.get("publication_type"),
                   peer_review_status=candidate.get("peer_review_status", "not_verified"),
                   identifier_assertions=candidate.get("identifiers", {}))
        row.update(discipline_assignment="query_or_seed_intent_unreviewed",
                   access_assertion=candidate.get("access_assertion", "not_verified"),
                   eligibility_policy_sha256=eligibility_policy_hash)
        row.update(metadata_path=candidate.get("metadata_path"),
                   related_publication_doi=candidate.get("related_publication_doi"),
                   work_relationships=candidate.get("work_relationships", []),
                   publication_status_claims=candidate.get("publication_status_claims", []),
                   publication_update_relations=candidate.get("publication_update_relations", []),
                   book_id=candidate.get("book_id"), course_id=candidate.get("course_id"),
                   unit_of_work=candidate.get("unit_of_work"), license=candidate.get("license"),
                   discovery_only=not scoped_unit(candidate, url),
                   scope_policy={k: candidate[k] for k in ("scopes", "allowed_body_url_patterns", "body_url_prefixes", "body_url_path_regex", "body_url_suffixes") if k in candidate},
                   work_type=candidate.get("work_type"),
                   query_mode=candidate.get("topic_query_mode", "collection_topic_discovery_not_frozen_benchmark"))
        row.update(parser_revision_sha256=parser_revision, configuration_sha256=configuration_hash,
                   collection_revision_sha256=run_metadata["collection_revision_sha256"], loaded_code_sha256=loaded_code_hash)
        page = None
        try:
            if candidate.get("document_type") in {"jats_xml", "xml"} or url.lower().endswith("/fulltextxml"):
                if not hasattr(service, "read_paper"):
                    raise ValueError("Official API fulltext reader not integrated; XML candidate deferred")
                # This is the exact selected full-text URL, not a resolver or
                # metadata URL. The production _scrape route owns its fixed
                # endpoint policy and keeps the complete archived JATS body.
                page = await service._scrape(url, "static", 0)
            else:
                page = await service._scrape(url, "static", 0)
            response_info = fetcher.responses.get(asyncio.current_task())
            mime = response_info[0].content_type if response_info else ""
            final = page.get("final_url", url)
            actual_ids = page.get("identifiers", {})
            actual_doi = normalize_doi(page.get("doi") or actual_ids.get("doi"))
            identity_conflict = bool(actual_doi and row["doi"] and actual_doi != row["doi"])
            row["doi"] = actual_doi or row["doi"]
            row["source_identifiers"] = actual_ids
            row["bibliographic_identity"] = "conflict" if identity_conflict else "primary_record_verified" if actual_doi else "provider_asserted"
            if page.get("publisher"):
                row.update(publisher=page["publisher"], source_family=publisher_family(page["publisher"]),
                           source_family_basis="primary_body_publisher_metadata")
            row["publication_type"] = page.get("source_provenance", {}).get("article_type") or row.get("publication_type")
            row["published_at"] = page.get("published_at")
            row["date_provenance"] = page.get("date_provenance")
            canonical = normalize_url(page.get("canonical_url") or final)
            sha = body_digest(page.get("markdown", ""))
            eligible, reason = admission(page, final, mime, candidate)
            duplicate = (state.identity("doi", row["doi"]) or state.identity("work", row["work_id"])
                         or state.identity("canonical_url", canonical)
                         or state.identity("body_literal_utf8_v2", sha))
            counts = state.counts()
            exclusion = None
            if identity_conflict:
                exclusion = "needs_review_identity_conflict"
            elif counts["family"][row["source_family"]] >= 1400:
                exclusion = "source_family_quota_reached"
            elif row["course"] and counts["course"][row["course"]] >= state.budget_for(final, candidate)[1]:
                exclusion = "single_course_quota_reached"
            elif row.get("source_channel") == "news" and state.db.execute(
                    "SELECT count(*) FROM inventory WHERE eligible=1 AND json_extract(result,'$.source_channel')='news' AND json_extract(result,'$.content_host')=?",
                    (row["content_host"],)).fetchone()[0] >= 100:
                exclusion = "initial_news_publisher_body_limit_reached"
            elif not eligible:
                exclusion = reason
            row.update(status="success", final_url=final, canonical_url=canonical,
                       title=page.get("title"), authors=page.get("authors", []),
                       document_type=document_type(final, mime, page.get("engine", "")),
                       engine=page.get("engine"), chars=len(page.get("markdown", "")),
                       pages=page.get("page_count", page.get("pages")), page_count=page.get("page_count"),
                       literal_body_sha256=sha, body_fingerprint_version="literal-markdown-utf8-v2",
                           normalized_body_sha256=legacy_normalized_body_digest(page.get("markdown", "")),
                           normalized_body_fingerprint_version="nfkc-whitespace-v1-diagnostic-only",
                           parser_body_hash_diagnostic=page.get("body_hash"), duplicate_of=duplicate,
                       admission_reason=reason, fulltext_eligible=eligible and not exclusion,
                       exclusion_reason=exclusion, content_role=role(reason),
                       full_text_eligibility=("needs_review" if reason.startswith("needs_review") or identity_conflict else
                           "eligible" if eligible and not exclusion else "ineligible"),
                       warnings=page.get("warnings", []), acquisition="raw_saved")
            (DATA / "pages" / run_id).mkdir(exist_ok=True)
            (DATA / "text" / run_id).mkdir(exist_ok=True)
            page_path = DATA / "pages" / run_id / f"{doc_id}.json"
            text_path = DATA / "text" / run_id / f"{doc_id}.md"
            page_path.write_text(json.dumps(page, ensure_ascii=False, indent=2), encoding="utf-8")
            text_path.write_bytes(page.get("markdown", "").encode("utf-8"))
            row.update(page_path=page_path.relative_to(ROOT).as_posix(), text_path=text_path.relative_to(ROOT).as_posix())
            row.update(page_sha256=digest(page_path.read_bytes()), text_sha256=digest(text_path.read_bytes()))
            if row["fulltext_eligible"]:
                state.remember("doi", row["doi"], doc_id, "expansion")
                state.remember("canonical_url", canonical, doc_id, "expansion")
                state.remember("body_literal_utf8_v2", sha, doc_id, "expansion")
                state.remember("work", row["work_id"], doc_id, "expansion")
        except Exception as exc:
            row.update(status="deferred" if "candidate deferred" in str(exc) else "failed",
                       error_type=type(exc).__name__, error=str(exc), exclusion_reason="no_successful_main_text")
        info = fetcher.responses.pop(asyncio.current_task(), None)
        response = info[0] if info else None
        if info:
            row.update(info[1])
        fetcher.context.pop(asyncio.current_task(), None)
        state.remember("attempted_url", url, doc_id, "expansion")
        state.inventory(row)
        state.db.execute("UPDATE tasks SET status=?,result=?,completed_at=? WHERE url=?",
                         (row["status"], json.dumps(row, ensure_ascii=False), now(), url))
        discover(state, candidate, page, response)
        state.db.commit()
        with (DOCS / "manifest.jsonl").open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        return row

    print(json.dumps({"run_id": run_id, "start": state.summary(run_id)}), flush=True)
    discovery_task = asyncio.create_task(discovery_worker()) if state.run_task_urls is None else None
    last_ingest = 0.0
    last_hold_review = float("-inf")
    try:
        while True:
            if time.monotonic() - last_ingest > 5:
                state.ingest()
                last_ingest = time.monotonic()
            counts = state.counts()
            if time.monotonic() - last_hold_review >= 15:
                released = revalidate_government_holds(state)
                last_hold_review = time.monotonic()
                if released:
                    print(json.dumps({"government_rendition_holds_released": released}), flush=True)
            raw_bytes = state.db.execute("SELECT coalesce(sum(json_extract(raw_meta,'$.fetched_bytes')),0) FROM tasks WHERE raw_meta IS NOT NULL").fetchone()[0]
            body_attempts = state.db.execute("SELECT count(*) FROM inventory WHERE baseline=0 AND json_extract(result,'$.status')!='duplicate_pre_fetch'").fetchone()[0]
            disk_bytes = sum(p.stat().st_size for p in DATA.rglob("*") if p.is_file()) if completed % 100 == 0 else 0
            stop = (counts["total"] >= stop_at_fulltexts or time.monotonic() - started >= args.run_seconds
                    or body_attempts >= 12000
                    or raw_bytes >= MAX_NEW_RAW_BYTES or disk_bytes >= MAX_NEW_DISK_BYTES
                    or shutil.disk_usage(DATA).free < MIN_FREE_DISK_BYTES)
            pending = state.pending_tasks()
            pending.sort(key=lambda r: counts["discipline"][json.loads(r["payload"])["discipline"]])
            for task_row in pending:
                if stop or len(active) >= 6:
                    break
                candidate = json.loads(task_row["payload"])
                url = candidate["url"]
                if state.run_task_urls is not None and url != task_row["url"]:
                    continue  # A mismatched payload cannot expand bounded scope.
                if url in active_urls:
                    continue
                host = urlsplit(url).hostname
                host_limit = 1 if host and host.endswith("arxiv.org") else 2
                if active_hosts[host] >= host_limit:
                    continue
                work_id = official_rendition_key(url, candidate.get("provider"), candidate.get("work_id"),
                                                 candidate.get("identifiers"))
                if work_id and (work_id in active_work_ids
                                or hold_government_alternative(state, task_row, candidate, work_id)):
                    continue
                if counts["family"][source_family(candidate)] >= 1400:
                    continue
                course, unit_limit = state.budget_for(url, candidate)
                if course and counts["course"][course] >= unit_limit:
                    continue
                if (candidate.get("document_type") in {"jats_xml", "xml"} or url.lower().endswith("/fulltextxml")) and not hasattr(service, "read_paper"):
                    continue
                doi = normalize_doi(candidate.get("doi"))
                doi_owner = state.admitted_doi_owner(doi) if doi else None
                if doi_owner and not released_government_alternative_matches_doi(state, candidate, work_id, doi, doi_owner):
                    row = {"id": "exp-" + digest(url.encode())[:20], "discipline": candidate["discipline"],
                           "source_family": family(url), "original_url": url, "course": course,
                           "status": "duplicate_pre_fetch", "fulltext_eligible": False, "doi": doi,
                           "duplicate_of": doi_owner, "exclusion_reason": "duplicate_doi",
                           "attempted_at": now(), "run_id": run_id}
                    state.inventory(row)
                    state.remember("attempted_url", url, row["id"], "expansion")
                    state.db.execute("UPDATE tasks SET status='duplicate_pre_fetch',result=? WHERE url=?", (json.dumps(row), url))
                    state.db.commit()
                    continue
                if "pmc.ncbi.nlm.nih.gov" in url:
                    continue  # use verified official OA API reader, not PMC site crawling
                state.db.execute("UPDATE tasks SET status='in_progress' WHERE url=?", (url,))
                state.db.commit()
                task = asyncio.create_task(collect(task_row))
                active[task] = (host, url, work_id)
                active_urls.add(url)
                if work_id:
                    active_work_ids.add(work_id)
                active_hosts[host] += 1
            if not active:
                if stop:
                    break
                if idle_since is None:
                    idle_since = time.monotonic()
                    print(json.dumps({"waiting_for_candidates_or_api_reader": True, "summary": state.summary(run_id)}), flush=True)
                waiting_for_discovery = discovery_task is not None and state.db.execute(
                    "SELECT 1 FROM discovery_queries WHERE status IN ('queued','running') LIMIT 1",
                ).fetchone()
                if time.monotonic() - idle_since >= args.idle_seconds and not waiting_for_discovery:
                    break
                await asyncio.sleep(1)
                continue
            idle_since = None
            done, _ = await asyncio.wait(active, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                host, url, work_id = active.pop(task)
                active_hosts[host] -= 1
                active_urls.remove(url)
                if work_id:
                    active_work_ids.remove(work_id)
                row = task.result()
                completed += 1
                if completed % 20 == 0:
                    summary = state.summary(run_id)
                    print(json.dumps({"completed_this_run": completed, "main_text_total": summary["unique_main_text_total"],
                                      "new_eligible": summary["new_eligible"], "by_discipline": summary["by_discipline"],
                                      "queue": summary["queue_status"], "last": {k: row.get(k) for k in ("id", "status", "fulltext_eligible", "exclusion_reason")}}), flush=True)
            if stop and not active:
                break
    finally:
        cleanup = [discovery_task] if discovery_task is not None else []
        cleanup.extend(active)
        for task in cleanup:
            task.cancel()
        await asyncio.gather(*cleanup, return_exceptions=True)
        await service.aclose()
        state.export()
        print(json.dumps({"finished": True, "summary": state.summary(run_id)}), flush=True)
        state.db.close()
        state.lock_file.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--ingest-only", action="store_true")
    parser.add_argument("--run-seconds", type=int, default=5400)
    parser.add_argument("--idle-seconds", type=int, default=180)
    parser.add_argument("--stop-at-fulltexts", type=positive_fulltext_target, default=DEFAULT_STOP_AT_FULLTEXTS,
                        help="Pre-review full-text acquisition stop threshold (default: %(default)s)")
    parser.add_argument("--run-allowlist", nargs=2, metavar=("PATH", "SHA256"),
                        help="Limit a run to the listed existing expansion capture IDs and disable discovery")
    asyncio.run(run(parser.parse_args()))
