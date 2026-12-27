"""Real codec/store lifecycle checks with two synthetic PCs and no network."""
import asyncio
import copy
import hashlib
import sqlite3
from types import SimpleNamespace

import pytest

from local_crawler import archive_bundle as core
from local_crawler.archive import Archive
from local_crawler.archive_key import archive_key_id
from local_crawler.desktop.archive_sync import ArchiveSync, ArchiveSyncError
from local_crawler.desktop.identity import project_fingerprint
from local_crawler.desktop.library import LibraryError, LibraryStore
from local_crawler.desktop.profile import ArchiveCredentials
from local_crawler.originals import EXTENSIONS, OriginalStore
from test_archive_bundle import _raw_rows, sample as _sample

sample = _sample
SECRET = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
OTHER = "BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBA"


class MemoryProfile:
    def __init__(self, credentials):
        self.credentials = credentials
        self.saves = []

    def load_archive_credentials(self):
        return self.credentials

    def save_archive_credentials(self, credentials):
        self.saves.append(credentials)
        self.credentials = credentials


class Manager:
    def __init__(self):
        self.release = None
        self.generation = 1

    def set_archive_release(self, key_id, revision):
        self.release = (key_id, revision)

    def clear_archive_release(self):
        self.release = None


class FakeRemote:
    """Retain exact encrypted bytes and fence commits against the current head."""
    def __init__(self):
        self.head = None
        self.objects = {}
        self.uploads = []
        self.downloads = []
        self.commits = []
        self.fail_upload_kind = None
        self.fail_commit = None
        self.closed = False

    async def library(self):
        return copy.deepcopy(self.head)

    async def upload_object(self, obj, *, key_id, **kwargs):
        self.uploads.append((obj["kind"], obj["object_id"]))
        if obj["kind"] == self.fail_upload_kind:
            raise OSError("synthetic upload failure")
        data = core._fs(obj["path"]).read_bytes()
        assert len(data) == obj["size"]
        assert hashlib.sha256(data).hexdigest() == obj["sha256"]
        value = {"data": data, "object": {"object_id": obj["object_id"], "kind": obj["kind"],
                 "key_id": key_id, "state": "sealed", "total_size": obj["size"], "sha256": obj["sha256"]}}
        if obj["object_id"] in self.objects:
            assert self.objects[obj["object_id"]] == value
        self.objects[obj["object_id"]] = value

    async def commit(self, object_id, key_id, expected_revision, pack_ids):
        if self.fail_commit == "before":
            raise OSError("synthetic commit failure")
        assert (self.head["head_revision"] if self.head else 0) == expected_revision
        assert self.objects[object_id]["object"]["kind"] == "snapshot"
        assert all(self.objects[pid]["object"]["kind"] == "pack" for pid in pack_ids)
        self.head = {"key_id": key_id, "head_revision": expected_revision + 1,
                     "head_object": object_id, "head_kind": "seed" if expected_revision == 0 else "final",
                     "head_owner_id": "1" * 32, "head_generation": 1, "updated_at": "synthetic"}
        self.commits.append(copy.deepcopy(self.head))
        if self.fail_commit == "after":
            raise OSError("synthetic committed response lost")
        return copy.deepcopy(self.head)

    async def object_metadata(self, object_id, **kwargs):
        return {"object": copy.deepcopy(self.objects[object_id]["object"]), "parts": []}

    async def download_object(self, object_id, path, **kwargs):
        self.downloads.append(object_id)
        with core._fs(path).open("xb") as stream:
            stream.write(self.objects[object_id]["data"])

    async def aclose(self):
        self.closed = True


def _peer(root, name, db=None, *, remote, credentials=None, seed=False):
    folder = root / name
    folder.mkdir()
    if db is None:
        source = folder / "source"
        source.mkdir()
        db = source / "archive.db"
    library = LibraryStore(folder / "library", db, project_fingerprint(db))
    profile = MemoryProfile(credentials or ArchiveCredentials(SECRET, "seed_candidate" if seed else "replica"))
    manager = Manager()
    sync = ArchiveSync(SimpleNamespace(db_path=db), library.root, profile, manager, None,
                       seed=seed, library=library, remote=remote)
    return SimpleNamespace(sync=sync, library=library, profile=profile, manager=manager, db=db)


