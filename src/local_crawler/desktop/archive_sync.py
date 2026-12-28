"""Fenced publication of one archive across installed Windows apps.

A pending publication is durable before upload. An uncertain commit retains
the claim and every local version. A timestamp never determines a revision.
"""
from __future__ import annotations

import asyncio
from contextlib import closing, suppress
import os
from pathlib import Path
import sqlite3
import threading
import time

from .. import archive_bundle as core
from .. import archive_sync_bundle as codec
from ..archive_key import archive_key_id, generate_archive_key
from .archive_remote import ArchiveRemote
from .identity import project_fingerprint
from .library import LibraryStore
from .profile import ArchiveCredentials


class ArchiveSyncError(ValueError):
    """User-facing status without keys, proofs, paths or remote response text."""


BACKUP_CONFLICT = ("온라인 보관함에 이 PC에 없는 새 자료가 있어 백업하지 않았습니다. 두 자료 모두 그대로 있습니다. "
                   "CRAWLER_APP_SHARING=on으로 앱을 열면 사용할 자료를 고를 수 있습니다.")
BACKUP_SETUP = ("온라인 백업을 사용하려면 CRAWLER_APP_SHARING=on으로 앱을 열어 "
                "공유 보관함과 열쇠를 먼저 준비해 주세요.")


class ArchiveSyncInterrupted(ArchiveSyncError):
    """The cancellation token or overall sync deadline was reached."""


class BackupUnavailable(ArchiveSyncError):
    """The user must first reconcile or initialize the shared archive."""


