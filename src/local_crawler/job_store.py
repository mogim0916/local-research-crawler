"""Durable, multi-thread and multi-process safe SQLite job store for site crawling.

Keeps crawl jobs, their URL queue, results, errors, notes and engine state in a
dedicated SQLite database (never the archive database). Uses WAL mode with
``synchronous=FULL`` so acknowledged commits survive abrupt process termination.
"""

from __future__ import annotations

import json
import logging
import math
import os
import random
import re
import secrets
import sqlite3
import threading
import time
import uuid
import weakref
import zlib
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .crawl_contract import (
    ACTIVE,
    MAX_DISCOVERY_DEPTH,
    MAX_JOB_PAGES,
    MAX_RESULT_BYTES,
    JobCounts,
    JobKind,
    JobRecord,
    JobStatus,
    ResultPage,
    Task,
    TaskError,
)

__all__ = [
    "SCHEMA_VERSION",
    "MAX_ENGINE_STATE_BYTES",
    "MAX_ERRORS_PER_JOB",
    "MAX_REQUEST_BYTES",
    "JobStoreBusyError",
    "JobStoreClosedError",
    "JobStoreCorruptError",
    "JobStoreDiskFullError",
    "JobStoreError",
    "JobStoreReadOnlyError",
    "JobStoreSchemaError",
    "SQLiteJobStore",
]

_LOG = logging.getLogger(__name__)

SCHEMA_VERSION = 2
MAX_REQUEST_BYTES = 64 * 1024 * 1024
MAX_ENGINE_STATE_BYTES = 32 * 1024 * 1024
MAX_ERRORS_PER_JOB = 100_000
MAX_LIST_LIMIT = 10_000
MAX_LEASE_LIMIT = 10_000
MAX_RESULT_LIMIT = 10_000

_VALID_KINDS: frozenset[str] = frozenset(("crawl", "batch", "extract"))
_VALID_STATUSES: frozenset[str] = frozenset(("scraping", "paused", "completed", "failed", "cancelled"))
_ACTIVE_STATUSES: frozenset[str] = frozenset(ACTIVE)
_FINAL_STATUSES: frozenset[str] = _VALID_STATUSES - _ACTIVE_STATUSES

_ARCHIVE_TABLES: frozenset[str] = frozenset(("archive_pages", "archive_fts"))
_V1_REQUIRED_TABLES: frozenset[str] = frozenset(("jobs", "queue", "results", "errors"))
_V2_REQUIRED_TABLES: frozenset[str] = _V1_REQUIRED_TABLES | {"job_notes"}

_SURROGATE_RE = re.compile(r"[\ud800-\udfff]")

# SQLite primary error codes (masked with 0xFF to cover extended codes).
_SQLITE_BUSY = 5
_SQLITE_LOCKED = 6
_SQLITE_READONLY = 8
_SQLITE_CORRUPT = 11
_SQLITE_FULL = 13
_SQLITE_NOTADB = 26

_ZLIB_LEVEL = 6
_VACUUM_CHUNK_PAGES = 512
_VACUUM_MAX_PAGES_PER_PURGE = 16_384
_ADD_LOOKUP_CHUNK = 500
_MIGRATE_HOST_CHUNK = 1_000

# Shared SQL so EXPLAIN QUERY PLAN checks in tests inspect the exact statement.
# The subquery reads only the covering index while filtering ready_at/host, then
# fetches full columns by PK strictly for the matched LIMIT rows.
_LEASE_SELECT_SQL = (
    "SELECT q.seq, q.url, q.key, q.host, q.depth, q.attempts, q.discovered_from "
    "FROM ("
    "  SELECT seq FROM queue "
    "  WHERE job_id = ? AND state = 'queued' AND ready_at <= ? "
    "  ORDER BY depth ASC, seq ASC "
    "  LIMIT ?"
    ") AS picked "
    "JOIN queue AS q ON q.job_id = ? AND q.seq = picked.seq "
    "ORDER BY q.depth ASC, q.seq ASC"
)
_LEASE_SELECT_EXCLUDE_SQL = (
    "SELECT q.seq, q.url, q.key, q.host, q.depth, q.attempts, q.discovered_from "
    "FROM ("
    "  SELECT seq FROM queue "
    "  WHERE job_id = ? AND state = 'queued' AND ready_at <= ? "
    "  AND host NOT IN (SELECT value FROM json_each(?)) "
    "  ORDER BY depth ASC, seq ASC "
    "  LIMIT ?"
    ") AS picked "
    "JOIN queue AS q ON q.job_id = ? AND q.seq = picked.seq "
    "ORDER BY q.depth ASC, q.seq ASC"
)
_RECLAIM_EXPIRED_SQL = (
    "UPDATE queue "
    "SET state = 'queued', ready_at = 0, lease_owner = NULL, lease_token = NULL, lease_until = NULL "
    "WHERE job_id = ? AND state = 'leased' AND lease_until <= ?"
)

_V2_SCHEMA_SQL = """
CREATE TABLE jobs (
    id TEXT PRIMARY KEY NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('crawl', 'batch')),
    status TEXT NOT NULL CHECK (status IN ('scraping', 'paused', 'completed', 'failed', 'cancelled')),
    request_json TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    max_pages INTEGER NOT NULL CHECK (max_pages >= 0),
    total_count INTEGER NOT NULL DEFAULT 0 CHECK (total_count >= 0),
    queued_count INTEGER NOT NULL DEFAULT 0 CHECK (queued_count >= 0),
    leased_count INTEGER NOT NULL DEFAULT 0 CHECK (leased_count >= 0),
    completed_count INTEGER NOT NULL DEFAULT 0 CHECK (completed_count >= 0),
    failed_count INTEGER NOT NULL DEFAULT 0 CHECK (failed_count >= 0),
    skipped_count INTEGER NOT NULL DEFAULT 0 CHECK (skipped_count >= 0),
    next_seq INTEGER NOT NULL DEFAULT 0 CHECK (next_seq >= 0),
    next_result_seq INTEGER NOT NULL DEFAULT 0 CHECK (next_result_seq >= 0),
    next_error_seq INTEGER NOT NULL DEFAULT 0 CHECK (next_error_seq >= 0),
    purging INTEGER NOT NULL DEFAULT 0 CHECK (purging IN (0, 1)),
    error TEXT,
    engine_state BLOB
);
CREATE TABLE queue (
    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    url TEXT NOT NULL,
    key TEXT NOT NULL,
    host TEXT NOT NULL DEFAULT '',
    depth INTEGER NOT NULL CHECK (depth >= 0),
    state TEXT NOT NULL CHECK (state IN ('queued', 'leased', 'completed', 'failed', 'skipped')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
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
    raw_bytes INTEGER NOT NULL CHECK (raw_bytes >= 0),
    PRIMARY KEY (job_id, result_seq),
    UNIQUE (job_id, url_seq)
);
CREATE TABLE errors (
    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    error_seq INTEGER NOT NULL,
    url TEXT NOT NULL,
    code TEXT NOT NULL,
    message TEXT NOT NULL,
    at REAL NOT NULL,
    status_code INTEGER,
    attempts INTEGER NOT NULL CHECK (attempts >= 0),
    PRIMARY KEY (job_id, error_seq)
);
CREATE TABLE job_notes (
    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    reason TEXT NOT NULL,
    count INTEGER NOT NULL CHECK (count >= 0),
    PRIMARY KEY (job_id, reason)
);
"""

