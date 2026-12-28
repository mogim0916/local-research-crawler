"""Fenced ciphertext transport. No keys, database access, or plaintext handling."""
from __future__ import annotations

import asyncio
from contextlib import suppress
import hashlib
import json
import os
import re
import shutil
import tempfile
import time

import httpx

from ..archive_bundle import BundleError, _fs, _normal, _open_file, _publish, _safe_path
from .ownership import (
    OwnershipAuthenticationRejected, OwnershipLost, OwnershipResponseUnclear,
    OwnershipUnavailable,
)
from .profile import ConnectionSettings

PART_SIZE = 8 * 1024 * 1024
MAX_SIZE = 32 * 1024 ** 3
MAX_JSON = 1024 * 1024
MIN_FREE_BYTES = 256 * 1024 * 1024
_ROOT = "/api/v2/archive"
_MESSAGE = "보관함 전송 응답 또는 암호문을 확인할 수 없습니다."
_RETRY_DELAYS = (1, 2, 4, 8, 15, 20, 20, 20, 20)
_COMMIT_DELAYS = (.1, .2, .3)


class ArchiveRemoteError(OwnershipUnavailable):
    """Redacted protocol, validation, or local ciphertext failure."""


class ArchiveRemoteCancelled(ArchiveRemoteError):
    """Cancellation or the whole-operation deadline expired."""


def _fail():
    return ArchiveRemoteError(_MESSAGE)


def _refusal(exc, attempt):
    # Only the first response can rule out a previous request having committed.
    exc.rejected = attempt == 0
    return exc


def _hex(value, length=64):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{%d}" % length, value) is not None


def _integer(value, low, high):
    return type(value) is int and low <= value <= high


def _exact(value, fields):
    if type(value) is not dict or set(value) != set(fields):
        raise _fail()


def _digest(parts):
    return hashlib.sha256("".join(f"{p['idx']}:{p['sha256']}\n" for p in parts).encode()).hexdigest()


def _head(value):
    if value is None:
        return None
    _exact(value, ("key_id", "head_revision", "head_object", "head_kind", "head_owner_id",
                   "head_generation", "updated_at"))
    if (not _hex(value["key_id"]) or not _hex(value["head_object"], 32)
            or not _hex(value["head_owner_id"], 32)
            or value["head_kind"] not in ("seed", "final")
            or not _integer(value["head_revision"], 1, 2**53 - 1)
            or not _integer(value["head_generation"], 1, 2**53 - 1)
            or type(value["updated_at"]) is not str or not 0 < len(value["updated_at"]) <= 128):
        raise _fail()
    return value


def _metadata(value, object_id):
    _exact(value, ("object", "parts"))
    obj, parts = value["object"], value["parts"]
    _exact(obj, ("object_id", "kind", "key_id", "owner_id", "part_count", "total_size",
                 "sha256", "state", "parts_digest", "created_at"))
    if (obj["object_id"] != object_id or obj["kind"] not in ("snapshot", "pack")
            or not _hex(obj["key_id"]) or not _hex(obj["owner_id"], 32)
            or not _integer(obj["part_count"], 1, 4096)
            or not _integer(obj["total_size"], 1, MAX_SIZE)
            or obj["part_count"] != (obj["total_size"] + PART_SIZE - 1) // PART_SIZE
            or not _hex(obj["sha256"]) or obj["state"] not in ("open", "sealed")
            or type(obj["created_at"]) is not str or not 0 < len(obj["created_at"]) <= 128
            or type(parts) is not list or len(parts) > obj["part_count"]):
        raise _fail()
    previous = -1
    for part in parts:
        _exact(part, ("idx", "sha256", "size"))
        if (not _integer(part["idx"], 0, obj["part_count"] - 1) or part["idx"] <= previous
                or not _hex(part["sha256"]) or type(part["size"]) is not int
                or part["size"] != min(PART_SIZE, obj["total_size"] - part["idx"] * PART_SIZE)):
            raise _fail()
        previous = part["idx"]
    if obj["state"] == "sealed":
        if (len(parts) != obj["part_count"] or not _hex(obj["parts_digest"])
                or obj["parts_digest"] != _digest(parts)):
            raise _fail()
    elif obj["parts_digest"] is not None:
        raise _fail()
    return value


