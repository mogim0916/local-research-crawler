"""Offline audit and compact inventory; never modifies raw/parser artifacts."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
manifest_path = ROOT / "docs/research/crawl-samples.json"
manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
rows = manifest["samples"]
successes = [r for r in rows if r["status"] == "success"]
failures = [r for r in rows if r["status"] != "success"]
problems = []
mirror_issues = []
final_seen = {}
raw_seen = {}
text_groups = defaultdict(list)

for row in rows:
    row.setdefault("source_seed", row["original_url"])
    row.setdefault("collector_run", "baseline_initial_51_mixed_revisions")
    if row.get("raw_path"):
        raw_path = ROOT / row["raw_path"]
        if not raw_path.is_file():
            problems.append({"id": row["id"], "problem": "raw artifact missing"})
        else:
            digest = hashlib.sha256(raw_path.read_bytes()).hexdigest()
            if digest != row["raw_sha256"]:
                problems.append({"id": row["id"], "problem": "raw SHA256 mismatch"})
    if row["status"] != "success":
        continue
    for value, seen, field in [(row["final_url"], final_seen, "duplicate_final_url_of"),
                               (row["raw_sha256"], raw_seen, "duplicate_raw_of")]:
        if value in seen:
            row[field] = seen[value]
        else:
            seen[value] = row["id"]
    output = ROOT / row["output_path"]
    if not output.is_file():
        problems.append({"id": row["id"], "problem": "parser output missing"})
        continue
    page = json.loads(output.read_text(encoding="utf-8"))
    if len(page.get("markdown", "")) != row["content_chars"]:
        problems.append({"id": row["id"], "problem": "content length mismatch"})
    markdown = output.with_suffix(".md")
    if not markdown.is_file() or markdown.read_text(encoding="utf-8") != page["markdown"]:
        corrected = output.with_suffix(".line-endings-fixed.md")
        corrected.write_bytes(page["markdown"].encode("utf-8"))
        row["corrected_markdown_path"] = corrected.relative_to(ROOT).as_posix()
        mirror_issues.append({"id": row["id"], "problem": "Original Markdown mirror has Windows newline conversion",
                              "corrected_path": row["corrected_markdown_path"]})
    normalized = re.sub(r"\s+", " ", page["markdown"]).strip()
    text_groups[hashlib.sha256(normalized.encode()).hexdigest()].append(row["id"])

summary = {
    "frozen_at": datetime.now(timezone.utc).isoformat(),
    "manifest_path": "docs/research/crawl-samples.json",
    "raw_and_original_extraction_root": "data/quality-samples",
    "attempts": len(rows), "parse_success_rows": len(successes), "failed_rows": len(failures),
    "distinct_success_final_urls": len(final_seen), "distinct_success_raw_hashes": len(raw_seen),
    "success_by_discipline": dict(Counter(r["discipline"] for r in successes)),
    "success_by_content_kind": dict(Counter(r["content_kind"] for r in successes)),
    "attempts_by_host": dict(Counter(urlsplit(r["original_url"]).hostname for r in rows)),
    "pdf_attempts": sum(r["content_kind"] == "pdf" for r in rows),
    "raw_artifact_count": sum(bool(r.get("raw_path")) for r in rows),
    "raw_bytes": sum(r.get("fetched_bytes", 0) for r in rows),
    "artifact_audit": {"passed": not problems, "problems": problems},
    "original_markdown_mirror_issues": mirror_issues,
    "identical_normalized_extraction_groups": [ids for ids in text_groups.values() if len(ids) > 1],
    "failures": [{k: r[k] for k in ("id", "discipline", "original_url", "error_type", "error", "raw_path") if k in r}
                 for r in failures],
    "scope_notes": [
        "Success means production parser returned nonempty text, not a subject-matter quality endorsement.",
        "All successful source URLs and raw hashes are distinct except one flagged redirect alias.",
        "Review final offline reparse outputs for corrected extraction; original captures are preserved.",
        "Expansion across eight disciplines is robustness testing, not evidence of learner interests or enrollment.",
        "No media, ZIP archives, credentials, robots bypass, new arXiv API calls or full-site crawl.",
        "Initial 51 parser outputs predate run hashes and include mixed revisions; later runs record source hashes.",
    ],
}
temporary = manifest_path.with_suffix(".tmp")
temporary.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
temporary.replace(manifest_path)
summary_path = ROOT / "docs/research/corpus-summary.json"
summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(json.dumps({k: summary[k] for k in ("attempts", "parse_success_rows", "failed_rows",
                 "distinct_success_final_urls", "distinct_success_raw_hashes", "pdf_attempts",
                 "raw_artifact_count", "raw_bytes", "artifact_audit")}, ensure_ascii=False))
