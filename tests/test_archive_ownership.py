"""Versioned ownership fences using synthetic state and MockTransport only."""
import copy
import json
from types import SimpleNamespace

import httpx
import pytest

from local_crawler.desktop.managed import ManagedExecution
from local_crawler.desktop.ownership import (
    OwnershipAuthenticationRejected, OwnershipLost, OwnershipResponseUnclear,
    OwnershipUnavailable, SharedOwnership,
)
from local_crawler.desktop.profile import ClaimState


OWNER, PROOF, KEY = "a" * 32, "P" * 43, "b" * 64
SETTINGS = SimpleNamespace(coordinator_origin="https://coordinator.test",
                           coordinator_service_token="S" * 40, coordinator_api_key="K" * 40)
HEAD = {"key_id": KEY, "head_revision": 4, "head_object": "c" * 32, "head_kind": "final",
        "head_owner_id": OWNER, "head_generation": 8, "updated_at": "2026-12-07T01:02:03.000Z"}


def claimed(library=None, generation=9):
    return {"status": "owned", "generation": generation,
            "automatic_takeover": False, "library": copy.deepcopy(library)}


def controller(handler, *, archive_mode=True):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)
    owner = SharedOwnership(SETTINGS.coordinator_origin, SETTINGS.coordinator_service_token,
                            SETTINGS.coordinator_api_key, OWNER, PROOF, "Synthetic PC",
                            client=client, archive_mode=archive_mode)
    return owner, client


@pytest.mark.parametrize("library", [None, HEAD], ids=["uninitialized", "existing-head"])
async def test_v2_claim_verify_release_paths_and_current_context(library):
    requests = []

    def handler(request):
        requests.append(request)
        action = request.url.path.rsplit("/", 1)[-1]
        assert request.url.host == "coordinator.test" and not request.url.query
        assert request.headers["Authorization"] == "Bearer " + "K" * 40
        assert request.headers["OAI-Sites-Authorization"] == "Bearer " + "S" * 40
        if action == "claim":
            return httpx.Response(200, json=claimed(library))
        if action == "verify":
            return httpx.Response(200, json={"status": "owned", "generation": 9,
                                             "automatic_takeover": False})
        return httpx.Response(200, json={"status": "released", "generation": 9})

    owner, client = controller(handler)
    async with client:
        with pytest.raises(OwnershipLost):
            owner.claim_context()
        result = await owner.claim()
        assert result == {"generation": 9, "owned": True, "library": library}
        assert owner.library == library
        if library is not None:
            result["library"]["head_revision"] = 999
            returned = owner.library
            returned["head_revision"] = 1000
            assert owner.library["head_revision"] == 4
        context = owner.claim_context()
        assert context == {"owner_id": OWNER, "proof": PROOF, "generation": 9}
        context["generation"] = 999
        assert owner.claim_context()["generation"] == 9
        assert await owner.verify()
        assert not owner.archive_release_ready
        with pytest.raises(OwnershipUnavailable):
            await owner.release_after_stop(quiesced=True)
        assert owner.owned and len(requests) == 2
        owner.set_archive_release(KEY if library else None, 4 if library else 0)
        assert owner.archive_release_ready
        assert await owner.release_after_stop(quiesced=True)
        assert not owner.owned and not owner.archive_release_ready
        with pytest.raises(OwnershipLost):
            owner.claim_context()
    assert [r.url.path for r in requests] == [
        "/api/v2/lock/claim", "/api/lock/verify", "/api/v2/lock/release"]
    body = json.loads(requests[-1].content)
    assert body == {"owner_id": OWNER, "proof": PROOF, "generation": 9,
                    "key_id": KEY if library else None, "known_revision": 4 if library else 0}


