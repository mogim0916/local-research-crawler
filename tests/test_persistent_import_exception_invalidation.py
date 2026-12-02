"""Check the extra v2 failure boundaries against a disposable archive."""

from contextlib import closing, contextmanager
import sqlite3

import pytest

from local_crawler import archive as archive_module


def page(text="Synthetic document"):
    return {"url": "https://example.org/import/document", "title": "Document",
            "markdown": text, "engine": "jats"}


def snapshot(path):
    with closing(sqlite3.connect(path)) as connection:
        return (
            connection.execute("SELECT rowid,* FROM archive_pages").fetchall(),
            connection.execute("SELECT rowid,url,title,markdown FROM archive_fts").fetchall(),
        )


def test_retry_reobserves_durable_write_when_map_publication_itself_is_interrupted(tmp_path, monkeypatch):
    archive = archive_module.Archive(tmp_path / "disposable.sqlite")
    original = archive_module._ImportFtsRows

    class InterruptedPublication(dict):
        def __setitem__(self, key, value):
            raise KeyboardInterrupt("interrupted while assigning committed rowid")

    class OneInterruptedPublication(original):
        armed = True

        def for_url(self, connection, url):
            found = super().for_url(connection, url)
            if self.armed:
                self.armed = False
                self.rows = InterruptedPublication(self.rows)
            return found

    monkeypatch.setattr(archive_module, "_ImportFtsRows", OneInterruptedPublication)
    with archive.import_writer() as save:
        with pytest.raises(KeyboardInterrupt, match="assigning committed rowid"):
            save(page(), fetched_at=100)
        one = snapshot(archive.path)
        assert len(one[0]) == len(one[1]) == 1
        assert save(page(), fetched_at=100) is True
        assert snapshot(archive.path) == one
        assert save(page("Corrected source prose"), fetched_at=100) is True
    assert archive.search("Corrected source") and not archive.search("Synthetic")
    assert len(snapshot(archive.path)[1]) == 1


def test_pretransaction_validation_exception_forces_a_fresh_map_on_retry(tmp_path, monkeypatch):
    archive = archive_module.Archive(tmp_path / "disposable.sqlite")
    statements = []
    connect = archive._connect

    @contextmanager
    def traced():
        with connect() as connection:
            connection.set_trace_callback(statements.append)
            yield connection

    monkeypatch.setattr(archive, "_connect", traced)
    with archive.import_writer() as save:
        assert save(page(), fetched_at=100) is True
        first = snapshot(archive.path)
        with pytest.raises(TypeError):
            save(page() | {"unserializable": object()}, fetched_at=100)
        assert snapshot(archive.path) == first
        assert save(page(), fetched_at=100) is True
        assert snapshot(archive.path) == first
    assert statements.count("SELECT url, rowid FROM archive_fts") == 2
