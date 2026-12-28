"""Live, fenced backups with a real journal, WAL, encrypted snapshots and packs."""
import asyncio
from datetime import datetime
import hashlib
import json
import os
import sqlite3
import subprocess
import threading
from types import SimpleNamespace

import httpx
import pytest

from local_crawler import archive_bundle as core, archive_sync_bundle as codec
from local_crawler.config import Settings
from local_crawler.desktop import archive_sync, backup
from local_crawler.desktop.archive_remote import ArchiveRemoteError
from local_crawler.desktop.archive_sync import BACKUP_CONFLICT
from local_crawler.desktop.backup import Solo
from local_crawler.desktop.ownership import (
    OwnershipAuthenticationRejected, OwnershipResponseUnclear, OwnershipUnavailable, SharedOwnership,
)
from local_crawler.desktop.verified_transport import ProxyError
from local_crawler.service import CrawlerService
from test_archive_sync import SECRET, _peer, _restart, _seed
from test_archive_sync_review import _wait_conflict
from test_desktop_host import NoNetwork, host_at, ready
from test_desktop_solo import _ui, imported as _imported, private as _private

private, imported = _private, _imported


def _write(service, number):
    url = f"https://example.org/article/{number}"
    body = f"한국어 原文 {number} 😀"
    original = service.originals.save(body.encode(), "pdf", url=url)
    service.archive.save({"url": url, "title": body, "markdown": body, "engine": "test", "original": original})


@pytest.fixture
async def pc(tmp_path, private, imported, monkeypatch):
    settings = Settings(app_sharing="off", app_mcp="off", db_path=tmp_path / "data/archive.db")
    service = CrawlerService(settings, fetcher=NoNetwork())
    _write(service, 0)
    peer, remote = await _seed((settings.db_path,), tmp_path)
    private.save_settings(imported)
    private.save_archive_credentials(peer.profile.credentials)
    remote.claims, remote.releases, remote.reject = [], [], None

    async def request(self, action, body):
        assert self._archive_mode
        if action == "claim":
            assert private.load_claim().proof == body["proof"]
            remote.claims.append(body["proof"])
            if remote.reject == "busy":
                return 409, {"holder": {"device_label": "다른 PC"}}
            if remote.reject:
                raise remote.reject("synthetic secret")
            return 200, {"status": "owned", "generation": len(remote.claims),
                         "automatic_takeover": False, "library": await remote.library()}
        assert action == "release" and body["generation"] == len(remote.claims)
        assert body["known_revision"] == (remote.head["head_revision"] if remote.head else 0)
        remote.releases.append(body["generation"])
        return 200, {"status": "released", "generation": body["generation"]}

    monkeypatch.setattr(SharedOwnership, "_request", request)
    monkeypatch.setattr(archive_sync, "ArchiveRemote", lambda *_: remote)

    def reopen():
        return Solo(settings, peer.library.root, private, imported)

    try:
        yield SimpleNamespace(solo=reopen(), reopen=reopen, remote=remote, store=private, lib=peer.library,
                              settings=settings, service=service, peer=peer)
    finally:
        await service.aclose()


async def _run(solo, kind):
    assert solo.start() == {"status": "started"}
    assert solo.status()["phase"] == "preparing"
    await asyncio.wait_for(solo.task, 30)
    view = solo.status()
    assert view["phase"] == "idle" and view["done"] == view["total"] == 0
    assert view["result"]["kind"] == kind, view
    assert datetime.fromisoformat(view["result"]["at"]).tzinfo
    return view["result"]["message"]


def _restore(pc, directory):
    oid = pc.remote.head["head_object"]
    manifest = pc.lib.load_manifest(oid)
    packs = {d["pack_id"] for d in manifest["files"].values()}
    for obj in packs | {oid}:
        (directory / obj).write_bytes(pc.remote.objects[obj]["data"])
    dest = directory / "restored"
    restored = codec.restore_library(directory / oid, SECRET, dest, {obj: directory / obj for obj in packs},
                                     scratch_root=directory)
    assert restored["manifest"] == manifest
    assert not manifest["originals"]["missing_referenced"]
    with sqlite3.connect(dest / "archive.db") as db:
        rows = db.execute("SELECT title, markdown, payload FROM archive_pages ORDER BY rowid").fetchall()
        assert db.execute("SELECT COUNT(*) FROM archive_fts").fetchone()[0] == len(rows)
    for title, markdown, payload in rows:
        page = json.loads(payload)
        assert title == markdown == page["markdown"] == page["title"]
        sha = page["original"]["sha256"]
        source = core._fs(dest / "originals" / sha[:2] / (sha + ".pdf")).read_bytes()
        assert source == title.encode() and hashlib.sha256(source).hexdigest() == sha
    return [row[0] for row in rows]


