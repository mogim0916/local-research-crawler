"""Request a natural checkpoint using durable queue states, without raw writes."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import time

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data/research-expansion"
DOCS = ROOT / "docs/research/expansion"
parser = argparse.ArgumentParser()
parser.add_argument("--resume", action="store_true")
parser.add_argument("--wait-seconds", type=int, default=90)
args = parser.parse_args()
db = sqlite3.connect(DATA / "checkpoint.sqlite", timeout=20)
if args.resume:
    bodies = db.execute("UPDATE tasks SET status='queued' WHERE status='phase_pause'").rowcount
    queries = db.execute("UPDATE discovery_queries SET status='queued' WHERE status='phase_pause'").rowcount
    db.commit()
    print(json.dumps({"resumed_bodies": bodies, "resumed_queries": queries}))
else:
    start = time.monotonic()
    total_bodies = total_queries = 0
    while True:
        total_bodies += db.execute("UPDATE tasks SET status='phase_pause' WHERE status='queued'").rowcount
        total_queries += db.execute("UPDATE discovery_queries SET status='phase_pause' WHERE status='queued'").rowcount
        db.commit()
        active_bodies = db.execute("SELECT count(*) FROM tasks WHERE status IN ('in_progress','fetched')").fetchone()[0]
        active_queries = db.execute("SELECT count(*) FROM discovery_queries WHERE status='running'").fetchone()[0]
        if active_bodies == 0 and active_queries == 0:
            event = {"at": datetime.now(timezone.utc).isoformat(), "action": "natural_phase_checkpoint",
                     "paused_bodies": total_bodies, "paused_queries": total_queries,
                     "active_bodies": 0, "active_queries": 0, "network_requests_by_control": 0}
            with (DOCS / "queue-control-events.jsonl").open("a", encoding="utf-8", newline="\n") as stream:
                stream.write(json.dumps(event) + "\n")
            print(json.dumps(event), flush=True)
            break
        if time.monotonic() - start >= args.wait_seconds:
            print(json.dumps({"checkpoint_pending": True, "active_bodies": active_bodies,
                              "active_queries": active_queries, "paused_bodies": total_bodies,
                              "paused_queries": total_queries}), flush=True)
            break
        time.sleep(1)
