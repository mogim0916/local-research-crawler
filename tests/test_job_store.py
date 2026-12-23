"""Tests for SQLiteJobStore: durability, concurrency, safety, scale and model invariants."""

from __future__ import annotations

import inspect
import json
import logging
import os
import random
import sqlite3
import stat
import subprocess
import sys
import threading
import time
import zlib
from pathlib import Path
from typing import Any

import pytest

from local_crawler.crawl_contract import (
    MAX_DISCOVERY_DEPTH,
    MAX_JOB_PAGES,
    MAX_RESULT_BYTES,
    JobCounts,
    JobStore,
    ResultPage,
    Task,
    TaskError,
)
from local_crawler.job_store import (
    MAX_ENGINE_STATE_BYTES,
    SCHEMA_VERSION,
    JobStoreBusyError,
    JobStoreClosedError,
    JobStoreCorruptError,
    JobStoreDiskFullError,
    JobStoreError,
    JobStoreReadOnlyError,
    JobStoreSchemaError,
    SQLiteJobStore,
    _LEASE_SELECT_EXCLUDE_SQL,
    _LEASE_SELECT_SQL,
)

_SRC_DIR = str(Path(__file__).resolve().parents[1] / "src")


class FakeClock:
    def __init__(self, start: float = 1_000.0) -> None:
        self.value = float(start)

    def __call__(self) -> float:
        return self.value

    def advance(self, delta: float) -> float:
        self.value += delta
        return self.value


def _worker_env() -> dict[str, str]:
    env = os.environ.copy()
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{_SRC_DIR}{os.pathsep}{existing}" if existing else _SRC_DIR
    env["PYTHONUTF8"] = "1"
    env.pop("OPENAI_API_KEY", None)
    return env


def _assert_db_invariants(db_path: Path, job_id: str | None = None) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchall()
        assert [row[0] for row in integrity] == ["ok"], f"integrity_check failed: {integrity}"

        if job_id is None:
            job_rows = conn.execute("SELECT * FROM jobs WHERE purging = 0").fetchall()
        else:
            job_rows = conn.execute(
                "SELECT * FROM jobs WHERE id = ? AND purging = 0", (job_id,)
            ).fetchall()

        for job in job_rows:
            jid = job["id"]
            state_counts = {
                s: 0 for s in ("queued", "leased", "completed", "failed", "skipped")
            }
            for row in conn.execute(
                "SELECT state, COUNT(*) AS cnt FROM queue WHERE job_id = ? GROUP BY state", (jid,)
            ):
                state_counts[row["state"]] = int(row["cnt"])
            total = sum(state_counts.values())
            assert job["total_count"] == total
            assert job["total_count"] <= job["max_pages"]
            assert job["queued_count"] == state_counts["queued"]
            assert job["leased_count"] == state_counts["leased"]
            assert job["completed_count"] == state_counts["completed"]
            assert job["failed_count"] == state_counts["failed"]
            assert job["skipped_count"] == state_counts["skipped"]

            res_count = conn.execute(
                "SELECT COUNT(*) FROM results WHERE job_id = ?", (jid,)
            ).fetchone()[0]
            uniq_res_urls = conn.execute(
                "SELECT COUNT(DISTINCT url_seq) FROM results WHERE job_id = ?", (jid,)
            ).fetchone()[0]
            assert res_count == state_counts["completed"]
            assert uniq_res_urls == res_count

            dup_keys = conn.execute(
                "SELECT key, COUNT(*) AS c FROM queue WHERE job_id = ? GROUP BY key HAVING c > 1",
                (jid,),
            ).fetchall()
            assert not dup_keys
            if job["status"] in ("completed", "failed", "cancelled"):
                assert state_counts["queued"] == 0
                assert state_counts["leased"] == 0
                live_tokens = conn.execute(
                    "SELECT COUNT(*) FROM queue WHERE job_id = ? AND lease_token IS NOT NULL",
                    (jid,),
                ).fetchone()[0]
                assert live_tokens == 0
    finally:
        conn.close()


def _create_v1_database(path: Path) -> dict[str, Any]:
    """Create a realistic schema-v1 SQLite database for upgrade testing."""
    conn = sqlite3.connect(str(path))
    try:
        conn.executescript(
            """
            CREATE TABLE jobs (
                id TEXT PRIMARY KEY NOT NULL,
                kind TEXT NOT NULL,
                status TEXT NOT NULL,
                request_json TEXT NOT NULL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                expires_at REAL NOT NULL,
                max_pages INTEGER NOT NULL,
                total_count INTEGER NOT NULL DEFAULT 0,
                queued_count INTEGER NOT NULL DEFAULT 0,
                leased_count INTEGER NOT NULL DEFAULT 0,
                completed_count INTEGER NOT NULL DEFAULT 0,
                failed_count INTEGER NOT NULL DEFAULT 0,
                skipped_count INTEGER NOT NULL DEFAULT 0,
                error TEXT,
                engine_state BLOB
            );
            CREATE TABLE queue (
                job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                seq INTEGER NOT NULL,
                url TEXT NOT NULL,
                key TEXT NOT NULL,
                depth INTEGER NOT NULL,
                state TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                ready_at REAL NOT NULL DEFAULT 0,
                lease_owner TEXT,
                lease_token TEXT,
                lease_until REAL,
                discovered_from TEXT,
                PRIMARY KEY (job_id, seq),
                UNIQUE (job_id, key)
            );
            CREATE TABLE results (
                job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                result_seq INTEGER NOT NULL,
                url_seq INTEGER NOT NULL,
                payload BLOB NOT NULL,
                raw_bytes INTEGER NOT NULL,
                PRIMARY KEY (job_id, result_seq)
            );
            CREATE TABLE errors (
                job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                error_seq INTEGER NOT NULL,
                url TEXT NOT NULL,
                code TEXT NOT NULL,
                message TEXT NOT NULL,
                at REAL NOT NULL,
                status_code INTEGER,
                attempts INTEGER NOT NULL,
                PRIMARY KEY (job_id, error_seq)
            );
            """
        )
        job_id = "job-v1-active"
        conn.execute(
            "INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                job_id,
                "crawl",
                "scraping",
                json.dumps({"urls": ["https://Example.COM/"]}, ensure_ascii=False),
                100.0,
                150.0,
                5000.0,
                100,
                5,
                3,
                0,
                1,
                1,
                0,
                None,
                b"v1-state",
            ),
        )
        queue_rows = [
            (job_id, 1, "https://Example.COM:8443/done", "k1", 0, "completed", 1, 0.0, None, None, None, None),
            (job_id, 2, "https://blocked.example/a", "k2", 1, "queued", 0, 0.0, None, None, None, "https://Example.COM:8443/done"),
            (job_id, 3, "http://[::1]:8080/ipv6", "k3", 1, "queued", 0, 0.0, None, None, None, None),
            (job_id, 4, "https://한국어.kr/페이지", "k4", 1, "queued", 0, 0.0, None, None, None, None),
            (job_id, 5, "http://[bad-ipv6/fail", "k5", 2, "failed", 2, 0.0, None, None, None, None),
        ]
        conn.executemany("INSERT INTO queue VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", queue_rows)
        doc_bytes = json.dumps({"url": "https://Example.COM:8443/done", "title": "완료"}, ensure_ascii=False).encode("utf-8")
        conn.execute(
            "INSERT INTO results VALUES (?,?,?,?,?)",
            (job_id, 1, 1, zlib.compress(doc_bytes), len(doc_bytes)),
        )
        conn.execute(
            "INSERT INTO errors VALUES (?,?,?,?,?,?,?,?)",
            (job_id, 1, "http://[bad-ipv6/fail", "network", "boom", 140.0, 502, 2),
        )
        conn.execute("PRAGMA user_version = 1")
        conn.commit()
        return {"job_id": job_id}
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 1. Protocol, pragmas, lifecycle and input guards
# ---------------------------------------------------------------------------

def test_protocol_signatures_match_contract():
    protocol_members = [
        name for name, member in inspect.getmembers(JobStore, predicate=inspect.isfunction)
        if not name.startswith("_")
    ]
    assert protocol_members
    for name in protocol_members:
        expected = inspect.signature(getattr(JobStore, name))
        actual = inspect.signature(getattr(SQLiteJobStore, name))
        assert list(actual.parameters.keys()) == list(expected.parameters.keys()), name
        for pname, ep in expected.parameters.items():
            ap = actual.parameters[pname]
            assert ap.kind == ep.kind, (name, pname)
            assert ap.default == ep.default, (name, pname)