async def test_consistent_wal_with_live_originals_and_later_shared_finish(pc, tmp_path, monkeypatch):
    remote, solo = pc.remote, pc.solo
    assert datetime.fromisoformat(solo.status()["last_saved_at"]).tzinfo
    initial = list(remote.uploads)
    await _run(solo, "unchanged")
    assert remote.uploads == initial and not list((pc.lib.root / "jobs").iterdir())
    stop, pinned, advanced = threading.Event(), threading.Event(), threading.Event()
    original = core._Budget.check

    def at_snapshot(self, path=None, required=0, phase=None):
        original(self, path, required, phase)
        if phase == "snapshot":
            pinned.set()
            assert advanced.wait(5)

    def write():
        for i in range(2, 1201):
            if stop.is_set():
                return i
            seen = pinned.is_set()
            _write(pc.service, i)
            if seen:
                advanced.set()
        return 1201

    _write(pc.service, 1)
    with monkeypatch.context() as patch:
        patch.setattr(core._Budget, "check", at_snapshot)
        writer = asyncio.create_task(asyncio.to_thread(write))
        try:
            await _run(solo, "saved")
        finally:
            stop.set()
            count = await writer
    assert pinned.is_set() and advanced.is_set()
    rows = await asyncio.to_thread(_restore, pc, tmp_path)
    assert 2 <= len(rows) < count
    assert rows == [f"한국어 原文 {i} 😀" for i in range(len(rows))]
    assert pc.store.load_claim() is None
    assert not list((pc.lib.root / "jobs").iterdir())
    _write(pc.service, count)
    resumed = _restart(pc.peer, remote)
    assert await resumed.prepare() == pc.settings.db_path
    await resumed.mark_running()
    await resumed.finish()
    assert not list((pc.lib.root / "jobs").iterdir())
    verify = tmp_path / "verify"
    verify.mkdir()
    assert len(await asyncio.to_thread(_restore, pc, verify)) == count + 1


@pytest.mark.parametrize("when", ["build", "upload", "before", "after"])
async def test_cancel_then_restart_rebuilds_from_live_db_and_recovers_claim(pc, tmp_path, monkeypatch, when):
    solo, remote = pc.solo, pc.remote
    _write(pc.service, 1)
    entered = asyncio.Event()
    loop = asyncio.get_running_loop()
    commit, upload = remote.commit, remote.upload_object

    def build(*args, cancel, **kwargs):
        loop.call_soon_threadsafe(entered.set)
        assert cancel.wait(8)
        raise core.BundleCancelled

    async def send(obj, **kwargs):
        await upload(obj, **kwargs)
        kwargs["progress"]({"done": 12, "total": obj["size"]})
        entered.set()
        await asyncio.sleep(60)

    async def publish(*args):
        if when == "after":
            await commit(*args)
        entered.set()
        await asyncio.sleep(60)

    with monkeypatch.context() as patch:
        if when == "build":
            patch.setattr(codec, "build_library", build)
        elif when == "upload":
            patch.setattr(remote, "upload_object", send)
        else:
            patch.setattr(remote, "commit", publish)
        solo.start()
        task = solo.task
        await asyncio.wait_for(entered.wait(), 12)
        if when == "upload":
            view = solo.status()
            assert view["phase"] == "uploading" and view["total"] > view["done"] == 12
        with pytest.raises(ProxyError) as exc:
            solo.start()
        assert exc.value.status == 409
        assert solo.cancel() == {"status": "cancelling"}
        assert solo.status()["phase"] == "cancelling" and solo.status()["done"] == 0
        await asyncio.wait_for(task, 4)
    assert solo.status()["result"]["kind"] == "cancelled"
    state = pc.lib.load()
    if when in {"build", "upload"}:
        assert remote.releases == [1] and pc.store.load_claim() is None
        assert state["pending"] is None
    else:
        assert not remote.releases and pc.store.load_claim().phase == "owned"
        assert state["phase"] == "publishing"
        pc.lib.cleanup("jobs")
        assert pc.lib.load_pending(state)["snapshot"]["path"].exists()
    _write(pc.service, 2)
    old = state["pending"] and state["pending"]["snapshot"]["object_id"]
    await _run(pc.reopen(), "saved")
    assert remote.claims[0] == remote.claims[1]
    assert pc.store.load_claim() is None and remote.releases[-1] == 2
    assert remote.head["head_object"] != old and not list((pc.lib.root / "jobs").iterdir())
    assert len(await asyncio.to_thread(_restore, pc, tmp_path)) == 3


