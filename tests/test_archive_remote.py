"""Synthetic ciphertext and MockTransport only; no live archive or network."""
import asyncio
from contextlib import contextmanager
import copy
import hashlib
import json
import threading
from types import SimpleNamespace

import httpx
import pytest

from local_crawler.desktop import archive_remote as module
from local_crawler.desktop.archive_remote import (
    ArchiveRemote, ArchiveRemoteCancelled, ArchiveRemoteError, PART_SIZE,
)
from local_crawler.desktop.ownership import (
    OwnershipAuthenticationRejected, OwnershipLost, OwnershipUnavailable,
)
from local_crawler.desktop.profile import ConnectionSettings


OBJECT = "a" * 32
KEY_ID = "b" * 64
OWNER = "c" * 32
CLAIM = {"owner_id": OWNER, "proof": "P" * 43, "generation": 7}
SETTINGS = ConnectionSettings("https://coordinator.test", "S" * 40, "K" * 40,
                              "tunnel_" + "d" * 32, "T" * 40)
NOW = "2026-12-07T01:02:03.000Z"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def parts_digest(parts):
    raw = "".join(str(part["idx"]) + ":" + part["sha256"] + "\n" for part in parts)
    return sha(raw.encode("utf-8"))


def descriptor(tmp_path, data):
    path = tmp_path / "opaque.encrypted"
    path.write_bytes(data)
    return {"object_id": OBJECT, "kind": "snapshot", "path": path,
            "size": len(data), "sha256": sha(data)}


class Service:
    """Minimal ack-preserving synthetic store with independent wire metadata."""
    def __init__(self, data, *, sealed=False):
        self.chunks = [data[i:i + PART_SIZE] for i in range(0, len(data), PART_SIZE)]
        self.parts = [{"idx": idx, "sha256": sha(chunk), "size": len(chunk)}
                      for idx, chunk in enumerate(self.chunks)]
        self.obj = {"object_id": OBJECT, "kind": "snapshot", "key_id": KEY_ID,
                    "owner_id": OWNER, "part_count": len(self.chunks), "total_size": len(data),
                    "sha256": sha(data), "state": "sealed" if sealed else "open",
                    "parts_digest": parts_digest(self.parts) if sealed else None, "created_at": NOW}
        self.saved = set(range(len(self.chunks))) if sealed else set()
        self.requests, self.puts = [], []
        self.hook = None

    def metadata(self):
        return {"object": copy.deepcopy(self.obj),
                "parts": [copy.deepcopy(p) for p in self.parts if p["idx"] in self.saved]}

    def __call__(self, request):
        assert request.url.scheme == "https" and request.url.host == "coordinator.test"
        assert not request.url.query
        assert request.headers["Authorization"] == "Bearer " + "K" * 40
        assert request.headers["OAI-Sites-Authorization"] == "Bearer " + "S" * 40
        assert request.headers["X-LRC-Owner"] == OWNER
        assert request.headers["X-LRC-Proof"] == "P" * 43
        assert request.headers["Accept-Encoding"] == "identity"
        self.requests.append(request)
        if self.hook:
            response = self.hook(request)
            if response is not None:
                return response
        path = request.url.path
        if path.endswith("/library"):
            return httpx.Response(200, json={"library": None})
        if path.endswith("/commit"):
            body = json.loads(request.content)
            assert body == {"object_id": OBJECT, "key_id": KEY_ID,
                            "expected_revision": 0, "pack_ids": []}
            return httpx.Response(200, json={"library": head(), "already_committed": False})
        if path.endswith("/objects"):
            assert json.loads(request.content) == {k: self.obj[k] for k in (
                "object_id", "kind", "key_id", "total_size", "part_count", "sha256")}
            return httpx.Response(200, json={"object_id": OBJECT})
        if "/parts/" in path:
            idx = int(path.rsplit("/", 1)[-1])
            if request.method == "GET":
                return httpx.Response(200, content=self.chunks[idx])
            assert request.content == self.chunks[idx]
            assert request.headers["X-LRC-Part-SHA256"] == self.parts[idx]["sha256"]
            already = idx in self.saved
            self.saved.add(idx)
            self.puts.append(idx)
            return httpx.Response(200, json={"object_id": OBJECT, "idx": idx,
                                             "already_uploaded": already})
        if path.endswith("/seal"):
            assert self.saved == set(range(len(self.chunks)))
            assert json.loads(request.content) == {"parts_digest": parts_digest(self.parts)}
            self.obj.update(state="sealed", parts_digest=parts_digest(self.parts))
            return httpx.Response(200, json={"object_id": OBJECT, "sealed": True})
        assert path.endswith("/objects/" + OBJECT)
        return httpx.Response(200, json=self.metadata())


