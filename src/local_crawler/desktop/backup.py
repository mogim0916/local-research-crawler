"""One installed PC. Only an explicit online backup takes a shared claim."""
from __future__ import annotations

import asyncio
from asyncio import sleep
from dataclasses import replace
from datetime import UTC, datetime
import errno
import logging

from ..archive_bundle import BundleCancelled, BundleDiskFull
from .archive_remote import ArchiveRemoteCancelled, ArchiveRemoteError
from .archive_sync import (
    ArchiveSync, ArchiveSyncError, ArchiveSyncInterrupted, BACKUP_CONFLICT, BACKUP_SETUP, BackupUnavailable,
    open_archive,
)
from .identity import project_fingerprint
from .library import LibraryError, LibraryStore
from .managed import ManagedExecution
from .ownership import OwnershipAuthenticationRejected, OwnershipBusy, OwnershipResponseUnclear, OwnershipUnavailable
from .verified_transport import ProxyError

_LOG = logging.getLogger("local_crawler.desktop")
_CANCELLED = "백업을 멈췄습니다. 이 PC의 자료는 그대로입니다. 온라인 저장 여부는 연결이 되면 다시 확인합니다."
_SAVED = "온라인 보관함에 백업했습니다."
_UNCHANGED = "새로 백업할 자료가 없습니다."
_RESERVED = "백업은 저장됐지만 아직 이 PC만 온라인 보관함을 쓸 수 있어 앱이 권한을 돌려주려고 계속 시도하고 있습니다."
_RECOVERY_DELAYS = (60, 300, 900, 3600)


def _failure(exc):
    if isinstance(exc, ArchiveSyncError) and not isinstance(exc, ArchiveSyncInterrupted):
        return str(exc)
    if isinstance(exc, OwnershipBusy):
        return "다른 PC에서 앱을 사용 중입니다. 그 PC에서 앱을 종료한 뒤 다시 백업해 주세요."
    if isinstance(exc, OwnershipAuthenticationRejected):
        return "연결 인증이 거절됐습니다. 앱을 종료하고 시작 메뉴의 '크롤러 연결 설정 복구'에서 새 연결 파일을 가져와 주세요."
    if getattr(exc, "rejected", False):
        return "서버가 백업 요청을 거절했습니다. 이 PC의 자료는 그대로입니다. 연결 설정을 확인한 뒤 다시 백업해 주세요."
    cause = exc
    for _ in range(8):
        if cause is None:
            break
        # A TimeoutError further down is a connection that did not answer, not our own limit.
        if (isinstance(cause, (BundleCancelled, ArchiveRemoteCancelled, ArchiveSyncInterrupted))
                or cause is exc and isinstance(exc, TimeoutError)):
            return "백업 제한 시간이 지났습니다. 잠시 뒤 다시 백업해 주세요."
        if isinstance(cause, BundleDiskFull) or getattr(cause, "errno", None) == errno.ENOSPC:
            return "백업에 필요한 디스크 공간이 부족합니다. 여유 공간을 확보한 뒤 다시 백업해 주세요."
        if isinstance(cause, OSError) and isinstance(exc, ArchiveRemoteError):
            return "이 PC의 백업 파일을 읽거나 쓸 수 없습니다. 파일과 접근 권한을 확인해 주세요."
        cause = cause.__context__
    if isinstance(exc, (ArchiveRemoteError, OwnershipResponseUnclear)):
        return "온라인 보관함의 응답이나 백업 파일을 확인할 수 없습니다. 잠시 뒤 다시 백업해 주세요."
    if isinstance(exc, (OwnershipUnavailable, ConnectionError)):
        return "온라인 보관함에 연결하지 못했습니다. 인터넷 연결을 확인한 뒤 다시 백업해 주세요."
    return "백업을 완료하지 못했습니다. 앱 로그를 확인해 주세요."