@pytest.mark.parametrize("shared", [True, False])
async def test_lost_commit_ack_adopts_saved_manifest_without_resending(pc, shared):
    _write(pc.service, 1)
    pc.remote.fail_commit = "after"
    if shared:
        with pytest.raises(OSError):
            await pc.peer.sync.finish()
    else:
        await _run(pc.solo, "failed")
        assert pc.store.load_claim().phase == "owned"
    pc.remote.fail_commit = None
    sent = list(pc.remote.uploads)
    solo = pc.reopen()
    assert solo.status()["result"] is None
    await _run(solo, "unchanged")
    assert pc.remote.uploads == sent and len(pc.remote.commits) == 2
    state = pc.lib.load()
    assert state["base_object"] == pc.remote.head["head_object"] and state["pending"] is None
    assert pc.lib.load_manifest(state["base_object"])["database"]["archive_pages"]["count"] == 2


async def test_foreign_head_never_overwrites_local_work_and_shared_offers_choice(pc, tmp_path):
    await _run(pc.solo, "unchanged")
    other = _peer(tmp_path, "other", remote=pc.remote)
    db = await other.sync.prepare()
    await other.sync.mark_running()
    service = CrawlerService(Settings(db_path=db), fetcher=NoNetwork())
    try:
        _write(service, 1)
    finally:
        await service.aclose()
    await other.sync.finish()
    _write(pc.service, 2)
    journal = pc.lib.root / "sync.json"
    before, uploads = journal.read_bytes(), list(pc.remote.uploads)
    assert await _run(pc.solo, "failed") == BACKUP_CONFLICT
    assert pc.remote.uploads == uploads and journal.read_bytes() == before
    assert pc.store.load_claim() is None and pc.remote.releases == [1, 2]
    shared = _restart(pc.peer, pc.remote)
    task = asyncio.create_task(shared.prepare())
    try:
        await _wait_conflict(shared, task)
        conflict = pc.reopen()
        assert conflict.settings.db_path == pc.settings.db_path
        assert conflict.status()["reason"] == BACKUP_CONFLICT
        with pytest.raises(ProxyError):
            conflict.start()
        await shared.resolve_conflict("local")
        assert await task == pc.settings.db_path
    finally:
        if not task.done():
            shared.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def test_busy_credentials_network_timeout_disk_and_no_head(pc, monkeypatch):
    class NoAnswer(OwnershipUnavailable):
        def __init__(self, text):
            super().__init__(text)
            self.__context__ = TimeoutError()

    before = list(pc.remote.uploads)
    for failure, label in (("busy", "다른 PC"), (OwnershipAuthenticationRejected, "크롤러 연결 설정 복구"),
                           (OwnershipUnavailable, "인터넷"), (NoAnswer, "인터넷"), (TimeoutError, "시간")):
        pc.remote.reject = failure
        message = await _run(pc.solo, "failed")
        assert label in message and "synthetic" not in message
    pc.remote.reject = None
    with monkeypatch.context() as patch:
        def limit(*_, **__):
            raise core.BundleCancelled("synthetic secret")

        patch.setattr(archive_sync.codec, "build_library", limit)
        assert "시간" in await _run(pc.solo, "failed")
    with monkeypatch.context() as patch:
        patch.setattr(core.shutil, "disk_usage", lambda _: SimpleNamespace(free=0))
        assert "공간" in await _run(pc.solo, "failed")
    assert pc.store.load_claim() is None
    pc.remote.head = None
    assert "CRAWLER_APP_SHARING=on" in await _run(pc.solo, "failed")
    assert not pc.solo.status()["available"]
    assert pc.remote.uploads == before and pc.store.load_claim() is None


async def test_saved_copy_counts_as_saved_when_the_claim_cannot_be_given_back(pc, monkeypatch):
    answer = SharedOwnership._request

    async def request(self, action, body):
        if action == "release":
            raise OwnershipUnavailable("synthetic secret")
        return await answer(self, action, body)

    _write(pc.service, 1)
    with monkeypatch.context() as patch:
        patch.setattr(SharedOwnership, "_request", request)
        revision = pc.remote.head["head_revision"]
        await _run(pc.solo, "saved")
    assert pc.remote.head["head_revision"] == revision + 1
    assert pc.store.load_claim() is not None
    await _run(pc.solo, "unchanged")
    assert pc.store.load_claim() is None


