"""Independent safety cases using only pytest-created synthetic databases."""
from contextlib import closing, contextmanager
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import sqlite3
from threading import Event

import pytest

from local_crawler.archive import Archive


def item(text="First body", **extra):
    return {"url": "https://example.net/noop-independent/1", "title": "Title",
            "markdown": text, "engine": "html", "published_at": None,
            "fetched_at": "2025-01-01T00:00:00Z", **extra}


def state(archive):
    with closing(sqlite3.connect(archive.path)) as c:
        return (c.execute("SELECT rowid,* FROM archive_pages ORDER BY url").fetchall(),
                c.execute("SELECT rowid,url,title,markdown FROM archive_fts ORDER BY rowid").fetchall())


@pytest.mark.parametrize("column,value", [
    ("title", "Incorrect title"), ("markdown", "Incorrect body"),
    ("engine", "pdf"), ("published_at", "2000-01-01"),
    ("payload", '{"stale":"metadata"}'), ("fetched_at", 90),
])
def test_every_nonkey_sql_field_difference_requires_original_write_path(tmp_path, monkeypatch, column, value):
    archive = Archive(tmp_path / "fields.sqlite")
    page = item()
    archive.save(page, fetched_at=100)
    expected = state(archive)[0]
    with closing(sqlite3.connect(archive.path)) as c, c:
        # Column identifiers are fixed test parameters, never user values.
        c.execute(f"UPDATE archive_pages SET {column}=?", (value,))
    statements = []
    connect = archive._connect
    @contextmanager
    def observed():
        with connect() as c:
            c.set_trace_callback(statements.append)
            yield c
    monkeypatch.setattr(archive, "_connect", observed)
    assert archive.save(page, fetched_at=100, preserve_newer=True) is True
    assert state(archive)[0] == expected
    assert any(s.lstrip().upper().startswith("INSERT INTO ARCHIVE_PAGES") for s in statements)


def test_same_payload_newer_sql_clock_and_wrong_cas_remain_untouched(tmp_path):
    archive = Archive(tmp_path / "cas.sqlite")
    page = item()
    archive.save(page, fetched_at=101)
    before = state(archive)
    assert archive.save(page, fetched_at=100, preserve_newer=True,
                        expected_previous_payload_sha256="0" * 64) is False
    assert state(archive) == before
    # A stale expected hash does not reject an already identical stored result:
    # CAS is a freshness override, not a mandatory condition on all saves.
    assert archive.save(page, fetched_at=101, preserve_newer=True,
                        expected_previous_payload_sha256="0" * 64) is True
    assert state(archive) == before


def test_explicit_nonpreserving_call_still_refreshes_sql_clock(tmp_path):
    archive = Archive(tmp_path / "ordinary.sqlite")
    archive.save(item(), fetched_at=101)
    assert archive.save(item(), fetched_at=100, preserve_newer=False) is True
    assert state(archive)[0][0][-1] == 100


def test_fts_repair_failure_rolls_back_page_update_and_damaged_index_state(tmp_path):
    archive = Archive(tmp_path / "rollback.sqlite")
    archive.save(item(), fetched_at=100)
    with closing(sqlite3.connect(archive.path)) as c, c:
        c.execute("DELETE FROM archive_fts")
        c.execute("""CREATE TRIGGER reject_fts_insert BEFORE INSERT ON archive_fts_content
                     BEGIN SELECT RAISE(ABORT, 'synthetic repair failure'); END""")
    before = state(archive)
    # FTS5 may normalize its shadow-table trigger error to "constraint failed".
    with pytest.raises(sqlite3.IntegrityError):
        archive.save(item("Replacement body"), fetched_at=101, preserve_newer=True)
    assert state(archive) == before


def test_inflight_writer_invalidates_previously_matching_cas_before_locked_read(tmp_path, monkeypatch):
    path = tmp_path / "cas-race.sqlite"
    writer, importer = Archive(path), Archive(path)
    writer.save(item(), fetched_at=101)
    old_payload = state(writer)[0][0][-2]
    old_digest = sha256(old_payload.encode()).hexdigest()
    dirty, release, trying = Event(), Event(), Event()
    writer_connect, importer_connect = writer._connect, importer._connect
    @contextmanager
    def pause_commit():
        with writer_connect() as c:
            yield c
            dirty.set()
            assert release.wait(5)
    @contextmanager
    def watch_import():
        with importer_connect() as c:
            c.set_trace_callback(lambda s: trying.set() if s == "BEGIN IMMEDIATE" else None)
            yield c
    monkeypatch.setattr(writer, "_connect", pause_commit)
    monkeypatch.setattr(importer, "_connect", watch_import)
    with ThreadPoolExecutor(max_workers=2) as workers:
        live = workers.submit(writer.save, item("New live body"), fetched_at=102)
        try:
            assert dirty.wait(5)
            imported = workers.submit(importer.save, item("Reviewed historical body"), fetched_at=100,
                                      preserve_newer=True, expected_previous_payload_sha256=old_digest)
            assert trying.wait(5)
            assert not imported.done()
        finally:
            release.set()
        assert live.result(timeout=5) is True
        assert imported.result(timeout=5) is False
    rows, fts = state(importer)
    assert rows[0][3] == fts[0][3] == "New live body"
    assert rows[0][-1] == 102