def _restart(peer, remote):
    return ArchiveSync(SimpleNamespace(db_path=peer.db), peer.library.root, peer.profile,
                       peer.manager, None, library=peer.library, remote=remote)


def _write(db, label, *, original=False):
    with sqlite3.connect(core._sqlite_uri(db, "rw"), uri=True) as connection:
        connection.execute("UPDATE archive_pages SET title=?, fetched_at=fetched_at+1", (label,))
        connection.execute("UPDATE archive_fts SET title=?", (label,))
        connection.execute("UPDATE news_state SET last_checked_at=last_checked_at+1")
    if original:
        OriginalStore(db).save(label.encode(), "epub", url="https://example.org/" + label, fetched_at=3)


async def _seed(sample, tmp_path, remote=None):
    remote = remote or FakeRemote()
    a = _peer(tmp_path, "a", sample[0], remote=remote, seed=True)
    assert await a.sync.prepare() == sample[0]
    await a.sync.mark_running()
    return a, remote


def _files(db):
    entries = core._inventory(db.parent / "originals", core._Budget(None, None, 60, 0))
    return {name: core._fs(db.parent / name).read_bytes() for name in entries}


def test_seed_writes_finish_and_release_ready_use_real_codec_and_journal(sample, tmp_path):
    async def scenario():
        a, remote = await _seed(sample, tmp_path)
        assert remote.head["head_revision"] == 1
        assert a.library.load()["phase"] == "running" and a.manager.release is None
        _write(a.db, "A changed", original=True)
        assert await a.sync.finish() is True
        assert remote.head["head_revision"] == 2
        assert a.library.load()["phase"] == "clean"
        assert a.manager.release == (archive_key_id(SECRET), 2)
        assert a.sync.can_release
    asyncio.run(scenario())


def test_replica_roundtrip_then_original_pc_reopens_latest(sample, tmp_path):
    async def scenario():
        a, remote = await _seed(sample, tmp_path)
        await a.sync.finish()
        b = _peer(tmp_path, "b", remote=remote)
        active = await b.sync.prepare()
        assert active != b.db and not b.db.exists()
        assert _raw_rows(active) == _raw_rows(a.db)
        assert _files(active) == _files(a.db)
        await b.sync.mark_running()
        _write(active, "B changed", original=True)
        await b.sync.finish()
        latest = _raw_rows(active)
        resumed = _restart(a, remote)
        selected = await resumed.prepare()
        assert _raw_rows(selected) == latest
        assert _files(selected) == _files(active)
        assert a.db.exists() and _raw_rows(a.db) != latest
    asyncio.run(scenario())


def test_every_kind_of_document_is_saved_on_close_and_reaches_the_other_pc(sample, tmp_path):
    async def scenario():
        a, remote = await _seed(sample, tmp_path)
        store = OriginalStore(a.db)
        kept = {ext: store.save(b"synthetic " + ext.encode(), ext, url="https://example.org/file." + ext, fetched_at=3)
                for ext in sorted(EXTENSIONS)}
        assert ArchiveSync._has_originals(store.root, core._Budget(None, None, 60, 0))
        assert await a.sync.finish() is True
        assert a.sync.can_release and a.library.load()["phase"] == "clean"
        b = _peer(tmp_path, "b", remote=remote)
        copies = OriginalStore(await b.sync.prepare())
        assert {ext: copies.read(reference) for ext, reference in kept.items()} == {
            ext: b"synthetic " + ext.encode() for ext in EXTENSIONS}
    asyncio.run(scenario())


def test_no_change_finish_uploads_and_commits_nothing(sample, tmp_path):
    async def scenario():
        a, remote = await _seed(sample, tmp_path)
        counts = (len(remote.uploads), len(remote.commits))
        assert await a.sync.finish()
        assert (len(remote.uploads), len(remote.commits)) == counts
        assert a.manager.release == (archive_key_id(SECRET), 1)
    asyncio.run(scenario())


