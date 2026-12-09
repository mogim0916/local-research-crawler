"""Project-scoped OS locks and authenticated native coordinator requests."""
from __future__ import annotations

import asyncio
import errno
import json
import os
from pathlib import Path
import secrets
import time

import httpx

from .identity import APP, bounded_json, build_id, nonce, project_fingerprint, sign, verify


def process_created(pid: int) -> str | None:
    if type(pid) is not int or pid <= 0:
        return None
    if os.name == "nt":
        from .winapi import process_created as windows_created
        return windows_created(pid)
    try:
        fields = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace").rsplit(")", 1)[1].split()
        return None if fields[0] in {"Z", "X"} else fields[19]
    except (OSError, IndexError):
        return None


def runtime_directory(db_path: Path, override: Path | None = None) -> Path:
    if override:
        return override.resolve()
    if os.name == "nt":
        from .winapi import known_folder
        root = known_folder("local_app_data")
    else:
        root = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    return root / "LocalResearchCrawler/projects" / project_fingerprint(db_path)[:16]


def atomic_json(path: Path, value: dict):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(path.name + "." + secrets.token_hex(8) + ".tmp")
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


class InstanceLock:
    def __init__(self, folder: Path):
        self.folder = folder
        self.handle = None

    def acquire(self) -> bool:
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        handle = (self.folder / "instance.lock").open("a+b")
        if handle.seek(0, 2) == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            handle.close()
            if exc.errno in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                return False
            raise
        self.handle = handle
        return True

    def release(self):
        if self.handle is None:
            return
        try:
            self.handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
        finally:
            self.handle.close()
            self.handle = None


def write_control_key(folder: Path) -> bytes:
    key = secrets.token_bytes(32)
    path = folder / "control.key"
    temporary = folder / ("control." + secrets.token_hex(8) + ".tmp")
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(key)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return key


def read_state(folder: Path, project_fp: str) -> tuple[dict, bytes] | None:
    try:
        state_path, key_path = folder / "state.json", folder / "control.key"
        if state_path.stat().st_size > 16384 or key_path.stat().st_size != 32:
            return None
        state = json.loads(state_path.read_text(encoding="utf-8"))
        if (not isinstance(state, dict) or state.get("project_fp") != project_fp
                or state.get("state") not in {"starting", "preparing", "ready", "archive_error",
                                             "archive_pending", "stopping", "stopped"}
                or type(state.get("pid")) is not int
                or not isinstance(state.get("instance_id"), str)
                or len(state["instance_id"]) != 32
                or state.get("process_created") != process_created(state["pid"])
                or state.get("process_created") is None
                or type(state.get("ui_port")) is not int
                or not 1 <= state["ui_port"] <= 65535
                or not isinstance(state.get("build_id"), str)):
            return None
        return state, key_path.read_bytes()
    except (OSError, ValueError, TypeError):
        return None


def control_proof_payload(state: dict, challenge: str) -> dict:
    return {"app": APP, "nonce": challenge, "instance_id": state["instance_id"],
            "project_fp": state["project_fp"], "ui_port": state["ui_port"],
            "build_id": state["build_id"]}


async def native_request(folder: Path, project_fp: str, action: str, *, wait: float = 30,
                         transport=None) -> dict:
    deadline = time.monotonic() + wait
    while True:
        saved = read_state(folder, project_fp)
        if saved and (saved[0]["state"] in {"ready", "preparing", "archive_error", "archive_pending", "stopping"}
                      or action in {"status", "stop"} and saved[0]["state"] == "starting"):
            state, key = saved
            challenge = nonce()
            base = f"http://127.0.0.1:{state['ui_port']}"
            try:
                async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=3,
                                             transport=transport) as client:
                    data = await bounded_json(client, "GET", base + "/ui/control/proof",
                                              params={"nonce": challenge})
                    payload = control_proof_payload(state, challenge)
                    if (not isinstance(data, dict) or set(data) != {"proof"}
                            or not verify(key, "control-proof", payload, data.get("proof"))):
                        raise ValueError("Control identity mismatch")
                    request = {"action": action, "nonce": nonce(), "timestamp": int(time.time()),
                               "instance_id": state["instance_id"], "client_build": build_id()}
                    reply = await bounded_json(client, "POST", base + "/ui/control/request", json=request,
                                              headers={"X-LRC-Control": sign(key, "control-request", request)},
                                              limit=65536)
                    if action == "open":
                        from urllib.parse import urlsplit, parse_qs
                        from .identity import valid_nonce
                        if not isinstance(reply, dict) or not isinstance(reply.get("url"), str):
                            raise ValueError("Invalid app URL")
                        parts = urlsplit(reply["url"])
                        query = parse_qs(parts.query, strict_parsing=True, keep_blank_values=True)
                        if (parts.scheme != "http" or parts.netloc != f"127.0.0.1:{state['ui_port']}"
                                or parts.path != "/" or parts.fragment or set(query) != {"b"}
                                or len(query["b"]) != 1 or not valid_nonce(query["b"][0])):
                            raise ValueError("Invalid app URL")
                    return reply
            except (httpx.HTTPError, ValueError, TypeError, TimeoutError, RecursionError):
                if action != "open":
                    raise ValueError("앱의 신원을 확인할 수 없습니다.") from None
        if time.monotonic() >= deadline:
            raise ValueError("실행 중인 앱의 준비 또는 신원 확인 시간이 초과됐습니다.")
        await asyncio.sleep(0.1)
