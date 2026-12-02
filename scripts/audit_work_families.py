"""Compare a frozen manifest's provisional row count with documented work counts."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from local_crawler.corpus_review_overlay import apply_review_decisions
from local_crawler.work_families import summarize_work_families


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EVIDENCE = ROOT / "docs/research/expansion/optimization/work-evidence.json"


def _check_archive_anchors(rows, anchors, root, kind):
    by_id = {row["id"]: row for row in rows}
    hash_key, path_key = f"{kind}_sha256", f"{kind}_path"
    verified, problems = [], []
    for capture_id, expected_hash in sorted(anchors):
        row = by_id.get(capture_id)
        if not row or row.get(hash_key) != expected_hash:
            continue  # The work audit reports snapshot drift or absent endpoints.
        artifact_path = row.get(path_key)
        if not isinstance(artifact_path, str) or not artifact_path:
            problems.append({"capture_id": capture_id, "problem": f"{kind}_path_missing"})
            row[hash_key] = None
            continue
        artifact = (root / artifact_path).resolve()
        if not artifact.is_relative_to(root) or not artifact.is_file():
            problems.append({"capture_id": capture_id, "problem": f"{kind}_not_available_in_workspace"})
            row[hash_key] = None
            continue
        with artifact.open("rb") as stream:
            actual_hash = hashlib.file_digest(stream, "sha256").hexdigest()
        if actual_hash == expected_hash:
            verified.append(capture_id)
        else:
            problems.append({"capture_id": capture_id, "problem": f"{kind}_hash_mismatch"})
            row[hash_key] = None
    return {"verified_capture_ids": verified, "problems": problems}


def audit_manifest(manifest, evidence_path=DEFAULT_EVIDENCE, *, review_path=None, root=ROOT):
    manifest, evidence_path, root = Path(manifest), Path(evidence_path), Path(root).resolve()
    manifest_bytes, evidence_bytes = manifest.read_bytes(), evidence_path.read_bytes()
    rows = [json.loads(line) for line in manifest_bytes.splitlines() if line.strip()]
    evidence = json.loads(evidence_bytes)
    if evidence.get("schema_version") != "expansion-work-evidence-1":
        raise ValueError("Unsupported work evidence schema.")
    anchors = {(relation[side]["capture_id"], relation[side]["raw_sha256"])
               for relation in evidence.get("reviewed_relationships", [])
               for side in ("left", "right")}
    raw_audit = _check_archive_anchors(rows, anchors, root, "raw")
    review = {}
    if review_path:
        review_bytes = Path(review_path).read_bytes()
        review_evidence = json.loads(review_bytes)
        decisions = review_evidence["decisions"]
        input_admissions = sum(row.get("fulltext_eligible") is True for row in rows)
        review_raw_audit = _check_archive_anchors(
            rows, {(d["capture_id"], d["raw_sha256"]) for d in decisions}, root, "raw",
        )
        review_page_audit = _check_archive_anchors(
            rows, {(d["capture_id"], d["page_sha256"]) for d in decisions
                   if d["applies_to"] == "extraction_revision"}, root, "page",
        )
        rows, review = apply_review_decisions(rows, review_evidence)
        review.update(review_decision_file=str(review_path),
                      review_decision_file_sha256=hashlib.sha256(review_bytes).hexdigest(),
                      input_provisional_admitted_rows=input_admissions,
                      raw_hash_check=review_raw_audit, page_hash_check=review_page_audit)
    return summarize_work_families(rows, evidence) | {
        "manifest": str(manifest),
        "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "manifest_rows": len(rows),
        "work_evidence": str(evidence_path),
        "work_evidence_sha256": hashlib.sha256(evidence_bytes).hexdigest(),
        "reviewed_relationship_raw_hash_check": raw_audit,
    } | ({"review_overlay": review} if review else {})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--evidence", type=Path, default=DEFAULT_EVIDENCE)
    parser.add_argument("--review-evidence", type=Path,
                        help="Apply capture-specific source and extraction decisions before counting works.")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = audit_manifest(args.manifest, args.evidence, review_path=args.review_evidence)
    if args.output:
        input_paths = {p.resolve() for p in (args.manifest, args.evidence, args.review_evidence)
                       if p is not None}
        if args.output.resolve() in input_paths:
            parser.error("Choose a report path separate from the manifest and evidence.")
        args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({
        "manifest_rows": result["manifest_rows"],
        "provisional_admitted_rows": result["provisional_admitted_rows"],
        "provisional_work_count_after_known_relationships":
            result["provisional_work_count_after_known_relationships"],
        "suppressed_rows": len(result["suppressed_capture_ids"]),
        "pending_relationships": len(result["pending_relationships"]),
        "reviewed_relationship_raw_hash_check": result["reviewed_relationship_raw_hash_check"],
        "review_admission_exclusions": result.get("review_overlay", {}).get("admission_exclusions_applied"),
        "review_topic_mismatches": result.get("review_overlay", {}).get("topic_mismatches_among_admitted_rows"),
        "certified_unique_main_text_works": result["certified_unique_main_text_works"],
    }, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
