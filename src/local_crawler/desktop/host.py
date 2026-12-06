"""One owned process, two exclusive loopback listeners, no PID termination."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from dataclasses import replace
import os
from pathlib import Path
import secrets
import threading
import time
import webbrowser

import httpx
import uvicorn

from .identity import APP, BackendIdentity, build_id, project_fingerprint, verify_backend
from .instance import atomic_json, process_created
from .local_actions import LocalActions
from .proxy import OperationProxy
from .session import Sessions
from .sockets import reserve_socket
from .ui_app import create_ui_app


class _OwnedServer(uvicorn.Server):
    @contextmanager
    def capture_signals(self):
        # The coordinator manages both servers, not the most recently started one.
        yield


def bounded_browser_open(url: str, *, timeout: float = 10) -> bool:
    finished, result = threading.Event(), []

    def run():
        try:
            result.append(bool(webbrowser.open(url, new=2)))
        except Exception:
            result.append(False)
        finally:
            finished.set()

    threading.Thread(target=run, name="lrc-browser", daemon=True).start()
    return bool(finished.wait(timeout) and result and result[0])


class DesktopHost:
    def __init__(self, settings, folder: Path, control_key: bytes, logger, redactor, *,
                 ui_port=None, backend_port=8765, open_mode="default", bootstrap_out=None,
                 browser_opener=bounded_browser_open, notify=None, service_factory=None,
                 startup_timeout=20, managed=None, tunnel=None, connection_action=None):
        self.settings, self.folder, self.key = settings, folder, control_key
        self.logger, self.redactor = logger, redactor
        self.ui_port = settings.ui_port if ui_port is None else ui_port
        self.backend_port, self.open_mode = backend_port, open_mode
        self.bootstrap_out = bootstrap_out
        self.browser_opener, self.notify = browser_opener, notify
        self.service_factory = service_factory
        self.managed, self.tunnel, self.connection_action = managed, tunnel, connection_action
        if (managed is None) != (tunnel is None):
            raise ValueError("공유 실행 권한과 앱 연결을 함께 준비하세요.")
        if not 0 < startup_timeout <= 20:
            raise ValueError("Invalid startup timeout")
        self.startup_timeout = startup_timeout
        self.owned_service = None
        self.sessions = Sessions()
        self.stop_event = asyncio.Event()
        self.state = {"app": APP, "state": "starting", "pid": os.getpid(),
                      "process_created": process_created(os.getpid()),
                      "instance_id": secrets.token_hex(16), "build_id": build_id(),
                      "project_fp": project_fingerprint(settings.db_path),
                      "ui_port": 0, "backend_port": 0, "backend_mode": "starting"}
        self.servers = []
        self.tasks = []
        self.sockets = []
        self.proxy = None
        self.banner = []
        self.backend_connected = True

    def _save_state(self):
        atomic_json(self.folder / "state.json", self.state)

    def status(self) -> dict:
        return {"status": self.state["state"], "version": self.version,
                "build_id": self.state["build_id"], "backend_mode": self.state["backend_mode"],
                "backend_port": self.state["backend_port"], "ui_port": self.state["ui_port"],
                "backend_connected": self.backend_connected,
                "remote_connections_stop_with_app": self.tunnel is not None or self.state["backend_mode"] == "owned_8765",
                "banners": list(self.banner), "logs": str(self.folder / "logs"),
                "sessions": len(self.sessions.sessions), "tunnel_checked": self.tunnel is not None,
                "tunnel_ready": bool(self.tunnel and self.tunnel.ready),
                "shared_execution": self.managed is not None,
                "connection_transfer_available": self.connection_action is not None,
                "keys_configured": {"openalex": bool(self.settings.openalex_api_key),
                                    "semantic_scholar": bool(self.settings.semantic_scholar_api_key),
                                    "kci": bool(self.settings.kci_api_key),
                                    "springer_nature": bool(self.settings.springer_nature_api_key),
                                    "core": bool(self.settings.core_api_key)},
                "browser_rendering": self.settings.browser}

    def shutdown(self):
        if self.managed:
            self.managed.block()
        self.stop_event.set()

    async def _start_backend(self):
        from .. import __version__
        from ..server import TOOL_NAMES, create_http_app
        from ..service import CrawlerService
        self.version = __version__
        if self.managed:
            configured = True
        else:
            try:
                remote_token = self.settings.require_http_token()
                configured = remote_token.isascii() and all(33 <= ord(c) <= 126 for c in remote_token)
            except ValueError:
                configured = False
        port = self.backend_port if configured and self.settings.app_mcp != "off" else 0
        active = self.settings if configured else replace(self.settings, bearer_token=secrets.token_urlsafe(48))
        if self.managed:
            # This token belongs only to this guarded server and its owned child.
            # Never attach a managed tunnel to an unfenced external backend.
            port = self.backend_port
            active = replace(self.settings, bearer_token=secrets.token_urlsafe(48))
        if not configured:
            # An invalid placeholder is never an authentication credential and
            # must not make every occurrence of a one-letter placeholder fail.
            self.redactor.values.discard(self.settings.bearer_token)
        self.redactor.add(active.bearer_token)
        wanted = BackendIdentity(active.bearer_token, active.db_path, TOOL_NAMES, settings=active)
        try:
            listener = reserve_socket(port)
        except OSError:
            if self.managed:
                raise ValueError("기존 서버가 앱의 주소를 사용 중입니다. 기존 수동 서버와 터널을 정상 종료한 뒤 앱을 다시 여세요.") from None
            if port and await verify_backend(port, wanted):
                self.state.update(backend_port=port, backend_mode="reused")
                self.banner.append("신원을 확인한 기존 서버를 사용합니다. 앱을 종료해도 이 서버는 유지됩니다.")
                return active
            listener = reserve_socket(0)
            self.banner.append("기본 백엔드 주소에 바인딩하거나 서버 신원을 확인할 수 없어 앱 전용 주소를 사용합니다. "
                               "다른 서버를 중지하지 않았습니다. 기존 원격 연결은 별도로 확인해야 하며 요청 간격은 서버별로 적용됩니다.")
        actual_port = listener.getsockname()[1]
        self.sockets.append(listener)
        mode = "owned_8765" if actual_port == 8765 else "owned_ephemeral"
        self.state.update(backend_port=actual_port, backend_mode=mode)
        if not self.managed and (not configured or self.settings.app_mcp == "off"):
            self.banner.append("앱 전용 서버로 시작했습니다. 터널용 서버는 시작하지 않았습니다.")
        service = (self.service_factory(active) if self.service_factory
                   else CrawlerService(active, allow_local_files=False))
        self.owned_service = service
        app = create_http_app(active, service, admission=self.managed.gate if self.managed else None)
        self._serve(app, listener)
        return active

    def _serve(self, app, listener):
        config = uvicorn.Config(app, host="127.0.0.1", port=listener.getsockname()[1],
                                log_config=None, access_log=False, proxy_headers=False,
                                limit_concurrency=32, timeout_keep_alive=10,
                                timeout_graceful_shutdown=10, lifespan="on")
        server = _OwnedServer(config)
        self.servers.append(server)

        async def managed_serve():
            try:
                await server.serve(sockets=[listener])
            except SystemExit:
                raise RuntimeError("Owned server startup failed") from None

        self.tasks.append(asyncio.create_task(managed_serve()))

    async def _local_action(self, operation, body):
        if operation == "connection_export" and self.connection_action:
            return await self.connection_action(operation, body)
        action = LocalActions(self.settings, self.folder / "logs")
        if operation == "inbox_parse" and self.managed:
            async with self.managed.gate.admitted():
                return await action(operation, body)
        return await action(operation, body)

    async def _connect_tunnel(self, active):
        if self.stop_event.is_set():
            return False
        startup = asyncio.create_task(self.tunnel.start(active.bearer_token, self.state["backend_port"]))
        stopped = asyncio.create_task(self.stop_event.wait())
        try:
            done, _ = await asyncio.wait({startup, stopped}, return_when=asyncio.FIRST_COMPLETED)
            if stopped in done:
                return False
            await startup
            return not self.stop_event.is_set()
        finally:
            for task in (startup, stopped):
                if not task.done():
                    task.cancel()
            await asyncio.gather(startup, stopped, return_exceptions=True)

    async def run(self):
        try:
            self._save_state()
            self.logger.info("host_starting")
            if self.managed:
                await self.managed.acquire()
            deadline = time.monotonic() + self.startup_timeout
            active = await asyncio.wait_for(self._start_backend(), self.startup_timeout)
            try:
                ui = reserve_socket(self.ui_port)
            except OSError:
                ui = reserve_socket(0)
                self.banner.append("기본 앱 주소를 사용 중이라 새 주소로 화면을 열었습니다.")
            self.sockets.append(ui)
            self.state["ui_port"] = ui.getsockname()[1]
            from ..server import TOOL_NAMES
            identity = BackendIdentity(active.bearer_token, active.db_path, TOOL_NAMES, settings=active)
            self.proxy = OperationProxy(self.state["backend_port"], active.bearer_token, self.redactor,
                                        identity=identity,
                                        connection_state=lambda value: setattr(self, "backend_connected", value))
            app = create_ui_app(port=self.state["ui_port"], state=self.state, control_key=self.key,
                                sessions=self.sessions, proxy=self.proxy, get_status=self.status,
                                shutdown=self.shutdown,
                                local_action=self._local_action)
            self._serve(app, ui)
            while True:
                if time.monotonic() >= deadline:
                    raise TimeoutError("앱 준비 시간이 초과됐습니다.")
                if any(task.done() for task in self.tasks):
                    raise OSError("앱 서버가 준비 전에 종료됐습니다.")
                if all(server.started for server in self.servers):
                    async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=2) as client:
                        response = await client.get(f"http://127.0.0.1:{self.state['ui_port']}/ui/healthz")
                    if (response.status_code == 200
                            and await verify_backend(self.state["backend_port"], identity)):
                        break
                await asyncio.sleep(0.05)
            # Publish only the proven local listeners, so native stop/status
            # works while the remote connection is still being prepared.
            self._save_state()
            if self.tunnel:
                if not await self._connect_tunnel(active):
                    return
                await self.managed.verify()
            if self.stop_event.is_set():
                return
            self.state["state"] = "ready"
            self._save_state()
            self.logger.info("host_ready mode=%s", self.state["backend_mode"])
            code = self.sessions.issue()
            self.redactor.add(code)
            url = f"http://127.0.0.1:{self.state['ui_port']}/?b={code}"
            if self.bootstrap_out:
                atomic_json(Path(self.bootstrap_out), {"url": url, "instance_id": self.state["instance_id"],
                                                       "ui_port": self.state["ui_port"],
                                                       "backend_port": self.state["backend_port"]})
            if self.open_mode == "default":
                opened = await asyncio.to_thread(self.browser_opener, url)
                if not opened:
                    self.logger.warning("browser_open_failed")
                    if self.notify:
                        self.notify("브라우저를 열지 못했습니다", "앱은 준비됐습니다. 다음 주소를 복사해 여세요:\n" + url)
            checked_at = time.monotonic()
            while not self.stop_event.is_set():
                if any(task.done() for task in self.tasks):
                    raise OSError("앱 서버가 예기치 않게 종료됐습니다.")
                if self.tunnel and not self.tunnel.is_running():
                    raise OSError("앱의 원격 연결이 종료됐습니다.")
                if self.managed and time.monotonic() - checked_at >= 10:
                    await self.managed.verify()
                    checked_at = time.monotonic()
                try:
                    await asyncio.wait_for(self.stop_event.wait(), 0.25)
                except TimeoutError:
                    pass
        except Exception as exc:
            if not self.stop_event.is_set():
                raise
            self.logger.info("host_stop_requested error_type=%s", type(exc).__name__)
        finally:
            quiesced = True
            if self.managed:
                self.managed.block()
            self.state["state"] = "stopping"
            try:
                self._save_state()
            except OSError:
                self.logger.warning("stopping_state_write_failed")
            if self.tunnel:
                try:
                    quiesced = await self.tunnel.stop()
                except Exception:
                    quiesced = False
                    self.logger.warning("managed_tunnel_stop_unconfirmed")
            for server in self.servers:
                server.should_exit = True
            if self.tasks:
                try:
                    await asyncio.wait_for(asyncio.gather(*self.tasks, return_exceptions=True), 12)
                except TimeoutError:
                    quiesced = False
                    self.logger.warning("server_shutdown_timeout")
            if self.proxy:
                try:
                    await self.proxy.aclose()
                except Exception:
                    quiesced = False
                    self.logger.warning("proxy_close_failed")
            if self.owned_service:
                try:
                    await self.owned_service.aclose()
                except Exception:
                    quiesced = False
                    self.logger.warning("owned_service_close_failed")
            for listener in self.sockets:
                listener.close()
            if self.managed:
                try:
                    released = await self.managed.finish(quiesced=quiesced)
                    if not released:
                        self.logger.warning("shared_ownership_retained_for_recovery")
                except Exception:
                    self.logger.warning("shared_ownership_release_unconfirmed")
            self.state["state"] = "stopped"
            try:
                self._save_state()
                (self.folder / "control.key").unlink(missing_ok=True)
            except OSError:
                self.logger.warning("stopped_state_cleanup_failed")
            self.logger.info("host_stopped")
