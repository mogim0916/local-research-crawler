"""Explicit UI-only access to the configured inbox, never arbitrary paths."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

from .. import ocr_models
from ..document_base import PDF_MODES
from ..document_formats import FORMAT_TEXT, SUFFIXES
from ..pdf_reading import ocr_state
from .packaging import is_frozen
from .verified_transport import ProxyError


class _NoNetwork:
    async def fetch(self, *_args, **_kwargs):
        raise ValueError("Inbox parsing does not make network requests")

    async def aclose(self):
        pass


def _ocr_view() -> dict:
    """What the window says about text recognition, and whether its button can help."""
    state = ocr_state()
    size = sum(model["size"] for model in state["models"]) // 1_000_000
    if state["ready"]:
        message = "글자 인식(OCR)을 쓸 수 있습니다. 스캔한 PDF와 이미지를 이 컴퓨터 안에서 읽습니다."
    elif not state["missing_packages"]:
        message = f"글자 인식(OCR) 모델이 없습니다. 아래 버튼을 누르면 약 {size} MB를 한 번 내려받습니다."
    elif is_frozen():
        message = ("이 앱 배포본에는 글자 인식(OCR) 구성 요소가 없어 스캔한 PDF와 이미지를 읽을 수 없습니다. "
                   "다른 문서는 모두 읽습니다. OCR은 Python으로 설치한 버전에서 쓸 수 있습니다.")
    else:
        message = state["reason"] + f" 그다음 이 화면에서 모델(약 {size} MB)을 내려받으세요."
    return {"ready": state["ready"], "can_install": not state["ready"] and not state["missing_packages"],
            "message": message}


class LocalActions:
    _installing = asyncio.Lock()        # one download at a time, whichever window asks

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

    async def _ocr(self, install: bool) -> dict:
        view = await asyncio.to_thread(_ocr_view)
        if not install or view["ready"]:
            return view
        if not view["can_install"]:
            raise ProxyError(view["message"], 409)
        if self._installing.locked():
            raise ProxyError("모델을 이미 내려받고 있습니다. 잠시 기다리세요.", 409)
        async with self._installing:
            if await asyncio.to_thread(ocr_models.main):
                raise ProxyError("글자 인식 모델을 내려받지 못했습니다. 인터넷 연결을 확인하고 다시 시도하세요.", 502)
        return await asyncio.to_thread(_ocr_view)

    async def __call__(self, operation: str, body: dict):
        if operation == "inbox_list":
            if body:
                raise ProxyError("보관 폴더 목록에는 추가 입력이 없습니다.", 422)
            return {"files": [p.name for p in self.files()], "limit": 1000,
                    "note": f"설정된 inbox의 최상위 문서만 표시합니다. 읽을 수 있는 형식: {FORMAT_TEXT}"}
        if operation in {"ocr_status", "ocr_install"}:
            if body:
                raise ProxyError("글자 인식 상태에는 추가 입력이 없습니다.", 422)
            return await self._ocr(operation == "ocr_install")
        if operation == "inbox_parse":
            if set(body) - {"name", "pages", "chapters", "pdf_mode"} or body.get("pdf_mode", "auto") not in PDF_MODES:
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
                args = {k: body[k] for k in ("pages", "chapters", "pdf_mode") if body.get(k)}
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