def head():
    return {"key_id": KEY_ID, "head_revision": 1, "head_object": OBJECT, "head_kind": "seed",
            "head_owner_id": OWNER, "head_generation": 7, "updated_at": NOW}


def remote(handler, provider=lambda: dict(CLAIM)):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)
    return ArchiveRemote(SETTINGS, provider, client=client), client


async def test_roundtrip_resume_progress_and_source_unchanged(tmp_path):
    data = b"ciphertext" * (PART_SIZE // 10 + 1)
    desc = descriptor(tmp_path, data)
    original = desc["path"].stat()
    service, cancel = Service(data), threading.Event()
    seen = []

    def progress(value):
        assert set(value) == {"phase", "done", "total"}
        seen.append(value)
        cancel.set()

    transport, client = remote(service)
    async with client:
        with pytest.raises(ArchiveRemoteCancelled):
            await transport.upload_object(desc, key_id=KEY_ID, cancel=cancel, progress=progress)
        assert service.saved == {0} and service.obj["state"] == "open"
        result = await transport.upload_object(desc, key_id=KEY_ID)
        assert result["object"]["state"] == "sealed"
        assert service.puts == [0, 1]  # The acknowledged first part was skipped on resume.
        await transport.upload_object(desc, key_id=KEY_ID)  # Fully sealed resume also skips writes.
        assert service.puts == [0, 1]
        destination = tmp_path / "download.encrypted"
        assert await transport.download_object(OBJECT, destination) == result
        assert destination.read_bytes() == data
        assert await transport.commit(OBJECT, KEY_ID, 0, []) == head()
        assert await transport.library() is None
    assert desc["path"].read_bytes() == data
    after = desc["path"].stat()
    assert (original.st_size, original.st_mtime_ns) == (after.st_size, after.st_mtime_ns)
    assert seen[0]["done"] == PART_SIZE
    assert sorted(p.name for p in tmp_path.iterdir()) == ["download.encrypted", "opaque.encrypted"]


async def test_retry_lost_ack_and_current_claim_per_request(tmp_path, pauses):
    data = b"encrypted bytes"
    service, current = Service(data), dict(CLAIM)
    once = False

    def hook(request):
        nonlocal once
        current["generation"] += 1
        if request.method == "PUT" and not once:
            once = True
            service.saved.add(0)  # R2 and acknowledgement persisted before response was lost.
            raise httpx.ReadError("sensitive server text", request=request)

    service.hook = hook
    transport, client = remote(service, lambda: dict(current))
    async with client:
        await transport.upload_object(descriptor(tmp_path, data), key_id=KEY_ID)
    assert [int(r.headers["X-LRC-Generation"]) for r in service.requests] == list(
        range(7, 7 + len(service.requests)))
    assert service.puts == [0] and service.saved == {0}


@pytest.fixture
def pauses(monkeypatch):
    delays = []

    async def advance(seconds):
        if seconds:
            delays.append(seconds)

    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: sum(delays)))
    monkeypatch.setattr(module.asyncio, "sleep", advance)
    return delays


