"""Versioned ownership fences using synthetic state and MockTransport only."""
import asyncio
import copy
import hashlib
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import httpx
import pytest

from local_crawler.desktop.managed import ManagedExecution
from local_crawler.desktop.ownership import (
    OwnershipAuthenticationRejected, OwnershipBusy, OwnershipLost, OwnershipResponseUnclear,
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


def _status_payload(label="크롤러 PC-ab12", *, active=True, acquired_at="2026-12-22T00:00:00.000Z",
                    generation=1, automatic_takeover=False):
    holder = ({"device_label": label, "acquired_at": acquired_at, "generation": generation}
              if active else None)
    return {"active": active, "holder": holder, "automatic_takeover": automatic_takeover}


async def test_v2_busy_queries_read_only_status_once_and_never_shows_acquired_at():
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path))
        if request.url.path == "/api/v2/lock/claim":
            return httpx.Response(409, json={"error": "in_use", "automatic_takeover": False})
        assert request.method == "GET" and request.url.path == "/api/lock/status"
        assert not request.content and not request.url.query and "origin" not in request.headers
        assert request.headers["Authorization"] == "Bearer " + SETTINGS.coordinator_api_key
        assert request.headers["OAI-Sites-Authorization"] == "Bearer " + SETTINGS.coordinator_service_token
        return httpx.Response(200, json=_status_payload(acquired_at="2020-01-02T03:04:05.000Z"))

    owner, client = controller(handler)
    async with client:
        with pytest.raises(OwnershipBusy) as captured:
            await owner.claim()
        assert not owner.owned and owner.library is None
        message = str(captured.value)
        assert "크롤러 PC-ab12가 보관함 사용 권한을 갖고 있습니다." in message
        assert "앱 종료" in message and "이 창을 닫고 이 PC에서 크롤러를 다시 여세요" in message
        assert "2020-01-02" not in message and "최근" not in message
        assert SETTINGS.coordinator_api_key not in message
        assert SETTINGS.coordinator_service_token not in message
    assert seen == [("POST", "/api/v2/lock/claim"), ("GET", "/api/lock/status")]


async def test_v2_busy_distinguishes_same_device_label_without_claiming_identity():
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: (
        httpx.Response(409, json={"error": "in_use", "automatic_takeover": False})
        if request.url.path == "/api/v2/lock/claim"
        else httpx.Response(200, json=_status_payload("크롤러 PC-aaaa")))))
    owner = SharedOwnership(SETTINGS.coordinator_origin, SETTINGS.coordinator_service_token,
                            SETTINGS.coordinator_api_key, OWNER, PROOF, "크롤러 PC-aaaa",
                            client=client, archive_mode=True)
    async with client:
        with pytest.raises(OwnershipBusy) as captured:
            await owner.claim()
        message = str(captured.value)
        assert not owner.owned
        assert "이 PC와 같은 이름(크롤러 PC-aaaa)" in message
        assert "복구 기록은 보존됩니다" in message


@pytest.mark.parametrize("status_response", [
    lambda r: httpx.Response(200, json=_status_payload(None)),
    lambda r: httpx.Response(200, json=_status_payload("Synthetic PC A")),
    lambda r: httpx.Response(200, json=_status_payload("크롤러 PC-AB12")),
    lambda r: httpx.Response(200, json=_status_payload("크롤러 PC-ab12\nsecret-prose")),
    lambda r: httpx.Response(200, json=_status_payload(SETTINGS.coordinator_api_key)),
    lambda r: httpx.Response(200, json={**_status_payload(), "extra": "secret-prose"}),
    lambda r: httpx.Response(200, json={
        "active": True, "automatic_takeover": False,
        "holder": {"device_label": "크롤러 PC-ab12", "acquired_at": "2026-12-22T00:00:00.000Z",
                   "generation": 1, "owner_id": "secret-prose"}}),
    lambda r: httpx.Response(200, json={"active": True, "automatic_takeover": False,
                                        "holder": {"device_label": "크롤러 PC-ab12"}}),
    lambda r: httpx.Response(200, json=_status_payload(acquired_at="   ")),
    lambda r: httpx.Response(200, json=_status_payload(generation=True)),
    lambda r: httpx.Response(200, json=_status_payload(automatic_takeover=True)),
    lambda r: httpx.Response(200, json=_status_payload(active=False)),
    lambda r: httpx.Response(200, json={"active": True, "holder": None, "automatic_takeover": False}),
    lambda r: httpx.Response(200, content=b'{"active":true,"active":true,"holder":null,"automatic_takeover":false}'),
    lambda r: httpx.Response(200, content=b"{" + b" " * 17000 + b"}"),
    lambda r: httpx.Response(302, headers={"location": "https://outside.test/secret-prose"}),
    lambda r: httpx.Response(404, content=b"secret-prose"),
    lambda r: httpx.Response(409, json={"error": "not_owned", "detail": "secret-prose"}),
    lambda r: httpx.Response(503, content=b"secret-prose"),
    lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("secret-prose", request=r)),
], ids=[
    "missing_label", "non_public_label", "uppercase_hex", "newline_injection", "api_key_label",
    "extra_top_key", "extra_holder_key", "incomplete_holder", "blank_acquired_at", "bool_generation",
    "auto_takeover_true", "released_during_check", "active_without_holder", "duplicate_key",
    "oversized", "redirect", "not_found", "conflict_on_status", "unavailable", "read_timeout",
])
async def test_v2_busy_falls_back_to_generic_guidance_on_uncertain_status(status_response):
    seen = []

    def handler(request):
        seen.append(request.url.path)
        if request.url.path == "/api/v2/lock/claim":
            return httpx.Response(409, json={"error": "in_use", "automatic_takeover": False})
        assert request.url.host == "coordinator.test"
        return status_response(request)

    owner, client = controller(handler)
    async with client:
        with pytest.raises(OwnershipBusy) as captured:
            await owner.claim()
        message = str(captured.value)
        assert not owner.owned and owner.library is None
        assert "크롤러 PC-" not in message and "secret-prose" not in message
        assert SETTINGS.coordinator_api_key not in message
        assert "다른 PC가 보관함 사용 권한을 갖고 있을 수 있습니다." in message
    assert seen == ["/api/v2/lock/claim", "/api/lock/status"]


