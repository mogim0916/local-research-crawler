"""Check final replay artifacts and the user-facing archive without networking."""
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3

from local_crawler.archive import Archive

ROOT = Path(__file__).resolve().parents[1]
manifest = json.loads((ROOT / "docs/research/reparsed-samples.json").read_text(encoding="utf-8"))
revision = hashlib.sha256(b"".join((ROOT / "src/local_crawler" / name).read_bytes()
                          for name in ("service.py", "extraction.py", "documents.py"))).hexdigest()
assert revision == manifest["extraction_revision_sha256"], "Replay source revision is stale"
assert (ROOT / "data/archive.db").is_file(), "User archive missing"
archive = Archive(ROOT / "data/archive.db")
problems = []
successes = []
raw_count = 0
for row in manifest["samples"]:
    if row.get("raw_path"):
        raw_count += 1
        raw = (ROOT / row["raw_path"]).read_bytes()
        if hashlib.sha256(raw).hexdigest() != row["raw_sha256"]:
            problems.append({"id": row["id"], "problem": "raw SHA256 differs"})
    if row["status"] != "success":
        continue
    successes.append(row)
    path = ROOT / row["output_path"]
    output = path.read_bytes()
    page = json.loads(output)
    if hashlib.sha256(output).hexdigest() != row["output_sha256"]:
        problems.append({"id": row["id"], "problem": "output SHA256 differs"})
    if len(page["markdown"]) != row["content_chars"]:
        problems.append({"id": row["id"], "problem": "output character count differs"})
    if path.with_suffix(".md").read_bytes() != page["markdown"].encode("utf-8"):
        problems.append({"id": row["id"], "problem": "Markdown mirror bytes differ"})
    stored = archive.get(page["url"], 10**12)
    if not stored or stored["markdown"] != page["markdown"] or stored.get("extraction_revision_sha256") != revision:
        problems.append({"id": row["id"], "problem": "user archive differs from replay"})
with sqlite3.connect(ROOT / "data/archive.db") as connection:
    integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
    pages = connection.execute("SELECT count(*) FROM archive_pages").fetchone()[0]
    indexed = connection.execute("SELECT count(*) FROM archive_fts").fetchone()[0]
    missing_fts = connection.execute("SELECT count(*) FROM archive_pages p LEFT JOIN archive_fts f ON p.url=f.url WHERE f.url IS NULL").fetchone()[0]
if integrity != "ok" or pages != indexed or missing_fts:
    problems.append({"problem": "archive/FTS integrity mismatch"})
result = {
    "checked_at": datetime.now(timezone.utc).isoformat(), "status": "passed" if not problems else "failed",
    "extraction_revision_sha256": revision, "network_requests": 0,
    "manifest_rows": len(manifest["samples"]), "raw_hashes_verified": raw_count,
    "successful_replays": len(successes),
    "distinct_success_raw_hashes": len({r["raw_sha256"] for r in successes}),
    "distinct_success_final_urls": len({r["final_url"] for r in successes}),
    "success_by_discipline": dict(Counter(r["discipline"] for r in successes)),
    "success_by_content_kind": dict(Counter(r["content_kind"] for r in successes)),
    "failed_or_unavailable_rows": len(manifest["samples"]) - len(successes),
    "markdown_mirrors_and_archive_text_match": not problems,
    "archive_pages": pages, "fts_rows": indexed, "sqlite_integrity": integrity,
    "archive_includes_prior_smoke_documents": True,
    "problems": problems,
}
(ROOT / "docs/research/archive-verification.json").write_text(
    json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(json.dumps(result, ensure_ascii=False))
raise SystemExit(0 if not problems else 1)