def test_pragmas_and_basic_lifecycle(tmp_path: Path):
    db_path = tmp_path / "jobs.db"
    clock = FakeClock(1_000.0)
    with SQLiteJobStore(db_path, clock=clock) as store:
        conn = sqlite3.connect(str(db_path))
        try:
            assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
            assert conn.execute("PRAGMA auto_vacuum").fetchone()[0] == 2
            assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        finally:
            conn.close()

        holder = store._acquire_holder()
        assert holder.conn is not None
        assert holder.conn.execute("PRAGMA synchronous").fetchone()[0] == 2
        assert holder.conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert holder.conn.execute("PRAGMA trusted_schema").fetchone()[0] == 0

        job = store.create("crawl", {"urls": ["https://example.com/"]}, ttl_seconds=600, max_pages=10)
        assert job.status == "scraping"
        assert job.counts == JobCounts()
        assert store.get(job.id) == job
        assert store.get("missing-id") is None

        clock.advance(1.0)
        job2 = store.create("batch", {"urls": ["https://a.example/"]}, ttl_seconds=600, max_pages=5)
        listed = store.list()
        assert [j.id for j in listed] == [job2.id, job.id]
        assert store.list(statuses=()) == []
        assert store.list(limit=0) == []
        assert [j.id for j in store.list(statuses=("scraping",))] == [job2.id, job.id]
        assert store.list(statuses=("completed",)) == []
        with pytest.raises(ValueError):
            store.list(statuses=("bogus",))  # type: ignore[arg-type]

        added = store.add(job.id, [("https://example.com/", "k0", 0)])
        assert added == 1
        tasks = store.lease(job.id, owner="w1", limit=5, seconds=30)
        assert len(tasks) == 1
        assert tasks[0].attempts == 1
        assert tasks[0].host == "example.com"

        clock.advance(10)
        assert store.renew(tasks[0], 30) is True
        assert store.complete(
            tasks[0],
            {"url": tasks[0].url, "markdown": "hello " * 100},
            discovered=[("https://example.com/a", "ka", 1)],
            state=b"snap-1",
        ) is True
        assert store.state(job.id) == b"snap-1"
        page = store.results(job.id)
        assert len(page.documents) == 1
        assert page.next_after is None

        store.note(job.id, "dup_text", 3)
        store.note(job.id, "dup_text", 2)
        store.note(job.id, "zero_noop", 0)
        fetched = store.get(job.id)
        assert fetched is not None
        assert fetched.notes == {"dup_text": 5}
        assert fetched.counts == JobCounts(total=2, queued=1, leased=0, completed=1, failed=0, skipped=0)
        assert store.finish(job.id, "cancelled", error="user stopped") is True
        cancelled = store.get(job.id)
        assert cancelled is not None
        assert cancelled.status == "cancelled"
        assert cancelled.error == "user stopped"
        assert cancelled.counts == JobCounts(total=2, queued=0, leased=0, completed=1, failed=0, skipped=1)
        assert cancelled.notes == {"dup_text": 5, "cancelled": 1}

    # close() is idempotent and subsequent calls fail closed.
    store.close()
    with pytest.raises(JobStoreClosedError):
        store.get(job.id)
    with pytest.raises(JobStoreClosedError):
        store.add(job.id, [])
    with pytest.raises(JobStoreClosedError):
        store.results(job.id)
    _assert_db_invariants(db_path)


def test_invalid_paths_and_archive_db_refused(tmp_path: Path):
    with pytest.raises(ValueError):
        SQLiteJobStore(":memory:")
    with pytest.raises(JobStoreError):
        SQLiteJobStore(tmp_path)

    archive_db = tmp_path / "archive.db"
    conn = sqlite3.connect(str(archive_db))
    conn.execute("CREATE TABLE archive_pages (url TEXT PRIMARY KEY)")
    conn.close()
    with pytest.raises(JobStoreSchemaError, match="archive"):
        SQLiteJobStore(archive_db)

    unknown_db = tmp_path / "unknown.db"
    conn = sqlite3.connect(str(unknown_db))
    conn.execute("CREATE TABLE something_else (id INTEGER PRIMARY KEY)")
    conn.close()
    with pytest.raises(JobStoreSchemaError):
        SQLiteJobStore(unknown_db)


# ---------------------------------------------------------------------------
# 2. Schema version, migration, corruption and secret-free logging
# ---------------------------------------------------------------------------

def test_refuses_newer_and_invalid_schema_versions(tmp_path: Path):
    newer_db = tmp_path / "newer.db"
    conn = sqlite3.connect(str(newer_db))
    conn.execute("CREATE TABLE jobs (id TEXT PRIMARY KEY)")
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 5}")
    conn.commit()
    conn.close()
    before = newer_db.read_bytes()

    with pytest.raises(JobStoreSchemaError, match=str(SCHEMA_VERSION + 5)):
        SQLiteJobStore(newer_db)
    assert newer_db.read_bytes() == before

    neg_db = tmp_path / "neg.db"
    conn = sqlite3.connect(str(neg_db))
    conn.execute("PRAGMA user_version = -1")
    conn.commit()
    conn.close()
    with pytest.raises(JobStoreSchemaError):
        SQLiteJobStore(neg_db)

    missing_table_db = tmp_path / "missing_table.db"
    conn = sqlite3.connect(str(missing_table_db))
    conn.execute("CREATE TABLE jobs (id TEXT PRIMARY KEY)")
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    conn.commit()
    conn.close()
    with pytest.raises(JobStoreCorruptError, match="missing tables"):
        SQLiteJobStore(missing_table_db)


def test_v1_to_v2_upgrade_preserves_data_and_backfills_hosts(tmp_path: Path):
    db_path = tmp_path / "v1.db"
    info = _create_v1_database(db_path)
    job_id = info["job_id"]

    with SQLiteJobStore(db_path, clock=FakeClock(200.0)) as store:
        conn = sqlite3.connect(str(db_path))
        try:
            assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        finally:
            conn.close()

        rec = store.get(job_id)
        assert rec is not None
        assert rec.counts == JobCounts(total=5, queued=3, leased=0, completed=1, failed=1, skipped=0)
        assert store.state(job_id) == b"v1-state"

        res = store.results(job_id)
        assert len(res.documents) == 1
        assert res.documents[0]["title"] == "완료"
        errs = store.errors(job_id)
        assert len(errs) == 1
        assert errs[0].code == "network"

        # Exclude backfilled host (case-insensitive) and verify remaining two hosts lease.
        tasks = store.lease(job_id, owner="w", limit=10, seconds=60, exclude_hosts=["BLOCKED.EXAMPLE"])
        assert sorted(t.host for t in tasks) == ["::1", "한국어.kr"]
        assert all(t.seq > 1 for t in tasks)

        # New add/complete continue monotonic seq/result_seq without collision.
        assert store.add(job_id, [("https://new.example/x", "k6", 0)]) == 1
        assert store.complete(tasks[0], {"url": tasks[0].url, "n": 2}) is True
        page = store.results(job_id)
        assert len(page.documents) == 2
        assert page.documents[1]["n"] == 2
        _assert_db_invariants(db_path, job_id)