@pytest.mark.parametrize("change", [
    lambda v: v.pop("library"), lambda v: v.update(unexpected="sensitive prose"),
    lambda v: v.update(generation=True), lambda v: v.update(generation=0),
    lambda v: v.update(automatic_takeover=True), lambda v: v.update(library=[]),
    lambda v: v["library"].update(head_generation=True),
    lambda v: v["library"].update(head_revision=0),
    lambda v: v["library"].update(head_kind=[]),
    lambda v: v["library"].update(head_object="../not-an-id"),
    lambda v: v["library"].update(key_id="secret"),
    lambda v: v["library"].update(updated_at="x" * 129),
    lambda v: v["library"].update(extra="sensitive prose"),
])
async def test_v2_claim_never_confirms_unvalidated_head(change):
    value = claimed(HEAD)
    change(value)
    owner, client = controller(lambda _: httpx.Response(200, json=value))
    async with client:
        with pytest.raises(OwnershipResponseUnclear) as captured:
            await owner.claim()
        assert not owner.owned and owner.library is None
        assert "sensitive prose" not in str(captured.value) and "secret" not in str(captured.value)
        with pytest.raises(OwnershipLost):
            owner.claim_context()


@pytest.mark.parametrize("raw", [
    b'{"status":"owned","generation":9,"automatic_takeover":false,"library":null,"library":null}',
    b'{"status":"owned","generation":9,"automatic_takeover":false,"library":NaN}',
    b"{" + b" " * 17000 + b"}",
], ids=["duplicate", "nan", "oversized"])
async def test_v2_strict_bounded_json(raw):
    owner, client = controller(lambda _: httpx.Response(200, content=raw))
    async with client:
        with pytest.raises(OwnershipResponseUnclear):
            await owner.claim()
        assert not owner.owned


@pytest.mark.parametrize("key_id,revision", [(None, 1), (KEY, 0), (KEY, True),
                                           (KEY, -1), (KEY, 2**53), ("bad", 1)])
async def test_release_readiness_rejects_inconsistent_key_revision(key_id, revision):
    owner, client = controller(lambda _: httpx.Response(200, json=claimed(HEAD)))
    async with client:
        with pytest.raises(OwnershipLost):
            owner.set_archive_release(KEY, 4)
        await owner.claim()
        with pytest.raises(ValueError):
            owner.set_archive_release(key_id, revision)
        assert not owner.archive_release_ready


async def test_release_readiness_is_cleared_explicitly_and_for_every_claim():
    generation = 8

    def handler(_):
        nonlocal generation
        generation += 1
        return httpx.Response(200, json=claimed(HEAD, generation))

    owner, client = controller(handler)
    async with client:
        await owner.claim()
        owner.set_archive_release(KEY, 4)
        owner.clear_archive_release()
        assert not owner.archive_release_ready
        owner.set_archive_release(KEY, 4)
        await owner.claim()
        assert not owner.archive_release_ready
        assert owner.claim_context()["generation"] == 10


async def test_failed_verify_revokes_transport_claim_context():
    calls = 0

    def handler(_):
        nonlocal calls
        calls += 1
        return (httpx.Response(200, json=claimed(HEAD)) if calls == 1
                else httpx.Response(409, json={"error": "not_owned"}))

    owner, client = controller(handler)
    async with client:
        await owner.claim()
        with pytest.raises(OwnershipLost):
            await owner.verify()
        with pytest.raises(OwnershipLost):
            owner.claim_context()


class Store:
    """In-memory recovery journal containing only synthetic ownership state."""
    def __init__(self):
        self.state = ClaimState(OWNER, PROOF)
        self.events = []
        self.cleared = False

    def prepare_claim(self):
        self.events.append("prepare")
        return self.state

    def save_claim(self, state):
        self.events.append(state.phase)
        self.state = state

    def clear_claim_after_release(self, **flags):
        assert flags == {"quiesced": True, "released": True}
        self.events.append("clear")
        self.cleared = True


def manager_for(handler, *, archive_mode=True):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    store, calls, closed = Store(), [], []

    def factory(*args, **kwargs):
        calls.append(kwargs)
        owner = SharedOwnership(*args, client=client, **kwargs)
        original_close = owner.aclose

        async def close():
            closed.append(True)
            await original_close()

        owner.aclose = close
        return owner

    manager = ManagedExecution(store, SETTINGS, "Synthetic PC", ownership_factory=factory,
                               archive_mode=archive_mode)
    return manager, store, client, calls, closed


