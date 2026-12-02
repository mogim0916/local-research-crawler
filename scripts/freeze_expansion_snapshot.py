"""Freeze a finite read-only checkpoint view for concurrent reviewers."""
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs/research/expansion"
db_path = ROOT / "data/research-expansion/checkpoint.sqlite"
connection = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
connection.execute("BEGIN")
rows = [json.loads(row[0]) for row in connection.execute("SELECT result FROM inventory WHERE baseline=0 ORDER BY rowid")]
connection.close()
stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
out = DOCS / "snapshots"
out.mkdir(exist_ok=True)
path = out / f"{stamp}.jsonl"
path.write_bytes(("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n").encode("utf-8"))
problems = []
for row in rows:
    for path_key, hash_key in (("raw_path", "raw_sha256"), ("page_path", "page_sha256"), ("text_path", "text_sha256")):
        if not row.get(path_key):
            continue
        artifact = ROOT / row[path_key]
        if not artifact.is_file() or hashlib.sha256(artifact.read_bytes()).hexdigest() != row.get(hash_key):
            problems.append({"id": row["id"], "artifact": path_key, "problem": "missing_or_hash_mismatch"})
meta = {"snapshot_path": path.relative_to(ROOT).as_posix(), "snapshot_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "frozen_at": datetime.now(timezone.utc).isoformat(), "rows": len(rows),
        "eligible_main_text": sum(row.get("fulltext_eligible", False) for row in rows),
        "by_discipline": dict(Counter(row["discipline"] for row in rows)),
        "parser_revisions": sorted({row.get("replay_parser_revision_sha256") or row.get("parser_revision_sha256", "unknown") for row in rows}),
        "artifact_audit_passed": not problems, "artifact_problems": problems,
        "note": "Finite new-expansion inventory view. Initial smoke rows link unchanged raw to separate repaired replay outputs; v1 baseline is separate."}
path.with_suffix(".json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
(DOCS / "latest-snapshot.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(meta, ensure_ascii=False))
