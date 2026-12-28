"""Separate loopback origin with tab sessions and fixed native control operations."""
from __future__ import annotations

import asyncio
import ipaddress
import logging
from pathlib import Path
from urllib.parse import parse_qs

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from ..request_json import parse_json
from .identity import sign, ui_authority, valid_nonce
from .instance import control_proof_payload
from .local_actions import LOGIN_FIELDS
from .verified_transport import ProxyError
from .session import ControlRequests, SessionCapacityError, Sessions, _digest

_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; "
                               "img-src 'self'; connect-src 'self'; base-uri 'none'; "
                               "form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin", "Cross-Origin-Resource-Policy": "same-origin",
    "Cache-Control": "no-store",
}
_ENCODED_HEADERS = tuple((k.lower().encode(), v.encode()) for k, v in _HEADERS.items())
_HEADER_NAMES = frozenset(k for k, _ in _ENCODED_HEADERS)


class _UIBoundary:
    def __init__(self, app, port: int):
        self.app, self.port = app, port

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            else:
                await self.app(scope, receive, send)
            return
        headers = dict(scope.get("headers", []))
        path = scope.get("path", "")
        started = False

        async def secured_send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers_list = [(k, v) for k, v in message.get("headers", [])
                                if k.lower() not in _HEADER_NAMES]
                headers_list.extend(_ENCODED_HEADERS)
                message = dict(message, headers=headers_list)
            await send(message)

        async def reject(status, text):
            await JSONResponse({"error": text}, status_code=status)(scope, receive, secured_send)

        async def dispatch(bounded_receive):
            try:
                await self.app(scope, bounded_receive, secured_send)
            except Exception as exc:
                logging.getLogger("local_crawler.desktop").error("ui_request_failed type=%s", type(exc).__name__)
                if started:
                    raise
                await reject(500, "앱 작업을 완료하지 못했습니다. 앱 상태와 로그를 확인하세요.")

        if (headers.get(b"host", b"").decode("latin-1") != ui_authority(self.port)
                or sum(k == b"host" for k, _ in scope.get("headers", [])) != 1):
            await reject(421, "올바르지 않은 앱 주소입니다.")
            return
        try:
            peer = scope.get("client")
            is_local = bool(peer and ipaddress.ip_address(peer[0]).is_loopback)
        except ValueError:
            is_local = False
        if not is_local:
            await reject(403, "이 PC에서만 앱을 사용할 수 있습니다.")
            return
        if path.startswith("/ui/control/"):
            if b"origin" in headers:
                await reject(403, "브라우저 제어 요청은 허용하지 않습니다.")
                return
        elif path.startswith("/ui/api/"):
            if (scope["method"] != "POST"
                    or headers.get(b"origin", b"").decode("latin-1") != f"http://{ui_authority(self.port)}"
                    or sum(k == b"origin" for k, _ in scope.get("headers", [])) != 1
                    or headers.get(b"sec-fetch-site", b"same-origin") != b"same-origin"):
                await reject(403, "같은 앱 화면에서 요청하세요.")
                return
        if scope["method"] == "POST":
            if headers.get(b"content-type", b"").split(b";", 1)[0].strip().lower() != b"application/json":
                await reject(415, "JSON 요청만 지원합니다.")
                return
            body = bytearray()
            while True:
                event = await receive()
                if event["type"] == "http.disconnect":
                    return
                body.extend(event.get("body", b""))
                if len(body) > 65536:
                    await reject(413, "요청이 너무 큽니다.")
                    return
                if not event.get("more_body", False):
                    break
            delivered = False

            async def bounded_receive():
                nonlocal delivered
                if not delivered:
                    delivered = True
                    return {"type": "http.request", "body": bytes(body), "more_body": False}
                return await receive()

            await dispatch(bounded_receive)
        else:
            await dispatch(receive)