async def test_saved_backup_retries_in_background_without_publishing(pc, monkeypatch):
    waits, proceed = asyncio.Queue(), asyncio.Event()
    online = False
    request = SharedOwnership._request

    async def pause(seconds):
        waits.put_nowait(seconds)
        await proceed.wait()
        proceed.clear()

    async def offline(self, action, body):
        if not online and (action == "release" or pc.remote.claims):
            raise OwnershipUnavailable("synthetic")
        return await request(self, action, body)

    monkeypatch.setattr(backup, "sleep", pause)
    monkeypatch.setattr(SharedOwnership, "_request", offline)
    _write(pc.service, 1)
    try:
        message = await _run(pc.solo, "saved")
        assert "저장" in message and "이 PC" in message and "계속" in message
        uploads = list(pc.remote.uploads)
        _write(pc.service, 2)
        for attempt, delay in enumerate((60, 300, 900, 3600, 3600), 1):
            assert await asyncio.wait_for(waits.get(), 2) == delay
            assert pc.store.load_claim() and pc.solo.status()["result"]["message"] == message
            online = attempt == 5
            proceed.set()
        assert await asyncio.wait_for(waits.get(), 3) == 60
        assert pc.store.load_claim().phase == "releasing" and pc.remote.releases == [2]
        assert not pc.solo.status()["release_pending"]
        proceed.set()
        async with asyncio.timeout(3):
            while pc.store.load_claim():
                await asyncio.sleep(0)
        assert pc.remote.uploads == uploads and pc.remote.releases == [2, 3]
        assert pc.solo.status()["result"]["kind"] == "saved"
        assert "계속" not in pc.solo.status()["result"]["message"]
        assert waits.empty()
    finally:
        await pc.solo.close(False)


async def test_startup_retries_without_guessing_success_and_close_waits_for_claim(pc, tmp_path, monkeypatch):
    _write(pc.service, 1)
    await _run(pc.solo, "saved")
    confirmed = pc.solo.last_saved_at
    _write(pc.service, 2)
    request = SharedOwnership._request

    async def lost_release(self, action, body):
        if action == "release":
            raise OwnershipUnavailable()
        return await request(self, action, body)

    monkeypatch.setattr(SharedOwnership, "_request", lost_release)
    with monkeypatch.context() as patch:
        patch.setattr(core.shutil, "disk_usage", lambda _: SimpleNamespace(free=0))
        assert "공간" in await _run(pc.solo, "failed")
    assert pc.store.load_claim().phase == "releasing"
    await pc.solo.close(False)
    reopened = pc.reopen()
    entered, paused, answer = asyncio.Event(), asyncio.Event(), asyncio.Event()
    calls = []

    async def offline(self, action, body):
        calls.append(action)
        if len(calls) == 1:
            raise OwnershipUnavailable()
        if action == "claim":
            entered.set()
            await asyncio.wait_for(answer.wait(), 4)
        return await request(self, action, body)

    async def pause(seconds):
        assert seconds == 60
        paused.set()

    monkeypatch.setattr(backup, "sleep", pause)
    monkeypatch.setattr(SharedOwnership, "_request", offline)
    reopened.recover()
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert paused.is_set() and calls == ["claim", "claim"]
        assert reopened.status()["result"] is None and reopened.status()["release_pending"]
        assert reopened.last_saved_at == confirmed
        app = host_at(tmp_path, pc.settings, backend_port=0, solo=reopened)
        assert any("권한" in text and "계속" in text for text in app.status()["banners"])
        asyncio.get_running_loop().call_later(.05, answer.set)
        await asyncio.wait_for(reopened.close(False), 3)
    finally:
        answer.set()
    assert calls == ["claim", "claim", "release"] and pc.store.load_claim().phase == "releasing"
    assert reopened.result is None and pc.remote.head["head_revision"] == 2
    fresh = pc.reopen()
    fresh.recover()
    await asyncio.wait_for(fresh._recovery, 4)
    assert calls[3:] == ["claim", "release"] and pc.store.load_claim() is None
    assert fresh.result is None and pc.remote.head["head_revision"] == 2


async def test_shutdown_timeout_preserves_proof_without_cancelling_claim(pc, monkeypatch):
    prior = pc.store.prepare_claim()
    entered, answer = asyncio.Event(), asyncio.Event()
    request = SharedOwnership._request

    async def delayed(self, action, body):
        if action == "claim":
            entered.set()
            await asyncio.wait_for(answer.wait(), 4)
        return await request(self, action, body)

    monkeypatch.setattr(SharedOwnership, "_request", delayed)
    pc.solo.recover()
    try:
        await asyncio.wait_for(entered.wait(), 3)
        await asyncio.wait_for(pc.solo.close(True), 2)
        assert not pc.solo._recovery.done() and pc.store.load_claim() == prior
    finally:
        answer.set()
        await asyncio.wait_for(pc.solo._recovery, 4)
    assert pc.store.load_claim().proof == prior.proof and pc.remote.releases == [1]
    fresh = pc.reopen()
    fresh.recover()
    await asyncio.wait_for(fresh._recovery, 4)
    assert pc.store.load_claim() is None and pc.remote.releases == [1, 2]


async def test_locked_claim_at_startup_is_retried_without_manual_backup(pc, monkeypatch):
    pc.store.prepare_claim()
    read = pc.store.load_claim
    locked = True

    def read_claim():
        if locked:
            raise PermissionError
        return read()

    monkeypatch.setattr(pc.store, "load_claim", read_claim)
    monkeypatch.setattr(backup, "_RECOVERY_DELAYS", (.01,))
    pc.solo.recover()
    locked = False
    assert pc.solo.status()["release_pending"]
    await asyncio.wait_for(pc.solo._recovery, 3)
    assert read() is None and pc.remote.releases == [1, 2] and pc.solo.result is None


