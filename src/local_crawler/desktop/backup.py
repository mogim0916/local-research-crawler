"""One installed PC. Only an explicit online backup takes a shared claim."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
import errno
import logging

from ..archive_bundle import BundleCancelled, BundleDiskFull, _fs
from .archive_remote import ArchiveRemoteCancelled
from .archive_sync import ArchiveSync, ArchiveSyncInterrupted, BACKUP_CONFLICT, BACKUP_SETUP, BackupUnavailable
from .identity import project_fingerprint
from .library import LibraryError, LibraryStore
from .managed import ManagedExecution
from .ownership import OwnershipAuthenticationRejected, OwnershipBusy, OwnershipUnavailable
from .verified_transport import ProxyError

_LOG = logging.getLogger("local_crawler.desktop")
_CANCELLED = "백업을 취소했습니다. 다음 백업에서 온라인 저장 여부를 확인하고 최신 자료로 다시 시작합니다."


def _failure(exc):
    if isinstance(exc, BackupUnavailable):
        return str(exc)
    if isinstance(exc, OwnershipBusy):
        return "다른 PC에서 앱을 사용 중입니다. 그 PC에서 앱을 종료한 뒤 다시 백업해 주세요."
    if isinstance(exc, OwnershipAuthenticationRejected):
        return "연결 인증이 거절됐습니다. 앱을 종료하고 시작 메뉴의 '크롤러 연결 설정 복구'에서 새 연결 파일을 가져와 주세요."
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
        cause = cause.__context__
    if isinstance(exc, (OwnershipUnavailable, ConnectionError)):
        return "온라인 보관함에 연결하지 못했습니다. 인터넷 연결을 확인한 뒤 다시 백업해 주세요."
    return "백업을 완료하지 못했습니다. 앱 로그를 확인해 주세요."


class Solo:
    def __init__(self, settings, root, store, connection):
        self.store, self.connection = store, connection
        try:
            self.library = LibraryStore(root, settings.db_path, project_fingerprint(settings.db_path))
            state = self.library.load()
            db = self.library.active_db(state)
            if _fs(root / "sync.json").exists() and not _fs(db).is_file():
                raise LibraryError
        except (OSError, LibraryError):
            raise ValueError("이 PC에서 마지막으로 사용한 보관함이나 동기화 기록을 읽을 수 없습니다. "
                             "기존 자료를 보호하기 위해 앱 시작을 중단했습니다.") from None
        self.settings = replace(settings, db_path=db, local_dir=settings.db_path.parent)
        self.last_saved_at = self.library.saved_at(state)
        self.reason = None
        if state["phase"] == "conflict":
            self.reason = BACKUP_CONFLICT
        elif connection is None:
            self.reason = ("시작 메뉴의 '크롤러 연결 설정 복구'에서 연결 파일을 가져온 뒤 "
                           "CRAWLER_APP_SHARING=on으로 공유 보관함을 먼저 준비해 주세요.")
        elif store.load_archive_credentials() is None:
            self.reason = BACKUP_SETUP
        self.result = self.task = self._sync = None
        self._cancelling = False

    def status(self):
        phase, done, total = "idle", 0, 0
        if self.task:
            view = self._sync.status() if self._sync else {}
            if self._cancelling:
                phase = "cancelling"
            elif view.get("phase") == "uploading":
                phase, done, total = "uploading", view["done"], view["total"]
            else:
                phase = "preparing"
        return {"available": self.reason is None, "reason": self.reason, "phase": phase,
                "done": done, "total": total, "last_saved_at": self.last_saved_at, "result": self.result}

    def start(self):
        if self.reason or self.task:
            raise ProxyError(self.reason or "이미 백업하고 있습니다. 완료될 때까지 기다려 주세요.", 409)
        self._cancelling = False
        self.task = asyncio.create_task(self._run())
        return {"status": "started"}

    def cancel(self):
        if not self.task:
            return {"status": "idle"}
        if not self._cancelling:
            self._cancelling = True
            if self._sync:
                self._sync.cancel()
                if self._sync.status()["phase"] != "saved":
                    self.task.cancel()  # interrupt network awaits, including an uncertain commit
        return {"status": "cancelling"}

    async def close(self, system_shutdown):
        task = self.task
        if task is None:
            return
        self.cancel()
        if self._sync:
            await self._sync.drain_files()
        # Do not hold shutdown for a release response. The claim proof is
        # durable even if this PC must recover it on the next explicit backup.
        await asyncio.wait({task}, timeout=.1)
        if not task.done():
            task.cancel()
            await asyncio.wait({task}, timeout=.3 if system_shutdown else 2)
            if not task.done():
                _LOG.warning("backup_stop_unconfirmed")

    async def _run(self):
        kind, message = "cancelled", _CANCELLED
        try:
            if not self._cancelling:
                async with asyncio.timeout(7200):
                    changed = await self._publish()
                if changed:
                    kind, message = "saved", "온라인 보관함에 백업했습니다."
                else:
                    kind, message = "unchanged", "새로 백업할 자료가 없습니다."
        except (Exception, asyncio.CancelledError) as exc:
            _LOG.warning("backup_interrupted type=%s", type(exc).__name__)
            if not self._cancelling:
                kind, message = "failed", _failure(exc)
                if isinstance(exc, BackupUnavailable):
                    self.reason = message
        finally:
            self.result = {"kind": kind, "message": message, "at": datetime.now(UTC).isoformat()}
            self._sync = self.task = None

    async def _publish(self):
        manager = ManagedExecution(self.store, self.connection, "크롤러 PC", archive_mode=True)
        sync = self._sync = ArchiveSync(self.settings, self.library.root, self.store, manager,
                                        self.connection, library=self.library)
        try:
            return await sync.backup()
        finally:
            if sync.state is not None:
                self.last_saved_at = self.library.saved_at(sync.state)
            # The copy is settled either way. A claim that is not given back stays with this PC,
            # with its durable proof, and the next backup takes it up again.
            try:
                if not await manager.finish(quiesced=sync.can_release):
                    _LOG.warning("backup_claim_kept")
            except Exception as exc:
                _LOG.warning("backup_claim_kept type=%s", type(exc).__name__)
            finally:
                await sync.aclose()
