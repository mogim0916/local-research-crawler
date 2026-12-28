"""Interrupted backups, damaged local state and a new PC with only an exported connection."""
import asyncio
from contextlib import closing
from dataclasses import replace
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sqlite3

import httpx
import pytest

from local_crawler import archive_bundle as core
from local_crawler.archive import Archive
from local_crawler.config import Settings
from local_crawler.desktop.archive_remote import ArchiveRemote, ArchiveRemoteCancelled
from local_crawler.desktop.archive_sync import ArchiveSync, ArchiveSyncError
from local_crawler.desktop.backup import Solo
from local_crawler.desktop.connection import ConnectionActions
from local_crawler.desktop.managed import ManagedExecution
from local_crawler.desktop.ownership import SharedOwnership
from local_crawler.desktop.profile import PrivateProfileStore, import_activation_profile
from local_crawler.originals import OriginalStore
from test_archive_sync import FakeRemote, _peer, _restart
from test_desktop_backup import _run, _write, imported as _imported, pc as _pc, private as _private
from test_desktop_host import host_at, ready
from test_desktop_solo import settings as _settings

private, imported, pc, settings = _private, _imported, _pc, _settings


@pytest.mark.parametrize("damage", ["zero", "header", "schema"])
async def test_unusable_archive_never_initialized_or_published(tmp_path, private, settings, damage):
    remote = FakeRemote()
    peer = _peer(tmp_path, "first", settings.db_path, remote=remote, seed=True)
    path = settings.db_path
    path.parent.mkdir()
    if damage == "schema":
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE other(data)")
    else:
        path.write_bytes(b"" if damage == "zero" else b"broken" * 2048)
    original, modified = path.read_bytes(), path.stat().st_mtime_ns
    with pytest.raises(ValueError, match="기존 자료"):
        Solo(settings, peer.library.root, private, None)
    with pytest.raises(ArchiveSyncError, match="기존 자료"):
        await peer.sync.prepare()
    assert (path.read_bytes(), path.stat().st_mtime_ns) == (original, modified)
    assert not remote.uploads and not (peer.library.root / "sync.json").exists()


@pytest.mark.parametrize("unreadable", [False, True])
async def test_versions_without_pointer_never_fall_back_to_default(tmp_path, private, settings, unreadable):
    peer = _peer(tmp_path, "replica", settings.db_path, remote=FakeRemote())
    root = peer.library.root
    _, folder = peer.library.new_version()
    archive = Archive(folder / "archive.db")
    archive.close()
    if unreadable:
        (root / "sync.json").write_bytes(b"{" * 4096)
    with pytest.raises(ValueError, match="versions"):
        Solo(settings, root, private, None)
    with pytest.raises(ArchiveSyncError, match="versions"):
        await peer.sync.prepare()
    assert not settings.db_path.exists() and (folder / "archive.db").exists()


async def test_empty_local_snapshot_cannot_replace_populated_copy(pc):
    with closing(sqlite3.connect(pc.settings.db_path)) as db, db:
        db.execute("DELETE FROM archive_pages")
        db.execute("DELETE FROM archive_fts")
    originals = pc.settings.db_path.parent / "originals"
    originals.rename(originals.with_name("preserved"))
    before = list(pc.remote.uploads)
    message = await _run(pc.solo, "failed")
    assert "하나도" in message and pc.store.load_claim() is None
    with pytest.raises(ArchiveSyncError, match="하나도"):
        await pc.peer.sync.finish()
    assert not pc.peer.sync.can_release and not pc.lib.load()["pending"]
    assert pc.remote.uploads == before and pc.remote.head["head_revision"] == 1