class Solo:
    def __init__(self, settings, root, store, connection):
        self.store, self.connection = store, connection
        try:
            self.library = LibraryStore(root, settings.db_path, project_fingerprint(settings.db_path))
            state, db = open_archive(self.library, solo=True)
        except (OSError, LibraryError):
            raise ValueError("이 PC에서 마지막으로 사용한 보관함이나 동기화 기록을 읽을 수 없습니다. "
                             "기존 자료를 보호하기 위해 앱 시작을 중단했습니다.") from None
        self.settings = replace(settings, db_path=db, local_dir=settings.db_path.parent)
        self.last_saved_at = self.library.saved_at(state)
        self._previous_save = self.last_saved_at if state["phase"] == "clean" else None
        self.reason = None
        if state["phase"] == "conflict":
            self.reason = BACKUP_CONFLICT
        elif connection is None:
            self.reason = ("시작 메뉴의 '크롤러 연결 설정 복구'에서 연결 파일을 가져온 뒤 "
                           "CRAWLER_APP_SHARING=on으로 공유 보관함을 먼저 준비해 주세요.")
        elif store.load_archive_credentials() is None:
            self.reason = BACKUP_SETUP
        self.result = self.task = self._sync = self._recovery = None
        self._cancelling = self._closing = False

    def status(self):
        phase, done, total = "idle", 0, 0
        if self.task and not (self._sync and self._sync.saved is not None and self.result):
            view = self._sync.status() if self._sync else {}
            if self._cancelling:
                phase = "cancelling"
            elif view.get("phase") == "uploading":
                phase, done, total = "uploading", view["done"], view["total"]
            else:
                phase = "preparing"
        pending = bool(self._recovery and not self._recovery.done() and not self.task)
        result = self.result
        if pending and result and result["kind"] in {"saved", "unchanged"}:
            prefix = _SAVED if result["kind"] == "saved" else _UNCHANGED
            result = dict(result, message=_RESERVED + result["message"].removeprefix(prefix))
        return {"available": self.reason is None, "reason": self.reason, "phase": phase,
                "done": done, "total": total, "last_saved_at": self.last_saved_at, "result": result,
                "release_pending": pending}

    def recover(self, *, delayed=False):
        if not self.connection or self._closing or self.task or (self._recovery and not self._recovery.done()):
            return
        try:
            claim = self.store.load_claim()
            if claim is not None:
                # A saved journal and a pending release survive a restart. A claim alone proves no save.
                if not self.result and claim.phase == "releasing" and self._previous_save:
                    self.result = {"kind": "saved", "message": _SAVED, "at": self._previous_save}
                self._recovery = asyncio.create_task(self._recover(delayed))
        except (OSError, ValueError):
            _LOG.warning("backup_claim_unreadable")

    async def _recover(self, delayed):
        attempt = 0
        while not self._closing and not self.task:
            if delayed:
                await sleep(_RECOVERY_DELAYS[attempt])
                attempt = min(attempt + 1, len(_RECOVERY_DELAYS) - 1)
            delayed = True
            try:
                if self.store.load_claim() is None:
                    return
                async with asyncio.timeout(15):
                    await self._publish(recover=True)
                if self.store.load_claim() is None:
                    return
            except Exception as exc:
                _LOG.debug("backup_recovery_deferred type=%s", type(exc).__name__)

    def start(self):
        if self.reason or self.task or self._closing:
            raise ProxyError(self.reason or "이미 백업하고 있습니다. 완료될 때까지 기다려 주세요.", 409)
        if self._recovery:
            self._recovery.cancel()
        self._cancelling = False
        self.task = asyncio.create_task(self._run())
        return {"status": "started"}

    def cancel(self):
        if not self.task or (self._sync and self._sync.saved is not None):
            return {"status": "idle"}
        if not self._cancelling:
            self._cancelling = True
            if self._sync:
                self._sync.cancel()
                # Wait for the bounded claim response so we can return a freshly granted slot.
                if self._sync.manager.confirmed:
                    self.task.cancel()
        return {"status": "cancelling"}

    async def close(self, system_shutdown):
        self._closing = True
        if self._recovery:
            self._recovery.cancel()
        self.cancel()
        if self._sync:
            await self._sync.drain_files()
        tasks = {task for task in (self.task, self._recovery) if task and not task.done()}
        if tasks:
            # Give a fenced release a short chance. The proof survives a slow or lost response.
            _, pending = await asyncio.wait(tasks, timeout=.3 if system_shutdown else 1.5)
            for task in pending:
                task.cancel()
            if pending and (await asyncio.wait(pending, timeout=.3))[1]:
                _LOG.warning("backup_stop_unconfirmed")

    def _result(self, kind, message):
        self.result = {"kind": kind, "message": message, "at": datetime.now(UTC).isoformat()}

    async def _run(self):
        kind, message = "cancelled", _CANCELLED
        try:
            if self._recovery:
                # Drain cancellation before taking a fresh generation with the same proof.
                await asyncio.gather(self._recovery, return_exceptions=True)
            if not self._cancelling:
                async with asyncio.timeout(7200):
                    await self._publish()
        except (Exception, asyncio.CancelledError) as exc:
            _LOG.warning("backup_interrupted type=%s", type(exc).__name__)
            if not self._cancelling:
                kind, message = "failed", _failure(exc)
                if isinstance(exc, BackupUnavailable):
                    self.reason = message
                elif self._sync and self._sync.status()["phase"] == "uploading" and not self._sync.can_release:
                    message += " 이 PC의 자료는 그대로입니다. 온라인 저장 여부는 연결이 되면 다시 확인합니다."
        finally:
            if not self._sync or self._sync.saved is None:
                self._result(kind, message)
            self._sync = self.task = None
            self.recover(delayed=True)

    async def _publish(self, *, recover=False):
        manager = ManagedExecution(self.store, self.connection, "크롤러 PC", archive_mode=True)
        sync = ArchiveSync(self.settings, self.library.root, self.store, manager,
                           self.connection, library=self.library)
        try:
            if recover:
                await sync.recover()
            else:
                self._sync = sync
                await sync.backup()
        finally:
            if sync.state is not None:
                self.last_saved_at = sync.confirmed_at or self.library.saved_at(sync.state)
            if sync.saved is True:
                self._result("saved", _SAVED + sync.notice)
            elif sync.saved is False:
                self._result("unchanged", _UNCHANGED + sync.notice)
            try:
                release = sync.can_release and not (recover and asyncio.current_task().cancelling())
                if not await manager.finish(quiesced=release) and not recover:
                    _LOG.warning("backup_claim_kept")
            except Exception as exc:
                if not recover:
                    _LOG.warning("backup_claim_kept type=%s", type(exc).__name__)
            finally:
                await sync.aclose()