@pytest.mark.parametrize("lost_answer", [False, True])
async def test_server_confirmation_survives_journal_failure_and_repairs_on_restart(pc, monkeypatch, lost_answer):
    _write(pc.service, 1)
    write = pc.solo.library._write
    commit = pc.remote.commit
    stamp = "2026-12-28T02:03:04+00:00"

    async def publish(*args):
        await commit(*args)
        pc.remote.head["updated_at"] = stamp
        if lost_answer:
            raise ConnectionError
        return await pc.remote.library()

    def full(path, data, **kwargs):
        if path.name == "sync.json" and json.loads(data)["base_revision"] == 2:
            raise OSError(28, "disk full")
        return write(path, data, **kwargs)

    monkeypatch.setattr(pc.solo.library, "_write", full)
    monkeypatch.setattr(pc.remote, "commit", publish)
    if lost_answer:
        monkeypatch.setattr(backup, "_RECOVERY_DELAYS", (.01,))
        await _run(pc.solo, "failed")
        await asyncio.wait_for(pc.solo._recovery, 4)
    else:
        await _run(pc.solo, "saved")
    assert pc.solo.result["kind"] == "saved" and pc.remote.head["head_revision"] == 2
    assert pc.solo.last_saved_at == stamp
    assert pc.remote.releases == [2 if lost_answer else 1] and pc.store.load_claim() is None
    assert pc.lib.load()["phase"] == "publishing"
    before = list(pc.remote.uploads)
    fresh = pc.reopen()
    fresh.recover()
    await asyncio.wait_for(fresh._recovery, 4)
    assert pc.lib.load()["base_revision"] == 2 and not pc.lib.load()["pending"]
    assert pc.store.load_claim() is None and pc.remote.uploads == before
    assert pc.reopen().last_saved_at == stamp


async def test_previous_confirmation_cannot_report_unsent_edits_as_saved(pc, monkeypatch):
    _write(pc.service, 1)
    save = pc.solo.library.save

    def blocked(state):
        if state["base_revision"] == 2:
            raise backup.LibraryError
        save(state)

    with monkeypatch.context() as patch:
        patch.setattr(pc.solo.library, "save", blocked)
        await _run(pc.solo, "saved")
        before = list(pc.remote.uploads)
        _write(pc.service, 2)
        message = await _run(pc.solo, "failed")
        assert "이전 백업" in message and "아직" in message
        assert pc.remote.uploads == before and pc.store.load_claim() is None
        assert pc.lib.load()["phase"] == "publishing"
        assert pc.lib.load_manifest(pc.remote.head["head_object"])["database"]["archive_pages"]["count"] == 2
    await _run(pc.solo, "saved")
    assert pc.lib.load_manifest(pc.remote.head["head_object"])["database"]["archive_pages"]["count"] == 3


async def test_journal_replace_survives_a_short_windows_reader(pc, monkeypatch):
    replace = os.replace
    attempts = []

    def locked(source, target):
        if str(target).endswith("sync.json"):
            attempts.append(target)
            if len(attempts) == 1:
                error = PermissionError()
                error.winerror = 5
                raise error
        replace(source, target)

    _write(pc.service, 1)
    monkeypatch.setattr(os, "replace", locked)
    await _run(pc.solo, "saved")
    assert len(attempts) == 3 and pc.lib.load()["base_revision"] == 2
    assert pc.remote.releases == [1] and pc.store.load_claim() is None


@pytest.mark.parametrize("resume", ["background", "restart", "button"])
async def test_unanswered_claim_followed_by_one_quiet_check(pc, monkeypatch, resume):
    request = SharedOwnership._request
    late, waiting = [], asyncio.Queue()
    proceed = asyncio.Event()

    async def timeout(self, action, body):
        if action == "claim" and not late:
            late.append(body)
            raise OwnershipUnavailable()
        return await request(self, action, body)

    async def pause(seconds):
        waiting.put_nowait(seconds)
        await proceed.wait()

    monkeypatch.setattr(SharedOwnership, "_request", timeout)
    monkeypatch.setattr(backup, "sleep", pause)
    _write(pc.service, 1)
    await _run(pc.solo, "failed")
    assert await asyncio.wait_for(waiting.get(), 2) == 60
    app = pc.solo
    if resume == "restart":
        await app.close(False)
        app = pc.reopen()
    message = await _run(app, "saved")
    assert "계속" not in message and not app.status()["release_pending"]
    assert pc.remote.releases == [1] and pc.store.load_claim().proof == late[0]["proof"]
    assert await asyncio.wait_for(waiting.get(), 2) == 60
    uploads = list(pc.remote.uploads)
    # The unanswered request takes effect after the server has already released generation 1.
    pc.remote.claims.append(late[0]["proof"])
    if resume == "button":
        await _run(app, "unchanged")
    else:
        if resume == "restart":
            await app.close(False)
            app = pc.reopen()
            app.recover()
        else:
            proceed.set()
        await asyncio.wait_for(app._recovery, 4)
    assert pc.remote.releases == [1, 3] and pc.store.load_claim() is None
    assert pc.remote.uploads == uploads and waiting.empty()