@pytest.mark.parametrize("area", ["scratch", "jobs"])
async def test_sweep_keeps_configured_archive_even_with_a_different_active_version(pc, tmp_path, area):
    root = tmp_path / "local/library"
    (root / area).mkdir(parents=True)
    if area == "jobs":
        work = root / area / ("b" * 32)
        work.mkdir()
        path = work / ("c" * 32 + ".lrc-snapshot")
        evidence = work / ("d" * 32 + ".lrc-pack")
    else:
        work = core._private_directory(root / area)
        path = work / "archive.db"
        evidence = work / "archive.db-journal"
    Archive(path).close()
    peer = _peer(tmp_path, "other", path, remote=pc.remote)
    sync = ArchiveSync(replace(pc.settings, db_path=path), root, peer.profile, peer.manager,
                       None, remote=pc.remote)
    active = await sync.prepare()
    assert active != path
    await sync.mark_running()
    evidence.write_bytes(b"keep")
    await sync.finish()
    assert active.exists() and path.exists() and evidence.read_bytes() == b"keep"


async def test_sweep_never_deletes_live_archive_during_shared_finish(pc, tmp_path):
    root = tmp_path / "shared"
    (root / "scratch").mkdir(parents=True)
    path = core._private_directory(root / "scratch") / "archive.db"
    db = Archive(path)
    db.save({"url": "https://example.org/1", "title": "첫 글", "markdown": "자료", "engine": "test"})
    db.close()
    remote = FakeRemote()
    sync = ArchiveSync(replace(pc.settings, db_path=path), root, pc.peer.profile, pc.peer.manager,
                       None, remote=remote, seed=True)
    assert await sync.prepare() == path
    await sync.mark_running()
    db = Archive(path)
    db.save({"url": "https://example.org/2", "title": "둘째 글", "markdown": "原文", "engine": "test"})
    db.close()
    assert await sync.finish() and path.exists()
    assert sync.library.load_manifest(remote.head["head_object"])["database"]["archive_pages"]["count"] == 2


