"""Synthetic regressions for the independently reviewed first-PC boundaries."""
import asyncio
import copy

import pytest

from local_crawler import archive_bundle as core
from local_crawler.archive import Archive
from local_crawler.desktop.archive_sync import ArchiveSyncError
from local_crawler.originals import OriginalStore
from test_archive_bundle import _raw_rows, sample as _sample
from test_archive_sync import _peer, _seed, _files

sample = _sample


async def _wait_conflict(sync, task):
    async with asyncio.timeout(15):
        while sync.status()["phase"] != "conflict":
            if task.done():
                await task
                raise AssertionError("Expected a conflict decision")
            await asyncio.sleep(.01)


def test_new_replica_with_missing_nested_data_parents_restores_without_creating_configured_db(sample, tmp_path):
    async def scenario():
        a, remote = await _seed(sample, tmp_path)
        await a.sync.finish()
        configured = tmp_path / "new-workspace" / "data" / "nested" / "archive.db"
        configured.parents[2].mkdir()
        b = _peer(tmp_path, "b", configured, remote=remote)
        assert not configured.parent.exists()
        active = await b.sync.prepare()
        assert active != configured and _raw_rows(active) == _raw_rows(a.db)
        assert _files(active) == _files(a.db)
        assert not configured.parent.exists()
        await b.sync.mark_running()
        await b.sync.finish()
        assert b.sync.can_release
    asyncio.run(scenario())


@pytest.mark.parametrize("choice", ["local", "remote"])
def test_same_document_different_first_sidecars_preserve_both_and_allow_either_choice(sample, tmp_path, choice):
    async def scenario():
        a, remote = await _seed(sample, tmp_path)
        await a.sync.finish()
        local_db = tmp_path / "local" / "archive.db"
        local_db.parent.mkdir()
        local = Archive(local_db)
        ref = OriginalStore(local_db).save(b"synthetic PDF", "pdf", url="https://different.example/first", fetched_at=99)
        local.save({"url": "https://different.example/local", "title": "Local choice", "engine": "synthetic",
                    "markdown": "Different local archive", "original": ref}, fetched_at=99)
        b = _peer(tmp_path, "b", local_db, remote=remote)
        local_rows, local_files = _raw_rows_simple(local_db), _files(local_db)
        remote_rows, remote_files = _raw_rows(a.db), _files(a.db)
        task = asyncio.create_task(b.sync.prepare())
        try:
            await _wait_conflict(b.sync, task)
            state = b.library.load()
            remote_db = b.library.version_path(state["conflict"]["version"]) / "archive.db"
            await b.sync.resolve_conflict(choice)
            active = await asyncio.wait_for(task, 15)
            assert _raw_rows_simple(local_db) == local_rows and _files(local_db) == local_files
            assert _raw_rows(remote_db) == remote_rows and _files(remote_db) == remote_files
            assert active == (local_db if choice == "local" else remote_db)
            assert remote.head["head_revision"] == (2 if choice == "local" else 1)
            await b.sync.mark_running()
            await b.sync.finish()
            assert b.sync.can_release
        finally:
            if not task.done():
                b.sync.cancel()
                with pytest.raises(ArchiveSyncError):
                    await task
    asyncio.run(scenario())


def _raw_rows_simple(db):
    import sqlite3
    with sqlite3.connect(core._sqlite_uri(db, "ro"), uri=True) as connection:
        return {name: connection.execute(f'SELECT * FROM "{name}" ORDER BY rowid').fetchall()
                for name in ("archive_pages", "archive_fts")}


def test_failed_local_choice_build_reopens_remote_choice_without_restarting(sample, tmp_path, monkeypatch):
    async def scenario():
        a, remote = await _seed(sample, tmp_path)
        await a.sync.finish()
        b = _peer(tmp_path, "b", sample[0], remote=remote)
        task = asyncio.create_task(b.sync.prepare())
        try:
            await _wait_conflict(b.sync, task)
            before = copy.deepcopy(b.library.load())
            async def failure(_previous):
                raise core.BundleError("synthetic disk failure")
            monkeypatch.setattr(b.sync, "_build", failure)
            with pytest.raises(core.BundleError):
                await b.sync.resolve_conflict("local")
            assert b.library.load() == before
            assert b.sync.status()["conflict"] and not task.done()
            await b.sync.resolve_conflict("remote")
            assert (await asyncio.wait_for(task, 15)).is_file()
        finally:
            if not task.done():
                b.sync.cancel()
                with pytest.raises(ArchiveSyncError):
                    await task
    asyncio.run(scenario())


@pytest.mark.parametrize("failure", ["before", "after"])
def test_failed_local_choice_publication_unblocks_preparation_and_keeps_pending(sample, tmp_path, failure):
    async def scenario():
        a, remote = await _seed(sample, tmp_path)
        await a.sync.finish()
        b = _peer(tmp_path, "b", sample[0], remote=remote)
        task = asyncio.create_task(b.sync.prepare())
        try:
            await _wait_conflict(b.sync, task)
            remote.fail_commit = failure
            with pytest.raises(OSError):
                await b.sync.resolve_conflict("local")
            with pytest.raises(ArchiveSyncError):
                await asyncio.wait_for(task, 5)
            assert b.library.load()["phase"] == "pending"
            assert b.library.load()["pending"] is not None
            assert not b.sync.status()["conflict"]
            assert not b.sync.can_release and not await b.sync.finish()
            assert b.manager.release is None
        finally:
            if not task.done():
                b.sync.cancel()
                with pytest.raises(ArchiveSyncError):
                    await task
    asyncio.run(scenario())


def test_local_unpublished_artifact_notice_does_not_cause_replica_upload_or_conflict(sample, tmp_path):
    async def scenario():
        source = next(core._fs(sample[0].parent / "originals").rglob("*.pdf"))
        artifact = source.parent / ".original-abcdefgh"
        artifact.write_bytes(b"unfinished original retained on this PC")
        a, remote = await _seed(sample, tmp_path)
        assert a.sync.status()["unpublished_original_count"] == 1
        await a.sync.finish()
        before = len(remote.commits)
        b = _peer(tmp_path, "b", remote=remote)
        await b.sync.prepare()
        await b.sync.mark_running()
        await b.sync.finish()
        assert len(remote.commits) == before
        assert b.sync.status()["unpublished_original_count"] == 0
        assert artifact.read_bytes() == b"unfinished original retained on this PC"
    asyncio.run(scenario())
