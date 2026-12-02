"""Seal the eight reviewers' bounded checkpoint decisions, without DB writes."""

from __future__ import annotations

import copy
import hashlib
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from local_crawler.corpus_review_overlay import apply_review_decisions


ROOT = Path("docs/research/expansion")
REVIEWS = ROOT / "reviews"
MANIFEST = Path("data/research-expansion/replays/canonical-checkpoint-20261130T123410Z-v2/manifest.jsonl")
EXPECTED_MANIFEST = "940cb145546fc528155e2c927d2d6187d448526e6899b037e7026496f8d329fd"
OLD = ROOT / "optimization/corpus-review-decisions.json"
OUT = ROOT / "optimization/checkpoint-20261130T123410Z-v2-review-decisions.json"
SELECTION = ROOT / "optimization/checkpoint-20261130T123410Z-v2-partial-selection.json"
AUDIT = ROOT / "optimization/checkpoint-20261130T123410Z-v2-review-decision-audit.json"
INPUTS = [
    ("mathematics", "mathematics-checkpoint-decisions.json", "decisions"),
    ("mathematics", "mathematics-checkpoint-extra-decisions.json", "decisions"),
    ("computer_science", "computer_science-canonical-checkpoint-review.json", "recommended_review_decisions"),
    ("psychology", "psychology-checkpoint-decisions.json", "decisions"),
    ("education", "education-checkpoint-decisions.json", "decisions"),
    ("philosophy", "philosophy-canonical-checkpoint-proposed-decisions.json", "decisions"),
    ("natural_sciences", "natural-sciences-canonical-checkpoint-review.json", "proposed_decisions"),
    ("social_sciences", "social_sciences-checkpoint-proposed-decisions.json", "canonical_checkpoint_decisions"),
    ("writing_language", "writing-language-canonical-checkpoint-proposed-decisions.json", "decisions"),
]


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def seal(path, value):
    if path.exists():
        raise FileExistsError(f"Immutable report already exists: {path}")
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main():
    assert sha(MANIFEST) == EXPECTED_MANIFEST
    old_sha = sha(OLD)
    rows = [json.loads(line) for line in MANIFEST.read_text(encoding="utf-8").splitlines()]
    by_id = {r["id"]: r for r in rows}
    decisions, input_provenance, validation = [], [], []
    for discipline, name, key in INPUTS:
        path = REVIEWS / name
        source_hash = sha(path)
        source = json.loads(path.read_text(encoding="utf-8"))
        proposed = source[key]
        input_provenance.append({"discipline": discipline, "path": path.as_posix(),
                                 "sha256": source_hash, "array": key, "decisions": len(proposed)})
        for index, original in enumerate(proposed):
            capture_id = original.get("capture_id") or original.get("id")
            row = by_id[capture_id]
            raw_hash, page_hash = sha(row["raw_path"]), sha(row["page_path"])
            page = json.loads(Path(row["page_path"]).read_text(encoding="utf-8"))
            markdown_hash = hashlib.sha256(page["markdown"].encode("utf-8")).hexdigest()
            assert raw_hash == row["raw_sha256"] == original["raw_sha256"]
            assert page_hash == row["page_sha256"]
            if original.get("page_sha256"):
                assert original["page_sha256"] == page_hash
            supplied_markdown = original.get("markdown_sha256") or original.get("exact_page_markdown_utf8_sha256")
            if supplied_markdown:
                assert supplied_markdown == markdown_hash
            assert row.get("literal_body_sha256") == markdown_hash
            assert sha(row["text_path"]) == row["text_sha256"]
            scope = original.get("applies_to") or original.get("scope")
            action = original.get("decision") or original.get("action")
            original_action, original_scope = action, scope
            # Preserve the intended temporary output hold. A source exclusion
            # is never inferred from an unreadable extraction of a valid source.
            if scope in {"extraction_revision", "literal_markdown"}:
                scope = "literal_markdown"
                if action in {"needs_review", "exclude_main_text"}:
                    action = "hold_extraction"
            assert action in {"hold_extraction", "annotate_extraction", "exclude_main_text", "topic_mismatch"}
            assert scope == ("source_identity" if action in {"exclude_main_text", "topic_mismatch"} else "literal_markdown")
            supplied_evidence = copy.deepcopy(original.get("evidence"))
            if isinstance(supplied_evidence, dict):
                evidence = supplied_evidence
            elif isinstance(supplied_evidence, list):
                evidence = {"observations": supplied_evidence}
            else:
                evidence = {}
            evidence.setdefault("report", original.get("evidence_report") or path.as_posix())
            evidence.setdefault("locator", original.get("evidence_locator") or f"/{key}/{index}")
            evidence.setdefault("source_url", page["url"])
            evidence.setdefault("raw_path", row["raw_path"])
            evidence.setdefault("page_path", row["page_path"])
            evidence["proposal_path"] = path.as_posix()
            evidence["proposal_sha256"] = source_hash
            evidence["proposal_locator"] = f"/{key}/{index}"
            decision = {
                "capture_id": capture_id, "raw_sha256": raw_hash, "page_sha256": page_hash,
                "markdown_sha256": markdown_hash, "markdown_hash_algorithm": "sha256_exact_utf8_markdown_v1",
                "decision": action, "applies_to": scope, "reason": original["reason"],
                "evidence": evidence, "reviewer_discipline": discipline,
                "normalization_provenance": {
                    "original_action": original_action, "original_scope": original_scope,
                    "reason": "Output-only holds use the root-approved raw+literal-Markdown scope; page SHA is provenance, not required matching. Source-identity exclusions retain their original scope.",
                    "markdown_hash_computed_from_verified_saved_page": supplied_markdown is None,
                },
            }
            for field in ("reviewed_primary_discipline", "content_role", "discipline_adjudication", "suggested_review_routing"):
                if field in original:
                    decision[field] = original[field]
            if scope == "literal_markdown":
                decision["require_page_sha256"] = False
            remediation = (original.get("remediation") or original.get("expected_resolution")
                           or original.get("expected_fix") or original.get("fix_disposition"))
            if action == "topic_mismatch":
                remediation = remediation or "Manual primary-discipline adjudication; keep substantive work in global count."
                route = "classification_only_no_parser_replay_required"
            elif action == "hold_extraction" and row.get("document_type") == "pdf":
                remediation = remediation or "Manual hold until a verified readable body is produced from the saved original."
                route = "manual_pdf_hold_no_unverified_repair"
            elif action == "exclude_main_text":
                remediation = remediation or "DOM/source-role admission check; preserve capture and metadata without treating landing/list as main text."
                route = "bounded_admission_reclassification"
            else:
                remediation = remediation or "Targeted parser correction, original-source comparison and saved-output/FTS recheck."
                route = "targeted_source_extraction_fix"
            decision["remediation"] = remediation
            decision["followup_route"] = route
            decision["post_fix_check"] = original.get("post_fix_check") or original.get("expected_fix") or remediation
            decisions.append(decision)
            validation.append({"capture_id": capture_id, "discipline": discipline,
                               "raw_and_page_and_markdown_verified": True,
                               "was_structurally_eligible": row.get("fulltext_eligible") is True,
                               "was_retained": row.get("retained_work_representative") is True,
                               "document_type": row.get("document_type")})
    assert len({d["capture_id"] for d in decisions}) == len(decisions)
    report = {
        "schema_version": "expansion-corpus-review-decisions-1",
        "status": "immutable_eight_reviewer_checkpoint_sidecar_not_applied_to_frozen_or_main_archive",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "base_manifest": MANIFEST.as_posix(), "base_manifest_sha256": EXPECTED_MANIFEST,
        "prior_decision_sidecar": OLD.as_posix(), "prior_decision_sidecar_sha256": old_sha,
        "prior_sidecar_decisions_preserved": len(json.loads(OLD.read_text(encoding="utf-8"))["decisions"]),
        "input_proposals": input_provenance,
        "decision_count": len(decisions),
        "decision_counts": dict(Counter(d["decision"] for d in decisions)),
        "reviewer_counts": dict(Counter(d["reviewer_discipline"] for d in decisions)),
        "decisions": decisions,
        "limits": ["Only confirmed reviewer cases are included; candidate anomalies are not blanket exclusions.",
                   "Source identity is tied to the captured raw bytes; a separate future full-body acquisition is not excluded by this sidecar.",
                   "A different output hash makes a literal-Markdown hold stale; changed output is not thereby certified correct. Required source/fix rechecks remain separate.",
                   "No metadata benchmark regrading, scientific validity score, blanket publisher quality inference, or 7000-body completion claim.",
                   "FR authority-text loss belongs to phase13 and is deliberately outside this checkpoint sidecar."],
    }
    derived, application = apply_review_decisions(rows, report)
    assert not application["pending_decisions"]
    before = sum(r.get("fulltext_eligible") is True and r.get("retained_work_representative") is True for r in rows)
    after = sum(r.get("fulltext_eligible") is True and r.get("retained_work_representative") is True for r in derived)
    selected = [d for d in decisions if d["followup_route"] in {"bounded_admission_reclassification", "targeted_source_extraction_fix"}]
    selection = {
        "schema_version": "expansion-partial-replay-selection-1",
        "base_manifest_sha256": EXPECTED_MANIFEST,
        "captures": [{"capture_id": d["capture_id"], "raw_sha256": d["raw_sha256"],
                      "reason": d["followup_route"] + ": " + d["reason"]} for d in selected],
        "selection_note": "Confirmed changed HTML/JATS scopes and source-role admission cases only. PDF holds and topic-only routing are separate, not automatically repaired by rerunning unchanged parsing.",
    }
    audit = {
        "schema_version": "checkpoint-review-decision-audit-1", "base_manifest_sha256": EXPECTED_MANIFEST,
        "validation": validation, "all_decisions_applied_in_memory": len(application["applied_decisions"]),
        "pending_decisions": application["pending_decisions"],
        "old_retained_flags_preview_before": before, "old_retained_flags_preview_after": after,
        "newly_held_or_excluded_previously_retained": before - after,
        "preview_not_a_new_canonical_count": True,
        "preview_limits": "Work graph was not recomputed and no stage/main database was changed. Canonical partial replay must rerun admission, representative selection, row hashes and DB/FTS verification.",
        "partial_replay_selection_count": len(selected),
        "manual_pdf_hold_ids": [d["capture_id"] for d in decisions if d["followup_route"] == "manual_pdf_hold_no_unverified_repair"],
        "classification_only_ids": [d["capture_id"] for d in decisions if d["followup_route"] == "classification_only_no_parser_replay_required"],
        "bounded_post_fix_check_plan": [
            "Recheck all changed affected rows against the same raw hashes, not only new text length or no-error status.",
            "JATS: exact child captions and anchors, source order, direct asset ownership, added accessibility text; unchanged primary identity/prose hashes/references/math where expected.",
            "HTML full-body/admission: source-specific argument or lesson body versus abstract, citation/download card or index; do not infer admission from character count.",
            "Philosophy and Korean HTML: all affected bibliography prefixes/list/quotation text, source order and unaffected body invariants.",
            "PDF glyph, cover-only, phonetic and layout failures remain manual holds until the new output is independently compared with rendered source. No guessed character substitutions.",
            "For promoted changed rows, verify exact saved JSON/Markdown, staged Archive.get and literal FTS; confirm excluded rows remain absent. No repeated all-corpus semantic review claim.",
        ],
    }
    assert sha(MANIFEST) == EXPECTED_MANIFEST and sha(OLD) == old_sha
    for entry in input_provenance:
        assert sha(entry["path"]) == entry["sha256"]
    seal(OUT, report)
    selection["decision_sidecar_sha256"] = sha(OUT)
    seal(SELECTION, selection)
    audit["decision_sidecar_sha256"] = sha(OUT)
    audit["partial_selection_sha256"] = sha(SELECTION)
    seal(AUDIT, audit)
    print(json.dumps({"decisions": len(decisions), "counts": report["decision_counts"],
                      "before_retained_flag_preview": before, "after_retained_flag_preview": after,
                      "selected_replay_captures": len(selected), "sidecar_sha256": sha(OUT),
                      "selection_sha256": sha(SELECTION), "audit_sha256": sha(AUDIT)}))


if __name__ == "__main__":
    main()