@pytest.mark.parametrize("temporary", [False, True])
async def test_retake_snapshot_and_report_missing_originals(pc, tmp_path, monkeypatch, temporary):
    _write(pc.service, 1)
    ref = pc.service.archive.get("https://example.org/article/1", 10**12)["original"]
    original = pc.service.originals._path(ref["sha256"], ref["ext"])
    moved = tmp_path / "moved.pdf"
    inventory = core._inventory
    snapshots = []
    take = core._snapshot

    def snapshot(*args):
        snapshots.append(True)
        return take(*args)

    def scan(*args, **kwargs):
        if len(snapshots) == 1:
            original.rename(moved)
        elif len(snapshots) == 2 and temporary:
            moved.rename(original)
        return inventory(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(core, "_inventory", scan)
        patch.setattr(core, "_snapshot", snapshot)
        message = await _run(pc.solo, "saved")
    assert 1 < len(snapshots) <= 3
    db = await _peer(tmp_path, "replica", remote=pc.remote).sync.prepare()
    if temporary:
        assert OriginalStore(db).read(ref) == "한국어 原文 1 😀".encode()
        assert "원본 1개" not in message
    else:
        assert OriginalStore(db).read(ref) is None and "원본 1개" in message
        assert "원본 1개" in await _run(pc.solo, "unchanged")


async def test_server_time_survives_reopening_replica(pc, tmp_path):
    pc.remote.head["updated_at"] = "2024-02-03T04:05:06.123Z"
    peer = _peer(tmp_path, "replica", remote=pc.remote)
    await peer.sync.prepare()
    solo = Solo(replace(pc.settings, db_path=peer.db), peer.library.root, pc.store, None)
    assert datetime.fromisoformat(solo.last_saved_at) == datetime.fromisoformat(pc.remote.head["updated_at"])


async def test_preflight_reclaims_encrypted_files_left_by_interrupted_build(pc, monkeypatch):
    _write(pc.service, 1)
    abandoned = pc.lib.new_job()[1]
    (abandoned / ("a" * 32 + ".lrc-pack")).write_bytes(b"old")
    preflight = core._preflight

    def check(*args):
        if abandoned.exists():
            raise core.BundleDiskFull
        return preflight(*args)

    monkeypatch.setattr(core, "_preflight", check)
    await _run(pc.solo, "saved")
    assert not abandoned.exists()


@pytest.mark.parametrize("failure", ["upload", "timeout", "refused"])
async def test_known_failure_has_no_pending_job_or_claim(pc, monkeypatch, failure):
    _write(pc.service, 1)

    async def fail(*args, **kwargs):
        if failure == "timeout":
            raise ArchiveRemoteCancelled
        if failure == "refused":
            claim = pc.store.load_claim()
            transport = httpx.MockTransport(lambda _: httpx.Response(409, json={"error": "not_owned_or_conflict"}))
            async with httpx.AsyncClient(transport=transport) as client:
                remote = ArchiveRemote(pc.store.load_settings(), lambda: {
                    "proof": claim.proof, "owner_id": claim.owner_id, "generation": claim.generation}, client=client)
                return await remote.commit(*args)
        raise ConnectionError

    monkeypatch.setattr(pc.remote, "commit" if failure == "refused" else "upload_object", fail)
    result = await _run(pc.solo, "failed")
    if failure == "timeout":
        assert "시간" in result
    if failure == "refused":
        assert "거절" in result
    assert pc.remote.head["head_revision"] == 1 and pc.lib.load()["pending"] is None
    assert pc.store.load_claim() is None and pc.remote.releases == [1]


async def test_uncertain_solo_commit_is_never_replayed_on_switch_to_shared(pc, monkeypatch):
    _write(pc.service, 1)
    entered = asyncio.Event()

    async def commit(*args):
        entered.set()
        await asyncio.sleep(60)

    with monkeypatch.context() as patch:
        patch.setattr(pc.remote, "commit", commit)
        pc.solo.start()
        task = pc.solo.task
        await asyncio.wait_for(entered.wait(), 15)
        pc.solo.cancel()
        await asyncio.wait_for(task, 5)
    assert pc.lib.load()["pending"] and pc.store.load_claim()
    before = list(pc.remote.uploads)
    with closing(sqlite3.connect(pc.settings.db_path)) as db, db:
        db.execute("DELETE FROM archive_pages WHERE url LIKE '%/1'")
        db.execute("DELETE FROM archive_fts WHERE url LIKE '%/1'")
    _write(pc.service, 2)
    shared = _restart(pc.peer, pc.remote)
    await shared.prepare()
    assert pc.remote.head["head_revision"] == 1 and pc.remote.uploads == before
    assert pc.lib.load()["pending"] is None
    await shared.mark_running()
    assert await shared.finish() and pc.remote.head["head_revision"] == 2


async def test_cancel_as_claim_is_granted_returns_slot_without_upload(pc, monkeypatch):
    granted, resume = asyncio.Event(), asyncio.Event()
    request = SharedOwnership._request
    uploads = list(pc.remote.uploads)

    async def delayed(self, action, body):
        answer = await request(self, action, body)
        if action == "claim":
            granted.set()
            await asyncio.wait_for(resume.wait(), 5)
        return answer

    monkeypatch.setattr(SharedOwnership, "_request", delayed)
    pc.solo.start()
    task = pc.solo.task
    await asyncio.wait_for(granted.wait(), 5)
    pc.solo.cancel()
    resume.set()
    await asyncio.wait_for(task, 5)
    assert pc.solo.result["kind"] == "cancelled" and pc.remote.uploads == uploads
    assert pc.remote.releases == [1] and pc.store.load_claim() is None


async def test_close_waiting_for_release_reports_saved(pc, monkeypatch):
    _write(pc.service, 1)
    entered = asyncio.Event()
    request = SharedOwnership._request

    async def delayed(self, action, body):
        if action == "release":
            entered.set()
            await asyncio.sleep(60)
        return await request(self, action, body)

    monkeypatch.setattr(SharedOwnership, "_request", delayed)
    pc.solo.start()
    await asyncio.wait_for(entered.wait(), 15)
    assert pc.solo.status()["result"]["kind"] == "saved"
    await asyncio.wait_for(pc.solo.close(False), 4)
    assert pc.solo.result["kind"] == "saved" and pc.store.load_claim().phase == "releasing"
    assert pc.remote.head["head_revision"] == 2 and pc.lib.load()["pending"] is None

@pytest.mark.parametrize("committed", [True, False])
async def test_app_recovers_old_claim_without_sending_and_stays_available(pc, tmp_path, committed):
    _write(pc.service, 1)
    pc.remote.fail_commit = "after" if committed else "before"
    await _run(pc.solo, "failed")
    assert pc.store.load_claim() and pc.lib.load()["pending"]
    pc.remote.fail_commit = None
    if committed:
        pc.remote.head["updated_at"] = "2024-02-03T04:05:06.123Z"
        (pc.lib.root / "manifests" / (pc.remote.head["head_object"] + ".json")).unlink()
    _write(pc.service, 2)
    before = list(pc.remote.uploads)
    solo = pc.reopen()
    app = host_at(tmp_path, pc.settings, backend_port=0, solo=solo)
    task = asyncio.create_task(app.run())
    try:
        await ready(app, task)
        async with asyncio.timeout(4):
            while pc.store.load_claim():
                await asyncio.sleep(.03)
        assert pc.remote.uploads == before and pc.remote.releases == [2]
        assert pc.lib.load()["pending"] is None
        assert pc.lib.load()["base_revision"] == (2 if committed else 1)
        if committed:
            assert solo.result["kind"] == "saved"
            assert datetime.fromisoformat(solo.last_saved_at) == datetime.fromisoformat(pc.remote.head["updated_at"])
        assert app.status()["status"] == "ready"
    finally:
        app.shutdown()
        await asyncio.wait_for(task, 10)


async def test_offline_recovery_is_serialized_with_next_backup(pc, tmp_path, monkeypatch):
    owner = ManagedExecution(pc.store, pc.store.load_settings(), "크롤러 PC", archive_mode=True)
    await owner.acquire()
    await owner.finish(quiesced=False)
    entered, resume = asyncio.Event(), asyncio.Event()
    request = SharedOwnership._request

    async def offline(self, action, body):
        if not entered.is_set():
            entered.set()
            await asyncio.wait_for(resume.wait(), 10)
            raise ConnectionError
        return await request(self, action, body)

    monkeypatch.setattr(SharedOwnership, "_request", offline)
    app = host_at(tmp_path, pc.settings, backend_port=0, solo=pc.solo)
    task = asyncio.create_task(app.run())
    try:
        await ready(app, task)
        await asyncio.wait_for(entered.wait(), 3)
        _write(app.owned_service, 1)
        pc.solo.start()
        await asyncio.sleep(.05)
        assert len(pc.remote.claims) == 1
        resume.set()
        await asyncio.wait_for(pc.solo.task, 15)
        assert pc.solo.result["kind"] == "saved" and pc.store.load_claim() is None
    finally:
        resume.set()
        app.shutdown()
        await asyncio.wait_for(task, 10)


async def test_lost_ack_shared_adopts_even_without_job_and_manifest(pc):
    _write(pc.service, 1)
    pc.remote.fail_commit = "after"
    await _run(pc.solo, "failed")
    pc.remote.fail_commit = None
    state = pc.lib.load()
    oid = pc.remote.head["head_object"]
    pc.lib.load_pending(state)["snapshot"]["path"].unlink()
    (pc.lib.root / "manifests" / (oid + ".json")).unlink()
    uploads = list(pc.remote.uploads)
    shared = _restart(pc.peer, pc.remote)
    assert await shared.prepare() == pc.settings.db_path
    assert not pc.lib.load()["pending"] and pc.lib.load()["base_object"] == oid
    await shared.mark_running()
    assert await shared.finish() and shared.can_release
    assert pc.remote.uploads == uploads and pc.remote.downloads == [oid]


@pytest.mark.parametrize("damaged", [True, False])
async def test_solo_rebuilds_all_packs_if_base_manifest_unavailable(pc, damaged):
    oid = pc.remote.head["head_object"]
    path = pc.lib.root / "manifests" / (oid + ".json")
    if damaged:
        path.write_bytes(b"broken")
    else:
        path.unlink()
    before = len(pc.remote.uploads)
    await _run(pc.solo, "saved")
    assert [kind for kind, _ in pc.remote.uploads[before:]] == ["pack", "snapshot"]
    assert pc.remote.head["head_object"] != oid and not pc.remote.downloads
    if damaged:
        assert path.read_bytes() == b"broken"
    await _run(pc.solo, "unchanged")


async def test_upload_cancel_frees_slot_and_later_backup_restores_on_new_pc(pc, tmp_path, monkeypatch):
    # Exercise the deployed claim/release predicates, including the known head at release.
    sql = Path("services/pc-lock-coordinator")
    queries = json.loads((sql / "queries.json").read_text(encoding="utf-8"))
    with closing(sqlite3.connect(":memory:")) as lock:
        lock.executescript((sql / "schema.sql").read_text(encoding="utf-8"))

        async def request(self, action, body):
            params = body["owner_id"], hashlib.sha256(body["proof"].encode()).hexdigest()
            if action == "claim":
                row = lock.execute(queries["claim_v2"], (*params, body["device_label"])).fetchone()
                if row is None:
                    return 409, {"holder": {"device_label": "다른 PC"}}
                return 200, {"status": "owned", "generation": row[0], "automatic_takeover": False,
                             "library": await pc.remote.library()}
            assert action == "release"
            lock.execute("INSERT OR REPLACE INTO archive_library VALUES ('crawler',:key_id,:head_revision,"
                         ":head_object,:head_kind,:head_owner_id,:head_generation,:updated_at)", pc.remote.head)
            row = lock.execute(queries["release_v2"], (*params, body["generation"], body["key_id"],
                                                       body["known_revision"])).fetchone()
            assert row is not None
            return 200, {"status": "released", "generation": row[0]}

        monkeypatch.setattr(SharedOwnership, "_request", request)
        _write(pc.service, 1)
        sent = asyncio.Event()
        upload = pc.remote.upload_object

        async def delayed(*args, **kwargs):
            await upload(*args, **kwargs)
            sent.set()
            await asyncio.sleep(60)

        with monkeypatch.context() as patch:
            patch.setattr(pc.remote, "upload_object", delayed)
            pc.solo.start()
            task = pc.solo.task
            await asyncio.wait_for(sent.wait(), 15)
            pc.solo.cancel()
            await asyncio.wait_for(task, 5)
        assert lock.execute("SELECT owner_id FROM runtime_slot").fetchone() == (None,)
        assert not pc.store.load_claim() and pc.lib.load()["pending"] is None
        await _run(pc.solo, "saved")
        password = "합성 연결 파일을 위한 긴 암호"
        export = ConnectionActions(pc.store.load_settings(),
                                   archive_credentials_provider=pc.store.load_archive_credentials)
        result = await export("connection_export", {"password": password})
        new_pc = PrivateProfileStore(tmp_path / "new-private")
        new_pc.import_profile(import_activation_profile(result["activation"].encode(), password))
        connection = new_pc.load_settings()
        manager = ManagedExecution(new_pc, connection, "크롤러 PC", archive_mode=True)
        await manager.acquire()
        settings = Settings(db_path=tmp_path / "new-data" / "archive.db")
        sync = ArchiveSync(settings, tmp_path / "new-library", new_pc, manager, connection)
        assert not settings.db_path.parent.exists()
        path = await sync.prepare()
        await sync.mark_running()
        archive = Archive(path)
        try:
            urls = {f"https://example.org/article/{i}" for i in range(2)}
            assert {row["url"] for row in archive.search("한국어 原文")} == urls
            for url in urls:
                page = archive.get(url, 10**12)
                assert page["markdown"] == f"한국어 原文 {url[-1]} 😀"
                assert OriginalStore(path).read(page["original"]) == page["markdown"].encode()
        finally:
            archive.close()
        assert await sync.finish() and await manager.finish(quiesced=sync.can_release)
        assert pc.remote.head["head_revision"] == 2 and new_pc.load_claim() is None