class _Budget:
    def __init__(self, cancel=None, progress=None):
        self.cancel, self.progress = cancel, progress
        self.deadline = time.monotonic() + 7200

    def check(self, path=None, required=0):
        if ((self.cancel is not None and self.cancel.is_set())
                or time.monotonic() >= self.deadline):
            raise ArchiveRemoteCancelled("보관함 전송이 취소되었거나 제한 시간이 지났습니다.")
        if path is not None and shutil.disk_usage(_fs(path)).free < required + MIN_FREE_BYTES:
            raise ArchiveRemoteError("보관함을 내려받을 디스크 여유 공간이 부족합니다.")

    def report(self, phase, done, total):
        self.check()
        if self.progress:
            self.progress({"phase": phase, "done": done, "total": total})

    async def wait(self, awaitable, check=None):
        task = asyncio.ensure_future(awaitable)
        try:
            while not task.done():
                self.check()
                if check:
                    check()
                await asyncio.wait({task}, timeout=min(.05, max(0, self.deadline - time.monotonic())))
            self.check()
            return await task
        finally:
            if not task.done():
                task.cancel()
            with suppress(BaseException):
                await task


class ArchiveRemote:
    def __init__(self, settings: ConnectionSettings, claim_provider, check=None, *, client=None,
                 part_size=PART_SIZE):
        if not isinstance(settings, ConnectionSettings) or not callable(claim_provider):
            raise _fail()
        if type(part_size) is not int or part_size != PART_SIZE:
            raise _fail()
        self._origin = settings.coordinator_origin.rstrip("/")
        self._authentication = {"OAI-Sites-Authorization": "Bearer " + settings.coordinator_service_token,
                                "Authorization": "Bearer " + settings.coordinator_api_key}
        self._provider = claim_provider
        self._check = check
        self._owns_client = client is None
        self._client = client if client is not None else httpx.AsyncClient(
            trust_env=False, follow_redirects=False, timeout=7)

    async def aclose(self):
        if self._owns_client:
            await self._client.aclose()

    def _headers(self):
        claim = self._provider()
        if (type(claim) is not dict or set(claim) != {"owner_id", "proof", "generation"}
                or not _hex(claim["owner_id"], 32) or type(claim["proof"]) is not str
                or re.fullmatch(r"[A-Za-z0-9_-]{43}", claim["proof"]) is None
                or not _integer(claim["generation"], 1, 2**53 - 1)):
            raise OwnershipLost("이 컴퓨터의 실행 권한을 확인할 수 없습니다.")
        return {**self._authentication, "Accept-Encoding": "identity", "X-LRC-Owner": claim["owner_id"],
                "X-LRC-Proof": claim["proof"], "X-LRC-Generation": str(claim["generation"])}

    @staticmethod
    def _json(raw):
        def unique(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise _fail()
                result[key] = value
            return result
        try:
            value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique,
                               parse_constant=lambda _: (_ for _ in ()).throw(_fail()))
        except (ValueError, UnicodeError, RecursionError):
            raise _fail() from None
        if type(value) is not dict:
            raise _fail()
        return value

    async def _request(self, method, suffix, budget, *, body=None, binary=None,
                       part_hash=None, expected_part=None, sink=None, disk_root=None):
        # Only internal suffixes, validated object IDs and integer indices reach this point.
        commit = suffix == "/commit"
        delays = _COMMIT_DELAYS if commit else _RETRY_DELAYS
        until = time.monotonic() + 120
        for attempt in range(len(delays) + 1):
            budget.check()
            if self._check:
                self._check()
            remaining = until - time.monotonic()
            if remaining <= 0:
                break
            headers = self._headers()
            if part_hash is not None:
                headers["X-LRC-Part-SHA256"] = part_hash
                headers["Content-Type"] = "application/octet-stream"
            try:
                status, value = await budget.wait(self._exchange(
                    method, suffix, headers, body, binary, expected_part, sink, budget, disk_root, remaining), self._check)
            except (httpx.HTTPError, TimeoutError, ConnectionError):
                pass
            else:
                if status == 200:
                    return value
                if status in {401, 403}:
                    raise _refusal(OwnershipAuthenticationRejected("공유 연결 인증이 거절됐습니다."), attempt)
                if status == 409 and value.get("error") == "not_owned":
                    raise _refusal(OwnershipLost("이 컴퓨터의 실행 권한이 유효하지 않습니다."), attempt)
                if status == 409 and value == {"error": "not_owned_or_conflict"}:
                    # The server combines a failed fence and CAS/object conflicts; neither
                    # an owned claim nor its loss can be inferred from this rejection.
                    error = ArchiveRemoteError("보관함 저장 권한 또는 최신 판본 조건이 맞지 않아 요청이 거절됐습니다.")
                    raise _refusal(error, attempt)
                if status != 429 and not 500 <= status <= 599:
                    if not commit and 400 <= status < 500:
                        raise _refusal(ArchiveRemoteError("보관함 전송 요청이 거절됐습니다."), 0)
                    raise OwnershipResponseUnclear(_MESSAGE)
            if attempt == len(delays) or time.monotonic() + delays[attempt] >= until:
                break
            delay = min(delays[attempt], max(0, budget.deadline - time.monotonic()))
            await budget.wait(asyncio.sleep(delay), self._check)
        raise OwnershipUnavailable("보관함 서비스에 일시적으로 연결할 수 없습니다.")

    async def _exchange(self, method, suffix, headers, body, binary, expected_part, sink,
                        budget, disk_root, remaining):
        timeout = min(remaining, 120 if binary is not None or expected_part is not None else 7)
        async with asyncio.timeout(timeout) as timer:
            async with self._client.stream(method, self._origin + _ROOT + suffix,
                                           headers=headers, json=body, content=binary,
                                           timeout=timeout, follow_redirects=False) as response:
                status = response.status_code
                # Error bodies are untrusted and unnecessary, except the fenced 409 code.
                if status >= 300 and status != 409:
                    return status, {}
                invalid = OwnershipResponseUnclear(_MESSAGE) if status == 409 else _fail()
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise invalid
                if status == 200 and expected_part is not None:
                    sink.seek(0)
                    sink.truncate()
                    digest, size = hashlib.sha256(), 0
                    async for chunk in response.aiter_bytes(chunk_size=1024 * 1024):
                        budget.check(disk_root, required=len(chunk))
                        size += len(chunk)
                        if size > expected_part["size"]:
                            raise _fail()
                        digest.update(chunk)
                        sink.write(chunk)
                    if size != expected_part["size"] or digest.hexdigest() != expected_part["sha256"]:
                        raise _fail()
                    return status, {}
                raw = bytearray()
                try:
                    async for chunk in response.aiter_bytes(chunk_size=65536):
                        raw.extend(chunk)
                        if len(raw) > MAX_JSON:
                            raise invalid
                    return status, self._json(raw)
                except (httpx.HTTPError, TimeoutError, ConnectionError, asyncio.CancelledError) as exc:
                    # asyncio.timeout cancels the reader before converting cancellation to TimeoutError.
                    if status == 409 and (timer.expired() or not isinstance(exc, asyncio.CancelledError)):
                        raise invalid from None
                    raise
                except ArchiveRemoteError:
                    raise invalid from None

    async def library(self):
        value = await self._request("GET", "/library", _Budget())
        _exact(value, ("library",))
        return _head(value["library"])

    async def object_metadata(self, object_id, *, cancel=None, _budget=None):
        if not _hex(object_id, 32):
            raise _fail()
        value = await self._request("GET", "/objects/" + object_id, _budget or _Budget(cancel))
        return _metadata(value, object_id)

    @staticmethod
    def _ack(value, object_id, *, idx=None, sealed=False):
        fields = {"object_id"}
        optional = {"already_registered"} if idx is None and not sealed else set()
        if idx is not None:
            fields.add("idx")
            optional = {"already_uploaded"}
        if sealed:
            optional = {"sealed"}
        if (type(value) is not dict or not fields <= set(value) <= fields | optional
                or value["object_id"] != object_id
                or (idx is not None and (type(value["idx"]) is not int or value["idx"] != idx))
                or any(type(value[k]) is not bool for k in optional if k in value)
                or (sealed and "sealed" in value and value["sealed"] is not True)):
            raise _fail()

    async def upload_object(self, descriptor, *, key_id, cancel=None, progress=None):
        budget = _Budget(cancel, progress)
        try:
            _exact(descriptor, ("object_id", "kind", "path", "size", "sha256"))
            object_id, size = descriptor["object_id"], descriptor["size"]
            if (not _hex(object_id, 32) or not _hex(key_id) or not _hex(descriptor["sha256"])
                    or descriptor["kind"] not in ("snapshot", "pack")
                    or not _integer(size, 1, MAX_SIZE)):
                raise _fail()
            path = _safe_path(descriptor["path"], local=True)
            with _open_file(path) as source:
                stamp = os.fstat(source.fileno())
                if stamp.st_size != size:
                    raise _fail()
                digest = hashlib.sha256()
                parts = []
                while chunk := source.read(PART_SIZE):
                    budget.check()
                    digest.update(chunk)
                    parts.append({"idx": len(parts), "size": len(chunk),
                                  "sha256": hashlib.sha256(chunk).hexdigest()})
                    await asyncio.sleep(0)
                if digest.hexdigest() != descriptor["sha256"]:
                    raise _fail()
                registration = {k: descriptor[k] for k in ("object_id", "kind", "sha256")}
                registration.update(key_id=key_id, total_size=size, part_count=len(parts))
                value = await self._request("POST", "/objects", budget, body=registration)
                self._ack(value, object_id)
                metadata = await self.object_metadata(object_id, _budget=budget)
                obj = metadata["object"]
                if any(obj[k] != registration[k] for k in registration):
                    raise _fail()
                acknowledged = {p["idx"]: p for p in metadata["parts"]}
                if any(parts[idx] != part for idx, part in acknowledged.items()):
                    raise _fail()
                source.seek(0)
                second_digest, done = hashlib.sha256(), 0
                for part in parts:
                    budget.check()
                    chunk = source.read(part["size"])
                    if len(chunk) != part["size"] or hashlib.sha256(chunk).hexdigest() != part["sha256"]:
                        raise _fail()
                    second_digest.update(chunk)
                    if part["idx"] not in acknowledged:
                        value = await self._request("PUT", f"/objects/{object_id}/parts/{part['idx']}",
                                                    budget, binary=chunk, part_hash=part["sha256"])
                        self._ack(value, object_id, idx=part["idx"])
                    done += len(chunk)
                    budget.report("upload", done, size)
                    await asyncio.sleep(0)
                after = os.fstat(source.fileno())
                if ((stamp.st_size, stamp.st_mtime_ns) != (after.st_size, after.st_mtime_ns)
                        or source.read(1) or second_digest.hexdigest() != descriptor["sha256"]):
                    raise _fail()
                if obj["state"] != "sealed":
                    value = await self._request("POST", f"/objects/{object_id}/seal", budget,
                                               body={"parts_digest": _digest(parts)})
                    self._ack(value, object_id, sealed=True)
                result = await self.object_metadata(object_id, _budget=budget)
                if result["object"]["state"] != "sealed" or result["parts"] != parts:
                    raise _fail()
                if any(result["object"][k] != registration[k] for k in registration):
                    raise _fail()
                return result
        except (OSError, BundleError, TypeError, KeyError):
            raise _fail() from None

    async def download_object(self, object_id, destination, *, cancel=None, progress=None):
        budget, temporary, part_file = _Budget(cancel, progress), None, None
        try:
            destination = _safe_path(destination, exists=False, local=True)
            if _fs(destination).exists():
                raise _fail()
            metadata = await self.object_metadata(object_id, _budget=budget)
            obj = metadata["object"]
            if obj["state"] != "sealed":
                raise _fail()
            # Whole output and one part coexist on this same volume. Reserve both
            # before creating any temporary files; callers' existing cache is untouched.
            budget.check(destination.parent, obj["total_size"] + min(PART_SIZE, obj["total_size"]))
            descriptor, name = tempfile.mkstemp(prefix=".lrc-transfer-", dir=_fs(destination.parent))
            temporary = _normal(name)
            with os.fdopen(descriptor, "w+b") as output:
                digest, done = hashlib.sha256(), 0
                for part in metadata["parts"]:
                    budget.check(destination.parent)
                    # A retry starts this single-part file from zero; the completed output is preserved.
                    descriptor, name = tempfile.mkstemp(prefix=".lrc-part-", dir=_fs(destination.parent))
                    part_file = _normal(name)
                    with os.fdopen(descriptor, "w+b") as sink:
                        await self._request("GET", f"/objects/{object_id}/parts/{part['idx']}", budget,
                                            expected_part=part, sink=sink, disk_root=destination.parent)
                        sink.seek(0)
                        while chunk := sink.read(1024 * 1024):
                            budget.check(destination.parent, required=len(chunk))
                            digest.update(chunk)
                            output.write(chunk)
                            done += len(chunk)
                            await asyncio.sleep(0)
                    _fs(part_file).unlink()
                    part_file = None
                    budget.report("download", done, obj["total_size"])
                if done != obj["total_size"] or digest.hexdigest() != obj["sha256"]:
                    raise _fail()
                output.flush()
                os.fsync(output.fileno())
            budget.check(destination.parent)
            _publish(temporary, destination)
            temporary = None
            return metadata
        except (OSError, BundleError, TypeError, KeyError):
            raise _fail() from None
        finally:
            for path in (part_file, temporary):
                if path is not None:
                    with suppress(OSError):
                        _fs(path).unlink()

    async def commit(self, object_id, key_id, expected_revision, pack_ids):
        if (not _hex(object_id, 32) or not _hex(key_id)
                or not _integer(expected_revision, 0, 2**53 - 2)
                or type(pack_ids) is not list or len(pack_ids) > 4096
                or any(not _hex(item, 32) for item in pack_ids) or len(set(pack_ids)) != len(pack_ids)):
            raise _fail()
        value = await self._request("POST", "/commit", _Budget(), body={
            "object_id": object_id, "key_id": key_id,
            "expected_revision": expected_revision, "pack_ids": pack_ids})
        _exact(value, ("library", "already_committed"))
        head = _head(value["library"])
        if (head is None or type(value["already_committed"]) is not bool
                or head["key_id"] != key_id or head["head_object"] != object_id
                or head["head_revision"] != expected_revision + 1):
            raise _fail()
        return head