def create_ui_app(*, port: int, state: dict, control_key: bytes, sessions: Sessions,
                  proxy, get_status, shutdown, local_action=None, assets_root=None) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(_UIBoundary, port=port)
    control = ControlRequests(control_key)
    total = asyncio.Semaphore(6)
    per_session: dict[str, asyncio.Semaphore] = {}
    login_attempts: dict[str, str] = {}
    assets = Path(assets_root) if assets_root is not None else Path(__file__).parent / "static"
    asset_cache: dict[Path, tuple[int, int, bytes]] = {}
    favicon_path = Path(__file__).parent / "assets/app.ico"

    def _cached_asset(path: Path) -> bytes:
        stat = path.stat()
        cached = asset_cache.get(path)
        if cached is not None and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
            return cached[2]
        data = path.read_bytes()
        asset_cache[path] = (stat.st_mtime_ns, stat.st_size, data)
        return data

    async def object_body(request):
        try:
            value = parse_json((await request.body()).decode("utf-8-sig"), depth=32)
        except (ValueError, UnicodeError, RecursionError):
            raise ProxyError("JSON 입력을 확인하세요.", 400) from None
        if not isinstance(value, dict):
            raise ProxyError("객체 형태의 입력이 필요합니다.", 400)
        return value

    @app.exception_handler(ProxyError)
    async def proxy_error(_request, exc):
        return JSONResponse({"error": str(exc)}, status_code=exc.status)

    @app.exception_handler(ValueError)
    async def input_error(_request, _exc):
        return JSONResponse({"error": "입력 또는 앱 상태를 확인하세요."}, status_code=400)

    @app.get("/")
    async def index():
        return Response(_cached_asset(assets / "index.html"), media_type="text/html")

    @app.get("/app.js")
    async def script():
        return Response(_cached_asset(assets / "app.js"), media_type="text/javascript")

    @app.get("/app.css")
    async def style():
        return Response(_cached_asset(assets / "app.css"), media_type="text/css")

    @app.get("/favicon.ico")
    async def icon():
        return Response(_cached_asset(favicon_path), media_type="image/x-icon")

    @app.get("/ui/healthz")
    async def health():
        return {"status": "ok"}

    @app.get("/ui/control/proof")
    async def proof(request: Request):
        if len(request.scope.get("query_string", b"")) > 256:
            raise ProxyError("잘못된 제어 요청입니다.", 400)
        try:
            query = parse_qs(request.scope.get("query_string", b"").decode("ascii"),
                             strict_parsing=True, keep_blank_values=True)
        except (UnicodeError, ValueError):
            raise ProxyError("잘못된 제어 요청입니다.", 400) from None
        values = query.get("nonce", [])
        if set(query) != {"nonce"} or len(values) != 1 or not valid_nonce(values[0]):
            raise ProxyError("잘못된 제어 요청입니다.", 400)
        return {"proof": sign(control_key, "control-proof", control_proof_payload(state, values[0]))}

    @app.post("/ui/control/request")
    async def native_control(request: Request):
        value = await object_body(request)
        if (value.get("instance_id") != state["instance_id"]
                or not control.accept(value, request.headers.get("x-lrc-control"))):
            raise ProxyError("제어 요청의 신원을 확인할 수 없습니다.", 401)
        if value["action"] == "open":
            code = sessions.issue()
            return {"url": f"http://127.0.0.1:{port}/?b={code}",
                    "update_available": value["client_build"] != state["build_id"]}
        if value["action"] == "stop":
            shutdown()
            return {"status": "stopping"}
        return get_status()

    @app.post("/ui/api/session")
    async def bootstrap(request: Request):
        value = await object_body(request)
        if set(value) != {"code"}:
            raise ProxyError("잘못된 앱 시작 코드입니다.", 400)
        try:
            token = sessions.consume(value.get("code"))
        except SessionCapacityError:
            raise ProxyError("모든 앱 세션에서 작업이 진행 중입니다. 작업이 끝난 뒤 앱 아이콘을 다시 누르세요.", 409) from None
        if token is None:
            raise ProxyError("시작 코드가 만료되거나 이미 사용됐습니다. 앱 아이콘을 다시 누르세요.", 401)
        return {"session": token}

    async def login(operation, body, owner):
        if local_action is None or operation not in LOGIN_FIELDS:
            raise ProxyError("지원하지 않는 로그인 작업입니다.", 404)
        if (set(body) != LOGIN_FIELDS[operation] or
                ("attempt_id" in body and not isinstance(body["attempt_id"], str))):
            raise ProxyError("로그인 작업의 입력 항목을 확인하세요.", 422)
        if "attempt_id" in body and login_attempts.get(owner) != body["attempt_id"]:
            raise ProxyError("로그인을 시작한 화면에서 확인해 주세요.", 403)
        value = await local_action(operation, body)
        if operation == "login_open":
            login_attempts[owner] = value["attempt_id"]
        elif "attempt_id" in body and (operation != "login_status" or value["state"] != "open"):
            if login_attempts.get(owner) == body["attempt_id"]:
                login_attempts.pop(owner, None)
        response = JSONResponse(value)
        if len(response.body) > 4 * 1024 * 1024:
            raise ProxyError("비공개 읽기 결과가 화면 표시 한도를 넘었습니다.", 502)
        return response

    @app.post("/ui/api/{operation}")
    async def operation(operation: str, request: Request):
        token = request.headers.get("x-lrc-session")
        with sessions.pin(token) as authorized:
            if not authorized:
                raise ProxyError("앱 세션이 만료됐습니다. 앱 아이콘을 다시 누르세요.", 401)
            # The boundary already buffered the bounded body. These two
            # synchronous controls never start proxy or local work.
            if operation == "status":
                body = await object_body(request)
                if body:
                    raise ProxyError("상태 조회에는 추가 입력이 없습니다.", 422)
                return get_status()
            if operation == "shutdown":
                body = await object_body(request)
                if set(body) - {"confirm_remote_disconnect"}:
                    raise ProxyError("잘못된 종료 요청입니다.", 422)
                remote_stops = get_status().get("remote_connections_stop_with_app",
                                               state.get("backend_mode") == "owned_8765")
                if remote_stops and body.get("confirm_remote_disconnect") is not True:
                    raise ProxyError("이 앱의 원격 연결도 종료됩니다. 종료 확인이 필요합니다.", 409)
                shutdown()
                return {"status": "stopping"}
            # Only expired/evicted idle sessions can lose their gate. In-flight
            # sessions stay pinned through body parsing, awaits and cancellation.
            active = sessions.sessions
            for old in list(per_session):
                if _digest(old) not in active:
                    per_session.pop(old, None)
                    login_attempts.pop(_digest(old), None)
            gate = per_session.setdefault(token, asyncio.Semaphore(3))
            if gate.locked() or total.locked():
                raise ProxyError("진행 중인 작업이 많습니다. 잠시 뒤 다시 시도하세요.", 429)
            body = await object_body(request)
            async with gate, total:
                if operation in {"backup_start", "backup_cancel", "local_api_key"}:
                    if body:
                        raise ProxyError("추가 입력 없이 요청하세요.", 422)
                    if not local_action:
                        raise ProxyError("이 앱에서는 사용할 수 없는 작업입니다.", 404)
                    return await local_action(operation, body)
                if operation.startswith("login_"):
                    return await login(operation, body, _digest(token))
                if local_action and operation in {"inbox_list", "inbox_parse", "ocr_status", "ocr_install", "open_logs", "open_inbox", "connection_export",
                                                  "archive_cancel", "archive_resolve"}:
                    return await local_action(operation, body)
                result, status = await proxy.call(operation, body)
                return JSONResponse(result, status_code=status)

    return app