async def test_close_stops_cleanup_after_save_and_returns_claim(pc, monkeypatch):
    _write(pc.service, 1)
    loop, entered = asyncio.get_running_loop(), asyncio.Event()
    stopped = []

    def cleanup(area, *, cancel):
        if area == "jobs" and pc.solo._sync.saved:
            loop.call_soon_threadsafe(entered.set)
            stopped.append(cancel.wait(2))

    monkeypatch.setattr(pc.solo.library, "cleanup", cleanup)
    pc.solo.start()
    await asyncio.wait_for(entered.wait(), 15)
    await asyncio.wait_for(pc.solo.close(False), 4)
    assert stopped == [True] and pc.solo.result["kind"] == "saved" and pc.remote.releases == [1]


def test_archive_key_redacted(pc, tmp_path):
    app = host_at(tmp_path, pc.settings, backend_port=0, solo=pc.solo)
    assert app.redactor.clean("자료 " + SECRET) == "자료 [redacted]"


async def test_upload_message_distinguishes_bad_answers_and_local_files(pc, monkeypatch):
    _write(pc.service, 1)

    async def fail(obj, **kwargs):
        if error is OSError:
            try:
                raise OSError("synthetic path")
            except OSError:
                raise ArchiveRemoteError("synthetic") from None
        raise error("synthetic")

    monkeypatch.setattr(pc.remote, "upload_object", fail)
    for error, label in ((OwnershipResponseUnclear, "응답"), (ArchiveRemoteError, "응답"), (OSError, "파일")):
        message = await _run(pc.solo, "failed")
        assert label in message and "인터넷" not in message and "synthetic" not in message
        assert pc.store.load_claim() is None


async def test_close_during_snapshot_waits_for_local_database(pc, monkeypatch):
    opened, release = threading.Event(), threading.Event()
    handles = []

    def snapshot(path, *args, cancel, **kwargs):
        db = sqlite3.connect(path)
        try:
            handles.append(db)
            opened.set()
            assert cancel.wait(5)
            release.wait(1)
        finally:
            db.close()
        raise core.BundleCancelled

    monkeypatch.setattr(codec, "build_library", snapshot)
    pc.solo.start()
    task = pc.solo.task
    try:
        assert await asyncio.to_thread(opened.wait, 10)
        await pc.solo.close(system_shutdown=True)
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            _ = handles[0].in_transaction
    finally:
        release.set()
        await asyncio.wait_for(task, 5)


async def test_close_during_backup_never_waits_for_network(pc, tmp_path, monkeypatch):
    opened, interrupted, entered = threading.Event(), asyncio.Event(), asyncio.Event()
    app = host_at(tmp_path, pc.settings, backend_port=0, solo=pc.solo, browser_opener=lambda _: opened.wait(20))
    app.open_mode = "default"
    task = asyncio.create_task(app.run())

    async def hang(*args, **kwargs):
        entered.set()
        try:
            await asyncio.sleep(60)
        finally:
            interrupted.set()

    monkeypatch.setattr(pc.remote, "upload_object", hang)
    try:
        await ready(app, task)
        assert not pc.remote.claims
        _write(app.owned_service, 3)
        async with httpx.AsyncClient(trust_env=False) as client:
            ui, headers = await _ui(app, client)
            start = await client.post(ui + "backup_start", headers=headers, json={})
            assert start.json() == {"status": "started"}
            await asyncio.wait_for(entered.wait(), 12)
            assert (await client.post(ui + "backup_start", headers=headers, json={})).status_code == 409
            assert (await client.post(ui + "status", headers=headers, json={})).json()["status"] == "ready"
            assert (await client.post(ui + "shutdown", headers=headers, json={})).status_code == 200
            # Cancellation reaches the backup even while the opener still has control.
            await asyncio.wait_for(interrupted.wait(), 2)
            opened.set()
            await asyncio.wait_for(task, 4)
    finally:
        opened.set()
        app.shutdown()
        if not task.done():
            await asyncio.wait_for(task, 5)
    assert pc.lib.load()["pending"] is None and pc.remote.releases == [1]
    assert pc.store.load_claim() is None