def test_corruption_reported_without_recreating_file(tmp_path: Path):
    garbage_path = tmp_path / "corrupt.db"
    garbage = b"not a sqlite database at all " * 64
    garbage_path.write_bytes(garbage)

    with pytest.raises(JobStoreCorruptError):
        SQLiteJobStore(garbage_path)
    assert garbage_path.read_bytes() == garbage

    truncated_path = tmp_path / "truncated.db"
    with SQLiteJobStore(truncated_path) as store:
        job = store.create("crawl", {"urls": ["https://a.example/"]}, ttl_seconds=60, max_pages=5)
        store.add(job.id, [("https://a.example/", "k1", 0)])
    # Truncate main file inside the header/page area.
    raw = truncated_path.read_bytes()
    truncated_bytes = raw[: max(100, len(raw) // 3)]
    truncated_path.write_bytes(truncated_bytes)
    for suffix in ("-wal", "-shm"):
        side = Path(str(truncated_path) + suffix)
        if side.exists():
            side.unlink()
    with pytest.raises(JobStoreCorruptError):
        SQLiteJobStore(truncated_path)
    assert truncated_path.read_bytes() == truncated_bytes


def test_corrupt_result_payload_and_json_nan_rejected_on_read(tmp_path: Path):
    db_path = tmp_path / "bad_payload.db"
    with SQLiteJobStore(db_path) as store:
        job = store.create("crawl", {"urls": ["https://a.example/"]}, ttl_seconds=60, max_pages=5)
        store.add(job.id, [("https://a.example/1", "k1", 0), ("https://a.example/2", "k2", 0), ("https://a.example/3", "k3", 0)])
        tasks = store.lease(job.id, owner="w", limit=3, seconds=60)
        for t in tasks:
            assert store.complete(t, {"ok": t.key}) is True

        conn = sqlite3.connect(str(db_path))
        try:
            # 1: corrupt zlib bytes
            conn.execute("UPDATE results SET payload = ? WHERE job_id = ? AND result_seq = 1", (b"bad-zlib", job.id))
            # 2: valid zlib, but raw_bytes mismatch
            conn.execute("UPDATE results SET raw_bytes = 99999 WHERE job_id = ? AND result_seq = 2", (job.id,))
            # 3: valid zlib, strict-violating NaN JSON
            nan_raw = b'{"x":NaN}'
            conn.execute(
                "UPDATE results SET payload = ?, raw_bytes = ? WHERE job_id = ? AND result_seq = 3",
                (zlib.compress(nan_raw), len(nan_raw), job.id),
            )
            conn.commit()
        finally:
            conn.close()

        with pytest.raises(JobStoreCorruptError):
            store.results(job.id, after=0, limit=1)
        with pytest.raises(JobStoreCorruptError):
            store.results(job.id, after=1, limit=1)
        with pytest.raises(JobStoreCorruptError):
            store.results(job.id, after=2, limit=1)

        # Decompression bomb guard: compressed zeros exceeding MAX_RESULT_BYTES.
        bomb = zlib.compress(b" " * (MAX_RESULT_BYTES + 1024), level=9)
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute(
                "UPDATE results SET payload = ?, raw_bytes = ? WHERE job_id = ? AND result_seq = 1",
                (bomb, 10, job.id),
            )
            conn.commit()
        finally:
            conn.close()
        with pytest.raises(JobStoreCorruptError):
            store.results(job.id, after=0, limit=1)


def test_secrets_never_logged(tmp_path: Path, caplog: pytest.LogCaptureFixture):
    secret = "SUPER-SECRET-TOKEN-9f8e7d6c5b"
    db_path = tmp_path / "secrets.db"
    caplog.set_level(logging.DEBUG)
    with SQLiteJobStore(db_path) as store:
        job = store.create("crawl", {"api_key": secret, "urls": [f"https://example.com/?token={secret}"]}, ttl_seconds=60, max_pages=5)
        store.add(job.id, [(f"https://example.com/?token={secret}", "k1", 0)])
        task = store.lease(job.id, owner="w", limit=1, seconds=60)[0]
        store.complete(task, {"body": f"bearer {secret}"}, state=secret.encode())
        store.add(job.id, [(f"https://example.com/e?token={secret}", "k2", 0)])
        task2 = store.lease(job.id, owner="w", limit=1, seconds=60)[0]
        store.fail(task2, TaskError(url=task2.url, code="http_error", message=f"denied {secret}", at=1.0, status_code=403, attempts=1))
        store.finish(job.id, "failed", error=f"failed {secret}")

    combined = "\n".join(record.getMessage() for record in caplog.records)
    assert secret not in combined
    assert task.lease_token not in combined


# ---------------------------------------------------------------------------
# 3. Uniqueness, lowest depth, max_pages concurrency, leasing, exclude_hosts
# ---------------------------------------------------------------------------

def test_idempotent_add_keeps_lowest_depth_only_for_queued(tmp_path: Path):
    db_path = tmp_path / "depth.db"
    with SQLiteJobStore(db_path) as store:
        job = store.create("crawl", {"urls": ["https://a.example/"]}, ttl_seconds=60, max_pages=10)
        # Same batch duplicate keys: keeps first-seen order and lowest depth.
        assert store.add(
            job.id,
            [
                ("https://a.example/p1", "k1", 5),
                ("https://a.example/p2", "k2", 4),
                ("https://a.example/p1-near", "k1", 2),
                ("https://a.example/p1-far", "k1", 9),
            ],
            discovered_from="https://a.example/root",
        ) == 2
        # Rediscovering queued k2 nearer updates depth; deeper does not raise it.
        assert store.add(job.id, [("https://a.example/p2", "k2", 1), ("https://a.example/p1", "k1", 8)]) == 0
        # k2 (depth 1) now leases before k1 (depth 2).
        t1 = store.lease(job.id, owner="w", limit=1, seconds=60)[0]
        assert t1.key == "k2"
        assert t1.depth == 1
        assert t1.discovered_from == "https://a.example/root"
        # Attempting to lower depth of already-leased k2 must not change it.
        assert store.add(job.id, [("https://a.example/p2", "k2", 0)]) == 0
        conn = sqlite3.connect(str(db_path))
        try:
            assert conn.execute("SELECT depth FROM queue WHERE job_id = ? AND key = 'k2'", (job.id,)).fetchone()[0] == 1
        finally:
            conn.close()
        # Complete k2 and rediscover k2 at depth 0: stays completed, depth unchanged.
        assert store.complete(t1, {"k": "k2"}) is True
        assert store.add(job.id, [("https://a.example/p2", "k2", 0)]) == 0
        conn = sqlite3.connect(str(db_path))
        try:
            row = conn.execute("SELECT state, depth FROM queue WHERE job_id = ? AND key = 'k2'", (job.id,)).fetchone()
            assert tuple(row) == ("completed", 1)
        finally:
            conn.close()
        # Same key in a separate job is independent.
        job2 = store.create("crawl", {"urls": ["https://a.example/"]}, ttl_seconds=60, max_pages=10)
        assert store.add(job2.id, [("https://a.example/p2", "k2", 0)]) == 1
        _assert_db_invariants(db_path)


def test_max_pages_enforced_with_concurrent_threads(tmp_path: Path):
    db_path = tmp_path / "max_pages_race.db"
    max_pages = 150
    with SQLiteJobStore(db_path) as store:
        job = store.create("batch", {"urls": ["https://a.example/"]}, ttl_seconds=60, max_pages=max_pages)
        barrier = threading.Barrier(8)
        accepted_counts: list[int] = []
        lock = threading.Lock()
        errors: list[BaseException] = []

        def writer(idx: int) -> None:
            try:
                batch = [(f"https://a.example/{idx}/{i}", f"k-{idx}-{i}", 0) for i in range(60)]
                batch.append(("https://a.example/shared", "shared", idx % 5))
                barrier.wait()
                n = store.add(job.id, batch)
                with lock:
                    accepted_counts.append(n)
            except BaseException as exc:
                errors.append(exc)

        threads = [threading.Thread(target=writer, args=(i,)) for i in range(8)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()

        assert not errors
        assert sum(accepted_counts) == max_pages
        rec = store.get(job.id)
        assert rec is not None
        assert rec.counts.total == max_pages
        assert rec.counts.queued == max_pages
        _assert_db_invariants(db_path, job.id)


def test_expired_lease_reclaims_and_persists_attempts_and_exclude_hosts(tmp_path: Path):
    db_path = tmp_path / "leases.db"
    clock = FakeClock(100.0)
    with SQLiteJobStore(db_path, clock=clock) as store:
        job = store.create("crawl", {"urls": ["https://a.example/"]}, ttl_seconds=1000, max_pages=10)
        store.add(
            job.id,
            [
                ("https://EXAMPLE.COM/1", "k1", 0),
                ("https://sub.example.com/2", "k2", 0),
                ("http://[::1]:8080/3", "k3", 0),
            ],
        )
        with pytest.raises(ValueError):
            store.lease(job.id, owner="w", limit=1, seconds=10, exclude_hosts="example.com")  # type: ignore[arg-type]

        # Exclude example.com and [::1]; sub.example.com must NOT be excluded.
        tasks = store.lease(job.id, owner="w", limit=5, seconds=10, exclude_hosts=[" EXAMPLE.COM ", "[::1]", "example.com"])
        assert [t.key for t in tasks] == ["k2"]
        assert tasks[0].host == "sub.example.com"
        assert tasks[0].attempts == 1

        # Expire k2 and reclaim while k2's host is excluded: counts update immediately.
        clock.advance(11)
        assert store.lease(job.id, owner="w2", limit=5, seconds=10, exclude_hosts=["sub.example.com", "example.com", "::1"]) == []
        mid = store.get(job.id)
        assert mid is not None
        assert mid.counts.queued == 3
        assert mid.counts.leased == 0

        # Old token cannot complete/renew/retry/fail/skip.
        assert store.complete(tasks[0], {"stale": True}) is False
        assert store.renew(tasks[0], 10) is False
        assert store.skip(tasks[0], "dup") is False
        err = TaskError(url=tasks[0].url, code="timeout", message="slow", at=clock(), attempts=1)
        assert store.retry(tasks[0], err, delay_seconds=0) is False
        assert store.fail(tasks[0], err) is False

        # Re-lease k2: attempts persists and increments to 2.
        again = store.lease(job.id, owner="w2", limit=5, seconds=10, exclude_hosts=["example.com", "::1"])
        assert len(again) == 1
        assert again[0].key == "k2"
        assert again[0].attempts == 2
        assert again[0].lease_token != tasks[0].lease_token

        # Retry with delay hides task until delay elapses; attempts persists to 3.
        assert store.retry(again[0], err, delay_seconds=25) is True
        assert store.lease(job.id, owner="w2", limit=5, seconds=10, exclude_hosts=["example.com", "::1"]) == []
        clock.advance(25)
        third = store.lease(job.id, owner="w2", limit=5, seconds=10, exclude_hosts=["example.com", "::1"])
        assert len(third) == 1
        assert third[0].attempts == 3
        assert len(store.errors(job.id)) == 1
        _assert_db_invariants(db_path, job.id)


# ---------------------------------------------------------------------------
# 4. Transaction atomicity and stale token refusal
# ---------------------------------------------------------------------------

def test_complete_is_all_or_nothing_on_mid_tx_failure(tmp_path: Path):
    db_path = tmp_path / "atomic.db"
    clock = FakeClock(50.0)
    with SQLiteJobStore(db_path, clock=clock) as store:
        job = store.create("crawl", {"urls": ["https://a.example/"]}, ttl_seconds=600, max_pages=10)
        store.add(job.id, [("https://a.example/1", "k1", 0)])
        task = store.lease(job.id, owner="w1", limit=1, seconds=60)[0]

        # Install a trigger that aborts insertion of discovered URLs AFTER results insert.
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute(
                """
                CREATE TRIGGER fail_discovered BEFORE INSERT ON queue
                WHEN NEW.key = 'k-boom'
                BEGIN
                    SELECT RAISE(ABORT, 'simulated failure');
                END
                """
            )
            conn.commit()
        finally:
            conn.close()

        with pytest.raises(JobStoreError):
            store.complete(
                task,
                {"url": task.url, "title": "should rollback"},
                discovered=[("https://a.example/ok", "k-ok", 1), ("https://a.example/boom", "k-boom", 1)],
                state=b"should-not-persist",
            )

        # Everything rolled back: lease intact, no result, no discovered URLs, no state.
        rec = store.get(job.id)
        assert rec is not None
        assert rec.counts == JobCounts(total=1, queued=0, leased=1, completed=0, failed=0, skipped=0)
        assert store.results(job.id).documents == ()
        assert store.state(job.id) is None

        # Remove trigger and complete with the still-valid lease.
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute("DROP TRIGGER fail_discovered")
            conn.commit()
        finally:
            conn.close()

        assert store.complete(
            task,
            {"url": task.url, "title": "committed"},
            discovered=[("https://a.example/ok", "k-ok", 1)],
            state=b"committed-state",
        ) is True
        assert store.state(job.id) == b"committed-state"
        assert store.results(job.id).documents[0]["title"] == "committed"
        _assert_db_invariants(db_path, job.id)


def test_complete_validation_does_not_mutate_store(tmp_path: Path):
    db_path = tmp_path / "validation.db"
    with SQLiteJobStore(db_path) as store:
        job = store.create("crawl", {"urls": ["https://a.example/"]}, ttl_seconds=600, max_pages=10)
        store.add(job.id, [("https://a.example/1", "k1", 0)])
        task = store.lease(job.id, owner="w1", limit=1, seconds=60)[0]

        with pytest.raises(ValueError):
            store.complete(task, {"x": float("nan")})
        with pytest.raises(ValueError):
            store.complete(task, {"x": float("inf")})
        with pytest.raises(ValueError):
            store.complete(task, {"x": "a" * (MAX_RESULT_BYTES + 1)})
        with pytest.raises(ValueError):
            store.complete(task, {"ok": True}, discovered=[("https://a.example/2", "k2", MAX_DISCOVERY_DEPTH + 1)])
        with pytest.raises(ValueError):
            store.complete(task, {"ok": True}, state=b"x" * (MAX_ENGINE_STATE_BYTES + 1))

        rec = store.get(job.id)
        assert rec is not None
        assert rec.counts.leased == 1
        assert store.results(job.id).documents == ()


# ---------------------------------------------------------------------------
# 5. Strict JSON, Unicode/surrogates, compression and paging under appends
# ---------------------------------------------------------------------------

def test_strict_json_unicode_and_lone_surrogates(tmp_path: Path):
    db_path = tmp_path / "unicode.db"
    with SQLiteJobStore(db_path) as store:
        for bad in (
            {"a": float("nan")},
            {"a": [1, float("-inf")]},
            {"a": object()},
            {float("nan"): "v"},
        ):
            with pytest.raises(ValueError):
                store.create("crawl", bad, ttl_seconds=60, max_pages=5)

        circular: dict[str, Any] = {}
        circular["self"] = circular
        with pytest.raises(ValueError):
            store.create("crawl", circular, ttl_seconds=60, max_pages=5)

        req = {"query": "한국어 검색 🧪 \ud800", "key_\udfff": "日本語 العربية"}
        job = store.create("crawl", req, ttl_seconds=60, max_pages=10)
        fetched = store.get(job.id)
        assert fetched is not None
        assert fetched.request["query"] == "한국어 검색 🧪 \ufffd"
        assert fetched.request["key_\ufffd"] == "日本語 العربية"

        assert store.add(job.id, [("https://example.com/\ud800", "k-\ud801", 0)], discovered_from="src-\ud802") == 1
        task = store.lease(job.id, owner="worker-\ud803", limit=1, seconds=60)[0]
        assert "\ufffd" in task.url
        assert "\ufffd" in task.key
        doc = {
            "title": "한글 제목 😀 👨‍👩‍👧‍👦 \ud800",
            "key_\udc00": "값",
            "body": "압축 테스트 한국어 본문 " * 200,
        }
        assert store.complete(task, doc) is True
        page = store.results(job.id)
        assert page.documents[0]["title"] == "한글 제목 😀 👨‍👩‍👧‍👦 \ufffd"
        assert page.documents[0]["key_\ufffd"] == "값"

        # Confirm zlib compression actually reduced stored BLOB size.
        conn = sqlite3.connect(str(db_path))
        try:
            blob_len, raw_bytes = conn.execute(
                "SELECT length(payload), raw_bytes FROM results WHERE job_id = ?", (job.id,)
            ).fetchone()
            assert blob_len < raw_bytes
        finally:
            conn.close()


def test_max_result_bytes_boundary_and_paging_while_appending(tmp_path: Path):
    db_path = tmp_path / "paging.db"
    with SQLiteJobStore(db_path) as store:
        job = store.create("crawl", {"urls": ["https://a.example/"]}, ttl_seconds=600, max_pages=20)
        # Exact MAX_RESULT_BYTES boundary.
        overhead = len(b'{"b":""}')
        exact_doc = {"b": "x" * (MAX_RESULT_BYTES - overhead)}
        over_doc = {"b": "x" * (MAX_RESULT_BYTES - overhead + 1)}
        store.add(job.id, [(f"https://a.example/{i}", f"k{i}", 0) for i in range(6)])
        tasks = store.lease(job.id, owner="w", limit=6, seconds=60)
        with pytest.raises(ValueError, match="exceeds maximum size"):
            store.complete(tasks[0], over_doc)
        assert store.complete(tasks[0], exact_doc) is True

        # Complete in reverse order to verify paging follows completion order.
        assert store.complete(tasks[2], {"id": "doc-2", "pad": "a" * 300}) is True
        assert store.complete(tasks[1], {"id": "doc-1", "pad": "b" * 300}) is True

        # max_bytes=1 still yields at least one document so client makes progress.
        p1 = store.results(job.id, after=0, limit=5, max_bytes=1)
        assert len(p1.documents) == 1
        assert len(p1.documents[0]["b"]) == MAX_RESULT_BYTES - overhead
        assert p1.next_after is not None

        # Interleave new completions while paging!
        assert store.complete(tasks[4], {"id": "doc-4", "pad": "c" * 300}) is True
        p2 = store.results(job.id, after=p1.next_after, limit=2, max_bytes=500)
        assert [d["id"] for d in p2.documents] == ["doc-2"]
        assert p2.next_after is not None

        assert store.complete(tasks[3], {"id": "doc-3", "pad": "d" * 300}) is True
        assert store.complete(tasks[5], {"id": "doc-5", "pad": "e" * 300}) is True

        seen = ["doc-0"] + [d["id"] for d in p2.documents]
        cursor: int | None = p2.next_after
        while cursor is not None:
            pg = store.results(job.id, after=cursor, limit=2, max_bytes=750)
            assert len(pg.documents) >= 1
            seen.extend(d["id"] for d in pg.documents)
            cursor = pg.next_after
        assert seen == ["doc-0", "doc-2", "doc-1", "doc-4", "doc-3", "doc-5"]


# ---------------------------------------------------------------------------
# 6. Final statuses, pause/resume, cancel semantics
# ---------------------------------------------------------------------------

def test_final_statuses_pause_resume_and_cancel(tmp_path: Path):
    db_path = tmp_path / "status.db"
    with SQLiteJobStore(db_path) as store:
        job = store.create("crawl", {"urls": ["https://a.example/"]}, ttl_seconds=600, max_pages=10)
        store.add(job.id, [(f"https://a.example/{i}", f"k{i}", 0) for i in range(4)])

        assert store.finish(job.id, "paused") is True
        assert store.finish(job.id, "paused") is False
        assert store.lease(job.id, owner="w", limit=4, seconds=60) == []
        assert store.finish(job.id, "scraping") is True

        leased = store.lease(job.id, owner="w", limit=2, seconds=60)
        assert len(leased) == 2
        assert store.complete(leased[0], {"ok": 0}) is True

        assert store.finish(job.id, "cancelled", error="stop") is True
        # Final status never changes again.
        for nxt in ("scraping", "paused", "completed", "failed", "cancelled"):
            assert store.finish(job.id, nxt) is False  # type: ignore[arg-type]

        rec = store.get(job.id)
        assert rec is not None
        assert rec.status == "cancelled"
        assert rec.counts == JobCounts(total=4, queued=0, leased=0, completed=1, failed=0, skipped=3)
        assert rec.notes == {"cancelled": 3}

        # Leased completion/retry/fail/skip/renew/add/lease all refused after cancel.
        err = TaskError(url=leased[1].url, code="net", message="x", at=1.0, attempts=1)
        assert store.complete(leased[1], {"ok": 1}, discovered=[("https://a.example/new", "kn", 1)]) is False
        assert store.renew(leased[1], 60) is False
        assert store.retry(leased[1], err, delay_seconds=0) is False
        assert store.fail(leased[1], err) is False
        assert store.skip(leased[1], "reason") is False
        assert store.add(job.id, [("https://a.example/late", "kl", 0)]) == 0
        assert store.lease(job.id, owner="w2", limit=5, seconds=60) == []
        store.note(job.id, "after_cancel", 1)
        assert store.get(job.id).notes == {"cancelled": 3}  # type: ignore[union-attr]
        assert len(store.results(job.id).documents) == 1
        _assert_db_invariants(db_path, job.id)

        # Clean completed job with no remainder does not pollute notes.
        job2 = store.create("crawl", {"urls": ["https://b.example/"]}, ttl_seconds=600, max_pages=5)
        store.add(job2.id, [("https://b.example/", "kb", 0)])
        t = store.lease(job2.id, owner="w", limit=1, seconds=60)[0]
        assert store.complete(t, {"ok": True}) is True
        assert store.finish(job2.id, "completed") is True
        assert store.get(job2.id).notes == {}  # type: ignore[union-attr]


# ---------------------------------------------------------------------------
# 7. purge_expired batching, live-lease guard and incremental vacuum
# ---------------------------------------------------------------------------

def test_purge_expired_respects_live_leases_and_reclaims_space(tmp_path: Path):
    db_path = tmp_path / "purge.db"
    clock = FakeClock(0.0)
    rng = random.Random(42)
    with SQLiteJobStore(db_path, clock=clock, purge_batch_size=3) as store:
        # Active job expired at t=10, but holds a live lease until t=100.
        live_job = store.create("crawl", {"urls": ["https://live.example/"]}, ttl_seconds=10, max_pages=5)
        store.add(live_job.id, [("https://live.example/1", "l1", 0)])
        store.lease(live_job.id, owner="w", limit=1, seconds=100)

        # Bulky completed job expired at t=10 (incompressible text so DB grows noticeably).
        old_job = store.create("crawl", {"urls": ["https://old.example/"]}, ttl_seconds=10, max_pages=50)
        urls = [(f"https://old.example/{i}", f"o{i}", 0) for i in range(15)]
        store.add(old_job.id, urls)
        tasks = store.lease(old_job.id, owner="w", limit=15, seconds=60)
        for t in tasks:
            blob = rng.randbytes(40_000).hex()
            assert store.complete(t, {"blob": blob}) is True
        assert store.finish(old_job.id, "completed") is True

        # Simulated interrupted purge job (purging=1) must be hidden and resumed.
        zombie = store.create("crawl", {"urls": ["https://z.example/"]}, ttl_seconds=9999, max_pages=5)
        store.add(zombie.id, [("https://z.example/1", "z1", 0)])
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute("UPDATE jobs SET purging = 1 WHERE id = ?", (zombie.id,))
            conn.commit()
        finally:
            conn.close()
        assert store.get(zombie.id) is None
        assert zombie.id not in [j.id for j in store.list()]
        assert store.add(zombie.id, [("https://z.example/2", "z2", 0)]) == 0

        # Checkpoint so size reflects main DB file before purge.
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            conn.close()
        size_before = db_path.stat().st_size

        # Purge at t=50: old_job and zombie purged; live_job MUST survive.
        purged = store.purge_expired(50.0)
        assert purged == 2
        assert store.get(old_job.id) is None
        assert store.get(zombie.id) is None
        assert store.get(live_job.id) is not None

        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            freelist_after = conn.execute("PRAGMA freelist_count").fetchone()[0]
        finally:
            conn.close()
        size_after = db_path.stat().st_size
        assert freelist_after == 0
        assert size_after < size_before, f"expected DB shrink: {size_before} -> {size_after}"

        # Once the live lease expires at t=100, purge deletes live_job too.
        assert store.purge_expired(120.0) == 1
        assert store.get(live_job.id) is None
        _assert_db_invariants(db_path)


# ---------------------------------------------------------------------------
# 8. Clock going backwards
# ---------------------------------------------------------------------------

def test_clock_going_backwards_preserves_safety(tmp_path: Path):
    db_path = tmp_path / "clock.db"
    clock = FakeClock(1_000.0)
    with SQLiteJobStore(db_path, clock=clock) as store:
        job = store.create("crawl", {"urls": ["https://a.example/"]}, ttl_seconds=100, max_pages=10)
        store.add(job.id, [("https://a.example/1", "k1", 0), ("https://a.example/2", "k2", 0)])
        t1 = store.lease(job.id, owner="w1", limit=1, seconds=60)[0]
        # t1.lease_until == 1060

        # Jump backwards by 500 seconds.
        clock.value = 500.0
        assert store.lease(job.id, owner="w2", limit=1, seconds=60)[0].key == "k2"
        # Neither k1 nor k2 expires early.
        assert store.lease(job.id, owner="w3", limit=5, seconds=60) == []
        assert store.purge_expired(500.0) == 0
        assert store.renew(t1, 60) is True  # lease_until becomes 560 (> 500)
        # updated_at stays monotonic (>= created_at=1000).
        assert store.get(job.id).updated_at >= 1_000.0  # type: ignore[union-attr]

        # Complete t1 while clock is still behind created_at.
        assert store.complete(t1, {"k": "k1"}) is True
        assert store.get(job.id).updated_at >= 1_000.0  # type: ignore[union-attr]

        # Move forward past k2's original expiry (560): k2 reclaims with attempts=2.
        clock.value = 561.0
        reclaimed = store.lease(job.id, owner="w4", limit=1, seconds=60)
        assert len(reclaimed) == 1
        assert reclaimed[0].key == "k2"
        assert reclaimed[0].attempts == 2
        _assert_db_invariants(db_path, job.id)


# ---------------------------------------------------------------------------
# 9. SQLITE_BUSY, SQLITE_FULL and SQLITE_READONLY simulation
# ---------------------------------------------------------------------------

def test_survives_transient_busy_and_times_out_when_stuck(tmp_path: Path):
    db_path = tmp_path / "busy.db"
    with SQLiteJobStore(db_path, busy_timeout_ms=2_000) as store:
        job = store.create("crawl", {"urls": ["https://a.example/"]}, ttl_seconds=600, max_pages=10)

        locked = threading.Event()
        holder_err: list[BaseException] = []

        def hold_lock() -> None:
            conn = sqlite3.connect(str(db_path), isolation_level=None)
            try:
                conn.execute("BEGIN IMMEDIATE")
                locked.set()
                time.sleep(0.25)
                conn.execute("ROLLBACK")
            except BaseException as exc:
                holder_err.append(exc)
                locked.set()
            finally:
                conn.close()

        th = threading.Thread(target=hold_lock)
        th.start()
        assert locked.wait(timeout=2.0)
        added = store.add(job.id, [("https://a.example/1", "k1", 0)])
        th.join(timeout=5.0)
        assert not holder_err
        assert added == 1

    # Persistent lock past short timeout raises JobStoreBusyError cleanly.
    with SQLiteJobStore(db_path, busy_timeout_ms=100) as short_store:
        locker2 = sqlite3.connect(str(db_path), isolation_level=None)
        try:
            locker2.execute("BEGIN IMMEDIATE")
            with pytest.raises(JobStoreBusyError):
                short_store.add(job.id, [("https://a.example/2", "k2", 0)])
        finally:
            locker2.execute("ROLLBACK")
            locker2.close()


def test_disk_full_simulation_rolls_back_cleanly(tmp_path: Path):
    db_path = tmp_path / "full.db"
    rng = random.Random(7)
    with SQLiteJobStore(db_path) as store:
        job = store.create("crawl", {"urls": ["https://a.example/"]}, ttl_seconds=600, max_pages=10)
        store.add(job.id, [("https://a.example/1", "k1", 0)])
        task = store.lease(job.id, owner="w", limit=1, seconds=60)[0]

        holder = store._acquire_holder()
        assert holder.conn is not None
        current_pages = holder.conn.execute("PRAGMA page_count").fetchone()[0]
        holder.conn.execute(f"PRAGMA max_page_count = {current_pages + 1}")

        with pytest.raises(JobStoreDiskFullError):
            store.complete(task, {"big": rng.randbytes(60_000).hex()})

        # Lift limit and verify the prior state & lease are completely intact.
        holder.conn.execute("PRAGMA max_page_count = 1073741823")
        assert store.get(job.id).counts.leased == 1  # type: ignore[union-attr]
        assert store.results(job.id).documents == ()
        assert store.complete(task, {"small": "ok"}) is True
        _assert_db_invariants(db_path, job.id)


def test_readonly_behavior(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "ro.db"
    with SQLiteJobStore(db_path) as store:
        job = store.create("crawl", {"urls": ["https://a.example/"]}, ttl_seconds=600, max_pages=5)
        store.add(job.id, [("https://a.example/1", "k1", 0)])

    # Simulate SQLITE_READONLY reliably across OS/privilege configs via mode=ro URI.
    real_connect = sqlite3.connect

    def ro_connect(target: str, *args: Any, **kwargs: Any) -> sqlite3.Connection:
        uri = Path(target).resolve().as_uri() + "?mode=ro"
        return real_connect(uri, *args, uri=True, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", ro_connect)
    with SQLiteJobStore(db_path) as ro_store:
        assert ro_store.get(job.id) is not None
        with pytest.raises(JobStoreReadOnlyError):
            ro_store.add(job.id, [("https://a.example/2", "k2", 0)])

    # Also test OS read-only attribute best-effort (skip assertion only if FS ignores chmod).
    monkeypatch.undo()
    mode_orig = db_path.stat().st_mode
    try:
        os.chmod(db_path, stat.S_IREAD)
        try:
            with SQLiteJobStore(db_path) as os_ro:
                assert os_ro.get(job.id) is not None
                try:
                    os_ro.add(job.id, [("https://a.example/3", "k3", 0)])
                except JobStoreReadOnlyError:
                    pass
        except JobStoreReadOnlyError:
            pass
    finally:
        os.chmod(db_path, mode_orig)


# ---------------------------------------------------------------------------
# 10. Property-style randomized operation test vs in-memory reference model
# ---------------------------------------------------------------------------

def test_randomized_operations_match_reference_model(tmp_path: Path):
    rng = random.Random(20261223)
    clock = FakeClock(1_000.0)
    db_path = tmp_path / "model.db"

    # Reference model per job.
    jobs: dict[str, dict[str, Any]] = {}
    hosts = ["a.example", "b.example", "c.example", "한글.kr"]

    def active_counts(m: dict[str, Any]) -> JobCounts:
        c = {s: 0 for s in ("queued", "leased", "completed", "failed", "skipped")}
        for row in m["queue"].values():
            c[row["state"]] += 1
        return JobCounts(total=len(m["queue"]), **c)

    def reclaim(m: dict[str, Any], now: float) -> None:
        for row in m["queue"].values():
            if row["state"] == "leased" and row["lease_until"] <= now:
                row["state"] = "queued"
                row["ready_at"] = 0.0
                row["lease_token"] = None
                row["lease_until"] = None

    def model_add(m: dict[str, Any], entries: list[tuple[str, str, int]], disc_from: str | None) -> int:
        if m["purging"] or m["status"] not in ("scraping", "paused"):
            return 0
        dedup: dict[str, tuple[str, str, int]] = {}
        for url, key, depth in entries:
            if key not in dedup:
                host = url.split("://", 1)[1].split("/", 1)[0].lower()
                dedup[key] = (url, host, depth)
            elif depth < dedup[key][2]:
                dedup[key] = (dedup[key][0], dedup[key][1], depth)
        added = 0
        for key, (url, host, depth) in dedup.items():
            if key in m["queue"]:
                row = m["queue"][key]
                if row["state"] == "queued" and depth < row["depth"]:
                    row["depth"] = depth
            elif len(m["queue"]) < m["max_pages"]:
                m["next_seq"] += 1
                m["queue"][key] = {
                    "seq": m["next_seq"],
                    "url": url,
                    "key": key,
                    "host": host,
                    "depth": depth,
                    "state": "queued",
                    "attempts": 0,
                    "ready_at": 0.0,
                    "lease_token": None,
                    "lease_until": None,
                    "discovered_from": disc_from,
                }
                added += 1
        return added

    with SQLiteJobStore(db_path, clock=clock, purge_batch_size=2) as store:
        leased_history: list[Task] = []
        for step in range(280):
            # Pick operation weights across the full API surface.
            op = rng.choices(
                ["create", "add", "lease", "renew", "complete", "retry", "fail", "skip",
                 "note", "finish", "results", "clock", "purge"],
                weights=[3, 18, 16, 6, 16, 6, 5, 5, 4, 4, 8, 6, 3],
            )[0]

            if op == "create" or not jobs:
                ttl = rng.choice([20.0, 100.0, 500.0])
                max_p = rng.randint(1, 20)
                rec = store.create("crawl", {"step": step}, ttl_seconds=ttl, max_pages=max_p)
                jobs[rec.id] = {
                    "status": "scraping",
                    "max_pages": max_p,
                    "expires_at": clock.value + ttl,
                    "purging": False,
                    "next_seq": 0,
                    "queue": {},
                    "results": [],
                    "errors": [],
                    "notes": {},
                    "state": None,
                }
                continue

            jid = rng.choice(list(jobs.keys()))
            m = jobs[jid]

            if op == "clock":
                delta = rng.choice([-15.0, -5.0, 5.0, 12.0, 30.0])
                clock.advance(delta)
            elif op == "add":
                batch = [
                    (f"https://{rng.choice(hosts)}/{rng.randint(0, 25)}", f"k{rng.randint(0, 25)}", rng.randint(0, 4))
                    for _ in range(rng.randint(1, 5))
                ]
                actual = store.add(jid, batch)
                expected = model_add(m, batch, None)
                assert actual == expected
            elif op == "lease":
                excl = rng.sample(hosts, rng.randint(0, 2))
                limit = rng.randint(1, 4)
                secs = rng.choice([10.0, 25.0])
                tasks = store.lease(jid, owner="w", limit=limit, seconds=secs, exclude_hosts=excl)
                if m["purging"] or m["status"] != "scraping":
                    assert tasks == []
                else:
                    reclaim(m, clock.value)
                    excl_set = {h.lower() for h in excl}
                    ready = [
                        r for r in m["queue"].values()
                        if r["state"] == "queued" and r["ready_at"] <= clock.value and r["host"] not in excl_set
                    ]
                    ready.sort(key=lambda r: (r["depth"], r["seq"]))
                    picked = ready[:limit]
                    assert [(t.seq, t.key, t.depth, t.host) for t in tasks] == [
                        (r["seq"], r["key"], r["depth"], r["host"]) for r in picked
                    ]
                    for t, r in zip(tasks, picked):
                        r["state"] = "leased"
                        r["attempts"] += 1
                        r["lease_token"] = t.lease_token
                        r["lease_until"] = clock.value + secs
                        assert t.attempts == r["attempts"]
                        leased_history.append(t)
            elif op in ("renew", "complete", "retry", "fail", "skip") and leased_history:
                task = rng.choice(leased_history)
                tm = jobs[task.job_id]
                row = tm["queue"].get(task.key)
                valid = (
                    not tm["purging"]
                    and tm["status"] in ("scraping", "paused")
                    and row is not None
                    and row["state"] == "leased"
                    and row["lease_token"] == task.lease_token
                    and row["lease_until"] > clock.value
                )
                if op == "renew":
                    secs = rng.choice([15.0, 40.0])
                    assert store.renew(task, secs) is valid
                    if valid:
                        row["lease_until"] = clock.value + secs
                elif op == "complete":
                    doc = {"step": step, "key": task.key, "txt": "한글" * rng.randint(1, 5)}
                    disc = [
                        (f"https://{rng.choice(hosts)}/{rng.randint(0, 25)}", f"k{rng.randint(0, 25)}", rng.randint(0, 4))
                        for _ in range(rng.randint(0, 3))
                    ]
                    new_state = f"s-{step}".encode() if rng.random() < 0.5 else None
                    assert store.complete(task, doc, disc, state=new_state) is valid
                    if valid:
                        row["state"] = "completed"
                        row["lease_token"] = None
                        row["lease_until"] = None
                        tm["results"].append(doc)
                        model_add(tm, disc, task.url)
                        if new_state is not None:
                            tm["state"] = new_state
                elif op == "retry":
                    delay = rng.choice([0.0, 10.0, 20.0])
                    err = TaskError(url=task.url, code="retry", message="tmp", at=clock.value, attempts=task.attempts)
                    assert store.retry(task, err, delay_seconds=delay) is valid
                    if valid:
                        row["state"] = "queued"
                        row["ready_at"] = clock.value + delay
                        row["lease_token"] = None
                        row["lease_until"] = None
                        tm["errors"].append(err)
                elif op == "fail":
                    err = TaskError(url=task.url, code="fail", message="perm", at=clock.value, status_code=404, attempts=task.attempts)
                    assert store.fail(task, err) is valid
                    if valid:
                        row["state"] = "failed"
                        row["lease_token"] = None
                        row["lease_until"] = None
                        tm["errors"].append(err)
                elif op == "skip":
                    reason = rng.choice(["dup", "robots"])
                    assert store.skip(task, reason) is valid
                    if valid:
                        row["state"] = "skipped"
                        row["lease_token"] = None
                        row["lease_until"] = None
                        tm["notes"][reason] = tm["notes"].get(reason, 0) + 1
            elif op == "note":
                cnt = rng.randint(1, 3)
                store.note(jid, "misc", cnt)
                if not m["purging"] and m["status"] in ("scraping", "paused"):
                    m["notes"]["misc"] = m["notes"].get("misc", 0) + cnt
            elif op == "finish":
                nxt = rng.choice(["paused", "scraping", "cancelled", "completed", "failed"])
                actual = store.finish(jid, nxt)
                if m["purging"] or m["status"] not in ("scraping", "paused") or m["status"] == nxt:
                    assert actual is False
                else:
                    assert actual is True
                    m["status"] = nxt
                    if nxt in ("completed", "failed", "cancelled"):
                        rem = 0
                        for row in m["queue"].values():
                            if row["state"] in ("queued", "leased"):
                                row["state"] = "skipped"
                                row["lease_token"] = None
                                row["lease_until"] = None
                                rem += 1
                        if rem:
                            key = "cancelled" if nxt == "cancelled" else f"job_{nxt}"
                            m["notes"][key] = m["notes"].get(key, 0) + rem
            elif op == "results":
                limit = rng.randint(1, 4)
                max_b = rng.choice([1, 80, 500])
                got: list[dict[str, Any]] = []
                after: int | None = 0
                while after is not None:
                    pg: ResultPage = store.results(jid, after=after, limit=limit, max_bytes=max_b)
                    got.extend(dict(d) for d in pg.documents)
                    after = pg.next_after
                assert got == ([] if m["purging"] else m["results"])
            elif op == "purge":
                purged = store.purge_expired(clock.value)
                exp_purged = 0
                for pk, pm in list(jobs.items()):
                    if pm["purging"]:
                        continue
                    has_live = any(
                        r["state"] == "leased" and r["lease_until"] > clock.value
                        for r in pm["queue"].values()
                    )
                    if pm["expires_at"] <= clock.value and (
                        pm["status"] not in ("scraping", "paused") or not has_live
                    ):
                        pm["purging"] = True
                        exp_purged += 1
                assert purged == exp_purged

            # Check live store matches model after each op.
            rec = store.get(jid)
            if m["purging"]:
                assert rec is None
            else:
                assert rec is not None
                assert rec.status == m["status"]
                assert rec.counts == active_counts(m)
                assert dict(rec.notes) == m["notes"]
                assert store.state(jid) == m["state"]
                assert store.errors(jid) == m["errors"]

        _assert_db_invariants(db_path)


# ---------------------------------------------------------------------------
# 11. Multi-process leasing with real subprocess workers
# ---------------------------------------------------------------------------

def test_multiprocess_atomic_leasing_and_completion(tmp_path: Path):
    db_path = tmp_path / "mp.db"
    total_urls = 120
    with SQLiteJobStore(db_path) as store:
        job = store.create("crawl", {"urls": ["https://mp.example/"]}, ttl_seconds=600, max_pages=total_urls)
        store.add(job.id, [(f"https://h{i % 10}.example/{i}", f"k{i}", i % 3) for i in range(60)])

    worker_code = r"""
import json, sys, time
from local_crawler.job_store import SQLiteJobStore

db_path, job_id, owner = sys.argv[1], sys.argv[2], sys.argv[3]
leased_keys = []
completed_keys = []
with SQLiteJobStore(db_path) as store:
    while True:
        tasks = store.lease(job_id, owner=owner, limit=4, seconds=60)
        if not tasks:
            break
        for t in tasks:
            leased_keys.append(t.key)
            idx = int(t.key[1:])
            disc = []
            if idx < 60:
                disc.append((f"https://h{(idx + 60) % 10}.example/{idx + 60}", f"k{idx + 60}", 3))
            ok = store.complete(t, {"key": t.key, "owner": owner}, discovered=disc)
            assert ok, f"lost lease for {t.key}"
            completed_keys.append(t.key)
        time.sleep(0.002)
print(json.dumps({"leased": leased_keys, "completed": completed_keys}))
"""
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", worker_code, str(db_path), job.id, f"proc-{i}"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=_worker_env(),
        )
        for i in range(4)
    ]
    all_completed: list[str] = []
    for p in procs:
        out, err = p.communicate(timeout=30)
        assert p.returncode == 0, f"worker failed: {err}"
        payload = json.loads(out)
        assert payload["leased"] == payload["completed"]
        all_completed.extend(payload["completed"])

    assert len(all_completed) == total_urls
    assert len(set(all_completed)) == total_urls
    with SQLiteJobStore(db_path) as store:
        rec = store.get(job.id)
        assert rec is not None
        assert rec.counts == JobCounts(total=total_urls, queued=0, leased=0, completed=total_urls)
        all_docs = []
        after: int | None = 0
        while after is not None:
            pg = store.results(job.id, after=after, limit=50)
            all_docs.extend(pg.documents)
            after = pg.next_after
        assert sorted(d["key"] for d in all_docs) == sorted(f"k{i}" for i in range(total_urls))
    _assert_db_invariants(db_path, job.id)


# ---------------------------------------------------------------------------
# 12. 24 random kill -9 (TerminateProcess) crash-consistency points
# ---------------------------------------------------------------------------

def test_kill_9_crash_consistency_24_points(tmp_path: Path):
    crash_script = tmp_path / "crash_writer.py"
    crash_script.write_text(
        r"""
import sys
from local_crawler.crawl_contract import TaskError
from local_crawler.job_store import SQLiteJobStore

db_path, job_id = sys.argv[1], sys.argv[2]
with SQLiteJobStore(db_path) as store:
    print("READY", flush=True)
    step = 0
    while step < 500:
        tasks = store.lease(job_id, owner="crasher", limit=2, seconds=2.0)
        if not tasks:
            break
        for t in tasks:
            step += 1
            if step % 9 == 0:
                store.fail(t, TaskError(url=t.url, code="e", message="m", at=float(step), attempts=t.attempts))
            elif step % 7 == 0:
                store.skip(t, "dup")
            elif step % 5 == 0:
                store.retry(t, TaskError(url=t.url, code="r", message="r", at=float(step), attempts=t.attempts), delay_seconds=0.0)
            else:
                disc = [(f"https://c.example/d/{step}", f"kd-{step}", 1)]
                store.complete(
                    t,
                    {"step": step, "key": t.key, "body": "크래시 내성 테스트 " * 20},
                    discovered=disc,
                    state=f"SNAP:{step}".encode("utf-8"),
                )
""",
        encoding="utf-8",
    )

    rng = random.Random(999)
    total_kills = 24
    db_path = tmp_path / "crash.db"
    with SQLiteJobStore(db_path) as store:
        job = store.create("crawl", {"urls": ["https://c.example/"]}, ttl_seconds=3600, max_pages=5_000)
        store.add(job.id, [(f"https://c.example/init/{i}", f"ki-{i}", 0) for i in range(400)])

    for i in range(total_kills):
        proc = subprocess.Popen(
            [sys.executable, str(crash_script), str(db_path), job.id],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=_worker_env(),
        )
        assert proc.stdout is not None
        ready = proc.stdout.readline().strip()
        assert ready == "READY"
        # Jitter kill timing across active commit cycles.
        time.sleep(rng.uniform(0.005, 0.04))
        proc.kill()
        proc.wait(timeout=5)

        _assert_db_invariants(db_path, job.id)
        with SQLiteJobStore(db_path) as store:
            rec = store.get(job.id)
            assert rec is not None
            snap = store.state(job.id)
            if snap is not None:
                assert snap.startswith(b"SNAP:")
                int(snap.decode("utf-8").split(":", 1)[1])
            # Verify every committed result decompresses and is strict valid JSON.
            after: int | None = 0
            count = 0
            while after is not None:
                pg = store.results(job.id, after=after, limit=100)
                for doc in pg.documents:
                    assert "key" in doc and "body" in doc
                    count += 1
                after = pg.next_after
            assert count == rec.counts.completed

    with SQLiteJobStore(db_path) as store:
        progressed = store.get(job.id)
        assert progressed is not None
        assert progressed.counts.completed > 0

    # Advance clock past all 2s leases and verify recovery & completion work cleanly.
    future = time.time() + 10.0
    with SQLiteJobStore(db_path, clock=lambda: future) as store:
        rec = store.get(job.id)
        assert rec is not None
        if rec.counts.leased > 0:
            reclaimed = store.lease(job.id, owner="recovery", limit=10, seconds=60)
            assert len(reclaimed) >= 1
            for t in reclaimed:
                assert store.complete(t, {"key": t.key, "body": "recovered"}) is True
        assert store.finish(job.id, "completed") is True
    _assert_db_invariants(db_path, job.id)


# ---------------------------------------------------------------------------
# 13. 100,000-row performance, EXPLAIN QUERY PLAN and exclude_hosts scale
# ---------------------------------------------------------------------------

def test_100k_rows_exclude_hosts_and_explain_query_plan(tmp_path: Path):
    db_path = tmp_path / "scale100k.db"
    n_rows = 100_000
    n_hosts = 5_000
    with SQLiteJobStore(db_path, purge_batch_size=2_000) as store:
        job = store.create("batch", {"urls": ["https://s.example/"]}, ttl_seconds=60, max_pages=MAX_JOB_PAGES)
        entries = [(f"https://h{i % n_hosts}.example/{i}", f"k{i}", i // 20_000) for i in range(n_rows)]

        t0 = time.perf_counter()
        added = store.add(job.id, entries)
        add_seconds = time.perf_counter() - t0
        assert added == n_rows
        assert add_seconds < 15.0, f"100k add took {add_seconds:.2f}s"

        # Verify EXPLAIN QUERY PLAN on exact lease statements.
        excl_hosts = [f"h{i}.example" for i in range(4_000)]
        excl_json = json.dumps(excl_hosts, separators=(",", ":"))
        conn = sqlite3.connect(str(db_path))
        try:
            plan_plain = [
                r[3] for r in conn.execute("EXPLAIN QUERY PLAN " + _LEASE_SELECT_SQL, (job.id, 1.0, 20, job.id)).fetchall()
            ]
            plan_excl = [
                r[3] for r in conn.execute(
                    "EXPLAIN QUERY PLAN " + _LEASE_SELECT_EXCLUDE_SQL, (job.id, 1.0, excl_json, 20, job.id)
                ).fetchall()
            ]
        finally:
            conn.close()

        assert any("COVERING INDEX idx_queue_ready" in line for line in plan_plain), plan_plain
        assert not any("SCAN queue" in line for line in plan_plain), plan_plain
        assert any("COVERING INDEX idx_queue_ready" in line for line in plan_excl), plan_excl
        assert not any("SCAN queue" in line for line in plan_excl), plan_excl
        # The excluded hosts are read once into a list, not once for every row. (Some SQLite versions add a Bloom filter.)
        assert any("LIST SUBQUERY" in line for line in plan_excl), plan_excl
        assert not any("CORRELATED" in line for line in plan_excl), plan_excl

        # O(1) counts read.
        t0 = time.perf_counter()
        rec = store.get(job.id)
        get_ms = (time.perf_counter() - t0) * 1000
        assert rec is not None and rec.counts.total == n_rows
        assert get_ms < 50.0, f"get() took {get_ms:.2f}ms"

        # Lease with 4,000 excluded hosts.
        t0 = time.perf_counter()
        tasks = store.lease(job.id, owner="scale-w", limit=20, seconds=60, exclude_hosts=excl_hosts)
        lease_ms = (time.perf_counter() - t0) * 1000
        assert len(tasks) == 20
        excl_set = set(excl_hosts)
        assert all(t.host not in excl_set for t in tasks)
        assert lease_ms < 500.0, f"lease with 4000 excluded hosts took {lease_ms:.2f}ms"

        # Batch purge cleans all 100,000 rows after finish.
        assert store.finish(job.id, "cancelled") is True
        t0 = time.perf_counter()
        assert store.purge_expired(time.time() + 1_000.0) == 1
        purge_s = time.perf_counter() - t0
        assert purge_s < 15.0, f"100k purge took {purge_s:.2f}s"
        assert store.get(job.id) is None
