"""Explicit connection/key transfer; fixed per-user paths for shared execution."""
from __future__ import annotations

import asyncio

from .profile import _safe_path, export_activation
from .verified_transport import ProxyError


def managed_paths():
    from .winapi import known_folder
    root = known_folder("local_app_data") / "LocalResearchCrawler"
    private, runtime = root / "private", root / "managed-runtime"
    # Validate lexical ancestors before any directory creation or OS lock.
    for path in (root, private, runtime):
        _safe_path(path)
    root.mkdir(parents=True, exist_ok=True)
    return private, runtime


class ConnectionActions:
    def __init__(self, settings, *, archive_credentials_provider=None):
        self.settings = settings
        self.archive_credentials_provider = archive_credentials_provider
        self._busy = asyncio.Lock()

    async def __call__(self, operation, body):
        if operation != "connection_export":
            raise ProxyError("지원하지 않는 연결 설정 작업입니다.", 404)
        if (not isinstance(body, dict) or set(body) != {"password"}
                or type(body["password"]) is not str or not 12 <= len(body["password"]) <= 1024):
            raise ProxyError("12자 이상의 내보내기 암호를 입력하세요.", 422)
        if self._busy.locked():
            raise ProxyError("연결 설정을 준비하고 있습니다. 잠시 뒤 다시 시도하세요.", 429)
        async with self._busy:
            def export():
                credentials = (None if self.archive_credentials_provider is None else
                               self.archive_credentials_provider())
                if credentials is None:
                    return export_activation(self.settings, body["password"])
                return export_activation(self.settings, body["password"], archive_secret=credentials.secret)

            raw = await asyncio.to_thread(export)
            return {"activation": raw.decode("utf-8"), "filename": "crawler-connection.lrc-activation.json"}