def test_newly_published_temporary_is_relisted_without_hiding_damaged_files(tmp_path, monkeypatch):
    root = tmp_path / "originals"
    digest = hashlib.sha256(b"synthetic").hexdigest()
    shard = root / digest[:2]
    shard.mkdir(parents=True)
    pending = shard / ".original-abc_0123"
    pending.write_bytes(b"synthetic")
    final = shard / (digest + ".pdf")
    original = core._original_entry

    def publish(path):
        if path == pending:
            pending.rename(final)
        return original(path)

    monkeypatch.setattr(core, "_original_entry", publish)
    budget = core._Budget(None, None, 5, 0)
    temps = []
    assert core._inventory(root, budget, temporaries=temps) == {
        f"originals/{shard.name}/{final.name}": {"size": 9, "sha256": digest}}
    assert not temps
    final.write_bytes(b"damaged")
    with pytest.raises(core.BundleError, match="digest"):
        core._inventory(root, budget, temporaries=[])


def test_posix_unlink_between_scan_and_private_copy_is_retried(tmp_path, monkeypatch):
    root = tmp_path / "originals"
    sha = hashlib.sha256(b"synthetic").hexdigest()
    shard = root / sha[:2]
    shard.mkdir(parents=True)
    path = shard / (sha + ".pdf")
    temp = shard / ".original-abc_0123"
    path.write_bytes(b"synthetic")
    os.link(path, temp)
    original = core._copy_original_alias

    def finish(*args):
        temp.unlink()
        return original(*args)

    monkeypatch.setattr(core, "_copy_original_alias", finish)
    temps, copies = [], {}
    files = core._inventory(root, core._Budget(None, None, 5, 0), work=tmp_path, source_copies=copies, temporaries=temps)
    assert len(files) == 1 and not copies and not temps
    os.link(path, tmp_path / "foreign.pdf")
    with pytest.raises(core.BundleError, match="hard links"):
        core._inventory(root, core._Budget(None, None, 5, 0), work=tmp_path, source_copies={}, temporaries=[])


def test_live_scan_has_a_retry_bound(tmp_path, monkeypatch):
    root = tmp_path / "originals"
    shard = root / "01"
    shard.mkdir(parents=True)
    (shard / ".original-abcd1234").touch()
    calls = []

    def vanish(path):
        calls.append(path)
        raise FileNotFoundError

    monkeypatch.setattr(core, "_original_entry", vanish)
    with pytest.raises(core.BundleError, match="settle"):
        core._inventory(root, core._Budget(None, None, 5, 0), temporaries=[])
    assert 1 < len(calls) < 20


@pytest.mark.parametrize("stop", ["settled", "deadline", "cancel"])
def test_busy_shard_waits_for_publication_inside_budget(tmp_path, monkeypatch, stop):
    root = tmp_path / "originals"
    data = "한국어 原文".encode()
    digest = hashlib.sha256(data).hexdigest()
    shard = root / digest[:2]
    shard.mkdir(parents=True)
    pending = shard / ".original-abc_0123"
    pending.write_bytes(data)
    final = shard / (digest + ".pdf")
    pauses, cancelled = [], threading.Event()
    original = core._original_entry

    def publish(seconds):
        pauses.append(seconds)
        if stop == "cancel":
            cancelled.set()
        elif len(pauses) == 7:
            pending.rename(final)

    def busy(path):
        if path == pending:
            raise FileNotFoundError
        return original(path)

    monkeypatch.setattr(core, "_original_entry", busy)
    monkeypatch.setattr(core, "time", SimpleNamespace(monotonic=lambda: sum(pauses), sleep=publish))
    budget = core._Budget(cancelled, None, .001 if stop == "deadline" else 2, 0)
    if stop == "settled":
        assert core._inventory(root, budget) == {
            f"originals/{shard.name}/{final.name}": {"size": len(data), "sha256": digest}}
        assert len(pauses) == 7 and 0 < pauses[0] < pauses[-1] <= .1 and pauses == sorted(pauses)
    else:
        with pytest.raises(core.BundleCancelled):
            core._inventory(root, budget)
        assert len(pauses) == 1 and sum(pauses) <= budget.deadline


