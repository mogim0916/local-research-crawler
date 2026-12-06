"""One-time operator provisioning through hidden stdin, never argv or env files.

Normal users transfer an encrypted activation file in the app. This helper lets
the owner prepare the first PC after reviewing the real private service setup.
It does not start a crawler, tunnel, or claim, or discover existing credentials.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import os
import sys


def provision(values, *, overwrite=False):
    from local_crawler.desktop.connection import managed_paths
    from local_crawler.desktop.instance import InstanceLock
    from local_crawler.desktop.profile import ConnectionSettings, PrivateProfileStore
    settings = ConnectionSettings.from_mapping(values)
    private, runtime = managed_paths()
    lock = InstanceLock(runtime)
    if not lock.acquire():
        raise ValueError("앱을 종료한 다음 연결 설정을 준비하세요.")
    try:
        store = PrivateProfileStore(private)
        if store.load_claim() is not None:
            raise ValueError("기존 실행 권한의 반납을 먼저 확인하세요.")
        store.save_settings(settings, overwrite=overwrite)
        return {"status": "saved", "coordinator": settings.coordinator_origin,
                "profile_protection": "current_user_DPAPI", "credentials_reported": False,
                "ownership_granted": False}
    finally:
        lock.release()


def main():
    if os.name != "nt" or sys.argv[1:] not in ([], ["--overwrite"]):
        print("Use this Windows helper with hidden stdin; only --overwrite is accepted.", file=sys.stderr)
        return 1
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetStdHandle.argtypes = [wintypes.DWORD]
    kernel.GetStdHandle.restype = wintypes.HANDLE
    kernel.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    handle, previous = kernel.GetStdHandle(-10 & 0xffffffff), wintypes.DWORD()
    console = bool(kernel.GetConsoleMode(handle, ctypes.byref(previous)))
    if console and not kernel.SetConsoleMode(handle, previous.value & ~4):  # ENABLE_ECHO_INPUT
        return 1
    try:
        print("Ready for protected connection JSON on stdin (input is hidden).", flush=True)
        raw = sys.stdin.buffer.readline(65537)
        if len(raw) > 65536:
            raise ValueError
        value = json.loads(raw.decode("utf-8"))
        result = provision(value, overwrite=sys.argv[1:] == ["--overwrite"])
        print(json.dumps(result, ensure_ascii=True), flush=True)
        return 0
    except Exception:
        print("Connection provisioning failed; credentials were not reported.", file=sys.stderr)
        return 1
    finally:
        if console:
            kernel.SetConsoleMode(handle, previous.value)


if __name__ == "__main__":
    raise SystemExit(main())
