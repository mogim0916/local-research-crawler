"""Collector run-scope checks using only disposable checkpoint databases."""

import asyncio
from contextlib import contextmanager
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from local_crawler import service as service_module


ROOT = next(path for path in Path(__file__).resolve().parents if (path / "pyproject.toml").is_file())
SPEC = importlib.util.spec_from_file_location("bounded_collector", ROOT / "scripts/collect_expansion_corpus.py")
c = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(c)


def candidate(url, **extra):
    return {"url": url, "discipline": "education", "candidate_kind": "fulltext", **extra}


def add(state, item, status, *, raw=None, result=None, completed=None):
    state.db.execute(
        "INSERT INTO tasks(url,payload,status,raw_meta,result,created_at,completed_at) VALUES(?,?,?,?,?,?,?)",
        (item["url"], json.dumps(item), status, raw, result, "2026-11-30T00:00:00Z", completed),
    )


def capture_id(url):
    # Compare with the established capture ID format independently of the new helper.
    return "exp-" + sha256(url.encode("utf-8")).hexdigest()[:20]


@contextmanager
def open_state(*urls):
    kwargs = {"allowed_capture_ids": frozenset(map(capture_id, urls))} if urls else {}
    state = c.State(**kwargs)
    try:
        yield state
    finally:
        state.db.close()
        state.lock_file.close()


def task_tuple(state, url):
    return tuple(state.db.execute("SELECT * FROM tasks WHERE url=?", (url,)).fetchone())


@pytest.fixture
def checkpoint(tmp_path, monkeypatch):
    data, docs = tmp_path / "data", tmp_path / "docs"
    monkeypatch.setattr(c, "DATA", data)
    monkeypatch.setattr(c, "DOCS", docs)
    # Dispatch tests use tiny synthetic inputs; test the real free-space floor
    # separately instead of depending on this developer PC's storage capacity.
    monkeypatch.setattr(c, "shutil", SimpleNamespace(
        disk_usage=lambda path: SimpleNamespace(free=20_000_000_000)))
    return data, docs


def test_hash_bound_manifest_must_be_nonempty_unique_and_exact(tmp_path):
    path = tmp_path / "allowlist.json"
    url = "https://example.org/allowed"
    raw = json.dumps({"capture_ids": [capture_id(url)]}).encode() + b"\n"
    path.write_bytes(raw)
    assert c.read_run_allowlist(path, sha256(raw).hexdigest()) == (raw, {capture_id(url)})
    with pytest.raises(ValueError, match="SHA256"):
        c.read_run_allowlist(path, "0" * 64)
    for ids in ([], [url], [capture_id(url)] * 2, [None], {"ids": [capture_id(url)]}):
        bad = json.dumps({"capture_ids": ids}).encode()
        path.write_bytes(bad)
        with pytest.raises(ValueError, match="nonempty list"):
            c.read_run_allowlist(path, sha256(bad).hexdigest())


def test_missing_id_fails_closed_before_restart_recovery_and_releases_lock(checkpoint):
    existing = "https://example.org/existing"
    with open_state() as state:
        add(state, candidate(existing), "in_progress", raw='{"source":"saved"}')
        original = task_tuple(state, existing)
        state.db.commit()
    with pytest.raises(ValueError, match="unique existing task"):
        with open_state(existing, "https://example.org/unknown"):
            pytest.fail("A partially resolved allowlist must never return a collector state.")
    # Acquire the same lock again and let an exact known bounded mode resume.
    # The earlier invalid attempt did not emit any history.
    with open_state(existing) as state:
        after = task_tuple(state, existing)
        assert after[2] == "fetched"
        assert after[:2] + after[3:] == original[:2] + original[3:]
        assert not (checkpoint[1] / "manifest.jsonl").exists()


def test_resume_only_recovers_approved_tasks_and_does_not_reset_failures(checkpoint):
    allowed = "https://example.org/approved"
    lost = "https://example.org/interrupted"
    outside = "https://example.org/outside-in-progress"
    failure = "https://example.org/failed"
    raw = '{"raw_sha256":"original","fetched_bytes":81}'
    prior_error = '{"status":"failed","error":"historic parse failure"}'
    with open_state() as state:
        add(state, candidate(allowed), "in_progress", raw=raw)
        add(state, candidate(lost), "in_progress")
        add(state, candidate(outside), "in_progress", raw=raw)
        add(state, candidate(failure), "failed", raw=raw, result=prior_error, completed="historic")
        state.db.execute("INSERT INTO discovery_queries(id,payload,status) VALUES('old','{}','running')")
        outside_before = task_tuple(state, outside)
        failure_before = task_tuple(state, failure)
        state.db.commit()
    with open_state(allowed, lost, failure) as state:
        assert [(row["url"], row["status"], row["raw_meta"]) for row in state.pending_tasks()] == [
            (allowed, "fetched", raw),
        ]
        assert task_tuple(state, outside) == outside_before
        assert task_tuple(state, failure) == failure_before
        assert task_tuple(state, lost)[2] == "interrupted"
        row = json.loads(task_tuple(state, lost)[4])
        assert row["id"] == capture_id(lost) and row["status"] == "interrupted"
        assert state.identity("attempted_url", lost) == capture_id(lost)
        assert state.db.execute("SELECT status FROM discovery_queries WHERE id='old'").fetchone()[0] == "running"
    ledger = (checkpoint[1] / "manifest.jsonl").read_bytes()
    with open_state(allowed, lost, failure) as state:
        assert len(state.pending_tasks()) == 1 and task_tuple(state, failure) == failure_before
    assert (checkpoint[1] / "manifest.jsonl").read_bytes() == ledger
    with open_state() as state:
        assert task_tuple(state, outside)[2] == "fetched"
        assert state.db.execute("SELECT status FROM discovery_queries WHERE id='old'").fetchone()[0] == "interrupted"


