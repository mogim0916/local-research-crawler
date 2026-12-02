"""Offline repair view for the first expansion scheduler race; raw is immutable."""
from datetime import datetime, timezone
import json

from collect_expansion_corpus import (
    DATA, DOCS, ROOT, State, admission, body_digest, digest, normalize_doi, role, work_key,
)
from local_crawler.documents import parse_document_bytes
from local_crawler.extraction import extract_html_page

state = State()
capture_path = DOCS / "manifest.jsonl"
capture_bytes = capture_path.read_bytes()
events = [json.loads(line) for line in capture_bytes.decode("utf-8").splitlines() if line.strip()]
first = {}
duplicates = []
for event in events:
    if event["id"] in first:
        duplicates.append(event["id"])
    else:
        first[event["id"]] = event
(DOCS / "incidents").mkdir(exist_ok=True)
incident_capture = DOCS / "incidents/initial-smoke-capture-events.jsonl"
if not incident_capture.exists():
    incident_capture.write_bytes(capture_bytes)
revision = digest(json.dumps({p.relative_to(ROOT).as_posix(): digest(p.read_bytes())
    for p in (ROOT / "src/local_crawler").rglob("*.py")}, sort_keys=True).encode())
replay_time = datetime.now(timezone.utc).isoformat()
out = DATA / "smoke-replay" / revision[:16]
out.mkdir(parents=True, exist_ok=True)
state.db.execute("DELETE FROM inventory WHERE baseline=0")
state.db.execute("DELETE FROM identities WHERE origin='expansion'")
replayed = []
for capture_id, event in first.items():
    row = dict(event, original_capture_id=capture_id, reprocessed_at=replay_time,
               original_page_path=event.get("page_path"), original_page_sha256=event.get("page_sha256"),
               replay_parser_revision_sha256=revision)
    row.pop("duplicate_of", None)
    if row.get("raw_path"):
        raw = (ROOT / row["raw_path"]).read_bytes()
        if digest(raw) != row["raw_sha256"]:
            raise ValueError("Raw SHA256 mismatch")
        try:
            page = parse_document_bytes(raw, ".pdf") if raw.startswith(b"%PDF-") else extract_html_page(raw, row["final_url"])
            page.update(url=row["original_url"], final_url=row["final_url"], fetched_at=row["fetched_at"],
                        reprocessed_at=replay_time, parser_revision_sha256=revision)
            eligible, reason = admission(page, row["final_url"], row.get("content_type", ""))
            sha = body_digest(page["markdown"])
            work = row.get("work_id") or work_key(row["final_url"])
            duplicate = (state.identity("doi", normalize_doi(row.get("doi"))) or state.identity("work", work)
                         or state.identity("canonical_url", row["final_url"]) or state.identity("body", sha))
            page_path = out / f"{capture_id}.json"
            text_path = out / f"{capture_id}.md"
            page_path.write_text(json.dumps(page, ensure_ascii=False, indent=2), encoding="utf-8")
            text_path.write_bytes(page["markdown"].encode("utf-8"))
            row.update(status="success", chars=len(page["markdown"]), engine=page["engine"],
                       title=page.get("title"), authors=page.get("authors", []),
                       fulltext_eligible=eligible and not duplicate, admission_reason=reason,
                       exclusion_reason="duplicate_main_text" if duplicate else reason if not eligible else None,
                       content_role=role(reason), full_text_eligibility="needs_review" if reason.startswith("needs_review") else
                           "eligible" if eligible and not duplicate else "ineligible",
                       work_id=work, duplicate_of=duplicate, normalized_body_sha256=sha,
                       page_path=page_path.relative_to(ROOT).as_posix(), page_sha256=digest(page_path.read_bytes()),
                       text_path=text_path.relative_to(ROOT).as_posix(), text_sha256=digest(text_path.read_bytes()))
            if row["fulltext_eligible"]:
                for kind, value in [("doi", normalize_doi(row.get("doi"))), ("work", work),
                                    ("canonical_url", row["final_url"]), ("body", sha)]:
                    state.remember(kind, value, row["id"], "expansion")
        except Exception as exc:
            row.update(status="failed", fulltext_eligible=False, error=str(exc))
    state.remember("attempted_url", row["original_url"], row["id"], "expansion")
    state.inventory(row)
    state.db.execute("UPDATE tasks SET status=?,result=? WHERE url=?", (row["status"], json.dumps(row, ensure_ascii=False), row["original_url"]))
    replayed.append(row)
state.db.commit()
replay_path = DOCS / "smoke-replay-manifest.jsonl"
with replay_path.open("w", encoding="utf-8", newline="\n") as stream:
    for row in replayed:
        stream.write(json.dumps(row, ensure_ascii=False) + "\n")
incident = {"incident": "Active fetched tasks could be scheduled again during parsing",
            "capture_event_count": len(events), "unique_capture_ids": len(first),
            "duplicate_event_ids": duplicates, "raw_changed": False,
            "capture_manifest_sha256": digest(capture_bytes),
            "original_output_note": "Three original parser JSON paths were rewritten during the race; capture hashes for those first events may not match final overwritten file. Raw bytes did not change.",
            "replay_manifest": replay_path.relative_to(ROOT).as_posix(),
            "replay_manifest_sha256": digest(replay_path.read_bytes()),
            "repair": "Active URLs excluded from scheduler. Replayed each unique raw capture once into separate immutable outputs; no HTTP requests.",
            "reprocessed_at": replay_time, "parser_revision_sha256": revision}
(DOCS / "incidents/initial-smoke-race.json").write_text(json.dumps(incident, ensure_ascii=False, indent=2), encoding="utf-8")
state.export()
print(json.dumps(state.summary(), ensure_ascii=False))