@pytest.mark.parametrize("failure", ["pack", "snapshot", "commit"])
def test_publication_failure_retains_pending_and_never_allows_release(sample, tmp_path, failure):
    async def scenario():
        a, remote = await _seed(sample, tmp_path)
        _write(a.db, "pending data", original=True)
        remote.fail_upload_kind = failure if failure != "commit" else None
        remote.fail_commit = "before" if failure == "commit" else None
        with pytest.raises(OSError):
            await a.sync.finish()
        state = a.library.load()
        assert state["phase"] == "pending" and state["pending"] is not None
        assert state["base_revision"] == remote.head["head_revision"] == 1
        assert a.manager.release is None and not a.sync.can_release
        assert a.library.load_pending(state)["snapshot"]["path"].exists()
        assert _raw_rows(a.db)["archive_pages"][0][1] == "pending data"
    asyncio.run(scenario())


@pytest.mark.parametrize("phase", ["publishing", "clean", "running"])
def test_journal_failure_preserves_recoverable_state_and_holds_claim(sample, tmp_path, monkeypatch, phase):
    async def scenario():
        if phase == "running":
            remote = FakeRemote()
            a = _peer(tmp_path, "a", sample[0], remote=remote, seed=True)
            await a.sync.prepare()
        else:
            a, remote = await _seed(sample, tmp_path)
            _write(a.db, "journal failure", original=True)
        before = _raw_rows(a.db)
        save = a.library.save
        def fail(state):
            if state["phase"] == phase:
                raise LibraryError("synthetic journal failure")
            return save(state)
        monkeypatch.setattr(a.library, "save", fail)
        if phase == "running":
            with pytest.raises(LibraryError):
                await a.sync.mark_running()
        else:
            with pytest.raises(LibraryError):
                await a.sync.finish()
        assert a.library.load()["phase"] in {"clean", "running", "publishing", "pending"}
        assert a.manager.release is None and not a.sync.can_release
        assert _raw_rows(a.db) == before
    asyncio.run(scenario())


def test_commit_ack_lost_then_restart_preserves_later_local_writes(sample, tmp_path):
    async def scenario():
        a, remote = await _seed(sample, tmp_path)
        _write(a.db, "committed data")
        remote.fail_commit = "after"
        with pytest.raises(OSError):
            await a.sync.finish()
        assert remote.head["head_revision"] == 2
        assert a.library.load()["phase"] == "pending"
        _write(a.db, "after lost acknowledgement")
        expected = _raw_rows(a.db)
        remote.fail_commit = None
        resumed = _restart(a, remote)
        assert await resumed.prepare() == a.db
        assert _raw_rows(a.db) == expected and a.manager.release is None
        await resumed.mark_running()
        await resumed.finish()
        assert remote.head["head_revision"] == 3
        assert a.library.load()["phase"] == "clean"
    asyncio.run(scenario())


def test_dirty_restart_cancel_cannot_release_claim(sample, tmp_path):
    async def scenario():
        a, remote = await _seed(sample, tmp_path)
        _write(a.db, "unpublished local")
        resumed = _restart(a, remote)
        resumed.cancel()
        with pytest.raises(ArchiveSyncError):
            await resumed.prepare()
        assert not await resumed.finish()
        assert a.manager.release is None
        assert a.library.load()["phase"] == "running"
    asyncio.run(scenario())