def test_only_approved_hold_releases_and_no_bounded_discovery_ingestion(checkpoint):
    data, _ = checkpoint
    allowed = "https://example.org/legal-approved"
    outside = "https://example.org/legal-outside"
    seed_allowed = "https://example.org/course/allowed"
    seed_outside = "https://example.org/course/outside"
    hidden = "https://example.org/course/child"
    held = json.dumps({"status": c.RENDITION_HOLD, "primary_doc_id": "missing-primary"})
    incoming = data / "incoming" / "later.jsonl"
    with open_state() as state:
        add(state, candidate(allowed), c.RENDITION_HOLD, result=held)
        add(state, candidate(outside), c.RENDITION_HOLD, result=held)
        add(state, candidate(seed_allowed), "seed_policy_hold")
        add(state, candidate(seed_outside), "seed_policy_hold")
        state.db.commit()
    incoming.write_text(json.dumps(candidate(hidden)) + "\n", encoding="utf-8")
    with open_state(allowed, seed_allowed) as state:
        before = task_tuple(state, outside)
        state.enqueue(candidate(outside, review_alternative=True))
        state.enqueue(candidate(hidden))
        state.enqueue({"search_query": "unapproved API query", "provider": "crossref"})
        c.discover(state, candidate(seed_allowed, candidate_kind="seed", scopes=["https://example.org/course/"]),
                   {"links": [hidden]}, None)
        state.ingest()
        assert not state.db.execute("SELECT 1 FROM ingested").fetchone()
        assert not state.db.execute("SELECT 1 FROM discovery_queries").fetchone()
        assert not state.db.execute("SELECT 1 FROM tasks WHERE url=?", (hidden,)).fetchone()
        assert task_tuple(state, seed_allowed)[2] == "queued"
        assert task_tuple(state, seed_outside)[2] == "seed_policy_hold"
        state.counts()
        assert c.revalidate_government_holds(state) == 1
        assert task_tuple(state, outside) == before
        assert {task["url"] for task in state.pending_tasks()} == {allowed, seed_allowed}
    with open_state() as state:
        state.ingest()
        state.counts()
        assert c.revalidate_government_holds(state) == 1
        assert {task["url"] for task in state.pending_tasks()} == {allowed, outside, seed_allowed, seed_outside, hidden}
        assert state.db.execute("SELECT 1 FROM ingested").fetchone()


def test_filter_applies_before_old_global_queue_slice(checkpoint):
    allowed = "https://example.org/late"
    with open_state() as state:
        rows = [
            (url, json.dumps(candidate(url)), "2020-01-01") for url in
            (f"https://example.org/backlog/{i}" for i in range(16001))
        ]
        state.db.executemany("INSERT INTO tasks(url,payload,status,created_at) VALUES(?,?,'queued',?)", rows)
        add(state, candidate(allowed), "queued")
        assert allowed not in {row["url"] for row in state.pending_tasks()}
        state.db.commit()
    with open_state(allowed) as state:
        assert [row["url"] for row in state.pending_tasks()] == [allowed]


def test_actual_run_does_not_dispatch_outside_or_mismatched_payload_or_start_api(checkpoint, monkeypatch):
    data, docs = checkpoint
    allowed = "https://example.org/actual-approved"
    outside = "https://example.org/foreign-body"
    bad = "https://example.org/approved-mismatched-payload"
    calls = []
    with open_state() as state:
        add(state, candidate(outside), "queued")
        add(state, candidate(allowed), "queued")
        add(state, candidate(bad), "queued")
        state.db.execute("UPDATE tasks SET payload=? WHERE url=?", (json.dumps(candidate(outside)), bad))
        state._query({"search_query": "an existing API queue", "provider": "crossref", "discipline": "education"})
        before = task_tuple(state, outside), task_tuple(state, bad)
        state.db.commit()
    path = data / "bound.json"
    raw = json.dumps({"capture_ids": sorted(map(capture_id, (allowed, bad)))}).encode()
    path.write_bytes(raw)

    class NoNetwork:
        def __init__(self, *args, **kwargs):
            pass

        async def fetch(self, *args, **kwargs):
            pytest.fail("Bounded synthetic dispatch must not reach the real fetcher.")

        async def aclose(self):
            pass

    class Service:
        def __init__(self, *args, **kwargs):
            pass

        async def _scrape(self, url, *args):
            calls.append(url)
            raise OSError("synthetic authorized failure")

        async def aclose(self):
            pass

    monkeypatch.setattr(c, "SafeFetcher", NoNetwork)
    monkeypatch.setattr(c.State, "baseline", lambda self: None)
    monkeypatch.setattr(service_module, "CrawlerService", Service)
    asyncio.run(c.run(SimpleNamespace(ingest_only=False, run_seconds=5, idle_seconds=0,
                                     run_allowlist=(path, sha256(raw).hexdigest()))))
    assert calls == [allowed]
    run_file, = (docs / "runs").glob("*.json")
    config = json.loads(run_file.read_bytes())["configuration"]["bounded_run"]
    assert config == {"capture_id_count": 2, "allowlist_sha256": sha256(raw).hexdigest(), "discovery_enabled": False}
    assert (data / "run-code" / run_file.stem / "run-allowlist.json").read_bytes() == raw
    with open_state(allowed, bad) as state:
        assert (task_tuple(state, outside), task_tuple(state, bad)) == before
        assert state.db.execute("SELECT status FROM discovery_queries").fetchone()[0] == "queued"
        assert task_tuple(state, allowed)[2] == "failed"
        assert "synthetic authorized failure" in task_tuple(state, allowed)[4]
