"""Synthetic private-coordinator requests; no sockets, keys or operating state."""
import asyncio
import json

import httpx
import pytest

from local_crawler.desktop.ownership import (
    OwnershipBusy, OwnershipLost, OwnershipUnavailable, SharedOwnership,
)

SERVICE = "synthetic-sites-service-access-0123456789"
KEY = "synthetic-coordinator-access-0123456789"


def controller(handler):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)
    lease = SharedOwnership("https://private.test", SERVICE, KEY, "a" * 32, "A" * 43,
                            "Synthetic PC", client=client)
    return lease, client


async def test_claim_verify_quiesce_and_release_order():
    actions = []
    def handler(request):
        action = request.url.path.rsplit("/", 1)[1]
        actions.append(action)
        assert request.headers["OAI-Sites-Authorization"] == "Bearer " + SERVICE
        assert request.headers["Authorization"] == "Bearer " + KEY
        return httpx.Response(200, json={"status": "released" if action == "release" else "owned",
                                         "generation": 3, "automatic_takeover": False})
    lease, client = controller(handler)
    async with client:
        assert not lease.owned
        assert await lease.claim() == {"generation": 3, "owned": True}
        assert await lease.verify()
        with pytest.raises(ValueError, match="종료된 뒤"):
            await lease.release_after_stop(quiesced=False)
        assert actions == ["claim", "verify"]
        assert await lease.release_after_stop(quiesced=True)
        assert not lease.owned and actions == ["claim", "verify", "release"]


async def test_busy_never_grants_permission_or_echoes_remote_text():
    lease, client = controller(lambda r: httpx.Response(409, json={"error": "in_use", "holder": KEY}))
    async with client:
        with pytest.raises(OwnershipBusy) as error:
            await lease.claim()
        assert KEY not in str(error.value) and not lease.owned


@pytest.mark.parametrize("label,shown", [("크롤러 PC-ab12", True), (KEY, False),
                                        ("크롤러 PC-ab12\n" + KEY, False)])
async def test_busy_displays_only_the_generated_public_device_label(label, shown):
    lease, client = controller(lambda request: httpx.Response(409, json={
        "error": "in_use", "holder": {"device_label": label}}))
    async with client:
        with pytest.raises(OwnershipBusy) as error:
            await lease.claim()
        assert ("크롤러 PC-ab12" in str(error.value)) is shown
        assert KEY not in str(error.value)


async def test_redirect_never_receives_credentials():
    seen = []
    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"location": "https://outside.test/collect"})
    lease, client = controller(handler)
    async with client:
        with pytest.raises(OwnershipUnavailable):
            await lease.claim()
        assert not lease.owned and seen == ["https://private.test/api/lock/claim"]


@pytest.mark.parametrize("failure", ["network", "wrong_generation", "lost", "huge"])
async def test_only_confirmed_verification_loss_revokes_local_permission(failure):
    calls = 0
    def handler(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(200, json={"status": "owned", "generation": 1, "automatic_takeover": False})
        if failure == "network":
            raise httpx.ReadTimeout("synthetic", request=request)
        if failure == "huge":
            return httpx.Response(200, content=json.dumps({"status": "owned", "noise": "x" * 20000}).encode())
        if failure == "lost":
            return httpx.Response(409, json={"error": "not_owned"})
        return httpx.Response(200,
                              json={"status": "owned", "generation": 2, "automatic_takeover": False})
    lease, client = controller(handler)
    async with client:
        await lease.claim()
        with pytest.raises((OwnershipLost, OwnershipUnavailable)):
            await lease.verify()
        if failure in {"lost", "wrong_generation"}:
            assert not lease.owned
            with pytest.raises(OwnershipLost):
                await lease.verify()
            assert calls == 2
        else:
            assert lease.owned
            with pytest.raises(OwnershipUnavailable):
                await lease.verify()
            assert calls == 3


async def test_lost_claim_response_has_no_implicit_retry_or_permission():
    calls = []
    def handler(request):
        calls.append(request)
        raise httpx.ReadError("ambiguous synthetic response", request=request)
    lease, client = controller(handler)
    async with client:
        with pytest.raises(OwnershipUnavailable):
            await lease.claim()
        assert len(calls) == 1 and not lease.owned


async def test_late_verification_cannot_grant_after_release_started():
    verifying, release_started, verification_done = asyncio.Event(), asyncio.Event(), asyncio.Event()
    async def handler(request):
        action = request.url.path.rsplit("/", 1)[1]
        if action == "verify":
            verifying.set()
            await release_started.wait()
        if action == "release":
            release_started.set()
            await verification_done.wait()
        return httpx.Response(200, json={"status": "released" if action == "release" else "owned",
                                         "generation": 1, "automatic_takeover": False})
    lease, client = controller(handler)
    async with client:
        await lease.claim()
        waiting = asyncio.create_task(lease.verify())
        await verifying.wait()
        stopping = asyncio.create_task(lease.release_after_stop(quiesced=True))
        await release_started.wait()
        try:
            with pytest.raises(OwnershipLost):
                await waiting
        finally:
            verification_done.set()
            await stopping
        assert not lease.owned
