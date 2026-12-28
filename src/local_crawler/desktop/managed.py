"""Draft managed ownership: durable claim, guarded work, quiesce, then release.

There is no lease expiry or automatic takeover. The caller holds a per-user
process lock for this entire lifecycle, including recovery of an uncertain claim.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace

from fastapi.responses import JSONResponse

from .ownership import OwnershipLost, OwnershipResponseUnclear, OwnershipUnavailable, SharedOwnership


class AdmissionGate:
    def __init__(self, ownership):
        self.ownership = ownership
        self.accepting = False
        self._blocked = False
        self.verification_state = "pending"
        self.active = 0
        self._empty = asyncio.Event()
        self._empty.set()

    def open(self):
        if self._blocked or not self.ownership.owned:
            raise OwnershipLost("이 컴퓨터의 실행 권한을 확인할 수 없습니다.")
        self.accepting = True
        self.verification_state = "verified"

    def block(self):
        self.accepting = False
        self._blocked = True
        self.verification_state = "blocked"

    async def verify(self):
        if not self.accepting:
            raise OwnershipLost("앱이 새 작업을 받지 않고 있습니다.")
        try:
            await self.ownership.verify()
        except OwnershipLost:
            self.block()
            raise
        except OwnershipUnavailable as exc:
            if self.accepting:
                self.verification_state = ("response_unclear" if isinstance(exc, OwnershipResponseUnclear)
                                           else "unavailable")
            raise
        # Cancellation does not grant admission or revoke a valid owner. Stop
        # and release are terminal even when an earlier verification succeeds.
        if not self.accepting or not self.ownership.owned:
            raise OwnershipLost("앱이 새 작업을 받지 않고 있습니다.")
        self.verification_state = "verified"
        return True

    @asynccontextmanager
    async def admitted(self):
        if not self.accepting:
            raise OwnershipLost("앱이 새 작업을 받지 않고 있습니다.")
        await self.verify()
        # Stop may have started while the modifying verification was in flight.
        if not self.accepting or not self.ownership.owned:
            raise OwnershipLost("앱이 새 작업을 받지 않고 있습니다.")
        self.active += 1
        self._empty.clear()
        try:
            yield
        finally:
            self.active -= 1
            if not self.active:
                self._empty.set()

    async def drained(self, *, timeout=12):
        self.block()
        try:
            await asyncio.wait_for(self._empty.wait(), timeout)
        except TimeoutError:
            return False
        return True


class OwnershipMiddleware:
    """Install inside TokenMiddleware, so unauthenticated calls cannot probe D1."""
    def __init__(self, app, gate):
        self.app, self.gate = app, gate

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        entered = False
        try:
            async with self.gate.admitted():
                entered = True
                await self.app(scope, receive, send)
        except (OwnershipLost, OwnershipUnavailable):
            if entered:
                raise  # Do not send a second response after application output.
            await JSONResponse({"error": "실행 권한을 확인하지 못해 이 요청을 받지 않았습니다. 앱 상태를 확인하세요."},
                               status_code=503, headers={"Cache-Control": "no-store"})(scope, receive, send)


class ManagedExecution:
    def __init__(self, store, settings, label, *, ownership_factory=SharedOwnership, archive_mode=False):
        if type(archive_mode) is not bool:
            raise ValueError("공유 보관함 연결 모드를 확인하세요.")
        self.store, self.settings, self.label = store, settings, label
        self.factory = ownership_factory
        self.archive_mode = archive_mode
        self.ownership = None
        self.gate = None
        self.state = None
        self.confirmed = False
        self._recheck = False

    @property
    def library(self):
        return self.ownership.library if self.ownership is not None else None

    @property
    def archive_release_ready(self):
        return self.ownership is not None and self.ownership.archive_release_ready

    def claim_context(self):
        if not self.confirmed or self.ownership is None:
            raise OwnershipLost("이 컴퓨터의 실행 권한을 확인할 수 없습니다.")
        return self.ownership.claim_context()

    def set_archive_release(self, key_id, known_revision):
        if not self.confirmed or self.ownership is None:
            raise OwnershipLost("이 컴퓨터의 실행 권한을 확인할 수 없습니다.")
        self.ownership.set_archive_release(key_id, known_revision)

    def clear_archive_release(self):
        if self.ownership is not None:
            self.ownership.clear_archive_release()

    async def acquire(self, *, solo=False):
        if self.ownership is not None:
            raise ValueError("앱 실행 권한은 한 번만 준비합니다.")
        # Persist first: a response can be lost after the coordinator committed.
        prior = self.store.load_claim() if solo else None
        self.state = prior or self.store.prepare_claim()
        if prior:
            # A prior unanswered request can arrive even after this generation is released.
            self._recheck = prior.phase == "claiming"
            if not self._recheck:
                self.state = replace(prior, phase="claiming")
                self.store.save_claim(self.state)
        if self.label == "크롤러 PC":
            self.label += "-" + self.state.owner_id[:4]
        self.ownership = self.factory(
            self.settings.coordinator_origin, self.settings.coordinator_service_token,
            self.settings.coordinator_api_key, self.state.owner_id, self.state.proof, self.label,
            **({"archive_mode": True} if self.archive_mode else {}))
        self.gate = AdmissionGate(self.ownership)
        result = await self.ownership.claim()
        self.confirmed = True
        self.state = replace(self.state, generation=result["generation"], phase="owned")
        # If this write fails, no backend may start. Recovery proof remains.
        self.store.save_claim(self.state)
        self.gate.open()

    async def verify(self):
        if self.gate is None or not self.gate.accepting:
            raise OwnershipLost("앱이 실행 권한을 다시 확인해야 합니다.")
        return await self.gate.verify()

    def block(self):
        if self.gate is not None:
            self.gate.block()

    async def finish(self, *, quiesced: bool):
        self.block()
        try:
            if not self.confirmed or quiesced is not True:
                return False
            if self.archive_mode and not self.archive_release_ready:
                return False
            if self.gate and not await self.gate.drained():
                return False
            self.state = replace(self.state, phase="releasing")
            self.store.save_claim(self.state)
            await self.ownership.release_after_stop(quiesced=True)
            if not self._recheck:
                self.store.clear_claim_after_release(quiesced=True, released=True)
            self.confirmed = False
            return True
        finally:
            if self.ownership is not None:
                await self.ownership.aclose()
