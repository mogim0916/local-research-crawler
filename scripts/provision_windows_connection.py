"""One-time operator provisioning through hidden stdin, never argv or env files.

Normal users transfer an encrypted activation file in the app. This helper lets
the owner prepare the first PC after reviewing the real private service setup.
It does not start a crawler, tunnel, or claim, or discover existing credentials.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys
from urllib.parse import urlsplit


_INVALID = "Connection provisioning failed; credentials were not reported."
_FIELDS = {"coordinator_origin", "coordinator_service_token", "coordinator_api_key",
           "tunnel_id", "tunnel_api_key"}
_ENV_KEYS = {"CONTROL_PLANE_TUNNEL_ID", "CONTROL_PLANE_API_KEY", "MCP_SERVER_URL"}
_MAX_BYTES = 65536


def _tunnel_values(path: Path) -> dict:
    """Read only the explicitly named, bounded literal file; never source/eval it."""
    from local_crawler.desktop.profile import _safe_path

    path = path.absolute()
    _safe_path(path)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_BYTES:
        raise ValueError(_INVALID)
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        _safe_path(path)
        if (not stat.S_ISREG(opened.st_mode) or opened.st_size > _MAX_BYTES
                or (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino)):
            raise ValueError(_INVALID)
        raw = stream.read(_MAX_BYTES + 1)
    if not 0 < len(raw) <= _MAX_BYTES:
        raise ValueError(_INVALID)
    text = raw.decode("ascii")
    if any(ord(c) < 32 and c not in "\r\n\t" for c in text):
        raise ValueError(_INVALID)
    values = {}
    for line in text.split("\n"):
        line = line.removesuffix("\r").strip(" \t")
        if not line or line.startswith("#"):
            continue
        match = re.fullmatch(r"([A-Z_]+)[ \t]*=[ \t]*(.+)", line)
        if not match or match[1] not in _ENV_KEYS or match[1] in values:
            raise ValueError(_INVALID)
        value = match[2]
        if value[:1] in {"'", '"'} and value[-1:] == value[:1]:
            value = value[1:-1]
        # No escaping, interpolation, shell operators, inline comments or expansion.
        pattern = r"[A-Za-z0-9._~:/+=\[\]-]+" if match[1] == "MCP_SERVER_URL" else r"[A-Za-z0-9._~:/+=-]+"
        if not re.fullmatch(pattern, value):
            raise ValueError(_INVALID)
        values[match[1]] = value
    if not {"CONTROL_PLANE_TUNNEL_ID", "CONTROL_PLANE_API_KEY"} <= values.keys():
        raise ValueError(_INVALID)
    if "MCP_SERVER_URL" in values:
        parts = urlsplit(values["MCP_SERVER_URL"])
        if (parts.scheme != "http" or parts.hostname not in {"127.0.0.1", "::1"}
                or parts.username is not None or parts.password is not None
                or parts.query or parts.fragment or parts.port is None or not 1 <= parts.port <= 65535
                or parts.path != "/mcp/"):
            raise ValueError(_INVALID)
    return {"tunnel_id": values["CONTROL_PLANE_TUNNEL_ID"],
            "tunnel_api_key": values["CONTROL_PLANE_API_KEY"]}


def _receipt(settings) -> dict:
    # This digest is public configuration, not a bearer credential: the Worker
    # hashes the supplied raw Authorization value before comparing it.
    return {"coordinator_origin": settings.coordinator_origin,
            "api_key_sha256": hashlib.sha256(settings.coordinator_api_key.encode("ascii")).hexdigest(),
            "credentials_reported": False, "ownership_granted": False,
            "rawkey_not_reported": True}


def provision(values, *, overwrite=False, generate_app_key=False, tunnel_config: Path | None = None):
    """Persist explicit settings, optionally creating a key held only in memory/DPAPI."""
    from local_crawler.desktop.connection import managed_paths
    from local_crawler.desktop.instance_lock import InstanceLock
    from local_crawler.desktop.profile import ConnectionSettings, PrivateProfileStore

    if (type(overwrite) is not bool or type(generate_app_key) is not bool
            or (tunnel_config is not None and not isinstance(tunnel_config, Path))):
        raise ValueError(_INVALID)
    expected = _FIELDS.copy()
    if generate_app_key:
        expected.remove("coordinator_api_key")
    if tunnel_config is not None:
        expected -= {"tunnel_id", "tunnel_api_key"}
    if type(values) is not dict or values.keys() != expected:
        raise ValueError(_INVALID)
    prepared = values.copy()
    try:
        if tunnel_config is not None:
            prepared.update(_tunnel_values(tunnel_config))
        if generate_app_key:
            prepared["coordinator_api_key"] = secrets.token_urlsafe(32)
        settings = ConnectionSettings.from_mapping(prepared)
    except Exception:
        raise ValueError(_INVALID) from None
    private, runtime = managed_paths()
    lock = InstanceLock(runtime)
    if not lock.acquire():
        raise ValueError(_INVALID)
    try:
        store = PrivateProfileStore(private)
        if store.load_claim() is not None:
            # A rejected or timed-out first claim must not make credential repair
            # impossible. Keep every ownership byte and forbid moving a pending
            # claim to another service or tunnel. The fixed OS mutex excludes an
            # active managed launcher throughout this explicit operator repair.
            if not overwrite:
                raise ValueError(_INVALID)
            store.repair_credentials(settings)
        else:
            store.save_settings(settings, overwrite=overwrite)
        persisted = store.load_settings()
        if persisted != settings:
            raise ValueError(_INVALID)
        return _receipt(persisted)
    finally:
        lock.release()


def report_key_digest():
    """Report the already stored key digest without changing settings or ownership."""
    from local_crawler.desktop.connection import managed_paths
    from local_crawler.desktop.instance_lock import InstanceLock
    from local_crawler.desktop.profile import PrivateProfileStore, _safe_path

    private, runtime = managed_paths()
    lock = InstanceLock(runtime)
    if not lock.acquire():
        raise ValueError(_INVALID)
    try:
        _safe_path(private)
        if not private.is_dir() or not (private / "profile.dpapi").is_file():
            raise ValueError(_INVALID)
        # Keep all normal protection checks. This can reapply the private DACL,
        # but does not change connection values, device/claim state or network.
        store = PrivateProfileStore(private)
        settings = store.load_settings()
        if settings is None:
            raise ValueError(_INVALID)
        return _receipt(settings)
    finally:
        lock.release()


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse normally includes unknown argv values and paths in errors.
        self.exit(2, _INVALID + "\n")


@contextmanager
def _hidden_stdin():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetStdHandle.argtypes = [wintypes.DWORD]
    kernel.GetStdHandle.restype = wintypes.HANDLE
    kernel.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    handle, previous = kernel.GetStdHandle(-10 & 0xffffffff), wintypes.DWORD()
    console = bool(kernel.GetConsoleMode(handle, ctypes.byref(previous)))
    if console and not kernel.SetConsoleMode(handle, previous.value & ~4):  # ENABLE_ECHO_INPUT
        raise ValueError(_INVALID)
    try:
        yield
    finally:
        if console:
            kernel.SetConsoleMode(handle, previous.value)


def main(argv=None):
    parser = _Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--generate-app-key", action="store_true")
    parser.add_argument("--tunnel-config", type=Path)
    parser.add_argument("--report-key-digest", action="store_true")
    args = parser.parse_args(argv)
    if args.report_key_digest and (args.overwrite or args.generate_app_key
                                   or args.tunnel_config is not None):
        parser.error("conflicting options")
    try:
        if os.name != "nt":
            raise ValueError(_INVALID)
        if args.report_key_digest:
            result = report_key_digest()
        else:
            from local_crawler.desktop.profile import _json
            with _hidden_stdin():
                print("Ready for protected connection JSON on stdin (input is hidden).", flush=True)
                value = _json(sys.stdin.buffer.readline(_MAX_BYTES + 1))
                result = provision(value, overwrite=args.overwrite,
                                   generate_app_key=args.generate_app_key,
                                   tunnel_config=args.tunnel_config)
        print(json.dumps(result, ensure_ascii=True), flush=True)
        return 0
    except Exception:
        print(_INVALID, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
