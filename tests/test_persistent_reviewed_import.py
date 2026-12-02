"""Targeted import/session checks on disposable SQLite files."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from hashlib import sha256
import sqlite3
from threading import Event

import pytest

from local_crawler.archive import Archive


def page(key="a", text="Original research evidence", **extra):
    return {"url": f"https://example.org/archive/{key}", "title": f"Item {key}",
            "markdown": text, "engine": "jats", **extra}


def snapshot(archive, item):
    url = item["url"]
    with closing(sqlite3.connect(archive.path)) as connection:
        return (
            connection.execute("SELECT rowid,* FROM archive_pages WHERE url=?", (url,)).fetchone(),
            connection.execute("SELECT rowid,url,title,markdown FROM archive_fts WHERE url=? ORDER BY rowid", (url,)).fetchall(),
        )


def replace_fts(connection, item, *, rowid=None):
    connection.execute("DELETE FROM archive_fts WHERE url=?", (item["url"],))
    connection.execute("INSERT INTO archive_fts(rowid,url,title,markdown) VALUES(?,?,?,?)",
                       (rowid, item["url"], item["title"], item["markdown"]))


def observe_sql(archive, monkeypatch):
    statements = []
    connect = archive._connect

    @contextmanager
    def traced():
        with connect() as connection:
            connection.set_trace_callback(statements.append)
            yield connection

    monkeypatch.setattr(archive, "_connect", traced)
    return statements


def test_actual_fts_rowids_and_own_commits_reuse_one_map(tmp_path, monkeypatch):
    archive = Archive(tmp_path / "isolated.sqlite")
    first, other = page(), page("b")
    archive.save(first, fetched_at=100)
    archive.save(other, fetched_at=100)
    with closing(sqlite3.connect(archive.path)) as connection, connection:
        replace_fts(connection, first, rowid=90)
    old, fts = snapshot(archive, first)
    assert old[0] != fts[0][0]
    sql = observe_sql(archive, monkeypatch)
    with archive.import_writer() as save:
        assert save(first, fetched_at=100)
        assert snapshot(archive, first) == (old, fts)
        assert save(page("c", "Distinct third report"), fetched_at=100)
        updated = page(text="Corrected research text")
        assert save(updated, fetched_at=100)
        written = snapshot(archive, first)
        assert save(updated, fetched_at=100)
        assert snapshot(archive, first) == written
    assert sql.count("SELECT url, rowid FROM archive_fts") == 1
    assert not any(statement.startswith("DELETE FROM archive_fts WHERE url") for statement in sql)
    assert archive.search("Corrected research")[0]["url"] == first["url"]
    assert len(archive.search("Original research")) == 1


@pytest.mark.parametrize("damage", ["new_duplicate", "missing", "stale_same_rowid", "other_url_reuses_rowid"])
def test_other_connection_commit_invalidates_complete_map(tmp_path, monkeypatch, damage):
    archive = Archive(tmp_path / "isolated.sqlite")
    target, other = page(), page("b", "Unrelated content")
    archive.save(target, fetched_at=100)
    archive.save(other, fetched_at=100)
    early_target = snapshot(archive, target)
    other_before = snapshot(archive, other)
    seed_rowid = early_target[1][0][0]
    sql = observe_sql(archive, monkeypatch)
    with archive.import_writer() as save:
        assert save(target, fetched_at=100)
        with closing(sqlite3.connect(archive.path)) as connection, connection:
            if damage == "new_duplicate":
                connection.execute("INSERT INTO archive_fts(url,title,markdown) VALUES(?,?,?)",
                                   (target["url"], target["title"], target["markdown"]))
            elif damage == "missing":
                connection.execute("DELETE FROM archive_fts WHERE url=?", (target["url"],))
            elif damage == "stale_same_rowid":
                replace_fts(connection, target | {"markdown": "Stalecaption"}, rowid=seed_rowid)
            else:
                connection.execute("DELETE FROM archive_fts WHERE url=?", (target["url"],))
                replace_fts(connection, other, rowid=seed_rowid)
        other_after_external_write = snapshot(archive, other)
        assert save(target, fetched_at=100)
        after, index = snapshot(archive, target)
        assert after == early_target[0]
        assert [row[1:] for row in index] == [(target["url"], target["title"], target["markdown"])]
        assert snapshot(archive, other) == other_after_external_write
    assert sql.count("SELECT url, rowid FROM archive_fts") == 2
    assert archive.search("Stalecaption") == []
    assert len(archive.search("Unrelated")) == 1
    assert (other_after_external_write != other_before) == (damage == "other_url_reuses_rowid")


def test_interleaved_writer_is_observed_under_begin_immediate(tmp_path, monkeypatch):
    archive = Archive(tmp_path / "isolated.sqlite")
    item = page()
    archive.save(item, fetched_at=100)
    holding = Event()
    release = Event()
    armed = Event()
    initial_connect = archive._connect

    def notice_lock(statement):
        if statement == "BEGIN IMMEDIATE" and armed.is_set():
            release.set()

    @contextmanager
    def traced():
        with initial_connect() as connection:
            connection.set_trace_callback(notice_lock)
            yield connection

    def external_write():
        with closing(sqlite3.connect(archive.path)) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            replace_fts(connection, item | {"markdown": "Interleaved bad index"}, rowid=900)
            holding.set()
            assert release.wait(5)

    monkeypatch.setattr(archive, "_connect", traced)
    with archive.import_writer() as save, ThreadPoolExecutor(max_workers=1) as pool:
        assert save(item, fetched_at=100)  # map formed before the other writer
        external = pool.submit(external_write)
        try:
            assert holding.wait(5)
            armed.set()
            assert save(item, fetched_at=100)
        finally:
            release.set()
        external.result(timeout=5)
    assert archive.search("Interleaved") == []
    assert len(archive.search("Original research")) == 1


def test_late_fts_failure_rolls_back_and_same_session_can_continue(tmp_path):
    archive = Archive(tmp_path / "isolated.sqlite")
    item = page()
    archive.save(item, fetched_at=100)
    original = snapshot(archive, item)
    with archive.import_writer() as save:
        assert save(item, fetched_at=100)
        with closing(sqlite3.connect(archive.path)) as connection, connection:
            connection.execute("""
                CREATE TRIGGER test_failed_index_insert BEFORE INSERT ON archive_fts_content
                WHEN new.c2 = 'Failure marker'
                BEGIN SELECT RAISE(ABORT, 'simulated index failure'); END
            """)
        with pytest.raises(sqlite3.DatabaseError):
            save(page(text="Failure marker"), fetched_at=100)
        assert snapshot(archive, item) == original
        assert save(page(text="Recovered research"), fetched_at=100)
        assert save(page("b"), fetched_at=100)
    assert len(archive.search("Recovered")) == 1
    assert archive.search("Failure marker") == []


def test_payload_timestamp_and_corrective_cas_guards_unchanged(tmp_path):
    archive = Archive(tmp_path / "isolated.sqlite")
    item = page(fetched_at="2025-10-09T08:53:20+00:00")
    archive.save(item, fetched_at=101)
    once = snapshot(archive, item)
    expected = sha256(once[0][-2].encode()).hexdigest()
    with archive.import_writer() as save:
        assert save(item, fetched_at=100) is False
        assert snapshot(archive, item) == once
        alias = item | {"fetched_at": "2025-10-09T08:53:20Z"}
        assert save(alias, fetched_at=101)
        assert snapshot(archive, item)[0][-2] != once[0][-2]
        assert save(item, fetched_at=100, expected_previous_payload_sha256=expected) is False
        latest = snapshot(archive, item)
        assert save(item, fetched_at=100, expected_previous_payload_sha256=sha256(latest[0][-2].encode()).hexdigest())
        assert snapshot(archive, item)[0][-1] == 100
        other = Archive(archive.path)
        assert other.save(page(text="Newly fetched live text"), fetched_at=200)
        assert save(page(text="Stale importer correction"), fetched_at=100, expected_previous_payload_sha256=expected) is False
    assert archive.search("Newly fetched") and not archive.search("Stale importer")