@pytest.mark.parametrize("status,error_type,body", [
    (401, OwnershipAuthenticationRejected, {}), (403, OwnershipAuthenticationRejected, {}),
    (409, OwnershipLost, {"error": "not_owned"}),
    (409, OwnershipUnavailable, {"error": "unexpected-secret"}),
    (302, OwnershipUnavailable, {}), (413, ArchiveRemoteError, {}), (503, OwnershipUnavailable, {}),
    (429, OwnershipUnavailable, {}),
])
async def test_http_failures_redacted_and_retry_policy(status, error_type, body, pauses):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(status, json=body, headers={"Location": "https://evil.test/?secret"})

    transport, client = remote(handler)
    async with client:
        with pytest.raises(error_type) as captured:
            await transport.library()
    if status in {503, 429}:
        assert 100 <= sum(pauses) <= 120 and 5 < len(seen) <= 20
        assert 0 < pauses[0] < max(pauses) <= 30
    else:
        assert not pauses and len(seen) == 1
    assert "secret" not in str(captured.value) and "PPPPP" not in str(captured.value)
    assert all(r.url.host == "coordinator.test" for r in seen)


async def test_part_retry_window_survives_connection_loss_and_throttling(tmp_path, pauses):
    data = b"opaque"
    service, progress = Service(data), []
    attempts = []

    def hook(request):
        if request.method == "PUT":
            attempts.append(request.content)
            if sum(pauses) < 35:
                raise httpx.ConnectError("offline")
            if sum(pauses) < 75:
                return httpx.Response(503)
            if sum(pauses) < 95:
                return httpx.Response(429)

    service.hook = hook
    transport, client = remote(service)
    async with client:
        result = await transport.upload_object(descriptor(tmp_path, data), key_id=KEY_ID, progress=progress.append)
    assert result["object"]["state"] == "sealed" and attempts == [data] * (len(pauses) + 1)
    assert 95 <= sum(pauses) <= 120 and pauses == sorted(pauses)
    assert progress == [{"phase": "upload", "done": len(data), "total": len(data)}]


async def test_retry_cancel_or_deadline_prevents_another_request(tmp_path, monkeypatch, pauses):
    cancel = threading.Event()
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(503)

    transport, client = remote(handler)
    async with client:
        budget = module._Budget()
        budget.deadline = .01
        with pytest.raises(ArchiveRemoteCancelled):
            await transport.object_metadata(OBJECT, _budget=budget)
        assert sum(pauses) <= .01 and len(calls) == 1

        async def stop(seconds):
            if seconds:
                cancel.set()

        monkeypatch.setattr(module.asyncio, "sleep", stop)
        with pytest.raises(ArchiveRemoteCancelled):
            await transport.upload_object(descriptor(tmp_path, b"opaque"), key_id=KEY_ID, cancel=cancel)
        assert len(calls) == 2 and cancel.is_set()


async def test_retry_policy_never_extends_commit_or_infers_refusal_after_lost_answer(pauses):
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) <= 5:
            raise httpx.ReadError("lost answer")
        return httpx.Response(409, json={"error": "not_owned_or_conflict"})

    transport, client = remote(handler)
    async with client:
        with pytest.raises(OwnershipUnavailable):
            await transport.commit(OBJECT, KEY_ID, 0, [])
        assert len(calls) == 4 and sum(pauses) == pytest.approx(.6)
        with pytest.raises(ArchiveRemoteError) as captured:
            await transport.commit(OBJECT, KEY_ID, 0, [])
        assert not captured.value.rejected and len(calls) == 6