class ArchiveSync:
    def __init__(self, settings, root, profile_store, manager, connection, *, seed=False,
                 remote=None, library=None, clock=time.monotonic):
        self.settings, self.profile, self.manager = settings, profile_store, manager
        self.library = library or LibraryStore(Path(root), settings.db_path,
                                                project_fingerprint(settings.db_path))
        self.remote = remote or ArchiveRemote(connection, manager.claim_context)
        self.seed = seed
        self._clock = clock
        self._cancel = threading.Event()
        self._files = set()
        self._deadline = None
        self._view = {"phase": "preparing", "message": "공유 보관함을 준비하고 있어요.",
                      "done": 0, "total": 0, "conflict": False}
        self.state = None
        self.secret = None
        self.can_release = False
        self._conflict_head = None
        self._conflict_manifest = None
        self._choice = asyncio.Event()
        self._choice_busy = False
        self._choice_error = False
        self._prepared = False
        self._running = False
        self._unpublished_original_count = 0

    def status(self):
        return {**self._view, "unpublished_original_count": self._unpublished_original_count}

    def cancel(self):
        self._cancel.set()
        self._choice.set()

    def _show(self, phase, message, *, conflict=False):
        self._view = {"phase": phase, "message": message, "done": 0, "total": 0,
                      "conflict": conflict}

    def _progress(self, value):
        # Codec callbacks run in a worker thread. Replace the whole tiny view.
        if value.get("phase") == "unpublished_temporaries":
            count = value.get("done")
            if type(count) is int and 0 <= count <= 1024:
                self._unpublished_original_count = count
            return
        self._view = {**self._view, "done": value.get("done", 0),
                      "total": value.get("total", 0)}

    def _check(self):
        if self._cancel.is_set() or (self._deadline is not None and self._clock() >= self._deadline):
            raise ArchiveSyncInterrupted("보관함 준비 또는 저장이 중단됐어요. 이 PC의 자료와 실행 권한을 보존합니다.")

    async def drain_files(self):
        """Wait only for local workers, which check cancellation and their own deadlines."""
        if self._files:
            await asyncio.wait(self._files)

    async def _worker(self, function, *args, **kwargs):
        """Do not release the app mutex while a cancelled file worker lives."""
        task = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
        self._files.add(task)
        task.add_done_callback(self._files.discard)
        try:
            result = await asyncio.shield(task)
        except asyncio.CancelledError:
            self._cancel.set()
            while not task.done():
                with suppress(asyncio.CancelledError, Exception):
                    await asyncio.shield(task)
            with suppress(BaseException):
                task.result()
            raise
        return result

    async def _cpu(self, function, *args, **kwargs):
        self._check()
        result = await self._worker(function, *args, **kwargs)
        self._check()
        return result

    def _options(self):
        remaining = max(1, (self._deadline or self._clock() + 7200) - self._clock())
        return {"scratch_root": self.library.root / "scratch", "cancel": self._cancel,
                "progress": self._progress, "timeout": min(7200, remaining)}

    def _pending_options(self):
        return {key: self._options()[key] for key in ("cancel", "timeout")}

    def _save(self, **changes):
        state = {**self.state, **changes}
        self.library.save(state)
        self.state = state

    def _allow_release(self, head):
        self.manager.set_archive_release(None if head is None else head["key_id"],
                                         0 if head is None else head["head_revision"])
        self.can_release = True

    def _hold(self):
        self.can_release = False
        self.manager.clear_archive_release()

    @staticmethod
    def _same(head, revision, object_id):
        return (head is not None and head["head_revision"] == revision
                and head["head_object"] == object_id)

    @staticmethod
    def _has_data(db, *, cancel=None, timeout=900):
        """Only inspect an existing archive read-only; never create an empty DB."""
        budget = core._Budget(cancel, None, timeout, 0)
        budget.check()
        path = core._normal(db)
        # LibraryStore already checks the complete lexical configured path.
        # A fresh Windows workspace need not contain its data/ directory yet.
        nearest = path
        while not core._fs(nearest).exists():
            budget.check()
            if nearest == nearest.parent:
                raise ArchiveSyncError("보관함이 있는 드라이브를 확인할 수 없어 시작을 멈췄어요.")
            nearest = nearest.parent
        core._safe_path(nearest, directory=core._fs(nearest).is_dir(), local=True)
        if not core._fs(path).exists():
            return ArchiveSync._has_originals(path.parent / "originals", budget)
        else:
            core._safe_path(path, local=True)
            with closing(sqlite3.connect(core._sqlite_uri(path, "ro"), uri=True, timeout=5)) as db:
                db.set_progress_handler(lambda: (budget.check() or 0), 1000)
                names = core._schema(db)
                for name in ("archive_pages", "archive_pdf_visual", "news_items", "news_state", "news_checks"):
                    if name in names and db.execute(f'SELECT 1 FROM "{name}" LIMIT 1').fetchone():
                        return True
        return ArchiveSync._has_originals(path.parent / "originals", budget)

    @staticmethod
    def _has_originals(originals, budget):
        """A shard or an unpublished acquisition is not populated seed data."""
        if not os.path.lexists(core._fs(originals)):
            return False
        core._safe_path(originals, directory=True, local=True)
        found = False
        count = 0
        with os.scandir(core._fs(originals)) as shards:
            for shard in shards:
                budget.check()
                if len(shard.name) != 2 or any(c not in "0123456789abcdef" for c in shard.name):
                    raise ArchiveSyncError("원본 보관함의 파일 구조를 확인하지 못했어요.")
                parent = core._safe_path(core._normal(shard.path), directory=True, local=True)
                with os.scandir(core._fs(parent)) as files:
                    for item in files:
                        budget.check()
                        count += 1
                        if count > core._MAX_FILES:
                            raise ArchiveSyncError("원본 파일 수가 준비 검사 한도를 넘었습니다.")
                        name = f"originals/{shard.name}/{item.name}"
                        if not core._valid_name(name) and not core._ORIGINAL_TEMP.fullmatch(name):
                            raise ArchiveSyncError("원본 보관함의 파일 구조를 확인하지 못했어요.")
                        info = core._original_entry(core._normal(item.path))
                        if core._valid_name(name) and not name.endswith(".json") and info.st_size:
                            found = True
        return found

    async def _build(self, previous):
        job_id, folder = self.library.new_job()
        result = await self._cpu(codec.build_library, self.library.active_db(self.state),
                                 folder, self.secret, previous=previous, **self._options())
        return job_id, result

    async def _cached_object(self, object_id, kind):
        self._check()
        metadata = await self.remote.object_metadata(object_id, cancel=self._cancel)
        obj = metadata["object"]
        if obj["state"] != "sealed" or obj["kind"] != kind or obj["key_id"] != archive_key_id(self.secret):
            raise ArchiveSyncError("공유 보관함의 객체 연결을 확인하지 못했어요. 자료를 바꾸지 않았습니다.")
        path = self.library.object_path(object_id)
        if core._fs(path).exists():
            details = await self._cpu(core._hash_file, path,
                                      core._Budget(self._cancel, None, 7200, 0))
            if details != {"size": obj["total_size"], "sha256": obj["sha256"]}:
                raise ArchiveSyncError("이 PC의 보관함 캐시가 손상됐어요. 기존 파일을 보존하고 복구를 기다립니다.")
        else:
            await self.remote.download_object(object_id, path, cancel=self._cancel,
                                              progress=self._progress)
        self._check()
        return path

    async def _stage(self, head):
        self._show("downloading", "다른 PC에서 저장한 최신 자료를 가져오고 있어요.")
        snapshot = await self._cached_object(head["head_object"], "snapshot")
        manifest = await self._cpu(codec.inspect_library, snapshot, self.secret, **self._options())
        packs = {}
        for pack_id in sorted({item["pack_id"] for item in manifest["files"].values()}):
            packs[pack_id] = await self._cached_object(pack_id, "pack")
        version, destination = self.library.new_version()
        active = self.library.active_db(self.state)
        cached_roots = ()
        if core._fs(active.parent).exists():
            cached_roots = (core._safe_path(active.parent, directory=True, local=True),)
        restored = await self._cpu(codec.restore_library, snapshot, self.secret, destination,
                                   packs, cached_roots=cached_roots, **self._options())
        if restored["manifest"] != manifest:
            raise ArchiveSyncError("가져온 보관함의 검증 결과가 일치하지 않습니다.")
        await self._cpu(self.library.save_manifest, head["head_object"], manifest)
        return version, manifest

    def _adopt(self, head, *, active=None, phase="clean"):
        self._save(active=self.state["active"] if active is None else active,
                   key_id=head["key_id"], base_revision=head["head_revision"],
                   base_object=head["head_object"], phase=phase, pending=None, conflict=None)

    async def _publish(self, job_id, publication, expected_revision, *, base_head=None):
        pending = await self._cpu(self.library.make_pending, publication, job_id, expected_revision,
                                  **self._pending_options())
        base = {} if base_head is None else {
            "key_id": base_head["key_id"], "base_revision": base_head["head_revision"],
            "base_object": base_head["head_object"]}
        # Keep the old conflict durable through every cancellable file/hash step.
        # The new base and its resumable publication become visible together.
        self._save(**base, phase="publishing", pending=pending, conflict=None)
        self._hold()
        return await self._send_pending(publication, expected_revision)

    async def _send_pending(self, publication, expected_revision):
        self._show("uploading", "이 PC의 새 자료를 안전하게 저장하고 있어요. 완료되면 PC를 바꿀 수 있어요.")
        try:
            for obj in [*publication["packs"], publication["snapshot"]]:
                self._check()
                self._progress({"done": 0, "total": obj["size"]})
                await self.remote.upload_object(obj, key_id=archive_key_id(self.secret),
                                                 cancel=self._cancel, progress=self._progress)
            self._check()
            head = await self.remote.commit(publication["snapshot"]["object_id"],
                                            archive_key_id(self.secret), expected_revision,
                                            publication["pack_ids"])
            self._check()
            if not self._same(head, expected_revision + 1, publication["snapshot"]["object_id"]):
                raise ArchiveSyncError("공유 보관함의 저장 완료 응답을 확인하지 못했어요.")
            await self._cpu(self.library.save_manifest, head["head_object"], publication["manifest"])
            self._adopt(head)
            return head
        except BaseException:
            # The head may have committed even when its response was lost.
            self._save(phase="pending")
            self._hold()
            raise

    async def _conflict(self, head):
        self._hold()
        self._save(phase="conflict", pending=None, conflict={"remote_revision": head["head_revision"],
                                              "remote_object": head["head_object"], "version": None})
        version, manifest = await self._stage(head)
        self._save(conflict={"remote_revision": head["head_revision"],
                             "remote_object": head["head_object"], "version": version})
        self._conflict_head, self._conflict_manifest = head, manifest
        self._show("conflict", "두 PC의 자료가 달라요. 두 판본을 모두 보존했습니다. 사용할 판본을 선택해 주세요.",
                   conflict=True)
        self._choice_error = False
        self._choice.clear()
        while not self._choice.is_set():
            self._check()
            try:
                await asyncio.wait_for(self._choice.wait(), .25)
            except TimeoutError:
                pass
        self._check()
        if self._choice_error:
            raise ArchiveSyncError("선택한 보관함을 게시하지 못했어요. 두 판본과 미완 작업을 보존했습니다. 다시 열어 이어 주세요.")

    async def resolve_conflict(self, choice):
        if (choice not in {"remote", "local"} or self._choice_busy
                or self._view["phase"] != "conflict" or self._conflict_head is None):
            raise ArchiveSyncError("지금 선택할 보관함 충돌이 없습니다.")
        self._check()
        self._choice_busy = True
        try:
            head = await self.remote.library()
            if head != self._conflict_head:
                raise ArchiveSyncError("공유 보관함이 바뀌어 선택을 적용하지 않았어요. 이 PC에서 다시 열어주세요.")
            if choice == "remote":
                self._adopt(head, active=self.state["conflict"]["version"])
            else:
                self._show("preparing", "이 PC 판본을 새 최신본으로 준비하고 있어요.")
                # The user selected the entire local version. First-acquisition
                # sidecars have fixed document names but can legitimately differ
                # between versions; the remote copy remains in its staged version
                # and immutable objects. Do not apply its bytes as merge rules.
                job, result = await self._build(None)
                if result["changed"]:
                    head = await self._publish(job, result, head["head_revision"], base_head=head)
                else:
                    self._adopt(head)
            self._conflict_head = self._conflict_manifest = None
            self._choice.set()
        except BaseException:
            if self.state["phase"] == "conflict":
                self._show("conflict", "선택을 적용하지 못했어요. 두 판본은 보존되어 있습니다. 다시 선택하거나 앱을 종료해 주세요.",
                           conflict=True)
            else:
                # A publication may have committed while its ACK was lost. Do
                # not offer the old remote choice or discard the pending job.
                self._choice_error = True
                self._choice.set()
                self._show("pending", "선택한 판본의 저장을 확인하지 못했어요. 이 PC에서 다시 열어 이어 주세요.")
            raise
        finally:
            self._choice_busy = False

    async def prepare(self):
        if self._prepared:
            raise ArchiveSyncError("보관함 준비를 중복 실행할 수 없습니다.")
        self._deadline = self._clock() + 7200
        self._hold()
        self.state = self.library.load()
        credentials = self.profile.load_archive_credentials()
        head = await self.remote.library()
        self._check()
        if credentials is not None and self.seed and credentials.role == "replica":
            raise ArchiveSyncError("다른 PC에서 가져온 보관함을 최초 게시본으로 지정할 수 없습니다.")
        if head is None:
            if self.state["base_revision"] or self.state["phase"] == "conflict":
                raise ArchiveSyncError("이전에 저장한 공유 보관함이 보이지 않아 시작을 멈췄어요.")
            if credentials is None:
                if not self.seed:
                    if self.state["phase"] == "clean":
                        self._allow_release(None)
                    raise ArchiveSyncError("최초 자료가 있는 PC에서 공유 보관함을 먼저 준비해 주세요.")
                if not await self._cpu(self._has_data, self.settings.db_path, **self._pending_options()):
                    self._allow_release(None)
                    raise ArchiveSyncError("최초 게시할 자료가 없습니다. 빈 보관함을 정본으로 만들지 않았어요.")
                credentials = ArchiveCredentials(generate_archive_key(), "seed_candidate")
                self.profile.save_archive_credentials(credentials)
            if credentials.role != "seed_candidate":
                if self.state["phase"] == "clean":
                    self._allow_release(None)
                raise ArchiveSyncError("최초 자료 PC의 공유 준비가 끝난 뒤 다시 열어주세요.")
            if (self.state["key_id"] not in {None, credentials.key_id}
                    or not await self._cpu(self._has_data, self.settings.db_path, **self._pending_options())):
                raise ArchiveSyncError("최초 보관함의 자료 또는 열쇠를 확인하지 못해 게시하지 않았어요.")
            self.secret = credentials.secret
            self._save(key_id=credentials.key_id)
            if self.state["pending"] is not None:
                publication = await self._cpu(self.library.load_pending, self.state,
                                              **self._pending_options())
                head = await self._send_pending(publication, 0)
            else:
                job, result = await self._build(None)
                head = await self._publish(job, result, 0)
        else:
            if credentials is None or head["key_id"] != credentials.key_id:
                # Never generate a replacement key for an established library.
                raise ArchiveSyncError("이 PC에 공유 보관함 열쇠가 없습니다. 최초 PC에서 새 연결 파일을 내보내 가져와 주세요.")
            self.secret = credentials.secret
            if self.state["key_id"] not in {None, credentials.key_id}:
                raise ArchiveSyncError("이 PC의 보관함과 가져온 열쇠가 일치하지 않습니다.")
            self._save(key_id=credentials.key_id)
            pending = self.state["pending"]
            if pending is not None:
                publication = await self._cpu(self.library.load_pending, self.state,
                                              **self._pending_options())
                if self._same(head, pending["expected_revision"] + 1,
                              publication["snapshot"]["object_id"]):
                    # The old backend may have written after that snapshot.
                    self._adopt(head, phase="running")
                elif ((pending["expected_revision"] == 0 and head is None)
                      or self._same(head, self.state["base_revision"], self.state["base_object"])):
                    head = await self._send_pending(publication, pending["expected_revision"])
                    self._save(phase="running")
                else:
                    await self._conflict(head)
                head = await self.remote.library()
            if self.state["phase"] == "conflict":
                await self._conflict(head)
            elif self._same(head, self.state["base_revision"], self.state["base_object"]):
                # Same head + dirty journal resumes this PC's preserved archive.
                self.library.active_db(self.state)
            elif self.state["base_revision"] == 0:
                # Do not discard pre-existing local research when importing.
                if await self._cpu(self._has_data, self.library.active_db(self.state), **self._pending_options()):
                    await self._conflict(head)
                else:
                    version, _ = await self._stage(head)
                    self._adopt(head, active=version)
            elif head["head_revision"] > self.state["base_revision"]:
                previous = await self._cpu(self.library.load_manifest, self.state["base_object"])
                _, result = await self._build(previous)
                if result["changed"]:
                    await self._conflict(head)
                else:
                    version, _ = await self._stage(head)
                    self._adopt(head, active=version)
            else:
                raise ArchiveSyncError("공유 보관함의 판본 순서가 일치하지 않아 자료를 바꾸지 않았어요.")
        self._check()
        core._safe_path(self.library.active_db(self.state), local=True)
        self._prepared = True
        self._show("prepared", "최신 자료를 확인했어요. 크롤러를 시작합니다.")
        # Even a nominally clean journal can contain out-of-contract CLI edits.
        # Release becomes safe only after finish has compared archive semantics.
        return self.library.active_db(self.state)

    async def mark_running(self):
        if not self._prepared or self._running:
            raise ArchiveSyncError("보관함을 준비한 뒤에만 크롤러를 시작할 수 있습니다.")
        self._check()
        self._hold()
        self._save(phase="running", pending=None, conflict=None)
        self._running = True
        self._show("running", "이 PC에서 자료를 사용하고 있어요. 앱 종료 시 다른 PC와 공유됩니다.")

    async def backup(self):
        """Claim a fresh generation. Never stage, merge or replace the live DB."""
        self._deadline = self._clock() + 7200
        await self._cpu(self.library.cleanup, "scratch", cancel=self._cancel)
        self.state = self.library.load()
        credentials = self.profile.load_archive_credentials()
        if self.state["phase"] == "conflict":
            raise BackupUnavailable(BACKUP_CONFLICT)
        if credentials is None:
            raise BackupUnavailable(BACKUP_SETUP)
        self.secret = credentials.secret
        try:
            await self.manager.acquire()
        finally:
            # The claim response itself contains the fenced head. Until the
            # first upload even a local failure leaves that revision settled.
            if self.manager.confirmed:
                self._allow_release(self.manager.library)
        self._check()
        head = self.manager.library
        if head is None:
            raise BackupUnavailable(BACKUP_SETUP)
        if head["key_id"] != credentials.key_id or self.state["key_id"] not in {None, credentials.key_id}:
            raise BackupUnavailable(BACKUP_SETUP)
        pending = self.state["pending"]
        adopted = pending and self._same(head, pending["expected_revision"] + 1, pending["snapshot"]["object_id"])
        if adopted:
            # make_pending persisted this manifest before the first send.
            # Reuse its pack IDs even when the commit acknowledgement was lost.
            self._adopt(head, phase="running")
        elif not self._same(head, self.state["base_revision"], self.state["base_object"]):
            raise BackupUnavailable(BACKUP_CONFLICT)
        # The new generation fences off an old send. Replace its pointer
        # atomically when the fresh publication is ready, never replay its files.
        return await self._save_changes() or bool(adopted)

    async def _save_changes(self):
        previous = await self._cpu(self.library.load_manifest, self.state["base_object"])
        pending = self.state["pending"]
        if pending and previous["files"] and len(pending["packs"]) == len(pending["pack_ids"]):
            # An incremental build keeps every prior pack. Only a whole-local
            # conflict choice replaces them all, including first-acquisition
            # metadata that can differ for identical document bytes.
            previous = None
        job, result = await self._build(previous)
        head = await self.remote.library()
        self._check()
        if not self._same(head, self.state["base_revision"], self.state["base_object"]):
            if self.can_release:
                raise BackupUnavailable(BACKUP_CONFLICT)
            raise ArchiveSyncError("공유 보관함이 바뀌었습니다. 이 PC 자료와 실행 권한을 보존합니다.")
        if result["changed"]:
            head = await self._publish(job, result, self.state["base_revision"])
        else:
            self._adopt(head)
        self._allow_release(head)
        self._show("saved", "최신 자료를 저장했어요. 앱이 종료되면 다른 PC에서 열 수 있어요.")
        await self._worker(self.library.cleanup, "jobs", cancel=self._cancel)
        return result["changed"]

    async def finish(self):
        """Caller has stopped every writer and its owned remote connection."""
        if not self._prepared:
            return self.can_release
        self._deadline = self._clock() + 7200
        self._hold()
        try:
            self._show("preparing", "추가된 자료를 확인하고 공유 보관함에 저장하고 있어요.")
            await self._cpu(self.library.cleanup, "scratch", cancel=self._cancel)
            await self._save_changes()
            return True
        except BaseException:
            self._hold()
            self._show("pending", "저장을 끝내지 못했어요. 자료와 실행 권한을 이 PC에 보존했습니다. 다시 열어 이어 주세요.")
            raise

    async def aclose(self):
        await self.drain_files()
        await self.remote.aclose()