@pytest.mark.parametrize("choice", ["remote", "local"])
def test_conflicting_local_drift_and_remote_changes_preserve_both_versions(sample, tmp_path, choice):
    async def scenario():
        a, remote = await _seed(sample, tmp_path)
        await a.sync.finish()
        b = _peer(tmp_path, "b", remote=remote)
        db = await b.sync.prepare()
        await b.sync.mark_running()
        _write(db, "remote B")
        await b.sync.finish()
        _write(a.db, "local A")
        local = _raw_rows(a.db)
        latest = _raw_rows(db)
        resumed = _restart(a, remote)
        task = asyncio.create_task(resumed.prepare())
        try:
            for _ in range(1000):
                if resumed.status()["phase"] == "conflict" or task.done():
                    break
                await asyncio.sleep(.01)
            assert resumed.status()["phase"] == "conflict"
            state = a.library.load()
            staged = a.library.version_path(state["conflict"]["version"]) / "archive.db"
            assert _raw_rows(staged) == latest and _raw_rows(a.db) == local
            assert a.manager.release is None
            await resumed.resolve_conflict(choice)
            selected = await task
            assert _raw_rows(selected) == (latest if choice == "remote" else local)
            assert _raw_rows(a.db) == local and _raw_rows(staged) == latest
            assert remote.head["head_revision"] == (2 if choice == "remote" else 3)
        finally:
            if not task.done():
                resumed.cancel()
                with pytest.raises(ArchiveSyncError):
                    await task
    asyncio.run(scenario())


def test_corrupt_encrypted_cache_is_preserved_without_overwrite(sample, tmp_path):
    async def scenario():
        _, remote = await _seed(sample, tmp_path)
        b = _peer(tmp_path, "b", remote=remote)
        cached = b.library.object_path(remote.head["head_object"])
        cached.write_bytes(b"corrupt cache evidence")
        before = b.library.load()
        with pytest.raises(ArchiveSyncError, match="캐시"):
            await b.sync.prepare()
        assert cached.read_bytes() == b"corrupt cache evidence"
        assert not remote.downloads and b.manager.release is None
        assert b.library.load()["active"] == before["active"]
        assert not b.db.exists()
    asyncio.run(scenario())


def test_wrong_archive_key_never_replaces_key_journal_or_database(sample, tmp_path, monkeypatch):
    async def scenario():
        _, remote = await _seed(sample, tmp_path)
        b = _peer(tmp_path, "b", remote=remote, credentials=ArchiveCredentials(OTHER, "replica"))
        before = b.library.load()
        monkeypatch.setattr("local_crawler.desktop.archive_sync.generate_archive_key",
                            lambda: pytest.fail("replacement key generation"))
        with pytest.raises(ArchiveSyncError, match="열쇠"):
            await b.sync.prepare()
        assert b.library.load() == before and not b.profile.saves
        assert not b.db.exists() and not remote.downloads
        assert b.manager.release is None and b.manager.generation == 1
    asyncio.run(scenario())


def test_pending_retry_reuses_objects_and_publishes_current_local_data(sample, tmp_path):
    async def scenario():
        a, remote = await _seed(sample, tmp_path)
        _write(a.db, "pending earlier", original=True)
        remote.fail_commit = "before"
        with pytest.raises(OSError):
            await a.sync.finish()
        pending = copy.deepcopy(a.library.load()["pending"])
        _write(a.db, "newer local")
        remote.fail_commit = None
        resumed = _restart(a, remote)
        await resumed.prepare()
        assert remote.head["head_object"] == pending["snapshot"]["object_id"]
        assert _raw_rows(a.db)["archive_pages"][0][1] == "newer local"
        await resumed.mark_running()
        await resumed.finish()
        assert remote.head["head_revision"] == 3
        assert a.manager.release == (archive_key_id(SECRET), 3)
    asyncio.run(scenario())


@pytest.mark.parametrize("choice", ["remote", "local"])
def test_pending_publication_conflict_can_choose_remote_or_publish_local(sample, tmp_path, choice):
    async def scenario():
        a, remote = await _seed(sample, tmp_path)
        _write(a.db, "pending local A")
        remote.fail_commit = "before"
        with pytest.raises(OSError):
            await a.sync.finish()
        remote.fail_commit = None
        b = _peer(tmp_path, "b", remote=remote)
        active = await b.sync.prepare()
        await b.sync.mark_running()
        _write(active, "committed B")
        await b.sync.finish()
        local, latest = _raw_rows(a.db), _raw_rows(active)
        resumed = _restart(a, remote)
        task = asyncio.create_task(resumed.prepare())
        try:
            for _ in range(1000):
                if resumed.status()["phase"] == "conflict" or task.done():
                    break
                await asyncio.sleep(.01)
            assert resumed.status()["phase"] == "conflict"
            await resumed.resolve_conflict(choice)
            selected = await task
            assert _raw_rows(selected) == (local if choice == "local" else latest)
            assert _raw_rows(a.db) == local
            assert remote.head["head_revision"] == (3 if choice == "local" else 2)
            assert a.manager.release is None
        finally:
            if not task.done():
                resumed.cancel()
                with pytest.raises(ArchiveSyncError):
                    await task
    asyncio.run(scenario())


