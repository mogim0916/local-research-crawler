"""UI-only operations for this PC. Login state never passes through the backend."""
from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

from .. import ocr_models
from ..document_base import DocumentParseError, PDF_MODES
from ..document_formats import FORMAT_TEXT, SUFFIXES
from ..errors import network_error_code
from ..pdf_reading import ocr_state
from .packaging import is_frozen
from .verified_transport import ProxyError


LOGIN_FIELDS = {
    "login_list": set(), "login_open": {"url", "name"}, "login_status": {"attempt_id"},
    "login_finish": {"attempt_id"}, "login_cancel": {"attempt_id"}, "login_delete": {"profile_id"},
    "login_read": {"profile_id", "url"},
}


def _profile(value):
    if (not all(isinstance(value.get(k), str) for k in ("id", "name", "site"))
            or any(value.get(k) is not None and type(value[k]) not in (int, float)
                   for k in ("created_at", "used_at", "expires_at"))):
        raise ProxyError("저장된 프로필 목록을 확인할 수 없습니다.", 502)
    return {k: value.get(k) for k in ("id", "name", "site", "created_at", "used_at", "expires_at")}


def _login_view(operation, value):
    # Allowlist even the reply. Future fields such as action results do not belong in the UI.
    if operation == "login_read":
        if value.get("private") is not True or not all(isinstance(value.get(k), str) for k in ("url", "title", "markdown")):
            raise ProxyError("비공개 읽기 결과를 확인할 수 없습니다.", 502)
        result = {key: value[key] for key in ("private", "url", "title", "markdown")}
        if isinstance(value.get("warning"), str):
            result["warning"] = value["warning"]
        return result
    if operation == "login_list":
        problems = value.get("problems", [])
        if not isinstance(problems, list) or not all(isinstance(item, str) for item in problems):
            raise ProxyError("프로필 상태를 확인할 수 없습니다.", 502)
        return {"available": value["available"] is True, "profiles": [_profile(p) for p in value["profiles"]],
                "problems": problems}
    if operation == "login_finish":
        return {"profile": _profile(value["profile"])}
    keys = {"login_open": ("attempt_id",), "login_status": ("state", "profile_id", "site", "detail"),
            "login_delete": ("deleted",), "login_cancel": ("cancelled",)}
    result = {k: value[k] for k in keys[operation]}
    if any(type(v) not in (str, bool) for v in result.values()):
        raise ProxyError("로그인 창 상태를 확인할 수 없습니다.", 502)
    return result


class LoginActions:
    """One local client for the lifetime of the host, independent of the active archive."""

    def __init__(self, settings, factory):
        self.settings, self.factory = settings, factory
        self.client = None
        self._calls = set()
        self._closed = False

    async def __call__(self, operation, body):
        if self._closed:
            raise ProxyError("로그인 창을 닫고 있습니다.", 503)
        if operation not in LOGIN_FIELDS or set(body) != LOGIN_FIELDS[operation] or any(
                not isinstance(v, str) or not v.strip() or len(v) > 8192 for v in body.values()):
            raise ProxyError("로그인 작업의 입력 항목을 확인하세요.", 422)
        if self.client is None:
            try:
                factory = self.factory
                if factory is None:
                    from ..page_tools import LocalPages
                    factory = LocalPages
                self.client = factory(self.settings)
            except Exception:
                raise ProxyError("로그인 기능을 시작하지 못했습니다. 이 PC의 Windows 보호 설정을 확인하세요.", 503) from None
        try:
            task = asyncio.create_task(self.client.call(operation, body))
            self._calls.add(task)
            try:
                value = await task
            finally:
                self._calls.discard(task)
        except ValueError as exc:
            # LocalPages returns a safe Korean message (no URLs, storage or credentials).
            raise ProxyError(str(exc), 400) from None
        except Exception:
            raise ProxyError("이 PC에서 로그인 작업을 완료할 수 없습니다.", 503) from None
        return _login_view(operation, value)

    async def aclose(self):
        self._closed = True
        if self.client is not None:
            client, self.client = self.client, None
            calls = list(self._calls)
            for task in calls:
                task.cancel()
            # Some browser calls can only finish once their window has closed.
            try:
                await client.aclose()
            finally:
                await asyncio.gather(*calls, return_exceptions=True)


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


def _download_failure(exc: Exception) -> str:
    code, status = network_error_code(exc), getattr(exc, "status_code", None)
    if status or code in {"robots_disallowed", "robots_unavailable"}:
        reason = "모델을 배포하는 사이트가 요청을 받지 않았습니다" + (f"(HTTP {status})" if status else "") + ". 나중에 다시 시도하세요."
    elif isinstance(exc, DocumentParseError):
        reason = "받은 파일이 공개된 모델과 달라 버렸습니다. 나중에 다시 시도하세요."
    elif isinstance(exc, OSError):
        reason = "파일을 저장하지 못했습니다. 디스크의 빈 공간을 확인하세요."
    else:
        reason = "인터넷 연결을 확인하고 다시 시도하세요."
    return "글자 인식 모델을 내려받지 못했습니다. " + reason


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
            try:
                await asyncio.to_thread(ocr_models.download)
            except (ValueError, OSError) as exc:
                logging.getLogger("local_crawler.desktop").warning(
                    "ocr_download_failed type=%s code=%s status=%s", type(exc).__name__, network_error_code(exc),
                    getattr(exc, "status_code", None))
                raise ProxyError(_download_failure(exc), 502) from None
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
