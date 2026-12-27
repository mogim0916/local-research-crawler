"""Loopback-only first-run setup; no crawler, tunnel or coordinator starts here.

The caller supplies its authorized private store and holds the local OS mutex for
the entire run, including the handoff to the normal desktop host.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import secrets
import time

import httpx
import uvicorn

from .host import _OwnedServer, bounded_browser_open, notify_background
from .identity import APP, build_id, project_fingerprint
from .instance import STARTUP_SECONDS, atomic_json, process_created
from .profile import ActivationProfile, _json, import_activation, import_activation_profile
from .verified_transport import ProxyError
from .session import Sessions
from .sockets import reserve_socket
from .ui_app import create_ui_app

MAX_ACTIVATION_BYTES = 48 * 1024
_IMPORT_ERROR = "활성화 파일 또는 암호를 확인할 수 없습니다. 파일과 암호를 다시 확인해 주세요."


async def _settle_worker(worker):
    """Do not release the caller's store mutex while a write thread still runs."""
    while not worker.done():
        try:
            await asyncio.shield(worker)
        except asyncio.CancelledError:
            continue
        except Exception:
            break
    if not worker.cancelled():
        try:
            worker.result()
        except Exception:
            pass


class SetupProxy:
    """The setup screen can only decrypt and save one explicit activation file."""

    def __init__(self, store, *, repair=False):
        self.store = store
        self.repair = repair
        self.configured = False
        self._gate = asyncio.Lock()
        self._closing = False
        self._pending = set()

    def stop_accepting(self):
        self._closing = True

    async def settle(self):
        for worker in tuple(self._pending):
            await _settle_worker(worker)

    def _import(self, raw, password):
        if _json(raw).get("version") == 2:
            # v2 must never degrade to separate settings/key writes or lose its key.
            transfer = import_activation_profile(raw, password)
            self.store.import_profile(transfer, repair=self.repair)
        else:
            settings = import_activation(raw, password)
            atomic_import = getattr(self.store, "import_profile", None)
            if atomic_import is not None:
                atomic_import(ActivationProfile(settings), repair=self.repair)
            elif self.repair:
                self.store.repair_credentials(settings)
            else:
                self.store.save_settings(settings, overwrite=False)
        self.configured = True

    async def call(self, operation, body):
        if operation != "connection_import":
            raise ProxyError("설정 화면에서는 이 작업을 사용할 수 없습니다.", 404)
        if (type(body) is not dict or set(body) != {"activation", "password"}
                or type(body["activation"]) is not str or type(body["password"]) is not str
                or not 12 <= len(body["password"]) <= 1024):
            raise ProxyError(_IMPORT_ERROR, 422)
        try:
            raw = body["activation"].encode("utf-8")
        except UnicodeError:
            raise ProxyError(_IMPORT_ERROR, 422) from None
        if not 0 < len(raw) <= MAX_ACTIVATION_BYTES:
            raise ProxyError(_IMPORT_ERROR, 422)
        # Keep the gate through thread completion even if an HTTP client leaves.
        # A cancelled to_thread await alone would let another save race the worker.
        async with self._gate:
            if self._closing:
                raise ProxyError("설정 화면을 닫고 있습니다. 앱 아이콘으로 다시 시작해 주세요.", 409)
            if self.configured:
                raise ProxyError("연결 설정이 이미 저장됐습니다. 앱 아이콘을 다시 눌러 주세요.", 409)
            worker = asyncio.create_task(asyncio.to_thread(self._import, raw, body["password"]))
            self._pending.add(worker)
            worker.add_done_callback(self._pending.discard)
            try:
                await asyncio.shield(worker)
            except asyncio.CancelledError:
                await _settle_worker(worker)
                raise
            except Exception:
                # Neither exception text nor request/settings data is displayed or logged.
                raise ProxyError(_IMPORT_ERROR, 422) from None
        return {"configured": True}, 200


class _FinishSetup:
    """Stop only after a successful import response has been sent by ASGI."""

    def __init__(self, app, shutdown):
        self.app, self.shutdown = app, shutdown

    async def __call__(self, scope, receive, send):
        succeeded = False

        async def after_send(message):
            nonlocal succeeded
            if message["type"] == "http.response.start":
                succeeded = message["status"] == 200
            await send(message)
            if (succeeded and message["type"] == "http.response.body"
                    and not message.get("more_body", False)
                    and scope.get("path") == "/ui/api/connection_import"):
                self.shutdown()

        await self.app(scope, receive, after_send)