async def test_managed_failed_sync_retains_confirmed_fence_and_owned_claim():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json=claimed(HEAD))

    manager, store, client, factory_calls, closed = manager_for(handler)
    async with client:
        await manager.acquire()
        assert factory_calls == [{"archive_mode": True}]
        assert manager.library == HEAD and manager.confirmed and manager.gate.accepting
        assert manager.claim_context() == {"owner_id": OWNER, "proof": PROOF, "generation": 9}
        assert await manager.finish(quiesced=True) is False
        assert len(requests) == 1 and closed == [True]
        assert manager.confirmed and store.state.phase == "owned"
        assert store.events == ["prepare", "owned"] and not store.cleared
        assert manager.ownership.owned and not manager.gate.accepting
        assert manager.claim_context()["generation"] == 9


async def test_managed_clearing_readiness_prevents_premature_release():
    manager, store, client, _, closed = manager_for(lambda _: httpx.Response(200, json=claimed(HEAD)))
    async with client:
        await manager.acquire()
        manager.set_archive_release(KEY, 4)
        assert manager.archive_release_ready
        manager.clear_archive_release()
        assert not manager.archive_release_ready
        assert await manager.finish(quiesced=True) is False
    assert not store.cleared and store.events == ["prepare", "owned"] and closed == [True]


async def test_managed_success_releases_only_confirmed_revision_and_clears_after_ack():
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.path.endswith("/claim"):
            return httpx.Response(200, json=claimed(HEAD))
        assert json.loads(request.content)["known_revision"] == 5
        return httpx.Response(200, json={"status": "released", "generation": 9})

    manager, store, client, _, closed = manager_for(handler)
    async with client:
        await manager.acquire()
        manager.set_archive_release(KEY, 5)  # A newly committed head, later than the claimed head.
        assert await manager.finish(quiesced=True)
        assert not manager.confirmed and not manager.ownership.owned
        with pytest.raises(OwnershipLost):
            manager.claim_context()
    assert store.events == ["prepare", "owned", "releasing", "clear"]
    assert store.cleared and closed == [True]
    assert requests[-1].url.path == "/api/v2/lock/release"


@pytest.mark.parametrize("failure", ["lost_response", "wrong_generation", "not_owned", "auth"])
async def test_managed_release_failure_keeps_recovery_proof(failure):
    def handler(request):
        if request.url.path.endswith("/claim"):
            return httpx.Response(200, json=claimed(HEAD))
        if failure == "lost_response":
            raise httpx.ReadError("sensitive remote prose", request=request)
        if failure == "not_owned":
            return httpx.Response(409, json={"error": "not_owned"})
        if failure == "auth":
            return httpx.Response(401, content=b"sensitive remote prose")
        return httpx.Response(200, json={"status": "released", "generation": 10})

    manager, store, client, _, closed = manager_for(handler)
    async with client:
        await manager.acquire()
        manager.set_archive_release(KEY, 4)
        with pytest.raises((OwnershipLost, OwnershipUnavailable)) as captured:
            await manager.finish(quiesced=True)
        assert "sensitive remote prose" not in str(captured.value)
        if failure == "auth":
            assert isinstance(captured.value, OwnershipAuthenticationRejected)
    assert manager.confirmed and not store.cleared
    assert store.state == ClaimState(OWNER, PROOF, 9, "releasing")
    assert closed == [True]


async def test_legacy_manager_factory_and_wire_shape_are_unchanged():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={
            "status": "owned" if request.url.path.endswith("/claim") else "released",
            "generation": 9, "automatic_takeover": False})

    manager, store, client, calls, _ = manager_for(handler, archive_mode=False)
    async with client:
        await manager.acquire()
        assert calls == [{}]
        assert await manager.finish(quiesced=True)
    assert [r.url.path for r in requests] == ["/api/lock/claim", "/api/lock/release"]
    assert set(json.loads(requests[-1].content)) == {"owner_id", "proof", "generation"}
    assert store.cleared
