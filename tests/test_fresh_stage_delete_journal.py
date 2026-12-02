"""Focused mode isolation and rollback checks for fresh replay staging."""

from contextlib import closing
from pathlib import Path
import sqlite3

import pytest

from local_crawler.archive import Archive


def page(markdown="Separate staging body"):
    return {
        "url": "https://example.org/reviewed/one",
        "title": "One reviewed document",
        "markdown": markdown,
        "engine": "jats",
    }


def read_mode(path):
    with closing(sqlite3.connect(path)) as connection:
        return connection.execute("PRAGMA journal_mode").fetchone()[0]


def test_delete_mode_isolated_to_new_stage_and_ordinary_reopen_uses_wal(tmp_path):
    live = Archive(tmp_path / "live.sqlite")
    assert live.save(page("Runtime body"), fetched_at=1)
    stage = Archive(tmp_path / "reviewed.sqlite", fresh_stage=True)
    assert read_mode(live.path) == "wal"
    assert read_mode(stage.path) == "delete"
    assert stage.populate_empty([(page(), 2)]) == 1
    assert read_mode(stage.path) == "delete"
    assert not any(Path(str(stage.path) + suffix).exists() for suffix in ("-wal", "-shm", "-journal"))
    assert stage.search("staging")[0]["url"] == page()["url"]
    assert live.search("Runtime")[0]["url"] == page()["url"]

    reopened = Archive(stage.path)
    assert read_mode(reopened.path) == "wal"
    assert reopened.search("staging") == stage.search("staging")
    assert reopened.save(page("Updated by ordinary archive"), fetched_at=3)
    assert reopened.search("ordinary")[0]["url"] == page()["url"]
    assert read_mode(live.path) == "wal"


@pytest.mark.parametrize("already_initialized", [False, True])
def test_new_stage_never_opens_or_changes_an_existing_path(tmp_path, already_initialized):
    target = tmp_path / "used.sqlite"
    if already_initialized:
        existing = Archive(target)
        existing.save(page("Existing capture"), fetched_at=1)
    else:
        target.touch()
    before = target.read_bytes()
    with pytest.raises(FileExistsError):
        Archive(target, fresh_stage=True)
    assert target.read_bytes() == before
    if already_initialized:
        assert read_mode(target) == "wal"


def test_rejects_stage_if_another_constructor_changed_mode_before_writer_lock(tmp_path):
    stage = Archive(tmp_path / "reviewed.sqlite", fresh_stage=True)
    Archive(stage.path)
    assert read_mode(stage.path) == "wal"
    with pytest.raises(RuntimeError, match="journal mode changed"):
        stage.populate_empty([(page(), 2)])
    assert read_mode(stage.path) == "wal"
    assert stage.search("staging") == []


def test_delete_stage_blocks_concurrent_writer_then_rolls_back_and_can_retry(tmp_path):
    stage = Archive(tmp_path / "reviewed.sqlite", fresh_stage=True)

    def entries():
        yield page(), 1000
        with closing(sqlite3.connect(stage.path, timeout=0.02)) as competitor:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                competitor.execute("BEGIN IMMEDIATE")
        raise OSError("simulated late provenance read failure")

    with pytest.raises(OSError, match="late provenance"):
        stage.populate_empty(entries())
    with closing(sqlite3.connect(stage.path)) as connection:
        assert connection.execute("SELECT count(*) FROM archive_pages").fetchone()[0] == 0
        assert connection.execute("SELECT count(*) FROM archive_fts").fetchone()[0] == 0
    assert read_mode(stage.path) == "delete"
    assert not Path(str(stage.path) + "-journal").exists()
    assert stage.populate_empty([(page(), 1000)]) == 1
    assert stage.search("staging")[0]["url"] == page()["url"]