def test_existing_remote_without_archive_credentials_stops_without_mutation(sample, tmp_path):
    async def scenario():
        _, remote = await _seed(sample, tmp_path)
        b = _peer(tmp_path, "b", remote=remote)
        b.profile.credentials = None
        before = b.library.load()
        with pytest.raises(ArchiveSyncError, match="열쇠"):
            await b.sync.prepare()
        assert b.library.load() == before
        assert b.manager.release is None and not await b.sync.finish()
        assert not b.profile.saves and not remote.downloads and not b.db.exists()
    asyncio.run(scenario())


def test_cancel_during_replica_download_keeps_claim_and_existing_configuration(sample, tmp_path, monkeypatch):
    async def scenario():
        _, remote = await _seed(sample, tmp_path)
        b = _peer(tmp_path, "b", remote=remote)
        download = remote.download_object
        async def cancel_download(*args, **kwargs):
            await download(*args, **kwargs)
            b.sync.cancel()
        monkeypatch.setattr(remote, "download_object", cancel_download)
        with pytest.raises(ArchiveSyncError):
            await b.sync.prepare()
        state = b.library.load()
        assert state["active"] == "configured" and state["base_revision"] == 0
        assert not b.db.exists() and b.manager.release is None
        assert not await b.sync.finish()
        cached = b.library.object_path(remote.head["head_object"])
        assert cached.read_bytes() == remote.objects[remote.head["head_object"]]["data"]
    asyncio.run(scenario())


def test_existing_seed_key_cannot_publish_an_empty_configured_archive(tmp_path, monkeypatch):
    async def scenario():
        remote = FakeRemote()
        a = _peer(tmp_path, "a", remote=remote, seed=True)
        Archive(a.db)
        before_db = a.db.read_bytes()
        before_state = a.library.load()
        monkeypatch.setattr("local_crawler.desktop.archive_sync.generate_archive_key",
                            lambda: pytest.fail("existing seed key must be preserved"))
        with pytest.raises(ArchiveSyncError):
            await a.sync.prepare()
        assert a.db.read_bytes() == before_db
        assert a.library.load() == before_state and not a.profile.saves
        assert not remote.objects and not remote.uploads and not remote.commits
        assert not list((a.library.root / "jobs").iterdir())
        assert a.manager.release is None and not await a.sync.finish()
    asyncio.run(scenario())


def test_seed_without_remote_rejects_another_journal_key_without_mutation(sample, tmp_path, monkeypatch):
    async def scenario():
        remote = FakeRemote()
        a = _peer(tmp_path, "a", sample[0], remote=remote, seed=True)
        state = {**a.library.load(), "key_id": archive_key_id(OTHER)}
        a.library.save(state)
        before_journal = (a.library.root / "sync.json").read_bytes()
        before_data = _raw_rows(a.db)
        monkeypatch.setattr("local_crawler.desktop.archive_sync.generate_archive_key",
                            lambda: pytest.fail("mismatched journal must not generate a replacement key"))
        with pytest.raises(ArchiveSyncError):
            await a.sync.prepare()
        assert (a.library.root / "sync.json").read_bytes() == before_journal
        assert a.library.load() == state and _raw_rows(a.db) == before_data
        assert not a.profile.saves and a.profile.credentials.secret == SECRET
        assert not remote.objects and not remote.uploads and not remote.commits
        assert not list((a.library.root / "jobs").iterdir())
        assert a.manager.release is None and not await a.sync.finish()
    asyncio.run(scenario())