async def test_retry_policy_stops_if_the_conflict_body_is_interrupted(pauses):
    class Broken(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"error":'
            raise httpx.ReadError("synthetic")

    transport, client = remote(lambda req: httpx.Response(409, stream=Broken()))
    async with client:
        with pytest.raises(module.OwnershipResponseUnclear):
            await transport.library()
    assert not pauses


@pytest.mark.parametrize("commit", [False, True])
async def test_timeout_after_409_headers_is_unclear_and_never_retried(monkeypatch, pauses, commit):
    class Stalled(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"{"
            await asyncio.Future()

    requests = []

    def conflict(request):
        requests.append(request)
        return httpx.Response(409, stream=Stalled())

    timeout = asyncio.timeout
    monkeypatch.setattr(module.asyncio, "timeout", lambda n: timeout(.02 if n == 7 else n))
    transport, client = remote(conflict)
    async with client:
        with pytest.raises(module.OwnershipResponseUnclear):
            if commit:
                await transport.commit(OBJECT, KEY_ID, 0, [])
            else:
                await transport.library()
    assert len(requests) == 1 and not pauses


@pytest.mark.parametrize("raw", [b"not json", b"[]", b'{"library":null,"library":null}',
                                  b'{"library":NaN}', b'{"library":null,"extra":1}',
                                  b" " * (1024 * 1024 + 1)],
                         ids=["invalid", "array", "duplicate", "nan", "extra", "oversized"])
async def test_malformed_bounded_json(raw):
    transport, client = remote(lambda _: httpx.Response(200, content=raw))
    async with client:
        with pytest.raises(ArchiveRemoteError):
            await transport.library()


@pytest.mark.parametrize("change", [
    lambda v: v["parts"].reverse(),
    lambda v: v["parts"].pop(),
    lambda v: v["parts"][0].update(sha256="z" * 64),
    lambda v: v["parts"][0].update(size=1),
    lambda v: v["object"].update(total_size=True),
    lambda v: v["object"].update(kind=[]),
    lambda v: v["object"].update(parts_digest="0" * 64),
    lambda v: v.update(extra="private"),
])
async def test_metadata_order_size_hash_and_shape_rejected(tmp_path, change):
    service = Service(b"x" * (PART_SIZE + 1), sealed=True)
    value = service.metadata()
    change(value)
    transport, client = remote(lambda _: httpx.Response(200, json=value))
    destination = tmp_path / "opaque"
    async with client:
        with pytest.raises(ArchiveRemoteError):
            await transport.download_object(OBJECT, destination)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("fault", ["whole_hash", "part_hash", "oversized", "short", "open"])
async def test_download_integrity_failures_leave_no_partial(tmp_path, fault):
    service = Service(b"opaque encrypted data", sealed=True)
    if fault == "whole_hash":
        service.obj["sha256"] = "0" * 64
    if fault == "open":
        service.obj.update(state="open", parts_digest=None)

    def hook(request):
        if "/parts/" in request.url.path:
            if fault == "part_hash":
                return httpx.Response(200, content=b"X" * len(service.chunks[0]))
            if fault == "oversized":
                return httpx.Response(200, content=service.chunks[0] + b"X")
            if fault == "short":
                return httpx.Response(200, content=service.chunks[0][:-1])

    service.hook = hook
    transport, client = remote(service)
    async with client:
        with pytest.raises(ArchiveRemoteError):
            await transport.download_object(OBJECT, tmp_path / "download")
    assert list(tmp_path.iterdir()) == []


async def test_existing_destination_and_racing_publication_are_preserved(tmp_path):
    service = Service(b"opaque", sealed=True)
    destination = tmp_path / "keep"
    destination.write_bytes(b"existing")
    transport, client = remote(service)
    async with client:
        with pytest.raises(ArchiveRemoteError):
            await transport.download_object(OBJECT, destination)
        assert not service.requests
        destination.unlink()

        def progress(_):
            destination.write_bytes(b"racing existing")

        with pytest.raises(ArchiveRemoteError):
            await transport.download_object(OBJECT, destination, progress=progress)
    assert destination.read_bytes() == b"racing existing"
    assert len(list(tmp_path.iterdir())) == 1


async def test_cancel_pending_request_is_prompt_and_cleans_own_partial(tmp_path):
    service = Service(b"opaque", sealed=True)
    entered, stopped = asyncio.Event(), asyncio.Event()
    cancel = threading.Event()

    async def handler(request):
        if "/parts/" in request.url.path:
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()
        return service(request)

    transport, client = remote(handler)
    untouched = tmp_path / "other-partial"
    untouched.write_bytes(b"preserve")
    async with client:
        task = asyncio.create_task(transport.download_object(OBJECT, tmp_path / "dest", cancel=cancel))
        await asyncio.wait_for(entered.wait(), 2)
        cancel.set()
        with pytest.raises(ArchiveRemoteCancelled):
            await asyncio.wait_for(task, 1)
        assert stopped.is_set()
    assert list(tmp_path.iterdir()) == [untouched]


async def test_async_task_cancellation_cleanup(tmp_path):
    service = Service(b"opaque", sealed=True)
    entered = asyncio.Event()

    async def handler(request):
        if "/parts/" in request.url.path:
            entered.set()
            await asyncio.Event().wait()
        return service(request)

    transport, client = remote(handler)
    async with client:
        task = asyncio.create_task(transport.download_object(OBJECT, tmp_path / "dest"))
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert list(tmp_path.iterdir()) == []


async def test_upload_bounded_reads_and_mismatch_before_registration(tmp_path, monkeypatch):
    data = b"opaque!" * (PART_SIZE // 7 + 1)
    desc = descriptor(tmp_path, data)
    real_open, reads = module._open_file, []

    class Guard:
        def __init__(self, handle):
            self.handle = handle

        def __getattr__(self, name):
            return getattr(self.handle, name)

        def read(self, count=-1):
            assert 0 < count <= PART_SIZE
            reads.append(count)
            return self.handle.read(count)

    @contextmanager
    def guarded(path):
        with real_open(path) as handle:
            yield Guard(handle)

    monkeypatch.setattr(module, "_open_file", guarded)
    service = Service(data)
    transport, client = remote(service)
    async with client:
        wrong = dict(desc, sha256="0" * 64)
        with pytest.raises(ArchiveRemoteError):
            await transport.upload_object(wrong, key_id=KEY_ID)
        assert service.requests == []
        await transport.upload_object(desc, key_id=KEY_ID)
    assert max(reads) == PART_SIZE and len(reads) >= 6


async def test_conflicting_acknowledged_part_never_overwritten(tmp_path):
    service = Service(b"opaque")
    service.saved = {0}
    service.parts[0]["sha256"] = "0" * 64
    transport, client = remote(service)
    async with client:
        with pytest.raises(ArchiveRemoteError):
            await transport.upload_object(descriptor(tmp_path, b"opaque"), key_id=KEY_ID)
    assert service.puts == [] and service.obj["state"] == "open"


async def test_current_ownership_missing_stops_before_network():
    seen = []
    transport, client = remote(lambda req: seen.append(req), lambda: None)
    async with client:
        with pytest.raises(OwnershipLost):
            await transport.library()
    assert seen == []


async def test_client_lifetime_and_default_safety(monkeypatch):
    supplied = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"library": None})))
    transport = ArchiveRemote(SETTINGS, lambda: dict(CLAIM), client=supplied)
    await transport.aclose()
    assert not supplied.is_closed
    await supplied.aclose()
    real_factory, options = httpx.AsyncClient, {}

    def factory(**kwargs):
        options.update(kwargs)
        return real_factory(transport=httpx.MockTransport(lambda _: httpx.Response(200)), **kwargs)

    monkeypatch.setattr(module.httpx, "AsyncClient", factory)
    owned = ArchiveRemote(SETTINGS, lambda: dict(CLAIM))
    await owned.aclose()
    assert owned._client.is_closed
    assert options["trust_env"] is False and options["follow_redirects"] is False


