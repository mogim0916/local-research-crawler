"""Explicit UI-only access to the configured inbox, never arbitrary paths."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

from ..document_formats import SUFFIXES
from .proxy import ProxyError


class _NoNetwork:
    async def fetch(self, *_args, **_kwargs):
        raise ValueError("Inbox parsing does not make network requests")

    async def aclose(self):
        pass


class LocalActions:
    def __init__(self, settings, logs: Path):
        self.settings, self.logs = settings, logs

    def files(self) -> list[Path]:
        root = self.settings.document_root.resolve()
        if not root.is_dir():
            return []
        result = []
        for path in root.iterdir():
            if (not path.is_symlink() and path.is_file()
                    and path.suffix.lower() in SUFFIXES
                    and path.resolve().parent == root):
                result.append(path)
            if len(result) >= 1000:
                break
        return sorted(result, key=lambda p: p.name.casefold())

    async def __call__(self, operation: str, body: dict):
        if operation == "inbox_list":
            if body:
                raise ProxyError("보관 폴더 목록에는 추가 입력이 없습니다.", 422)
            return {"files": [p.name for p in self.files()], "limit": 1000,
                    "note": "설정된 inbox의 최상위 문서만 표시합니다."}
        if operation == "inbox_parse":
            if set(body) - {"name", "pages", "chapters"}:
                raise ProxyError("지원하지 않는 문서 입력입니다.", 422)
            name = body.get("name")
            if (not isinstance(name, str) or not name or len(name) > 255
                    or any(c in name for c in ("/", "\\", "\0", ":"))):
                raise ProxyError("목록에서 문서를 선택하세요.", 422)
            selected = next((p for p in self.files() if p.name == name), None)
            if selected is None:
                raise ProxyError("문서가 목록에 없거나 파일 경로가 바뀌었습니다.", 404)
            # A separate local-only instance avoids toggling the shared HTTP
            # service's allow_local_files flag while MCP requests are running.
            from ..service import CrawlerService
            service = CrawlerService(self.settings, allow_local_files=True, fetcher=_NoNetwork())
            try:
                args = {k: body[k] for k in ("pages", "chapters") if body.get(k)}
                return await service.parse_document(str(selected), **args)
            finally:
                await service.aclose()
        if operation in {"open_logs", "open_inbox"}:
            if body:
                raise ProxyError("폴더 열기에는 추가 입력이 없습니다.", 422)
            path = self.logs if operation == "open_logs" else self.settings.document_root
            path.mkdir(parents=True, exist_ok=True)
            if os.name != "nt":
                return {"status": "unsupported", "note": "Windows 탐색기 열기 기능입니다."}
            await asyncio.to_thread(os.startfile, str(path))
            return {"status": "opened"}
        raise ProxyError("지원하지 않는 로컬 작업입니다.", 404)