async def test_v2_busy_status_deadline_falls_back_without_retry(monkeypatch):
    import local_crawler.desktop.ownership as ownership_module
    monkeypatch.setattr(ownership_module, "_STATUS_TIMEOUT_SECONDS", 0.05)
    seen = []

    async def handler(request):
        seen.append(request.url.path)
        if request.url.path == "/api/v2/lock/claim":
            return httpx.Response(409, json={"error": "in_use", "automatic_takeover": False})
        await asyncio.sleep(0.5)
        return httpx.Response(200, json=_status_payload())

    owner, client = controller(handler)
    async with client:
        with pytest.raises(OwnershipBusy) as captured:
            await owner.claim()
        assert not owner.owned and "크롤러 PC-" not in str(captured.value)
    assert seen == ["/api/v2/lock/claim", "/api/lock/status"]


@pytest.mark.parametrize("stage,code", [
    ("claim", 401), ("claim", 403), ("status", 401), ("status", 403),
])
async def test_v2_auth_failure_is_distinguished_from_busy(stage, code):
    seen = []

    def handler(request):
        seen.append(request.url.path)
        if request.url.path == "/api/v2/lock/claim":
            if stage == "claim":
                return httpx.Response(code, content=b"secret-auth-prose")
            return httpx.Response(409, json={"error": "in_use", "automatic_takeover": False})
        return httpx.Response(code, content=b"secret-auth-prose")

    owner, client = controller(handler)
    async with client:
        with pytest.raises(OwnershipAuthenticationRejected) as captured:
            await owner.claim()
        assert not owner.owned
        assert "secret-auth-prose" not in str(captured.value)
    assert seen == (["/api/v2/lock/claim"] if stage == "claim"
                    else ["/api/v2/lock/claim", "/api/lock/status"])


async def test_v2_busy_sql_flow_releases_then_reacquires_with_library_head():
    root = Path(__file__).resolve().parents[1] / "services/pc-lock-coordinator"
    queries = json.loads((root / "queries.json").read_text(encoding="utf-8"))
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript((root / "schema.sql").read_text(encoding="utf-8"))
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path))
        if request.url.path == "/api/lock/status":
            row = db.execute(queries["status"]).fetchone()
            return httpx.Response(200, json={
                "active": bool(row), "holder": dict(row) if row else None,
                "automatic_takeover": False})
        body = json.loads(request.content)
        ph = hashlib.sha256(body["proof"].encode()).hexdigest()
        if request.url.path == "/api/v2/lock/claim":
            row = db.execute(queries["claim_v2"], [body["owner_id"], ph, body["device_label"]]).fetchone()
            db.commit()
            if not row:
                return httpx.Response(409, json={"error": "in_use", "automatic_takeover": False})
            return httpx.Response(200, json={
                "status": "owned", "generation": row["generation"],
                "automatic_takeover": False, "library": None})
        row = db.execute(queries["release_v2"], [
            body["owner_id"], ph, body["generation"], body["key_id"], body["known_revision"]]).fetchone()
        db.commit()
        return (httpx.Response(200, json={"status": "released", "generation": row["generation"],
                                          "automatic_takeover": False})
                if row else httpx.Response(409, json={"error": "not_owned_or_conflict"}))

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False)
    try:
        async with client:
            pc_a = SharedOwnership(SETTINGS.coordinator_origin, SETTINGS.coordinator_service_token,
                                   SETTINGS.coordinator_api_key, "a" * 32, "A" * 43,
                                   "크롤러 PC-aaaa", client=client, archive_mode=True)
            pc_b = SharedOwnership(SETTINGS.coordinator_origin, SETTINGS.coordinator_service_token,
                                   SETTINGS.coordinator_api_key, "b" * 32, "B" * 43,
                                   "크롤러 PC-bbbb", client=client, archive_mode=True)
            assert (await pc_a.claim())["generation"] == 1
            with pytest.raises(OwnershipBusy) as captured:
                await pc_b.claim()
            assert "크롤러 PC-aaaa가 보관함 사용 권한을 갖고 있습니다." in str(captured.value)
            assert not pc_b.owned
            pc_a.set_archive_release(None, 0)
            assert await pc_a.release_after_stop(quiesced=True)
            result = await pc_b.claim()
            assert result == {"generation": 2, "owned": True, "library": None}
            assert pc_b.owned
    finally:
        db.close()
    assert seen == [
        ("POST", "/api/v2/lock/claim"),
        ("POST", "/api/v2/lock/claim"),
        ("GET", "/api/lock/status"),
        ("POST", "/api/v2/lock/release"),
        ("POST", "/api/v2/lock/claim"),
    ]
