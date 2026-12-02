"""Archive no-op safety checks on isolated synthetic SQLite fixtures."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from hashlib import sha256
import sqlite3
from threading import Event

import pytest

from local_crawler.archive import Archive


def page(key="one", text="Original research text", **metadata):
    return {
        "url": f"https://example.org/archive/{key}", "title": f"Item {key}",
        "markdown": text, "engine": "jats", **metadata,
    }


def current(archive, target):
    with closing(sqlite3.connect(archive.path)) as connection:
        archive_row = connection.execute("SELECT rowid,* FROM archive_pages WHERE url=?", (target,)).fetchone()
        fts_rows = connection.execute(
            "SELECT rowid,url,title,markdown FROM archive_fts WHERE url=? ORDER BY rowid", (target,),
        ).fetchall()
    return archive_row, fts_rows


def test_exact_import_keeps_both_rowids_and_does_not_issue_archive_or_fts_write(tmp_path):
    archive = Archive(tmp_path / "synthetic.sqlite")
    item = page()
    archive.save(item, fetched_at=100)
    archive.save(page("other"), fetched_at=125)
    with closing(sqlite3.connect(archive.path)) as connection, connection:
        connection.execute("DELETE FROM archive_fts WHERE url=?", (item["url"],))
        connection.execute("INSERT INTO archive_fts(rowid,url,title,markdown) VALUES(88,?,?,?)",
                           (item["url"], item["title"], item["markdown"]))
        connection.execute("""
            CREATE TRIGGER archive_write_fails BEFORE UPDATE ON archive_pages
            BEGIN SELECT RAISE(ABORT, 'unexpected archive write'); END
        """)
        connection.execute("""
            CREATE TRIGGER fts_write_fails BEFORE DELETE ON archive_fts_content
            BEGIN SELECT RAISE(ABORT, 'unexpected FTS write'); END
        """)
    prior = current(archive, item["url"])
    assert prior[0][0] != prior[1][0][0]
    assert archive.save(item, fetched_at=100, preserve_newer=True) is True
    assert current(archive, item["url"]) == prior
    assert archive.search("Original research")


@pytest.mark.parametrize("damage", ["missing", "stale_title", "stale_body", "duplicate"])
def test_accepted_import_repairs_missing_wrong_or_duplicated_visible_fts_rows(tmp_path, damage):
    archive = Archive(tmp_path / "synthetic.sqlite")
    item = page()
    archive.save(item, fetched_at=100)
    row = current(archive, item["url"])[0]
    with closing(sqlite3.connect(archive.path)) as connection, connection:
        if damage != "duplicate":
            connection.execute("DELETE FROM archive_fts WHERE url=?", (item["url"],))
        if damage != "missing":
            title = "Staletitle" if damage == "stale_title" else item["title"]
            text = "Stalebody" if damage == "stale_body" else item["markdown"]
            connection.execute("INSERT INTO archive_fts(url,title,markdown) VALUES(?,?,?)",
                               (item["url"], title, text))
    assert archive.save(item, fetched_at=100, preserve_newer=True)
    after, indexed = current(archive, item["url"])
    assert after == row
    assert [entry[1:] for entry in indexed] == [(item["url"], item["title"], item["markdown"])]
    assert len(archive.search("Original research")) == 1
    assert archive.search("Stalebody") == archive.search("Staletitle") == []


def test_payload_and_all_sql_columns_must_match_and_iso_alias_is_a_change(tmp_path):
    archive = Archive(tmp_path / "synthetic.sqlite")
    stamp = "2025-10-09T08:53:20+00:00"
    item = page(fetched_at=stamp)
    archive.save(item, fetched_at=1_760_000_000)
    normal = current(archive, item["url"])[0]
    with closing(sqlite3.connect(archive.path)) as connection, connection:
        connection.execute("UPDATE archive_pages SET published_at='stale SQL column' WHERE url=?", (item["url"],))
    assert archive.save(item, fetched_at=1_760_000_000, preserve_newer=True)
    assert current(archive, item["url"])[0] == normal

    alias = item | {"fetched_at": stamp.removesuffix("+00:00") + "Z"}
    assert archive.save(alias, fetched_at=1_760_000_000, preserve_newer=True)
    changed = current(archive, item["url"])[0]
    assert changed[:-2] == normal[:-2] and changed[-1] == normal[-1]
    assert changed[-2] != normal[-2] and alias["fetched_at"] in changed[-2]


def test_newer_capture_is_not_repaired_by_older_input_and_explicit_cas_still_works(tmp_path):
    archive = Archive(tmp_path / "synthetic.sqlite")
    item = page()
    archive.save(item, fetched_at=101)
    newer = current(archive, item["url"])[0]
    with closing(sqlite3.connect(archive.path)) as connection, connection:
        connection.execute("DELETE FROM archive_fts WHERE url=?", (item["url"],))
    assert archive.save(item, fetched_at=100, preserve_newer=True) is False
    assert current(archive, item["url"]) == (newer, [])
    expected = sha256(newer[-2].encode()).hexdigest()
    assert archive.save(item, fetched_at=100, preserve_newer=True, expected_previous_payload_sha256=expected)
    fixed, fts = current(archive, item["url"])
    assert fixed[-1] == 100 and len(fts) == 1


def test_unchanged_check_waits_for_inflight_live_writer_and_respects_newer_capture(tmp_path, monkeypatch):
    path = tmp_path / "synthetic.sqlite"
    writer = Archive(path)
    importer = Archive(path)
    old = page()
    writer.save(old, fetched_at=100)
    newest = page(text="Concurrent live capture")
    writer_has_writes = Event()
    allow_commit = Event()
    importer_tried_writer_lock = Event()
    write_connect = writer._connect
    import_connect = importer._connect

    @contextmanager
    def pause_live_before_commit():
        with write_connect() as connection:
            yield connection
            writer_has_writes.set()
            assert allow_commit.wait(5)

    @contextmanager
    def observe_lock_attempt():
        with import_connect() as connection:
            connection.set_trace_callback(
                lambda statement: importer_tried_writer_lock.set() if statement == "BEGIN IMMEDIATE" else None,
            )
            yield connection

    monkeypatch.setattr(writer, "_connect", pause_live_before_commit)
    monkeypatch.setattr(importer, "_connect", observe_lock_attempt)
    with ThreadPoolExecutor(max_workers=2) as pool:
        live = pool.submit(writer.save, newest, fetched_at=101)
        try:
            assert writer_has_writes.wait(5)
            imported = pool.submit(importer.save, old, fetched_at=100, preserve_newer=True)
            assert importer_tried_writer_lock.wait(5)
            assert not imported.done()
        finally:
            allow_commit.set()
        assert live.result(timeout=5) is True
        assert imported.result(timeout=5) is False
    assert importer.search("Concurrent live capture") and importer.search("Original research") == []