async def test_disposable_files_only_in_own_work_and_job_directories(pc, tmp_path):
    root = pc.lib.root
    scratch = root / "scratch"
    job = pc.lib.new_job()[1]
    stage = core._private_directory(job)
    (stage / "object").write_bytes(b"old")
    (job / ("1" * 32 + ".lrc-pack")).touch()
    work = core._private_directory(scratch)
    for name in ("archive.db", "archive.db-shm", "archive.db-wal", "2" * 32 + ".encrypted", ".original-copy-abcdefgh"):
        (work / name).touch()
    outside = tmp_path / "outside"
    outside.mkdir()
    untouched = [outside / "archive.db", scratch / "archive.db", root / "objects" / ("4" * 32 + ".object"),
                 root / "versions" / "archive.db", root / "manifests" / ("5" * 32 + ".json"),
                 pc.lib.new_job()[1] / "memo.txt", root / "jobs" / "readme"]
    for path in untouched:
        path.write_bytes(b"keep")
    hardlink = pc.lib.new_job()[1] / ("6" * 32 + ".lrc-snapshot")
    os.link(untouched[0], hardlink)
    await _run(pc.solo, "unchanged")
    assert not work.exists() and not job.exists()
    assert all(path.read_bytes() == b"keep" for path in [*untouched, hardlink])
    assert pc.lib.load_manifest(pc.remote.head["head_object"])
    later = core._private_directory(scratch)
    (later / "archive.db").touch()
    stage = later / "archive/originals/aa"
    stage.mkdir(parents=True)
    (later / "archive/archive.db").touch()
    core._fs(stage / ("a" * 64 + ".pdf")).touch()
    shared = _restart(pc.peer, pc.remote)
    await shared.prepare()
    await shared.mark_running()
    assert await shared.finish() and not later.exists()


async def test_cleanup_never_descends_through_a_junction_or_symlink(pc, tmp_path):
    keep = tmp_path / "outside"
    keep.mkdir()
    (keep / "archive.db").write_bytes(b"keep")
    (keep / ("4" * 32 + ".lrc-pack")).write_bytes(b"keep")
    for area, name in [("scratch", ".lrc-bundle-abcdef01"), ("jobs", "2" * 32)]:
        link = pc.lib.root / area / name
        if os.name == "nt":
            subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(link), str(keep)],
                           capture_output=True, check=True, timeout=10)
        else:
            link.symlink_to(keep, target_is_directory=True)
        pc.lib.cleanup(area)
        assert link.is_dir() and len(list(keep.iterdir())) == 2


@pytest.mark.parametrize("restart", ["solo", "shared"])
async def test_failed_shared_local_choice_does_not_mix_in_foreign_sidecars(pc, tmp_path, monkeypatch, restart):
    # Both PCs acquired the same bytes from different URLs before first sync.
    remote = pc.remote
    peer = _peer(tmp_path, "local", remote=remote)
    settings = Settings(db_path=peer.db, app_sharing="off")
    service = CrawlerService(settings, fetcher=NoNetwork())
    ref = service.originals.save("한국어 原文 0 😀".encode(), "pdf", url="https://other.example/file")
    service.archive.save({"url": "https://other.example/file", "title": "local", "markdown": "local",
                          "engine": "test", "original": ref})
    await service.aclose()
    task = asyncio.create_task(peer.sync.prepare())
    interrupted = []
    upload = remote.upload_object

    async def observe(*args, **kwargs):
        interrupted.append(peer.library.load())
        await upload(*args, **kwargs)

    monkeypatch.setattr(remote, "upload_object", observe)
    try:
        await _wait_conflict(peer.sync, task)
        remote.fail_commit = "before"
        with pytest.raises(OSError):
            await peer.sync.resolve_conflict("local")
        with pytest.raises(archive_sync.ArchiveSyncError):
            await task
    finally:
        if not task.done():
            peer.sync.cancel()
            await asyncio.gather(task, return_exceptions=True)
    remote.fail_commit = None
    if restart == "shared":
        # A power cut during the first upload has no chance to run exception handlers.
        peer.library.save(interrupted[0])
        sync = _restart(peer, remote)
        assert await sync.prepare() == peer.db
        assert remote.head["head_object"] == interrupted[0]["pending"]["snapshot"]["object_id"]
        await sync.mark_running()
        assert await sync.finish() and sync.can_release
    else:
        solo = Solo(settings, peer.library.root, pc.store, pc.store.load_settings())
        await _run(solo, "saved")
    latest = peer.library.load_manifest(remote.head["head_object"])["files"]
    assert latest.keys() == core._inventory(peer.db.parent / "originals", core._Budget(None, None, 5, 0)).keys()


async def test_old_build_abandoned_with_claim_and_partial_job(pc):
    from local_crawler.desktop.managed import ManagedExecution
    before = list(pc.remote.uploads)
    assert pc.solo.start() == {"status": "started"}
    task = pc.solo.task
    pc.solo.cancel()
    await task
    assert not pc.remote.claims and pc.solo.result["kind"] == "cancelled"
    owner = ManagedExecution(pc.store, pc.store.load_settings(), "크롤러 PC", archive_mode=True)
    await owner.acquire()
    assert not await owner.finish(quiesced=False)
    abandoned = core._private_directory(pc.lib.root / "scratch")
    (abandoned / "archive.db").touch()
    partial = pc.lib.new_job()[1]
    (partial / ("a" * 32 + ".lrc-pack")).touch()
    await _run(pc.reopen(), "unchanged")
    assert pc.remote.uploads == before and not abandoned.exists() and not partial.exists()
    assert pc.remote.claims[0] == pc.remote.claims[1] and pc.remote.releases == [2]
