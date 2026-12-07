"""Interrupted conflict choices and genuinely empty seed boundaries."""
import asyncio
from types import SimpleNamespace

import pytest

from local_crawler import archive_bundle as core
from local_crawler.archive import Archive
from local_crawler.desktop import archive_sync as sync_module
from local_crawler.desktop import library as library_module
from local_crawler.desktop.archive_sync import ArchiveSync, ArchiveSyncError
from local_crawler.desktop.library import LibraryError, LibraryStore
from local_crawler.originals import OriginalStore
from test_archive_bundle import sample as _sample
from test_archive_sync import FakeRemote, _peer, _restart, _seed, _files
from test_archive_sync_review import _wait_conflict, _raw_rows_simple

sample = _sample


@pytest.mark.parametrize("interruption", ["before_pending", "after_hash", "journal_write"])
@pytest.mark.parametrize("choice", ["local", "remote"])
def test_interrupted_local_choice_preserves_conflict_until_pending_is_atomic(sample, tmp_path, monkeypatch,
                                                                           interruption, choice):
    async def scenario():
        a, remote = await _seed(sample, tmp_path)
        await a.sync.finish()
        local_db = tmp_path / "local" / "archive.db"
        local_db.parent.mkdir()
        archive = Archive(local_db)
        original = OriginalStore(local_db).save(b"synthetic PDF", "pdf", url="https://local.example/first", fetched_at=1)
        archive.save({"url": "https://local.example/paper", "title": "local", "markdown": "local bytes",
                      "engine": "synthetic", "original": original}, fetched_at=1)
        b = _peer(tmp_path, "b", local_db, remote=remote)
        rows, files = _raw_rows_simple(local_db), _files(local_db)
        task = asyncio.create_task(b.sync.prepare())
        reached = []
        try:
            await _wait_conflict(b.sync, task)
            before = b.library.load()
            with monkeypatch.context() as patch:
                if interruption == "before_pending":
                    original_pending = b.library.make_pending
                    def interrupted(*args, **kwargs):
                        reached.append(True)
                        b.sync._cancel.set()
                        return original_pending(*args, **kwargs)
                    patch.setattr(b.library, "make_pending", interrupted)
                elif interruption == "after_hash":
                    original_paths = b.library._publication_paths
                    def interrupted(*args, **kwargs):
                        value = original_paths(*args, **kwargs)
                        reached.append(True)
                        b.sync._cancel.set()
                        return value
                    patch.setattr(b.library, "_publication_paths", interrupted)
                else:
                    original_save = b.library.save
                    def interrupted(state):
                        if state["phase"] == "publishing":
                            reached.append(True)
                            raise OSError("synthetic atomic journal failure")
                        return original_save(state)
                    patch.setattr(b.library, "save", interrupted)
                with pytest.raises((ValueError, OSError)):
                    await b.sync.resolve_conflict("local")
            assert reached
            assert b.library.load() == before and remote.head["head_revision"] == 1
            assert b.manager.release is None
        finally:
            b.sync.cancel()
            if not task.done():
                with pytest.raises(ArchiveSyncError):
                    await asyncio.wait_for(task, 5)
            else:
                with pytest.raises(ArchiveSyncError):
                    task.result()
        resumed = _restart(b, remote)
        preparing = asyncio.create_task(resumed.prepare())
        try:
            await _wait_conflict(resumed, preparing)
            await resumed.resolve_conflict(choice)
            active = await asyncio.wait_for(preparing, 10)
            assert (active == local_db) == (choice == "local")
            assert _raw_rows_simple(local_db) == rows and _files(local_db) == files
            await resumed.mark_running()
            assert await resumed.finish() and resumed.can_release
        finally:
            if not preparing.done():
                resumed.cancel()
                with pytest.raises(ArchiveSyncError):
                    await preparing
    asyncio.run(scenario())


@pytest.mark.parametrize("artifact", ["temporary", "empty_shard", "sidecar_only"])
def test_unpublished_artifacts_and_empty_folders_do_not_seed_or_generate_key(tmp_path, artifact):
    async def scenario():
        db = tmp_path / "source" / "archive.db"
        db.parent.mkdir()
        Archive(db)
        shard = db.parent / "originals" / "ab"
        shard.mkdir(parents=True)
        if artifact == "temporary":
            target = shard / ".original-abcdefgh"
            target.write_bytes(b"unfinished acquisition, retained")
        elif artifact == "sidecar_only":
            target = shard / ("ab" + "1" * 62 + ".pdf.json")
            target.write_bytes(b"{}")
        remote = FakeRemote()
        a = _peer(tmp_path, "a", db, remote=remote, seed=True)
        a.profile.credentials = None
        before = {str(p): core._fs(p).read_bytes() for p in shard.iterdir()}
        with pytest.raises(ArchiveSyncError):
            await a.sync.prepare()
        assert remote.head is None and not remote.objects and not remote.commits
        assert not a.profile.saves and a.profile.credentials is None
        assert a.library.load()["phase"] == "clean"
        assert {str(p): core._fs(p).read_bytes() for p in shard.iterdir()} == before
    asyncio.run(scenario())


def test_ancestor_search_stops_at_unavailable_root_without_looping(tmp_path, monkeypatch):
    calls = []
    def unavailable(path):
        calls.append(path)
        if len(calls) > 50:
            raise AssertionError("ancestor search failed to stop")
        return SimpleNamespace(exists=lambda: False)
    store = LibraryStore.__new__(LibraryStore)
    store.configured_db = tmp_path / "unavailable" / "archive.db"
    monkeypatch.setattr(library_module, "path_for_io", unavailable)
    with pytest.raises(LibraryError):
        store._check_configured()
    assert len(calls) < 50
    calls.clear()
    monkeypatch.setattr(sync_module.core, "_fs", unavailable)
    with pytest.raises(ArchiveSyncError):
        ArchiveSync._has_data(store.configured_db)
    assert len(calls) < 50
