"""Explicit archive maintenance with an offline backup and server coordination."""

from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4


TRIGRAM_CREATE = (
    "CREATE VIRTUAL TABLE archive_trigram USING fts5(title, markdown, "
    "content='archive_pages', content_rowid='rowid', tokenize='trigram')",
    "CREATE TRIGGER archive_trigram_insert AFTER INSERT ON archive_pages BEGIN "
    "INSERT INTO archive_trigram(rowid, title, markdown) VALUES(new.rowid, new.title, new.markdown); END",
    "CREATE TRIGGER archive_trigram_delete AFTER DELETE ON archive_pages BEGIN "
    "INSERT INTO archive_trigram(archive_trigram, rowid, title, markdown) "
    "VALUES('delete', old.rowid, old.title, old.markdown); END",
    "CREATE TRIGGER archive_trigram_update AFTER UPDATE OF title, markdown ON archive_pages BEGIN "
    "INSERT INTO archive_trigram(archive_trigram, rowid, title, markdown) "
    "VALUES('delete', old.rowid, old.title, old.markdown); "
    "INSERT INTO archive_trigram(rowid, title, markdown) VALUES(new.rowid, new.title, new.markdown); END",
    "INSERT INTO archive_trigram(archive_trigram) VALUES('rebuild')",
)


def archive_connection(path: Path, *, writable: bool = False) -> sqlite3.Connection:
    return sqlite3.connect(path.resolve().as_uri() + ("?mode=rw" if writable else "?mode=ro"),
                           uri=True, timeout=0.5)


@contextmanager
def archive_lease(path: Path, *, exclusive: bool = False):
    """Keep a SQLite lock on a separate file for the duration of a server or command."""
    database = path.resolve()
    lock_path = database.with_name(database.name + ".maintenance-lock")
    with closing(sqlite3.connect(lock_path, timeout=0.5)) as lock:
        try:
            lock.execute("BEGIN EXCLUSIVE" if exclusive else "BEGIN")
            lock.execute("SELECT name FROM sqlite_master LIMIT 1").fetchone()
        except sqlite3.OperationalError as exc:
            if (getattr(exc, "sqlite_errorcode", 0) & 255) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise ValueError("Archive server or maintenance is active. Stop it before proceeding.") from None
            raise
        yield


def backup_archive(path: Path) -> Path:
    backup = path.with_name(f"{path.name}.backup-{uuid4().hex}.sqlite")
    with backup.open("xb"):
        pass
    try:
        with closing(archive_connection(path)) as source, closing(sqlite3.connect(backup)) as target:
            source.backup(target)
    except Exception:
        backup.unlink()
        raise
    return backup


def trigram_support() -> bool:
    if sqlite3.sqlite_version_info < (3, 34, 0):
        return False
    with closing(sqlite3.connect(":memory:")) as db:
        try:
            db.execute("CREATE VIRTUAL TABLE probe USING fts5(text, tokenize='trigram')")
        except sqlite3.OperationalError:
            return False
    return True


def has_trigram(db: sqlite3.Connection) -> bool:
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='archive_trigram'"
    ).fetchone() is not None


def _body_signature(db: sqlite3.Connection) -> tuple[int, str]:
    digest = hashlib.sha256()
    count = 0
    for url, markdown in db.execute("SELECT url, markdown FROM archive_pages ORDER BY url"):
        digest.update(hashlib.sha256(url.encode("utf-8")).digest())
        digest.update(hashlib.sha256(markdown.encode("utf-8")).digest())
        count += 1
    return count, digest.hexdigest()


def reindex_archive(path: Path, *, apply: bool = False, remove: bool = False) -> dict:
    path = path.resolve(strict=True)
    supported = trigram_support()
    if apply and not supported:
        raise ValueError("Archive trigram indexing requires SQLite 3.34+ with FTS5 trigram support.")
    action = "remove" if remove else "build"
    if not apply:
        with closing(archive_connection(path)) as db:
            count = db.execute("SELECT count(*) FROM archive_pages").fetchone()[0]
            return {"status": "dry_run", "action": action, "rows": count,
                    "sqlite_version": sqlite3.sqlite_version, "supported": supported,
                    "index_present": has_trigram(db), "minimum_query_chars": 3}
    with archive_lease(path, exclusive=True), closing(archive_connection(path, writable=True)) as db:
        db.execute("BEGIN IMMEDIATE")
        count, digest = _body_signature(db)
        if remove and not has_trigram(db):
            return {"status": "already_absent", "action": action, "rows": count}
        backup = backup_archive(path)
        for event in ("insert", "delete", "update"):
            db.execute(f"DROP TRIGGER IF EXISTS archive_trigram_{event}")
        db.execute("DROP TABLE IF EXISTS archive_trigram")
        if not remove:
            for statement in TRIGRAM_CREATE:
                db.execute(statement)
            db.execute("INSERT INTO archive_trigram(archive_trigram, rank) VALUES('integrity-check', 1)")
        if _body_signature(db) != (count, digest):
            raise ValueError(f"Archive row count or text changed. Backup: {backup}")
        db.commit()
    return {"status": "applied", "action": action, "rows": count, "body_sha256": digest,
            "backup": str(backup)}