_V2_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_jobs_created
    ON jobs(purging, created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_status_created
    ON jobs(purging, status, created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_queue_ready
    ON queue(job_id, state, depth, seq, ready_at, host);
CREATE INDEX IF NOT EXISTS idx_queue_expired
    ON queue(job_id, state, lease_until, depth, seq, host);
CREATE UNIQUE INDEX IF NOT EXISTS idx_results_url_seq
    ON results(job_id, url_seq);
"""


class JobStoreError(RuntimeError):
    """Base error raised by SQLiteJobStore for storage failures."""


class JobStoreSchemaError(JobStoreError):
    """Raised when the database uses an incompatible or newer schema version."""


class JobStoreCorruptError(JobStoreError):
    """Raised when database corruption is detected; the file is never recreated."""


class JobStoreBusyError(JobStoreError):
    """Raised when SQLITE_BUSY persists beyond the configured retry deadline."""


class JobStoreReadOnlyError(JobStoreError):
    """Raised when writing to a read-only database or filesystem."""


class JobStoreDiskFullError(JobStoreError):
    """Raised when SQLite reports the database or disk is full."""


class JobStoreClosedError(JobStoreError):
    """Raised when an operation is attempted after close()."""


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _check_finite_number(value: Any, name: str, *, min_value: float | None = None,
                         strict_min: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number.")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{name} must be a finite number.")
    if min_value is not None:
        if strict_min and result <= min_value:
            raise ValueError(f"{name} must be greater than {min_value}.")
        if not strict_min and result < min_value:
            raise ValueError(f"{name} must be at least {min_value}.")
    return result


def _clean_text(value: str) -> str:
    """Replace lone UTF-16 surrogates so SQLite UTF-8 storage never fails."""
    if _SURROGATE_RE.search(value):
        return _SURROGATE_RE.sub("\ufffd", value)
    return value


def _sanitize_json(value: Any, _seen: set[int] | None = None) -> Any:
    """Recursively replace lone surrogates in JSON strings (keys and values)."""
    if isinstance(value, str):
        return _clean_text(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if _seen is None:
        _seen = set()
    if isinstance(value, Mapping):
        obj_id = id(value)
        if obj_id in _seen:
            raise ValueError("Circular reference in JSON payload.")
        _seen.add(obj_id)
        try:
            return {
                (_clean_text(k) if isinstance(k, str) else k): _sanitize_json(v, _seen)
                for k, v in value.items()
            }
        finally:
            _seen.discard(obj_id)
    if isinstance(value, (list, tuple)):
        obj_id = id(value)
        if obj_id in _seen:
            raise ValueError("Circular reference in JSON payload.")
        _seen.add(obj_id)
        try:
            return [_sanitize_json(item, _seen) for item in value]
        finally:
            _seen.discard(obj_id)
    return value


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"Non-standard JSON constant {token!r} is not allowed.")


def _encode_strict_json(payload: Mapping[str, Any], *, max_bytes: int, label: str) -> bytes:
    if not isinstance(payload, Mapping):
        raise ValueError(f"{label} must be a mapping.")
    try:
        text = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        raw = text.encode("utf-8")
    except UnicodeEncodeError:
        try:
            cleaned = _sanitize_json(payload)
            text = json.dumps(cleaned, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            raw = text.encode("utf-8")
        except (TypeError, ValueError, RecursionError) as exc:
            raise ValueError(f"{label} is not valid strict JSON.") from exc
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError(f"{label} is not valid strict JSON.") from exc
    if len(raw) > max_bytes:
        raise ValueError(f"{label} exceeds maximum size ({len(raw)} > {max_bytes} bytes).")
    return raw


def _decode_strict_json(raw: bytes | str, *, label: str) -> dict[str, Any]:
    try:
        text = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else raw
        parsed = json.loads(text, parse_constant=_reject_json_constant)
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise JobStoreCorruptError(f"Stored {label} JSON is corrupt or invalid.") from exc
    if not isinstance(parsed, dict):
        raise JobStoreCorruptError(f"Stored {label} JSON must be an object.")
    return parsed


def _decompress_result(payload: bytes, expected_bytes: int) -> bytes:
    if not isinstance(payload, (bytes, bytearray, memoryview)):
        raise JobStoreCorruptError("Stored result payload is not binary data.")
    if not _is_int(expected_bytes) or expected_bytes < 0 or expected_bytes > MAX_RESULT_BYTES:
        raise JobStoreCorruptError("Stored result size metadata is invalid.")
    try:
        decompressor = zlib.decompressobj()
        raw = decompressor.decompress(bytes(payload), MAX_RESULT_BYTES + 1)
        if decompressor.unconsumed_tail or len(raw) > MAX_RESULT_BYTES:
            raise JobStoreCorruptError("Stored result exceeds MAX_RESULT_BYTES after decompression.")
        tail = decompressor.flush()
        raw += tail
        if not decompressor.eof or len(raw) != expected_bytes:
            raise JobStoreCorruptError("Stored result failed integrity check.")
        return raw
    except zlib.error as exc:
        raise JobStoreCorruptError("Stored result failed decompression.") from exc


def _extract_host(url: str) -> str:
    """Extract normalized lowercase hostname from a URL; empty string if absent/invalid."""
    try:
        hostname = urlsplit(url).hostname
    except ValueError:
        return ""
    return hostname.lower().rstrip(".") if hostname else ""      # "a.com." is the host "a.com"


def _normalize_exclude_hosts(exclude_hosts: Sequence[str]) -> list[str]:
    if isinstance(exclude_hosts, (str, bytes)):
        raise ValueError("exclude_hosts must be a sequence of host strings, not a single string.")
    seen: set[str] = set()
    for item in exclude_hosts:
        if not isinstance(item, str):
            raise ValueError("Each entry in exclude_hosts must be a string.")
        host = _clean_text(item).strip().lower().rstrip(".")
        if host.startswith("[") and host.endswith("]"):
            host = host[1:-1]
        if host:
            seen.add(host)
    return sorted(seen)


def _validate_url_entries(
    urls: Sequence[tuple[str, str, int]],
) -> list[tuple[str, str, str, int]]:
    """Validate and deduplicate (url, key, depth) preserving first-seen order and lowest depth."""
    by_key: dict[str, tuple[str, str, int]] = {}
    for entry in urls:
        if not isinstance(entry, tuple) and not isinstance(entry, list):
            raise ValueError("Each queued URL entry must be a (url, key, depth) tuple.")
        if len(entry) != 3:
            raise ValueError("Each queued URL entry must have exactly 3 items: (url, key, depth).")
        url, key, depth = entry
        if not isinstance(url, str) or not url.strip():
            raise ValueError("Queued URL must be a non-empty string.")
        if not isinstance(key, str) or not key.strip():
            raise ValueError("Queued key must be a non-empty string.")
        if not _is_int(depth) or depth < 0 or depth > MAX_DISCOVERY_DEPTH:
            raise ValueError(f"depth must be an integer between 0 and {MAX_DISCOVERY_DEPTH}.")
        clean_url = _clean_text(url)
        clean_key = _clean_text(key)
        existing = by_key.get(clean_key)
        if existing is None:
            by_key[clean_key] = (clean_url, _extract_host(clean_url), depth)
        elif depth < existing[2]:
            by_key[clean_key] = (existing[0], existing[1], depth)
    # Python dicts preserve first-seen key insertion order.
    return [(url, key, host, depth) for key, (url, host, depth) in by_key.items()]


def _validate_task_error(error: TaskError) -> tuple[str, str, str, float, int | None, int]:
    if not isinstance(error, TaskError):
        raise ValueError("error must be a TaskError instance.")
    if not isinstance(error.url, str) or not error.url.strip():
        raise ValueError("error.url must be a non-empty string.")
    if not isinstance(error.code, str) or not error.code.strip():
        raise ValueError("error.code must be a non-empty string.")
    if not isinstance(error.message, str):
        raise ValueError("error.message must be a string.")
    at = _check_finite_number(error.at, "error.at")
    if error.status_code is not None and not _is_int(error.status_code):
        raise ValueError("error.status_code must be an integer or None.")
    if not _is_int(error.attempts) or error.attempts < 0:
        raise ValueError("error.attempts must be a non-negative integer.")
    return (
        _clean_text(error.url),
        _clean_text(error.code),
        _clean_text(error.message),
        at,
        error.status_code,
        error.attempts,
    )


def _sqlite_primary_code(exc: sqlite3.Error) -> int | None:
    code = getattr(exc, "sqlite_errorcode", None)
    return (code & 0xFF) if isinstance(code, int) else None


def _is_busy_error(exc: sqlite3.Error) -> bool:
    code = _sqlite_primary_code(exc)
    if code in (_SQLITE_BUSY, _SQLITE_LOCKED):
        return True
    msg = str(exc).lower()
    return "database is locked" in msg or "database table is locked" in msg or "busy" in msg


def _translate_sqlite_error(exc: sqlite3.Error, path: Path) -> JobStoreError:
    code = _sqlite_primary_code(exc)
    msg = str(exc).lower()
    if code in (_SQLITE_CORRUPT, _SQLITE_NOTADB) or any(
        hint in msg for hint in ("not a database", "malformed", "corrupt", "file is encrypted")
    ):
        return JobStoreCorruptError(f"Job store database is corrupt or invalid: {path}")
    if code == _SQLITE_FULL or "database or disk is full" in msg:
        return JobStoreDiskFullError(f"Job store database or disk is full: {path}")
    if code == _SQLITE_READONLY or "readonly" in msg:
        return JobStoreReadOnlyError(f"Job store database is read-only: {path}")
    if code in (_SQLITE_BUSY, _SQLITE_LOCKED):
        return JobStoreBusyError(f"Job store database remained busy: {path}")
    return JobStoreError(f"Job store SQLite failure ({type(exc).__name__}): {exc}")


class _ConnHolder:
    """Thread-owned connection wrapper that closes safely on thread exit or store.close()."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn: sqlite3.Connection | None = conn
        self.lock = threading.Lock()

    def close(self) -> None:
        with self.lock:
            conn = self.conn
            self.conn = None
        if conn is not None:
            try:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            try:
                conn.close()
            except sqlite3.Error:
                pass

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass


class SQLiteJobStore:
    """Durable SQLite implementation of crawl_contract.JobStore."""

    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        clock: Callable[[], float] = time.time,
        busy_timeout_ms: int = 30_000,
        purge_batch_size: int = 500,
    ) -> None:
        if isinstance(path, str) and path == ":memory:":
            raise ValueError("SQLiteJobStore requires a filesystem path, not ':memory:'.")
        if not callable(clock):
            raise ValueError("clock must be callable.")
        if not _is_int(busy_timeout_ms) or busy_timeout_ms < 0:
            raise ValueError("busy_timeout_ms must be a non-negative integer.")
        if not _is_int(purge_batch_size) or purge_batch_size < 1:
            raise ValueError("purge_batch_size must be a positive integer.")

        self.path = Path(path).expanduser().resolve()
        if self.path.exists() and self.path.is_dir():
            raise JobStoreError(f"Job store path is a directory: {self.path}")
        self.path.parent.mkdir(parents=True, exist_ok=True)

        self._clock = clock
        self._busy_timeout_ms = busy_timeout_ms
        self._purge_batch_size = purge_batch_size
        self._closed = False
        self._state_lock = threading.Lock()
        self._local = threading.local()
        self._holders: weakref.WeakSet[_ConnHolder] = weakref.WeakSet()

        # Verify file state, journal mode and schema before exposing the store.
        existed = self.path.exists() and self.path.stat().st_size > 0
        holder = self._open_holder()
        try:
            self._init_schema(holder, existed=existed)
        except Exception:
            holder.close()
            raise
        with self._state_lock:
            self._holders.add(holder)
        self._local.holder = holder

    def __enter__(self) -> SQLiteJobStore:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def close(self) -> None:
        """Close all open SQLite connections tracked by this store instance."""
        with self._state_lock:
            self._closed = True
            holders = list(self._holders)
            self._holders.clear()
        for holder in holders:
            holder.close()
        if hasattr(self._local, "holder"):
            delattr(self._local, "holder")

    def _now(self) -> float:
        return _check_finite_number(self._clock(), "clock()")

    def _open_holder(self) -> _ConnHolder:
        # check_same_thread=False lets store.close() close connections of other
        # threads; per-holder locks prevent concurrent access to one connection.
        try:
            conn = sqlite3.connect(
                str(self.path),
                timeout=self._busy_timeout_ms / 1000.0,
                isolation_level=None,
                check_same_thread=False,
            )
            conn.row_factory = sqlite3.Row
            conn.execute(f"PRAGMA busy_timeout = {self._busy_timeout_ms}")
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA synchronous = FULL")
            conn.execute("PRAGMA trusted_schema = OFF")
        except sqlite3.Error as exc:
            try:
                conn.close()  # type: ignore[possibly-undefined]
            except Exception:
                pass
            raise _translate_sqlite_error(exc, self.path) from exc
        return _ConnHolder(conn)

    def _acquire_holder(self) -> _ConnHolder:
        holder: _ConnHolder | None = getattr(self._local, "holder", None)
        if holder is not None and holder.conn is not None:
            with self._state_lock:
                if self._closed:
                    raise JobStoreClosedError("Job store is closed.")
            return holder
        with self._state_lock:
            if self._closed:
                raise JobStoreClosedError("Job store is closed.")
        new_holder = self._open_holder()
        with self._state_lock:
            if self._closed:
                new_holder.close()
                raise JobStoreClosedError("Job store is closed.")
            self._holders.add(new_holder)
        self._local.holder = new_holder
        return new_holder

    def _init_schema(self, holder: _ConnHolder, *, existed: bool) -> None:
        deadline = time.monotonic() + max(self._busy_timeout_ms / 1000.0, 0.05)
        attempt = 0
        while True:
            try:
                with holder.lock:
                    conn = holder.conn
                    if conn is None:
                        raise JobStoreClosedError("Job store is closed.")
                    self._init_schema_locked(conn, existed=existed)
                    return
            except sqlite3.Error as exc:
                if _is_busy_error(exc) and time.monotonic() < deadline:
                    attempt += 1
                    self._sleep_busy(attempt, deadline)
                    continue
                raise _translate_sqlite_error(exc, self.path) from exc

    def _init_schema_locked(self, conn: sqlite3.Connection, *, existed: bool) -> None:
        tables = self._table_names(conn)
        user_version = int(conn.execute("PRAGMA user_version").fetchone()[0])

        if tables & _ARCHIVE_TABLES and user_version == 0:
            raise JobStoreSchemaError(
                f"Job store must use its own SQLite file, not the archive database: {self.path}"
            )
        if user_version > SCHEMA_VERSION:
            raise JobStoreSchemaError(
                f"Unsupported job store schema version {user_version}; "
                f"this build supports up to version {SCHEMA_VERSION}."
            )
        if user_version < 0:
            raise JobStoreSchemaError(f"Invalid job store schema version {user_version}.")
        if existed and tables:
            self._quick_check(conn)

        if not tables and user_version == 0:
            # auto_vacuum must be configured before any tables exist.
            conn.execute("PRAGMA auto_vacuum = INCREMENTAL")
            self._ensure_wal_mode(conn)
            self._exec_in_immediate(conn, self._create_v2_schema)
            return

        if user_version == 0:
            raise JobStoreSchemaError(
                f"Existing SQLite database is not a recognized job store: {self.path}"
            )
        if user_version == 1:
            missing = _V1_REQUIRED_TABLES - tables
            if missing:
                raise JobStoreCorruptError(
                    f"Job store schema v1 is missing tables {sorted(missing)}: {self.path}"
                )
            self._ensure_wal_mode(conn)
            self._exec_in_immediate(conn, self._migrate_v1_to_v2)
            return

        # user_version == SCHEMA_VERSION
        missing = _V2_REQUIRED_TABLES - tables
        if missing:
            raise JobStoreCorruptError(
                f"Job store schema v{SCHEMA_VERSION} is missing tables {sorted(missing)}: {self.path}"
            )
        self._ensure_wal_mode(conn)

    @staticmethod
    def _table_names(conn: sqlite3.Connection) -> set[str]:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        return {str(row[0]) for row in rows}

    def _quick_check(self, conn: sqlite3.Connection) -> None:
        rows = conn.execute("PRAGMA quick_check(1)").fetchall()
        if len(rows) != 1 or str(rows[0][0]).lower() != "ok":
            raise JobStoreCorruptError(f"Job store failed SQLite integrity check: {self.path}")

    @staticmethod
    def _ensure_wal_mode(conn: sqlite3.Connection) -> None:
        current = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
        if current != "wal":
            result = str(conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]).lower()
            if result != "wal":
                raise JobStoreError(f"Failed to enable WAL mode (got {result!r}).")

    def _exec_in_immediate(self, conn: sqlite3.Connection, fn: Callable[[sqlite3.Connection], Any]) -> Any:
        conn.execute("BEGIN IMMEDIATE")
        try:
            result = fn(conn)
        except Exception:
            self._safe_rollback(conn)
            raise
        conn.execute("COMMIT")
        return result

    @staticmethod
    def _create_v2_schema(conn: sqlite3.Connection) -> None:
        for stmt in (_V2_SCHEMA_SQL + _V2_INDEX_SQL).split(";"):
            sql = stmt.strip()
            if sql:
                conn.execute(sql)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def _migrate_v1_to_v2(self, conn: sqlite3.Connection) -> None:
        # Re-check under the write lock in case another process migrated first.
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if version == SCHEMA_VERSION:
            return
        if version > SCHEMA_VERSION:
            raise JobStoreSchemaError(
                f"Unsupported job store schema version {version}; "
                f"this build supports up to version {SCHEMA_VERSION}."
            )
        if version != 1:
            raise JobStoreSchemaError(f"Cannot migrate job store from schema version {version}.")

        job_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
        if "next_seq" not in job_cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN next_seq INTEGER NOT NULL DEFAULT 0")
        if "next_result_seq" not in job_cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN next_result_seq INTEGER NOT NULL DEFAULT 0")
        if "next_error_seq" not in job_cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN next_error_seq INTEGER NOT NULL DEFAULT 0")
        if "purging" not in job_cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN purging INTEGER NOT NULL DEFAULT 0")

        conn.execute(
            "UPDATE jobs SET "
            "next_seq = COALESCE((SELECT MAX(seq) FROM queue WHERE queue.job_id = jobs.id), 0), "
            "next_result_seq = COALESCE((SELECT MAX(result_seq) FROM results WHERE results.job_id = jobs.id), 0), "
            "next_error_seq = COALESCE((SELECT MAX(error_seq) FROM errors WHERE errors.job_id = jobs.id), 0)"
        )

        queue_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(queue)").fetchall()}
        if "host" not in queue_cols:
            conn.execute("ALTER TABLE queue ADD COLUMN host TEXT NOT NULL DEFAULT ''")
        self._backfill_hosts(conn)

        conn.execute(
            "CREATE TABLE IF NOT EXISTS job_notes ("
            "job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE, "
            "reason TEXT NOT NULL, "
            "count INTEGER NOT NULL CHECK (count >= 0), "
            "PRIMARY KEY (job_id, reason))"
        )
        for stmt in _V2_INDEX_SQL.split(";"):
            sql = stmt.strip()
            if sql:
                conn.execute(sql)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        _LOG.info("Migrated job store schema from v1 to v%d", SCHEMA_VERSION)

    @staticmethod
    def _backfill_hosts(conn: sqlite3.Connection) -> None:
        last: tuple[str, int] | None = None
        while True:
            if last is None:
                rows = conn.execute(
                    "SELECT job_id, seq, url FROM queue "
                    "ORDER BY job_id ASC, seq ASC LIMIT ?",
                    (_MIGRATE_HOST_CHUNK,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT job_id, seq, url FROM queue "
                    "WHERE (job_id > ?) OR (job_id = ? AND seq > ?) "
                    "ORDER BY job_id ASC, seq ASC LIMIT ?",
                    (last[0], last[0], last[1], _MIGRATE_HOST_CHUNK),
                ).fetchall()
            if not rows:
                break
            updates = [(_extract_host(str(r["url"])), r["job_id"], r["seq"]) for r in rows]
            conn.executemany(
                "UPDATE queue SET host = ? WHERE job_id = ? AND seq = ?",
                updates,
            )
            last = (str(rows[-1]["job_id"]), int(rows[-1]["seq"]))

    @staticmethod
    def _safe_rollback(conn: sqlite3.Connection) -> None:
        try:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass

    @staticmethod
    def _sleep_busy(attempt: int, deadline: float) -> None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        delay = min(0.005 * (2 ** min(attempt, 5)), 0.1)
        delay *= 0.5 + random.random() * 0.5
        time.sleep(min(delay, remaining))

    def _run_read(self, fn: Callable[[sqlite3.Connection], Any]) -> Any:
        deadline = time.monotonic() + max(self._busy_timeout_ms / 1000.0, 0.0)
        attempt = 0
        while True:
            holder = self._acquire_holder()
            try:
                with holder.lock:
                    with self._state_lock:
                        if self._closed:
                            raise JobStoreClosedError("Job store is closed.")
                    conn = holder.conn
                    if conn is None:
                        raise JobStoreClosedError("Job store is closed.")
                    conn.execute("BEGIN")
                    try:
                        result = fn(conn)
                    finally:
                        self._safe_rollback(conn)
                    return result
            except sqlite3.Error as exc:
                if _is_busy_error(exc) and time.monotonic() < deadline:
                    attempt += 1
                    self._sleep_busy(attempt, deadline)
                    continue
                raise _translate_sqlite_error(exc, self.path) from exc

    def _run_write(self, fn: Callable[[sqlite3.Connection], Any]) -> Any:
        deadline = time.monotonic() + max(self._busy_timeout_ms / 1000.0, 0.0)
        attempt = 0
        while True:
            holder = self._acquire_holder()
            try:
                with holder.lock:
                    with self._state_lock:
                        if self._closed:
                            raise JobStoreClosedError("Job store is closed.")
                    conn = holder.conn
                    if conn is None:
                        raise JobStoreClosedError("Job store is closed.")
                    conn.execute("BEGIN IMMEDIATE")
                    try:
                        result = fn(conn)
                    except sqlite3.Error:
                        self._safe_rollback(conn)
                        raise
                    except Exception:
                        self._safe_rollback(conn)
                        raise
                    # Retry COMMIT on transient BUSY without rolling back or rerunning fn.
                    while True:
                        try:
                            conn.execute("COMMIT")
                            return result
                        except sqlite3.Error as exc:
                            if _is_busy_error(exc) and time.monotonic() < deadline:
                                attempt += 1
                                self._sleep_busy(attempt, deadline)
                                continue
                            self._safe_rollback(conn)
                            raise
            except sqlite3.Error as exc:
                if _is_busy_error(exc) and time.monotonic() < deadline:
                    attempt += 1
                    self._sleep_busy(attempt, deadline)
                    continue
                raise _translate_sqlite_error(exc, self.path) from exc

    @staticmethod
    def _record_from_row(row: sqlite3.Row, notes: Mapping[str, int]) -> JobRecord:
        request = _decode_strict_json(row["request_json"], label="request")
        counts = JobCounts(
            total=int(row["total_count"]),
            queued=int(row["queued_count"]),
            leased=int(row["leased_count"]),
            completed=int(row["completed_count"]),
            failed=int(row["failed_count"]),
            skipped=int(row["skipped_count"]),
        )
        # The v2 database distinguishes site traversal from a queue of seeds. An extract uses
        # the latter, with its own logical kind in the request and JSON in the engine state slot.
        extract = row["kind"] == "batch" and request.get("kind") == "extract"
        state = row["engine_state"] if extract else None
        return JobRecord(
            id=str(row["id"]),
            kind="extract" if extract else row["kind"],
            extraction=_decode_strict_json(state, label="extraction") if state else {},
            status=row["status"],
            request=request,
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
            expires_at=float(row["expires_at"]),
            counts=counts,
            error=row["error"],
            notes=dict(notes),
        )

    @staticmethod
    def _add_urls_in_tx(
        conn: sqlite3.Connection,
        job_id: str,
        entries: list[tuple[str, str, str, int]],
        *,
        discovered_from: str | None,
        max_pages: int,
        total_count: int,
        next_seq: int,
    ) -> tuple[int, int, bool]:
        """Insert new URLs up to max_pages and lower depth on existing queued keys.

        Returns (added_count, updated_next_seq, depth_changed).
        """
        if not entries:
            return 0, next_seq, False
        existing: dict[str, tuple[str, int]] = {}
        if total_count > 0:
            keys = [key for _, key, _, _ in entries]
            for start in range(0, len(keys), _ADD_LOOKUP_CHUNK):
                chunk = keys[start : start + _ADD_LOOKUP_CHUNK]
                placeholders = ",".join("?" * len(chunk))
                rows = conn.execute(
                    f"SELECT key, state, depth FROM queue WHERE job_id = ? AND key IN ({placeholders})",
                    (job_id, *chunk),
                ).fetchall()
                for row in rows:
                    existing[str(row["key"])] = (str(row["state"]), int(row["depth"]))

        remaining = max(0, max_pages - total_count)
        to_insert: list[tuple[Any, ...]] = []
        to_lower: list[tuple[int, str, str]] = []
        for url, key, host, depth in entries:
            prev = existing.get(key)
            if prev is not None:
                prev_state, prev_depth = prev
                if prev_state == "queued" and depth < prev_depth:
                    to_lower.append((depth, job_id, key))
            elif remaining > 0:
                next_seq += 1
                remaining -= 1
                to_insert.append(
                    (job_id, next_seq, url, key, host, depth, "queued", 0, 0.0, discovered_from)
                )

        if to_lower:
            conn.executemany(
                "UPDATE queue SET depth = ? "
                "WHERE job_id = ? AND key = ? AND state = 'queued' AND depth > ?",
                [(d, jid, k, d) for d, jid, k in to_lower],
            )
        if to_insert:
            conn.executemany(
                "INSERT INTO queue "
                "(job_id, seq, url, key, host, depth, state, attempts, ready_at, discovered_from) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                to_insert,
            )
        return len(to_insert), next_seq, bool(to_lower)

    @staticmethod
    def _add_note_in_tx(conn: sqlite3.Connection, job_id: str, reason: str, count: int) -> None:
        conn.execute(
            "INSERT INTO job_notes (job_id, reason, count) VALUES (?, ?, ?) "
            "ON CONFLICT(job_id, reason) DO UPDATE SET count = count + excluded.count",
            (job_id, reason, count),
        )

    @staticmethod
    def _record_error_in_tx(
        conn: sqlite3.Connection,
        job_id: str,
        next_error_seq: int,
        err: tuple[str, str, str, float, int | None, int],
    ) -> int:
        if next_error_seq >= MAX_ERRORS_PER_JOB:
            SQLiteJobStore._add_note_in_tx(conn, job_id, "errors_dropped", 1)
            return next_error_seq
        error_seq = next_error_seq + 1
        url, code, message, at, status_code, attempts = err
        conn.execute(
            "INSERT INTO errors (job_id, error_seq, url, code, message, at, status_code, attempts) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (job_id, error_seq, url, code, message, at, status_code, attempts),
        )
        return error_seq

    def create(
        self,
        kind: JobKind,
        request: Mapping[str, Any],
        *,
        ttl_seconds: float,
        max_pages: int,
    ) -> JobRecord:
        if (kind not in _VALID_KINDS or not isinstance(request, Mapping)
                or (kind == "extract") != (request.get("kind") == "extract")):
            raise ValueError(f"Unsupported job kind: {kind!r}.")
        ttl = _check_finite_number(ttl_seconds, "ttl_seconds", min_value=0.0)
        if not _is_int(max_pages) or max_pages < 0 or max_pages > MAX_JOB_PAGES:
            raise ValueError(f"max_pages must be an integer between 0 and {MAX_JOB_PAGES}.")
        raw_request = _encode_strict_json(request, max_bytes=MAX_REQUEST_BYTES, label="request")
        request_text = raw_request.decode("utf-8")
        decoded_request = _decode_strict_json(raw_request, label="request")
        job_id = str(uuid.uuid4())

        def _tx(conn: sqlite3.Connection) -> JobRecord:
            now = self._now()
            expires_at = now + ttl
            conn.execute(
                "INSERT INTO jobs "
                "(id, kind, status, request_json, created_at, updated_at, expires_at, max_pages) "
                "VALUES (?, ?, 'scraping', ?, ?, ?, ?, ?)",
                (job_id, "batch" if kind == "extract" else kind, request_text, now, now, expires_at, max_pages),
            )
            return JobRecord(
                id=job_id,
                kind=kind,
                status="scraping",
                request=decoded_request,
                created_at=now,
                updated_at=now,
                expires_at=expires_at,
                counts=JobCounts(),
                error=None,
                notes={},
            )

        return self._run_write(_tx)

    def get(self, job_id: str) -> JobRecord | None:
        if not isinstance(job_id, str) or not job_id:
            return None

        def _tx(conn: sqlite3.Connection) -> JobRecord | None:
            row = conn.execute(
                "SELECT * FROM jobs WHERE id = ? AND purging = 0", (job_id,)
            ).fetchone()
            if row is None:
                return None
            note_rows = conn.execute(
                "SELECT reason, count FROM job_notes WHERE job_id = ?", (job_id,)
            ).fetchall()
            notes = {str(r["reason"]): int(r["count"]) for r in note_rows}
            return self._record_from_row(row, notes)

        return self._run_read(_tx)

    def list(
        self,
        *,
        statuses: Sequence[JobStatus] | None = None,
        limit: int = 100,
    ) -> list[JobRecord]:
        if not _is_int(limit) or limit < 0 or limit > MAX_LIST_LIMIT:
            raise ValueError(f"limit must be an integer between 0 and {MAX_LIST_LIMIT}.")
        status_filter: list[str] | None = None
        if statuses is not None:
            if isinstance(statuses, (str, bytes)):
                raise ValueError("statuses must be a sequence of status strings, not a string.")
            status_filter = []
            for st in statuses:
                if st not in _VALID_STATUSES:
                    raise ValueError(f"Invalid job status: {st!r}.")
                if st not in status_filter:
                    status_filter.append(st)
            if not status_filter:
                return []
        if limit == 0:
            return []

        def _tx(conn: sqlite3.Connection) -> list[JobRecord]:
            if status_filter is None:
                rows = conn.execute(
                    "SELECT * FROM jobs WHERE purging = 0 "
                    "ORDER BY created_at DESC, id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            else:
                placeholders = ",".join("?" * len(status_filter))
                rows = conn.execute(
                    f"SELECT * FROM jobs WHERE purging = 0 AND status IN ({placeholders}) "
                    "ORDER BY created_at DESC, id DESC LIMIT ?",
                    (*status_filter, limit),
                ).fetchall()
            if not rows:
                return []
            job_ids = [str(r["id"]) for r in rows]
            notes_by_job: dict[str, dict[str, int]] = {jid: {} for jid in job_ids}
            for start in range(0, len(job_ids), _ADD_LOOKUP_CHUNK):
                chunk = job_ids[start : start + _ADD_LOOKUP_CHUNK]
                placeholders = ",".join("?" * len(chunk))
                note_rows = conn.execute(
                    f"SELECT job_id, reason, count FROM job_notes WHERE job_id IN ({placeholders})",
                    chunk,
                ).fetchall()
                for nr in note_rows:
                    notes_by_job[str(nr["job_id"])][str(nr["reason"])] = int(nr["count"])
            return [self._record_from_row(r, notes_by_job[str(r["id"])]) for r in rows]

        return self._run_read(_tx)

    def add(
        self,
        job_id: str,
        urls: Sequence[tuple[str, str, int]],
        *,
        discovered_from: str | None = None,
    ) -> int:
        if not isinstance(job_id, str) or not job_id:
            return 0
        if discovered_from is not None and not isinstance(discovered_from, str):
            raise ValueError("discovered_from must be a string or None.")
        clean_from = _clean_text(discovered_from) if discovered_from is not None else None
        entries = _validate_url_entries(urls)
        if not entries:
            # Touch store check so closed stores still raise.
            return self._run_read(lambda _conn: 0)

        def _tx(conn: sqlite3.Connection) -> int:
            now = self._now()
            job = conn.execute(
                "SELECT status, purging, max_pages, total_count, next_seq FROM jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            if job is None or int(job["purging"]) != 0 or job["status"] not in _ACTIVE_STATUSES:
                return 0
            added, new_next_seq, lowered = self._add_urls_in_tx(
                conn,
                job_id,
                entries,
                discovered_from=clean_from,
                max_pages=int(job["max_pages"]),
                total_count=int(job["total_count"]),
                next_seq=int(job["next_seq"]),
            )
            if added or lowered:
                conn.execute(
                    "UPDATE jobs SET "
                    "total_count = total_count + ?, queued_count = queued_count + ?, "
                    "next_seq = ?, updated_at = MAX(updated_at, ?) "
                    "WHERE id = ?",
                    (added, added, new_next_seq, now, job_id),
                )
            return added

        return self._run_write(_tx)

    def lease(
        self,
        job_id: str,
        *,
        owner: str,
        limit: int,
        seconds: float,
        exclude_hosts: Sequence[str] = (),
    ) -> list[Task]:
        if not isinstance(owner, str) or not owner.strip():
            raise ValueError("owner must be a non-empty string.")
        if not _is_int(limit) or limit < 0 or limit > MAX_LEASE_LIMIT:
            raise ValueError(f"limit must be an integer between 0 and {MAX_LEASE_LIMIT}.")
        lease_seconds = _check_finite_number(seconds, "seconds", min_value=0.0, strict_min=True)
        excluded = _normalize_exclude_hosts(exclude_hosts)
        if not isinstance(job_id, str) or not job_id or limit == 0:
            return self._run_read(lambda _conn: [])
        clean_owner = _clean_text(owner)
        excl_json = json.dumps(excluded, ensure_ascii=False, separators=(",", ":")) if excluded else None

        def _tx(conn: sqlite3.Connection) -> list[Task]:
            now = self._now()
            job = conn.execute(
                "SELECT status, purging FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()
            if job is None or int(job["purging"]) != 0 or job["status"] != "scraping":
                return []

            reclaimed = conn.execute(_RECLAIM_EXPIRED_SQL, (job_id, now)).rowcount
            if excl_json is not None:
                rows = conn.execute(
                    _LEASE_SELECT_EXCLUDE_SQL, (job_id, now, excl_json, limit, job_id)
                ).fetchall()
            else:
                rows = conn.execute(_LEASE_SELECT_SQL, (job_id, now, limit, job_id)).fetchall()

            lease_until = now + lease_seconds
            tasks: list[Task] = []
            updates: list[tuple[Any, ...]] = []
            for row in rows:
                seq = int(row["seq"])
                attempts = int(row["attempts"]) + 1
                token = secrets.token_hex(16)
                updates.append((attempts, clean_owner, token, lease_until, job_id, seq))
                tasks.append(
                    Task(
                        job_id=job_id,
                        seq=seq,
                        url=str(row["url"]),
                        key=str(row["key"]),
                        host=str(row["host"]),
                        depth=int(row["depth"]),
                        attempts=attempts,
                        lease_token=token,
                        discovered_from=row["discovered_from"],
                    )
                )

            if updates:
                conn.executemany(
                    "UPDATE queue "
                    "SET state = 'leased', attempts = ?, lease_owner = ?, lease_token = ?, lease_until = ? "
                    "WHERE job_id = ? AND seq = ? AND state = 'queued'",
                    updates,
                )
            if reclaimed or tasks:
                queued_delta = reclaimed - len(tasks)
                leased_delta = len(tasks) - reclaimed
                conn.execute(
                    "UPDATE jobs SET "
                    "queued_count = queued_count + ?, leased_count = leased_count + ?, "
                    "updated_at = MAX(updated_at, ?) "
                    "WHERE id = ?",
                    (queued_delta, leased_delta, now, job_id),
                )
            return tasks

        return self._run_write(_tx)

    def renew(self, task: Task, seconds: float) -> bool:
        if not isinstance(task, Task):
            raise ValueError("task must be a Task instance.")
        lease_seconds = _check_finite_number(seconds, "seconds", min_value=0.0, strict_min=True)

        def _tx(conn: sqlite3.Connection) -> bool:
            now = self._now()
            job = conn.execute(
                "SELECT status, purging FROM jobs WHERE id = ?", (task.job_id,)
            ).fetchone()
            if job is None or int(job["purging"]) != 0 or job["status"] not in _ACTIVE_STATUSES:
                return False
            updated = conn.execute(
                "UPDATE queue SET lease_until = ? "
                "WHERE job_id = ? AND seq = ? AND state = 'leased' "
                "AND lease_token = ? AND lease_until > ?",
                (now + lease_seconds, task.job_id, task.seq, task.lease_token, now),
            ).rowcount
            if updated != 1:
                return False
            conn.execute(
                "UPDATE jobs SET updated_at = MAX(updated_at, ?) WHERE id = ?",
                (now, task.job_id),
            )
            return True

        return self._run_write(_tx)

    def complete(
        self,
        task: Task,
        document: Mapping[str, Any],
        discovered: Sequence[tuple[str, str, int]] = (),
        *,
        state: bytes | None = None,
    ) -> bool:
        if not isinstance(task, Task):
            raise ValueError("task must be a Task instance.")
        raw_doc = _encode_strict_json(document, max_bytes=MAX_RESULT_BYTES, label="document")
        compressed = zlib.compress(raw_doc, level=_ZLIB_LEVEL)
        entries = _validate_url_entries(discovered)
        state_bytes: bytes | None = None
        if state is not None:
            if not isinstance(state, (bytes, bytearray, memoryview)):
                raise ValueError("state must be bytes or None.")
            state_bytes = bytes(state)
            if len(state_bytes) > MAX_ENGINE_STATE_BYTES:
                raise ValueError(
                    f"state exceeds maximum size ({len(state_bytes)} > {MAX_ENGINE_STATE_BYTES} bytes)."
                )

        def _tx(conn: sqlite3.Connection) -> bool:
            now = self._now()
            job = conn.execute(
                "SELECT status, purging, max_pages, total_count, next_seq, next_result_seq "
                "FROM jobs WHERE id = ?",
                (task.job_id,),
            ).fetchone()
            if job is None or int(job["purging"]) != 0 or job["status"] not in _ACTIVE_STATUSES:
                return False
            updated = conn.execute(
                "UPDATE queue SET state = 'completed', "
                "lease_owner = NULL, lease_token = NULL, lease_until = NULL "
                "WHERE job_id = ? AND seq = ? AND state = 'leased' "
                "AND lease_token = ? AND lease_until > ?",
                (task.job_id, task.seq, task.lease_token, now),
            ).rowcount
            if updated != 1:
                return False

            result_seq = int(job["next_result_seq"]) + 1
            conn.execute(
                "INSERT INTO results (job_id, result_seq, url_seq, payload, raw_bytes) "
                "VALUES (?, ?, ?, ?, ?)",
                (task.job_id, result_seq, task.seq, compressed, len(raw_doc)),
            )
            added, new_next_seq, _ = self._add_urls_in_tx(
                conn,
                task.job_id,
                entries,
                discovered_from=_clean_text(task.url),
                max_pages=int(job["max_pages"]),
                total_count=int(job["total_count"]),
                next_seq=int(job["next_seq"]),
            )
            if state_bytes is not None:
                conn.execute(
                    "UPDATE jobs SET "
                    "total_count = total_count + ?, queued_count = queued_count + ?, "
                    "leased_count = leased_count - 1, completed_count = completed_count + 1, "
                    "next_seq = ?, next_result_seq = ?, engine_state = ?, "
                    "updated_at = MAX(updated_at, ?) "
                    "WHERE id = ?",
                    (added, added, new_next_seq, result_seq, state_bytes, now, task.job_id),
                )
            else:
                conn.execute(
                    "UPDATE jobs SET "
                    "total_count = total_count + ?, queued_count = queued_count + ?, "
                    "leased_count = leased_count - 1, completed_count = completed_count + 1, "
                    "next_seq = ?, next_result_seq = ?, "
                    "updated_at = MAX(updated_at, ?) "
                    "WHERE id = ?",
                    (added, added, new_next_seq, result_seq, now, task.job_id),
                )
            return True

        return self._run_write(_tx)

    def retry(self, task: Task, error: TaskError, *, delay_seconds: float) -> bool:
        if not isinstance(task, Task):
            raise ValueError("task must be a Task instance.")
        delay = _check_finite_number(delay_seconds, "delay_seconds", min_value=0.0)
        err = _validate_task_error(error)

        def _tx(conn: sqlite3.Connection) -> bool:
            now = self._now()
            job = conn.execute(
                "SELECT status, purging, next_error_seq FROM jobs WHERE id = ?", (task.job_id,)
            ).fetchone()
            if job is None or int(job["purging"]) != 0 or job["status"] not in _ACTIVE_STATUSES:
                return False
            updated = conn.execute(
                "UPDATE queue SET state = 'queued', ready_at = ?, "
                "lease_owner = NULL, lease_token = NULL, lease_until = NULL "
                "WHERE job_id = ? AND seq = ? AND state = 'leased' "
                "AND lease_token = ? AND lease_until > ?",
                (now + delay, task.job_id, task.seq, task.lease_token, now),
            ).rowcount
            if updated != 1:
                return False
            new_error_seq = self._record_error_in_tx(
                conn, task.job_id, int(job["next_error_seq"]), err
            )
            conn.execute(
                "UPDATE jobs SET "
                "queued_count = queued_count + 1, leased_count = leased_count - 1, "
                "next_error_seq = ?, updated_at = MAX(updated_at, ?) "
                "WHERE id = ?",
                (new_error_seq, now, task.job_id),
            )
            return True

        return self._run_write(_tx)

    def fail(self, task: Task, error: TaskError) -> bool:
        if not isinstance(task, Task):
            raise ValueError("task must be a Task instance.")
        err = _validate_task_error(error)

        def _tx(conn: sqlite3.Connection) -> bool:
            now = self._now()
            job = conn.execute(
                "SELECT status, purging, next_error_seq FROM jobs WHERE id = ?", (task.job_id,)
            ).fetchone()
            if job is None or int(job["purging"]) != 0 or job["status"] not in _ACTIVE_STATUSES:
                return False
            updated = conn.execute(
                "UPDATE queue SET state = 'failed', "
                "lease_owner = NULL, lease_token = NULL, lease_until = NULL "
                "WHERE job_id = ? AND seq = ? AND state = 'leased' "
                "AND lease_token = ? AND lease_until > ?",
                (task.job_id, task.seq, task.lease_token, now),
            ).rowcount
            if updated != 1:
                return False
            new_error_seq = self._record_error_in_tx(
                conn, task.job_id, int(job["next_error_seq"]), err
            )
            conn.execute(
                "UPDATE jobs SET "
                "leased_count = leased_count - 1, failed_count = failed_count + 1, "
                "next_error_seq = ?, updated_at = MAX(updated_at, ?) "
                "WHERE id = ?",
                (new_error_seq, now, task.job_id),
            )
            return True

        return self._run_write(_tx)

    def skip(self, task: Task, reason: str) -> bool:
        if not isinstance(task, Task):
            raise ValueError("task must be a Task instance.")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("reason must be a non-empty string.")
        clean_reason = _clean_text(reason)

        def _tx(conn: sqlite3.Connection) -> bool:
            now = self._now()
            job = conn.execute(
                "SELECT status, purging FROM jobs WHERE id = ?", (task.job_id,)
            ).fetchone()
            if job is None or int(job["purging"]) != 0 or job["status"] not in _ACTIVE_STATUSES:
                return False
            updated = conn.execute(
                "UPDATE queue SET state = 'skipped', "
                "lease_owner = NULL, lease_token = NULL, lease_until = NULL "
                "WHERE job_id = ? AND seq = ? AND state = 'leased' "
                "AND lease_token = ? AND lease_until > ?",
                (task.job_id, task.seq, task.lease_token, now),
            ).rowcount
            if updated != 1:
                return False
            self._add_note_in_tx(conn, task.job_id, clean_reason, 1)
            conn.execute(
                "UPDATE jobs SET "
                "leased_count = leased_count - 1, skipped_count = skipped_count + 1, "
                "updated_at = MAX(updated_at, ?) "
                "WHERE id = ?",
                (now, task.job_id),
            )
            return True

        return self._run_write(_tx)

    def note(self, job_id: str, reason: str, count: int = 1) -> None:
        if not isinstance(job_id, str) or not job_id:
            return
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("reason must be a non-empty string.")
        if not _is_int(count) or count < 0:
            raise ValueError("count must be a non-negative integer.")
        if count == 0:
            self._run_read(lambda _conn: None)
            return
        clean_reason = _clean_text(reason)

        def _tx(conn: sqlite3.Connection) -> None:
            now = self._now()
            job = conn.execute(
                "SELECT status, purging FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()
            if job is None or int(job["purging"]) != 0 or job["status"] not in _ACTIVE_STATUSES:
                return
            self._add_note_in_tx(conn, job_id, clean_reason, count)
            conn.execute(
                "UPDATE jobs SET updated_at = MAX(updated_at, ?) WHERE id = ?",
                (now, job_id),
            )

        self._run_write(_tx)

    def save_extraction(self, job_id: str, state: Mapping) -> bool:
        raw = _encode_strict_json(state, max_bytes=MAX_RESULT_BYTES, label="extraction")
        return self._run_write(lambda conn: conn.execute(
            "UPDATE jobs SET engine_state = ? WHERE id = ? AND status IN ('scraping', 'paused') AND purging = 0",
            (raw, job_id)).rowcount == 1)

    def state(self, job_id: str) -> bytes | None:
        if not isinstance(job_id, str) or not job_id:
            return None

        def _tx(conn: sqlite3.Connection) -> bytes | None:
            row = conn.execute(
                "SELECT engine_state FROM jobs WHERE id = ? AND purging = 0", (job_id,)
            ).fetchone()
            if row is None or row["engine_state"] is None:
                return None
            return bytes(row["engine_state"])

        return self._run_read(_tx)

    def finish(self, job_id: str, status: JobStatus, *, error: str | None = None) -> bool:
        if status not in _VALID_STATUSES:
            raise ValueError(f"Invalid job status: {status!r}.")
        if error is not None and not isinstance(error, str):
            raise ValueError("error must be a string or None.")
        if not isinstance(job_id, str) or not job_id:
            return self._run_read(lambda _conn: False)
        clean_error = _clean_text(error) if error is not None else None

        def _tx(conn: sqlite3.Connection) -> bool:
            now = self._now()
            job = conn.execute(
                "SELECT status, purging FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()
            if job is None or int(job["purging"]) != 0:
                return False
            current = str(job["status"])
            if current in _FINAL_STATUSES or current == status:
                return False

            if status in _ACTIVE_STATUSES:
                conn.execute(
                    "UPDATE jobs SET status = ?, error = ?, updated_at = MAX(updated_at, ?) "
                    "WHERE id = ?",
                    (status, clean_error, now, job_id),
                )
                return True

            # Transition remaining queued and leased URLs to skipped and clear leases.
            remainder = conn.execute(
                "UPDATE queue SET state = 'skipped', "
                "lease_owner = NULL, lease_token = NULL, lease_until = NULL "
                "WHERE job_id = ? AND state IN ('queued', 'leased')",
                (job_id,),
            ).rowcount
            if remainder > 0:
                note_reason = "cancelled" if status == "cancelled" else f"job_{status}"
                self._add_note_in_tx(conn, job_id, note_reason, remainder)
            conn.execute(
                "UPDATE jobs SET status = ?, error = ?, "
                "queued_count = 0, leased_count = 0, skipped_count = skipped_count + ?, "
                "updated_at = MAX(updated_at, ?), "
                # Results are kept for the whole TTL after the end, however long the job took.
                "expires_at = MAX(expires_at, ? + expires_at - created_at) "
                "WHERE id = ?",
                (status, clean_error, remainder, now, now, job_id),
            )
            return True

        return self._run_write(_tx)

    def pause(self, job_id: str) -> bool:
        """The process running this job stops: nothing is leased until resume()."""
        return self._set_running(job_id, "paused")

    def resume(self, job_id: str) -> bool:
        """Make an active job runnable again. Only for a caller that knows no process is running it.

        URLs a dead process had leased are ready at once instead of after their lease, and that
        interrupted attempt is not counted against them.
        """
        return self._set_running(job_id, "scraping")

    def _set_running(self, job_id: str, status: JobStatus) -> bool:
        if not isinstance(job_id, str) or not job_id:
            return False

        def _tx(conn: sqlite3.Connection) -> bool:
            job = conn.execute(
                "SELECT status, purging FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()
            if job is None or int(job["purging"]) != 0 or job["status"] not in _ACTIVE_STATUSES:
                return False
            released = conn.execute(
                "UPDATE queue SET state = 'queued', ready_at = 0, attempts = MAX(attempts - 1, 0), "
                "lease_owner = NULL, lease_token = NULL, lease_until = NULL "
                "WHERE job_id = ? AND state = 'leased'",
                (job_id,),
            ).rowcount
            conn.execute(
                "UPDATE jobs SET status = ?, queued_count = queued_count + ?, "
                "leased_count = leased_count - ?, updated_at = MAX(updated_at, ?) WHERE id = ?",
                (status, released, released, self._now(), job_id),
            )
            return True

        return self._run_write(_tx)

    def results(
        self,
        job_id: str,
        *,
        after: int = 0,
        limit: int = 100,
        max_bytes: int = 10 * 1024 * 1024,
    ) -> ResultPage:
        if not _is_int(after) or after < 0:
            raise ValueError("after must be a non-negative integer.")
        if not _is_int(limit) or limit < 1 or limit > MAX_RESULT_LIMIT:
            raise ValueError(f"limit must be an integer between 1 and {MAX_RESULT_LIMIT}.")
        if not _is_int(max_bytes) or max_bytes < 1:
            raise ValueError("max_bytes must be a positive integer.")
        if not isinstance(job_id, str) or not job_id:
            return self._run_read(lambda _conn: ResultPage(documents=(), next_after=None))

        def _tx(conn: sqlite3.Connection) -> ResultPage:
            job = conn.execute(
                "SELECT 1 FROM jobs WHERE id = ? AND purging = 0", (job_id,)
            ).fetchone()
            if job is None:
                return ResultPage(documents=(), next_after=None)

            # Inspect sizes first so we avoid reading overflow BLOBs past max_bytes.
            meta_rows = conn.execute(
                "SELECT result_seq, raw_bytes FROM results "
                "WHERE job_id = ? AND result_seq > ? "
                "ORDER BY result_seq ASC LIMIT ?",
                (job_id, after, limit + 1),
            ).fetchall()
            if not meta_rows:
                return ResultPage(documents=(), next_after=None)

            chosen_seqs: list[int] = []
            total_bytes = 0
            has_more = False
            for row in meta_rows:
                seq = int(row["result_seq"])
                raw_size = int(row["raw_bytes"])
                if len(chosen_seqs) >= limit:
                    has_more = True
                    break
                if chosen_seqs and total_bytes + raw_size > max_bytes:
                    has_more = True
                    break
                chosen_seqs.append(seq)
                total_bytes += raw_size

            first_seq = chosen_seqs[0]
            last_seq = chosen_seqs[-1]
            data_rows = conn.execute(
                "SELECT result_seq, payload, raw_bytes FROM results "
                "WHERE job_id = ? AND result_seq >= ? AND result_seq <= ? "
                "ORDER BY result_seq ASC",
                (job_id, first_seq, last_seq),
            ).fetchall()
            docs: list[Mapping[str, Any]] = []
            for row in data_rows:
                raw = _decompress_result(row["payload"], int(row["raw_bytes"]))
                docs.append(_decode_strict_json(raw, label="result"))
            return ResultPage(
                documents=tuple(docs),
                next_after=(last_seq if has_more else None),
            )

        return self._run_read(_tx)

    def errors(self, job_id: str) -> list[TaskError]:
        if not isinstance(job_id, str) or not job_id:
            return self._run_read(lambda _conn: [])

        def _tx(conn: sqlite3.Connection) -> list[TaskError]:
            job = conn.execute(
                "SELECT 1 FROM jobs WHERE id = ? AND purging = 0", (job_id,)
            ).fetchone()
            if job is None:
                return []
            rows = conn.execute(
                "SELECT url, code, message, at, status_code, attempts "
                "FROM errors WHERE job_id = ? ORDER BY error_seq ASC",
                (job_id,),
            ).fetchall()
            return [
                TaskError(
                    url=str(r["url"]),
                    code=str(r["code"]),
                    message=str(r["message"]),
                    at=float(r["at"]),
                    status_code=(int(r["status_code"]) if r["status_code"] is not None else None),
                    attempts=int(r["attempts"]),
                )
                for r in rows
            ]

        return self._run_read(_tx)

    def purge_expired(self, now: float) -> int:
        cutoff = _check_finite_number(now, "now")
        batch = self._purge_batch_size

        def _claim_expired(conn: sqlite3.Connection) -> list[str]:
            # Resume any previously interrupted purge jobs as well as newly expired ones.
            rows = conn.execute(
                "SELECT id FROM jobs "
                "WHERE purging = 1 OR ("
                "  expires_at <= ? AND ("
                "    status NOT IN ('scraping', 'paused') "
                # An unfinished job goes only when nobody has touched it for its whole TTL.
                "    OR updated_at + expires_at - created_at <= ? AND NOT EXISTS ("
                "      SELECT 1 FROM queue "
                "      WHERE queue.job_id = jobs.id "
                "        AND queue.state = 'leased' "
                "        AND queue.lease_until > ?"
                "    )"
                "  )"
                ") "
                "LIMIT ?",
                (cutoff, cutoff, cutoff, batch),
            ).fetchall()
            job_ids = [str(r["id"]) for r in rows]
            if job_ids:
                placeholders = ",".join("?" * len(job_ids))
                conn.execute(
                    f"UPDATE jobs SET purging = 1 WHERE id IN ({placeholders}) AND purging = 0",
                    job_ids,
                )
            return job_ids

        purged_jobs = 0
        deleted_any = False
        while True:
            job_ids = self._run_write(_claim_expired)
            if not job_ids:
                break
            for job_id in job_ids:
                deleted_any = True
                self._purge_job_children(job_id, batch)
                if self._run_write(
                    lambda conn, jid=job_id: conn.execute(
                        "DELETE FROM jobs WHERE id = ? AND purging = 1", (jid,)
                    ).rowcount
                ):
                    purged_jobs += 1

        if deleted_any:
            self._incremental_vacuum()
        return purged_jobs

    def _purge_job_children(self, job_id: str, batch: int) -> None:
        tables = (
            ("results", "result_seq"),
            ("errors", "error_seq"),
            ("job_notes", "reason"),
            ("queue", "seq"),
        )
        for table, pk_col in tables:
            sql = (
                f"DELETE FROM {table} WHERE job_id = ? AND {pk_col} IN ("
                f"SELECT {pk_col} FROM {table} WHERE job_id = ? LIMIT ?)"
            )
            while True:
                removed = self._run_write(
                    lambda conn, q=sql, jid=job_id: conn.execute(q, (jid, jid, batch)).rowcount
                )
                if removed < batch:
                    break

    def _incremental_vacuum(self) -> None:
        """Return freed pages to the OS in bounded chunks without failing purge."""
        holder = self._acquire_holder()
        try:
            with holder.lock:
                conn = holder.conn
                if conn is None or conn.in_transaction:
                    return
                auto_vacuum = int(conn.execute("PRAGMA auto_vacuum").fetchone()[0])
                if auto_vacuum != 2:
                    return
                reclaimed = 0
                prev_free = int(conn.execute("PRAGMA freelist_count").fetchone()[0])
                while prev_free > 0 and reclaimed < _VACUUM_MAX_PAGES_PER_PURGE:
                    chunk = min(_VACUUM_CHUNK_PAGES, prev_free, _VACUUM_MAX_PAGES_PER_PURGE - reclaimed)
                    # incremental_vacuum yields one row per step; fetchall() drives all `chunk` pages.
                    conn.execute(f"PRAGMA incremental_vacuum({chunk})").fetchall()
                    new_free = int(conn.execute("PRAGMA freelist_count").fetchone()[0])
                    if new_free >= prev_free:
                        break
                    reclaimed += prev_free - new_free
                    prev_free = new_free
        except sqlite3.Error:
            # Vacuum is best-effort reclamation; the next purge can finish it.
            _LOG.debug("Skipping incremental vacuum due to SQLite state")