@pytest.mark.parametrize("object_id", ["../other", "a" * 32 + "?key=value", "https://evil.test", "A" * 32])
async def test_ids_cannot_change_fixed_origin_or_paths(object_id):
    seen = []
    transport, client = remote(lambda req: seen.append(req))
    async with client:
        with pytest.raises(ArchiveRemoteError):
            await transport.object_metadata(object_id)
    assert seen == []


async def test_download_partial_stream_network_retry_is_not_appended_twice(tmp_path, pauses):
    data = b"opaque" * (1024 * 1024 // 3)
    service, attempts = Service(data, sealed=True), 0

    class Interrupted(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield data[:1024 * 1024]
            raise httpx.ReadError("untrusted sensitive text")

    def hook(request):
        nonlocal attempts
        if "/parts/" in request.url.path:
            attempts += 1
            if attempts == 1:
                return httpx.Response(200, stream=Interrupted())

    service.hook = hook
    transport, client = remote(service)
    async with client:
        await transport.download_object(OBJECT, tmp_path / "download")
    assert attempts == 2 and (tmp_path / "download").read_bytes() == data
    assert len(list(tmp_path.iterdir())) == 1


async def test_mutated_upload_source_cannot_be_sealed(tmp_path):
    data = b"opaque"
    desc, service = descriptor(tmp_path, data), Service(data)

    def hook(request):
        if request.method == "PUT":
            # Simulates a writer violating the caller's private immutable-cache contract.
            desc["path"].write_bytes(data + b"changed")

    service.hook = hook
    transport, client = remote(service)
    async with client:
        with pytest.raises(ArchiveRemoteError):
            await transport.upload_object(desc, key_id=KEY_ID)
    assert service.obj["state"] == "open"
    assert not any(r.url.path.endswith("/seal") for r in service.requests)
    assert desc["path"].read_bytes() == data + b"changed"


async def test_hardlinked_upload_is_rejected_before_network(tmp_path):
    desc = descriptor(tmp_path, b"opaque")
    (tmp_path / "other").hardlink_to(desc["path"])
    service = Service(b"opaque")
    transport, client = remote(service)
    async with client:
        with pytest.raises(ArchiveRemoteError):
            await transport.upload_object(desc, key_id=KEY_ID)
    assert service.requests == []


async def test_deadline_stops_before_request(monkeypatch):
    original = module._Budget.__init__

    def expired(self, cancel=None, progress=None):
        original(self, cancel, progress)
        self.deadline = 0

    monkeypatch.setattr(module._Budget, "__init__", expired)
    seen = []
    transport, client = remote(lambda req: seen.append(req))
    async with client:
        with pytest.raises(ArchiveRemoteCancelled):
            await transport.library()
    assert seen == []


async def test_actual_server_combined_conflict_is_explicit_rejection_not_ownership_loss():
    seen, claim = [], dict(CLAIM)

    def handler(request):
        seen.append(request)
        return httpx.Response(409, json={"error": "not_owned_or_conflict"})

    transport, client = remote(handler, lambda: dict(claim))
    async with client:
        with pytest.raises(ArchiveRemoteError) as captured:
            await transport.commit(OBJECT, KEY_ID, 0, [])
    assert type(captured.value) is ArchiveRemoteError
    assert not isinstance(captured.value, (OwnershipLost, module.OwnershipResponseUnclear))
    assert claim == CLAIM and len(seen) == 1
    assert "not_owned_or_conflict" not in str(captured.value)


@pytest.mark.parametrize("raw", [
    b'{"error":"unexpected-secret"}', b'{"error":"not_owned_or_conflict","extra":1}',
    b'{"error":"not_owned_or_conflict","error":"not_owned_or_conflict"}',
    b"not json", b"[]", b" " * (module.MAX_JSON + 1),
], ids=["unknown", "extra", "duplicate", "invalid", "array", "oversized"])
async def test_malformed_conflict_response_remains_unclear(raw):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(409, content=raw)

    transport, client = remote(handler)
    async with client:
        with pytest.raises(module.OwnershipResponseUnclear) as captured:
            await transport.commit(OBJECT, KEY_ID, 0, [])
    assert "secret" not in str(captured.value) and len(seen) == 1


@pytest.mark.parametrize("extra_free", [0, 12, 23], ids=["floor-only", "whole-only", "one-byte-short"])
async def test_download_preflight_reserves_whole_plus_part_and_preserves_cache(
        tmp_path, monkeypatch, extra_free):
    data = b"ciphertext12"
    assert len(data) == 12
    service, claim, checks = Service(data, sealed=True), dict(CLAIM), []
    keep = {tmp_path / ".lrc-transfer-other-call": b"existing ciphertext",
            tmp_path / ".lrc-part-other-call": b"existing partial",
            tmp_path / "claim.json": b'{"phase":"owned"}'}
    for path, content in keep.items():
        path.write_bytes(content)

    def usage(path):
        checks.append(path)
        return SimpleNamespace(free=module.MIN_FREE_BYTES + extra_free)

    def no_temp_creation(*args, **kwargs):
        pytest.fail("A failed disk preflight must not create temporary files")

    monkeypatch.setattr(module.shutil, "disk_usage", usage)
    monkeypatch.setattr(module.tempfile, "mkstemp", no_temp_creation)
    transport, client = remote(service, lambda: dict(claim))
    async with client:
        with pytest.raises(ArchiveRemoteError, match="여유 공간"):
            await transport.download_object(OBJECT, tmp_path / "download")
    assert checks == [module._fs(tmp_path)]
    assert len(service.requests) == 1  # Metadata only: no part request on insufficient space.
    assert not any("/parts/" in r.url.path for r in service.requests)
    assert claim == CLAIM and set(tmp_path.iterdir()) == set(keep)
    assert all(path.read_bytes() == content for path, content in keep.items())


@pytest.mark.parametrize("phase", ["receive", "append", "publish"])
async def test_download_stops_on_midflight_freefall_and_cleans_only_own_files(
        tmp_path, monkeypatch, phase):
    data = b"tiny opaque bytes"
    service, claim = Service(data, sealed=True), dict(CLAIM)
    available = {"free": module.MIN_FREE_BYTES + 2 * len(data)}
    keep = {tmp_path / ".lrc-transfer-previous": b"old cache",
            tmp_path / ".lrc-part-previous": b"old partial",
            tmp_path / "claim.json": b'{"phase":"owned"}'}
    for path, content in keep.items():
        path.write_bytes(content)
    checks = []

    def usage(path):
        checks.append(path)
        return SimpleNamespace(free=available["free"])

    def hook(request):
        if phase == "receive" and "/parts/" in request.url.path:
            available["free"] = module.MIN_FREE_BYTES - 1

    service.hook = hook
    monkeypatch.setattr(module.shutil, "disk_usage", usage)
    transport, client = remote(service, lambda: dict(claim))
    real_request = transport._request

    async def request_with_competing_writer(*args, **kwargs):
        value = await real_request(*args, **kwargs)
        if phase == "append" and kwargs.get("expected_part") is not None:
            assert kwargs["sink"].tell() == len(data)  # Verified part already received.
            available["free"] = module.MIN_FREE_BYTES - 1
        return value

    def progress(_):
        if phase == "publish":
            available["free"] = module.MIN_FREE_BYTES - 1

    monkeypatch.setattr(transport, "_request", request_with_competing_writer)
    async with client:
        with pytest.raises(ArchiveRemoteError, match="여유 공간"):
            await transport.download_object(OBJECT, tmp_path / "download", progress=progress)
    assert sum("/parts/" in r.url.path for r in service.requests) == 1
    assert len(checks) >= 3 and all(path == module._fs(tmp_path) for path in checks)
    assert claim == CLAIM and set(tmp_path.iterdir()) == set(keep)
    assert all(path.read_bytes() == content for path, content in keep.items())


async def test_download_exact_space_reservation_boundary_succeeds(tmp_path, monkeypatch):
    data = b"tiny encrypted object"
    service = Service(data, sealed=True)
    monkeypatch.setattr(module.shutil, "disk_usage", lambda _: SimpleNamespace(
        free=module.MIN_FREE_BYTES + 2 * len(data)))
    transport, client = remote(service)
    async with client:
        await transport.download_object(OBJECT, tmp_path / "download")
    assert (tmp_path / "download").read_bytes() == data
    assert len(list(tmp_path.iterdir())) == 1