class SetupHost:
    def __init__(self, settings, folder: Path, control_key: bytes, logger, redactor, store, *,
                 open_mode="default", bootstrap_out=None, browser_opener=bounded_browser_open,
                 notify=None, ui_port=None, startup_timeout=STARTUP_SECONDS, repair=False):
        if not 0 < startup_timeout <= STARTUP_SECONDS:
            raise ValueError("Invalid startup timeout")
        self.settings, self.folder, self.key = settings, Path(folder), control_key
        self.logger, self.redactor = logger, redactor
        self.ui_port = settings.ui_port if ui_port is None else ui_port
        self.open_mode, self.bootstrap_out = open_mode, bootstrap_out
        self.browser_opener, self.notify = browser_opener, notify
        self.startup_timeout = startup_timeout
        self.sessions, self.stop_event = Sessions(), asyncio.Event()
        self._cancelled = False
        self.proxy = SetupProxy(store, repair=repair)
        self.servers, self.tasks, self.sockets = [], [], []
        self.state = {"app": APP, "state": "starting", "pid": os.getpid(),
                      "process_created": process_created(os.getpid()),
                      "instance_id": secrets.token_hex(16), "build_id": build_id(),
                      "project_fp": project_fingerprint(settings.db_path),
                      "ui_port": 0, "backend_port": 0, "backend_mode": "setup"}

    def _save_state(self):
        atomic_json(self.folder / "state.json", self.state)

    def status(self):
        return {"status": "setup" if self.state["state"] == "ready" else self.state["state"],
                "build_id": self.state["build_id"], "backend_mode": "setup",
                "backend_port": 0, "ui_port": self.state["ui_port"],
                "backend_connected": False, "remote_connections_stop_with_app": False,
                "configured": self.proxy.configured, "sessions": len(self.sessions.sessions),
                "connection_repair": self.proxy.repair}

    def shutdown(self):
        self._cancelled = True
        self.proxy.stop_accepting()
        self.stop_event.set()

    def finish_setup(self):
        # A prior explicit stop wins even when its in-flight write succeeds.
        self.proxy.stop_accepting()
        self.stop_event.set()

    def _serve(self, app, listener):
        server = _OwnedServer(uvicorn.Config(
            app, host="127.0.0.1", port=listener.getsockname()[1], log_config=None,
            access_log=False, proxy_headers=False, limit_concurrency=32,
            timeout_keep_alive=10, timeout_graceful_shutdown=10, lifespan="on"))
        self.servers.append(server)

        async def serve():
            try:
                await server.serve(sockets=[listener])
            except SystemExit:
                raise RuntimeError("Setup server startup failed") from None

        self.tasks.append(asyncio.create_task(serve()))

    async def run(self) -> bool:
        deadline = time.monotonic() + self.startup_timeout
        try:
            self._save_state()
            self.logger.info("setup_starting")
            try:
                listener = reserve_socket(self.ui_port)
            except OSError:
                listener = reserve_socket(0)
            self.sockets.append(listener)
            self.state["ui_port"] = listener.getsockname()[1]
            app = create_ui_app(port=self.state["ui_port"], state=self.state, control_key=self.key,
                                sessions=self.sessions, proxy=self.proxy, get_status=self.status,
                                shutdown=self.shutdown,
                                assets_root=Path(__file__).parent / "setup_static")
            app.add_middleware(_FinishSetup, shutdown=self.finish_setup)
            self._serve(app, listener)
            while True:
                if time.monotonic() >= deadline:
                    raise TimeoutError("설정 화면 준비 시간이 초과됐습니다.")
                if any(task.done() for task in self.tasks):
                    raise OSError("설정 화면 서버가 준비 전에 종료됐습니다.")
                if all(server.started for server in self.servers):
                    async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=2) as client:
                        response = await client.get(f"http://127.0.0.1:{self.state['ui_port']}/ui/healthz")
                    if response.status_code == 200:
                        break
                await asyncio.sleep(.05)
            self.state["state"] = "ready"
            self._save_state()
            self.logger.info("setup_ready")
            code = self.sessions.issue()
            self.redactor.add(code)
            url = f"http://127.0.0.1:{self.state['ui_port']}/?b={code}"
            if self.bootstrap_out:
                atomic_json(Path(self.bootstrap_out), {"url": url, "instance_id": self.state["instance_id"],
                                                       "ui_port": self.state["ui_port"], "backend_port": 0})
            if self.open_mode == "default":
                if not await asyncio.to_thread(self.browser_opener, url):
                    self.logger.warning("setup_browser_open_failed")
                    if self.notify:
                        notify_background(self.notify, "설정 화면을 열지 못했습니다",
                                          "다음 주소를 복사해 여세요:\n" + url, self.logger)
            while not self.stop_event.is_set():
                if any(task.done() for task in self.tasks):
                    raise OSError("설정 화면 서버가 예기치 않게 종료됐습니다.")
                try:
                    await asyncio.wait_for(self.stop_event.wait(), .25)
                except TimeoutError:
                    pass
        finally:
            self.proxy.stop_accepting()
            self.state["state"] = "stopping"
            try:
                self._save_state()
            except OSError:
                self.logger.warning("setup_stopping_state_write_failed")
            for server in self.servers:
                server.should_exit = True
            if self.tasks:
                try:
                    await asyncio.wait_for(asyncio.gather(*self.tasks, return_exceptions=True), 12)
                except TimeoutError:
                    self.logger.warning("setup_shutdown_timeout")
            for listener in self.sockets:
                listener.close()
            await self.proxy.settle()
            self.state["state"] = "stopped"
            try:
                self._save_state()
            except OSError:
                self.logger.warning("setup_stopped_state_write_failed")
            # The caller owns control.key and keeps it through the normal-host handoff.
            self.logger.info("setup_stopped")
        return self.proxy.configured and not self._cancelled
