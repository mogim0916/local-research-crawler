"""Apply capture-specific reviewer decisions to a separate corpus view."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from copy import deepcopy


_SHA256 = re.compile(r"[0-9a-f]{64}")
_DECISION_SCOPES = {
    "exclude_main_text": {"source_identity"},
    "topic_mismatch": {"source_identity"},
    "hold_extraction": {"extraction_revision", "literal_markdown"},
    "annotate_extraction": {"extraction_revision", "literal_markdown"},
}
_ADMISSION_DECISIONS = {"exclude_main_text", "hold_extraction"}
REVIEWED_EXTRACTION_HOLD = "reviewed_extraction_hold"


def has_reviewed_extraction_hold(page: dict) -> bool:
    reasons = (page.get("quality") or {}).get("body_usable_reasons") or []
    return page.get("content_scope") == "reviewed_unusable_extraction" or REVIEWED_EXTRACTION_HOLD in reasons


def with_reviewed_extraction_hold(page: dict) -> dict:
    quality = dict(page.get("quality") or {})
    quality.update(status="needs_review", body_usable=False, body_usable_reasons=list(dict.fromkeys([
        *(quality.get("body_usable_reasons") or []), REVIEWED_EXTRACTION_HOLD])))
    return page | {"quality": quality, "full_text": False, "content_scope": "reviewed_unusable_extraction"}


def _canonical_json_sha256(value):
    try:
        encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    except (TypeError, ValueError):
        return None


def _same_capture(page, decision, raw_sha256):
    """A parsed page can lack raw metadata, but supplied identities must agree."""
    original = page.get("original")
    archived_hash = original.get("sha256") if isinstance(original, dict) else None
    hashes = (raw_sha256, page.get("raw_sha256"), archived_hash)
    return (
        page.get("capture_id") is None or page["capture_id"] == decision.get("capture_id")
    ) and all(h == decision.get("raw_sha256") for h in hashes if h is not None)


def _merge_reviews(quality, field, matched, aliases, *, conflicts=(), retired=()):
    """Merge exact saved records with the current decisions or resolution history.

    Both complete JSON hashes are pinned by the packaged registry. Preserve
    unrelated entries, their order and any additional reviewer metadata.
    Copy public records so edits to the returned page cannot change the cache.
    """
    links = aliases.get(field) if isinstance(aliases, dict) else None
    pairs = [(_canonical_json_sha256(item), item) for item in matched]
    current = {key: item for key, item in pairs if key is not None}
    legacy = {}
    if isinstance(links, dict):
        for key in current:
            old = links.get(key)
            if isinstance(old, str) and _SHA256.fullmatch(old) and old not in current:
                legacy[old] = key if old not in legacy else None  # Ignore ambiguous links.

    result, seen, obsolete = [], set(), set()
    for item in quality.get(field, []):
        digest = _canonical_json_sha256(item)
        key = legacy.get(digest, digest)
        if key not in current:
            result.append(item)
            continue
        if key in conflicts:
            # A conflicting capture cannot authorize replacement or retirement.
            # Its existing warning still represents this literal-body finding.
            result.append(item)
        elif key in retired:
            obsolete.add(current[key]["reason"])
        elif key not in seen:
            result.append(deepcopy(current[key]))
        seen.add(key)
    for key, item in pairs:
        if key not in seen and key not in retired:
            result.append(deepcopy(item))
            if key is not None:
                seen.add(key)
    return result, obsolete


def _resolved_annotations(page, matches, resolutions, raw_sha256):
    if not resolutions or not isinstance(page.get("tables"), list):
        return []
    annotations = [d for d in matches if d["decision"] == "annotate_extraction"]
    if not annotations:
        return []
    tables_sha256 = _canonical_json_sha256(page["tables"])
    if tables_sha256 is None:
        return []
    resolved = []
    for annotation in annotations:
        if not _same_capture(page, annotation, raw_sha256):
            continue
        annotation_sha256 = _canonical_json_sha256(annotation)
        if annotation_sha256 is None:
            continue
        for resolution in resolutions:
            if (
                resolution.get("field") == "tables"
                and resolution.get("field_sha256") == tables_sha256
                and resolution.get("annotation_sha256") == annotation_sha256
                and resolution.get("capture_id") == annotation["capture_id"]
                and resolution.get("source_url") == annotation["evidence"]["source_url"]
                and resolution.get("markdown_sha256") == annotation["markdown_sha256"]
                and resolution.get("raw_sha256") == annotation["raw_sha256"]
            ):
                resolved.append({"annotation": annotation, "resolution": resolution})
                break
    return resolved


def _is_runtime_extraction_decision(decision: dict) -> bool:
    return (
        (decision.get("decision") == "annotate_extraction"
         or (decision.get("decision") == "hold_extraction" and decision.get("applies_to") == "literal_markdown"))
        and decision.get("applies_to") in {"extraction_revision", "literal_markdown"}
    )


def index_reviewed_decisions(evidence: dict) -> dict[str, tuple[dict, ...]]:
    grouped: dict[str, list[dict]] = {}
    for decision in evidence.get("decisions", []):
        if not _is_runtime_extraction_decision(decision):
            continue
        url = decision["evidence"].get("source_url")
        if isinstance(url, str) and url:
            grouped.setdefault(url, []).append(decision)
    return {url: tuple(items) for url, items in grouped.items()}


def attach_reviewed_extraction_findings(page, evidence, *, raw_sha256=None, page_sha256=None, decisions_by_url=None):
    """Expose warnings only for the reviewed URL and extracted Markdown bytes.

    The archive may only have the parsed page. A replay can also supply the
    raw digest so both source and output are checked before a warning applies.
    An exact repaired table snapshot can resolve a specific annotation; body
    holds and quality safeguards remain in force.
    """
    urls = dict.fromkeys(
        url for url in (page.get("url"), page.get("final_url")) if isinstance(url, str) and url
    )
    if not urls:
        return page
    if decisions_by_url is not None:
        groups = [decisions_by_url[url] for url in urls if url in decisions_by_url]
        if not groups:
            return page
    # If both redirect endpoints have decisions, preserve their registry order.
    if decisions_by_url is not None and len(groups) == 1:
        pool = groups[0]
    else:
        pool = (
            d for d in evidence.get("decisions", [])
            if _is_runtime_extraction_decision(d) and d["evidence"].get("source_url") in urls
        )
    candidates = [
        d for d in pool
        if (
            not d.get("require_page_sha256")
            or (page_sha256 is not None and d.get("page_sha256") == page_sha256)
        )
        and (raw_sha256 is None or d["raw_sha256"] == raw_sha256)
    ]
    text = page.get("markdown")
    if not candidates or not isinstance(text, str):
        return page
    markdown_sha256 = hashlib.sha256(text.encode("utf-8")).hexdigest()
    matches = [d for d in candidates if d.get("markdown_sha256") == markdown_sha256]
    if not matches:
        return page
    quality = dict(page.get("quality") or {})
    aliases = evidence.get("legacy_review_sha256")
    warnings = list(page.get("warnings") or [])
    resolved = _resolved_annotations(
        page, matches, evidence.get("annotation_resolutions", []), raw_sha256
    )
    retired = {entry["resolution"]["annotation_sha256"] for entry in resolved}
    conflicts = {
        _canonical_json_sha256(d) for d in matches if not _same_capture(page, d, raw_sha256)
    }
    findings, obsolete_warnings = _merge_reviews(
        quality,
        "reviewed_extraction_findings",
        matches,
        aliases,
        conflicts=conflicts,
        retired=retired,
    )
    if resolved:
        history, _ = _merge_reviews(quality, "resolved_extraction_findings", resolved, aliases)
        matches = [d for d in matches if _canonical_json_sha256(d) not in retired]
        for finding in findings:
            if isinstance(finding, dict) and isinstance(finding.get("reason"), str):
                obsolete_warnings.discard(finding["reason"])
        warnings = [warning for warning in warnings if warning not in obsolete_warnings]
        quality["resolved_extraction_findings"] = history
    for finding in matches:
        if finding["reason"] not in warnings:
            warnings.append(finding["reason"])
    quality["reviewed_extraction_findings"] = findings
    if matches:
        quality["status"] = "needs_review"
    updates = {"quality": quality, "warnings": warnings}
    if any(d["decision"] == "hold_extraction" for d in matches):
        updates = with_reviewed_extraction_hold(updates)
    return page | updates


def apply_review_decisions(rows, evidence):
    """Leave original capture rows intact and report every applied or stale decision.

    Source-identity findings stay bound to archived raw bytes across replays.
    Legacy extraction-revision findings require the saved-page hash. Explicit
    literal-Markdown findings require exact UTF-8 body identity, so metadata
    changes cannot release the same reviewed defective body.
    """
    if evidence.get("schema_version") != "expansion-corpus-review-decisions-1":
        raise ValueError("Unsupported corpus review decision schema.")
    by_id = {}
    for row in rows:
        if row["id"] in by_id:
            raise ValueError(f"Duplicate manifest capture ID: {row['id']!r}")
        by_id[row["id"]] = row

    applied, pending, changed = [], [], {}
    seen = set()
    for decision in evidence.get("decisions", []):
        capture_id = decision["capture_id"]
        action, scope = decision["decision"], decision["applies_to"]
        raw_hash, page_hash = decision.get("raw_sha256"), decision.get("page_sha256")
        if (not decision.get("reason") or not decision.get("evidence")
                or not isinstance(raw_hash, str) or not _SHA256.fullmatch(raw_hash)
                or action not in _DECISION_SCOPES or scope not in _DECISION_SCOPES[action]
                or (scope == "extraction_revision"
                    and (not isinstance(page_hash, str) or not _SHA256.fullmatch(page_hash)))
                or (scope == "literal_markdown" and (
                    not isinstance(decision.get("markdown_sha256"), str)
                    or not _SHA256.fullmatch(decision["markdown_sha256"])
                    or (page_hash is not None and (not isinstance(page_hash, str) or not _SHA256.fullmatch(page_hash)))
                    or not isinstance(decision.get("require_page_sha256", False), bool)
                    or (decision.get("require_page_sha256") and page_hash is None)))):
            raise ValueError(f"Invalid corpus review decision for {capture_id!r}.")
        key = (capture_id, "admission" if action in _ADMISSION_DECISIONS else action)
        if key in seen:
            raise ValueError(f"Conflicting corpus review decisions for {capture_id!r}.")
        seen.add(key)

        row = by_id.get(capture_id)
        if not row or row.get("status") != "success" or row.get("raw_sha256") != raw_hash:
            pending.append(decision | {"status": "capture_absent_or_raw_hash_changed"})
            continue
        if scope == "extraction_revision" and row.get("page_sha256") != page_hash:
            pending.append(decision | {"status": "reviewed_page_revision_no_longer_current"})
            continue
        if scope == "literal_markdown":
            if (row.get("literal_body_sha256") or row.get("text_sha256")) != decision["markdown_sha256"]:
                pending.append(decision | {"status": "reviewed_markdown_no_longer_current"})
                continue
            if decision.get("require_page_sha256") and row.get("page_sha256") != page_hash:
                pending.append(decision | {"status": "reviewed_page_revision_no_longer_current"})
                continue

        existing = changed.get(capture_id, row)
        updates = {"review_decisions": [*existing.get("review_decisions", []), decision]}
        if action in _ADMISSION_DECISIONS:
            updates.update(pre_review_fulltext_eligible=row.get("fulltext_eligible"),
                           fulltext_eligible=False, review_exclusion_reason=decision["reason"],
                           full_text_eligibility=("ineligible" if action == "exclude_main_text" else "needs_review"))
            if decision.get("content_role"):
                updates["content_role"] = decision["content_role"]
        elif action == "topic_mismatch":
            updates["discovery_discipline_mismatch"] = True
            if decision.get("reviewed_primary_discipline"):
                updates["reviewed_primary_discipline"] = decision["reviewed_primary_discipline"]
        else:
            updates["reviewed_extraction_findings"] = [*existing.get("reviewed_extraction_findings", []), decision]
        changed[capture_id] = existing | updates
        applied.append(decision | {"previously_admitted": row.get("fulltext_eligible") is True})

    derived = [changed.get(capture_id, row) for capture_id, row in by_id.items()]
    reviewed_discipline_counts = Counter(
        row["reviewed_primary_discipline"] for row in derived
        if row.get("fulltext_eligible") is True and row.get("reviewed_primary_discipline")
    )
    return derived, {
        "applied_decisions": applied,
        "pending_decisions": pending,
        "admission_exclusions_applied": sum(d["previously_admitted"] and d["decision"] in _ADMISSION_DECISIONS
                                            for d in applied),
        "topic_mismatches_among_admitted_rows": sum(d["previously_admitted"] and d["decision"] == "topic_mismatch"
                                                    for d in applied),
        "reviewed_extraction_warning_rows": sum(
            bool(row.get("reviewed_extraction_findings")) for row in derived),
        "reviewed_discipline_assignments_among_admitted_rows": dict(reviewed_discipline_counts),
    }
