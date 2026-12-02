"""Extra bounded-run review cases; run beside the author's disposable tests."""

import asyncio
from hashlib import sha256
import json
from types import SimpleNamespace

import pytest
import test_bounded_run_allowlist as author_tests

from test_bounded_run_allowlist import (
    add, c, candidate, capture_id, open_state, task_tuple,
)

checkpoint = author_tests.checkpoint


@pytest.mark.parametrize("condition", ["missing", "changed", "ingest_only"])
def test_run_rejects_bad_input_before_state_construction(tmp_path, monkeypatch, condition):
    path = tmp_path / "scope.json"
    raw = json.dumps({"capture_ids": [capture_id("https://example.org/approved")]}).encode()
    if condition != "missing":
        path.write_bytes(raw + (b"\n" if condition == "changed" else b""))

    def forbidden_state(**kwargs):
        pytest.fail("Invalid run input reached checkpoint construction.")

    monkeypatch.setattr(c, "State", forbidden_state)
    with pytest.raises((ValueError, FileNotFoundError)):
        asyncio.run(c.run(SimpleNamespace(
            ingest_only=condition == "ingest_only", run_allowlist=(path, sha256(raw).hexdigest()),
        )))


def test_bounded_missing_checkpoint_creates_no_state_directories(checkpoint):
    data, docs = checkpoint
    with pytest.raises(ValueError, match="existing checkpoint"):
        c.State(allowed_capture_ids={capture_id("https://example.org/missing")})
    assert not data.exists() and not docs.exists()


def test_ambiguous_id_resolution_fails_before_recovery(checkpoint, monkeypatch):
    urls = ["https://example.org/a", "https://example.org/b"]
    with open_state() as state:
        for url in urls:
            add(state, candidate(url), "in_progress", raw='{"saved":true}')
        original = [task_tuple(state, url) for url in urls]
        state.db.commit()
    fake_id = "exp-" + "a" * 20
    monkeypatch.setattr(c, "task_capture_id", lambda url: fake_id)
    with pytest.raises(ValueError, match="unique existing task"):
        c.State(allowed_capture_ids={fake_id})
    # Read the disposable DB directly so verification cannot trigger recovery.
    import sqlite3
    with sqlite3.connect(checkpoint[0] / "checkpoint.sqlite") as db:
        assert [db.execute("SELECT * FROM tasks WHERE url=?", (url,)).fetchone() for url in urls] == original
    assert not (checkpoint[1] / "manifest.jsonl").exists()


def test_existing_ingestion_markers_and_legacy_search_metadata_stay_exact(checkpoint):
    data, _ = checkpoint
    allowed = "https://example.org/approved"
    with open_state() as state:
        add(state, candidate(allowed), "queued")
        path = data / "incoming" / "previous.jsonl"
        path.write_text(json.dumps(candidate("https://example.org/new-unapproved")), encoding="utf-8")
        state.db.execute("INSERT INTO ingested VALUES(?,?)", (str(path), "previous-hash"))
        state.db.execute("INSERT INTO metadata VALUES('legacy',?)", (json.dumps({"search_query": "old query"}),))
        state.db.execute("INSERT INTO discovery_queries(id,payload,status,error) VALUES('query','{}','running','old error')")
        before = {table: state.db.execute(f"SELECT * FROM {table}").fetchall() for table in
                  ("ingested", "metadata", "discovery_queries")}
        before = {table: list(map(tuple, rows)) for table, rows in before.items()}
        state.db.commit()
    with open_state(allowed) as state:
        state.ingest()
        for table, rows in before.items():
            assert list(map(tuple, state.db.execute(f"SELECT * FROM {table}"))) == rows
        assert [row["url"] for row in state.pending_tasks()] == [allowed]


def test_baseline_scope_limitation_is_real_but_does_not_modify_foreign_task(checkpoint, tmp_path, monkeypatch):
    """Document the narrower dispatch contract, not approval of a new mutation."""
    data, docs = checkpoint
    root = tmp_path / "source-root"
    (root / "docs/research").mkdir(parents=True)
    (root / "docs/research/crawl-samples.json").write_text('{"samples":[]}', encoding="utf-8")
    monkeypatch.setattr(c, "ROOT", root)
    allowed = "https://example.org/approved"
    outside = "https://example.org/outside"
    with open_state() as state:
        add(state, candidate(allowed), "queued")
        add(state, candidate(outside), "failed", result='{"error":"preserve"}', completed="old")
        state.db.execute("INSERT INTO inventory VALUES('old-baseline',1,'education','example',NULL,0,'{}')")
        state.db.execute("INSERT INTO identities VALUES('work','old-work','old-baseline','baseline')")
        outside_before = task_tuple(state, outside)
        state.db.commit()
    with open_state(allowed) as state:
        state.baseline()
        assert not state.db.execute("SELECT 1 FROM inventory WHERE id='old-baseline'").fetchone()
        assert not state.db.execute("SELECT 1 FROM identities WHERE origin='baseline'").fetchone()
        assert state.db.execute("SELECT 1 FROM runs WHERE id='baseline-policy'").fetchone()
        assert (docs / "baseline-inventory.jsonl").read_bytes() == b""
        assert task_tuple(state, outside) == outside_before
