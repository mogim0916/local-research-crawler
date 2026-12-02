"""Import-session fault controls; all databases are pytest temp files."""
from contextlib import closing, contextmanager
import sqlite3

import pytest

from local_crawler.archive import Archive


def page(key="new"):
    return {"url": f"https://example.net/commit-boundary/{key}", "title": key,
            "markdown": "Exact imported synthetic body", "engine": "html"}


def rows(path):
    with closing(sqlite3.connect(path)) as c:
        return (c.execute("SELECT url,title,markdown,payload,fetched_at FROM archive_pages ORDER BY url").fetchall(),
                c.execute("SELECT rowid,url,title,markdown FROM archive_fts ORDER BY rowid").fetchall())


@pytest.mark.parametrize("failure", [OSError, KeyboardInterrupt])
def test_session_invalidates_map_when_commit_succeeds_but_exit_raises(tmp_path, monkeypatch, failure):
    """Fault injection models an exception before post-commit map publication."""
    archive = Archive(tmp_path / "commit-outcome.sqlite")

    class CommitThenFail(sqlite3.Connection):
        armed = True

        def __exit__(self, exc_type, exc, tb):
            result = super().__exit__(exc_type, exc, tb)
            if exc_type is None and self.armed:
                self.armed = False
                raise failure("injected exception after commit, before map publication")
            return result

    @contextmanager
    def fault_connection():
        c = sqlite3.connect(archive.path, factory=CommitThenFail)
        c.row_factory = sqlite3.Row
        try:
            with c:
                yield c
        finally:
            c.close()

    monkeypatch.setattr(archive, "_connect", fault_connection)
    with archive.import_writer() as save:
        with pytest.raises(failure):
            save(page(), fetched_at=100)
        committed = rows(archive.path)
        assert len(committed[0]) == len(committed[1]) == 1
        assert save(page(), fetched_at=100) is True
        # Retry must observe the committed row and must not append a duplicate.
        assert rows(archive.path) == committed


def test_session_continues_after_a_real_deferred_commit_constraint_failure(tmp_path, monkeypatch):
    """SQLite's deferred FK check fails at COMMIT, then rolls the row back."""
    archive = Archive(tmp_path / "commit-rollback.sqlite")
    with closing(sqlite3.connect(archive.path)) as c, c:
        c.executescript("""
            CREATE TABLE required_parent(id INTEGER PRIMARY KEY);
            CREATE TABLE commit_gate(id INTEGER REFERENCES required_parent(id) DEFERRABLE INITIALLY DEFERRED);
            CREATE TRIGGER commit_failure AFTER INSERT ON archive_pages
            WHEN new.title = 'fail'
            BEGIN INSERT INTO commit_gate(id) VALUES(1); END;
        """)
    original = archive._connect

    @contextmanager
    def foreign_keys():
        with original() as c:
            c.execute("PRAGMA foreign_keys=ON")
            yield c

    monkeypatch.setattr(archive, "_connect", foreign_keys)
    with archive.import_writer() as save:
        assert save(page("first"), fetched_at=100)
        before = rows(archive.path)
        with pytest.raises(sqlite3.IntegrityError):
            save(page("fail"), fetched_at=100)
        assert rows(archive.path) == before
        assert save(page("second"), fetched_at=100)
        assert save(page("first"), fetched_at=100)
    assert len(rows(archive.path)[0]) == len(rows(archive.path)[1]) == 2
