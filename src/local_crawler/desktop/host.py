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
from .instance import STARTUP_SECONDS, atomic_json, process_created
from .local_actions import LOGIN_FIELDS, LocalActions, LoginActions
from .ownership import OwnershipAuthenticationRejected, OwnershipBusy, OwnershipLost, OwnershipUnavailable
from .proxy import OperationProxy
from .verified_transport import ProxyError
from .session import Sessions
from .sockets import reserve_socket
from .ui_app import create_ui_app

_OWNERSHIP_CHECK_SECONDS = 10
_SYSTEM_SHUTDOWN_BUDGET = 1.5
_RETRY_DELAYS = (5, 15, 60, 300)
_TUNNEL_CHECK_SECONDS = 30


def _backend_app(settings, service, managed, mcp_token=None):
    from ..crawl_tools import build_manager
    from ..server import create_http_app
    # Background jobs would keep working outside the shared-execution gate.
    manager = None if managed else build_manager(settings, service)
    return create_http_app(settings, service, admission=managed.gate if managed else None, manager=manager,
                           mcp_token=mcp_token)


class _PreparingProxy:
    """The UI exists before the archive and backend become available."""
    def __init__(self, host):
        self.host, self.target = host, None

    async def call(self, operation, body):
        if self.target is None or self.host.state["state"] != "ready":
            raise ProxyError("보관함을 준비하거나 저장하고 있습니다. 앱 상태를 확인하세요.", 503)
        return await self.target.call(operation, body)

    async def aclose(self):
        if self.target is not None:
            await self.target.aclose()


def notify_background(callback, title, message, logger):
    """A modal notice must not block serving, monitoring, or app shutdown."""
    if callback is None:
        return None

    def show():
        try:
            callback(title, message)
        except Exception:
            logger.warning("desktop_notice_failed")

    thread = threading.Thread(target=show, name="lrc-notice", daemon=True)
    thread.start()
    return thread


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
                 startup_timeout=STARTUP_SECONDS, managed=None, tunnel=None, connection_action=None,
                 archive_sync=None, local_pages_factory=None, solo=None):
        from .. import __version__
        self.version = __version__
        self.settings, self.folder, self.key = settings, folder, control_key
        if solo and managed:
            raise ValueError("공유 실행과 이 PC 전용 실행을 함께 사용할 수 없습니다.")
        self.solo = solo
        self.active_settings = solo.settings if solo else settings
        self._solo_connection = solo.connection if solo and settings.app_mcp != "off" else None
        self._tunnel_task = self._tunnel_key = None
        self._tunnel_ready = self._retrying = False
        self.archive_sync = archive_sync
        self.archive_error = None
        self._ui_count = 0
        self._archive_dismiss = asyncio.Event()
        self.logger, self.redactor = logger, redactor
        if solo and solo.connection and (credentials := solo.store.load_archive_credentials()):
            redactor.add(credentials.secret)
        if archive_sync:
            archive_sync.redactor = redactor
        self.ui_port = settings.ui_port if ui_port is None else ui_port
        self.backend_port, self.open_mode = backend_port, open_mode
        self.bootstrap_out = bootstrap_out
        self.browser_opener, self.notify = browser_opener, notify
        self.service_factory = service_factory
        self._login = LoginActions(self.active_settings, local_pages_factory)
        self._login_quiesced = True
        self.managed, self.tunnel, self.connection_action = managed, tunnel, connection_action
        if (managed is None) != (tunnel is None):
            raise ValueError("공유 실행 권한과 앱 연결을 함께 준비하세요.")
        if archive_sync is not None and managed is None:
            raise ValueError("자동 보관함은 공유 실행 권한과 함께 준비하세요.")
        if not 0 < startup_timeout <= STARTUP_SECONDS:
            raise ValueError("Invalid startup timeout")
        self.startup_timeout = startup_timeout
        self.owned_service = None
        self.sessions = Sessions()
        self.stop_event = asyncio.Event()
        self.system_shutdown = False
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

    def _save_archive_state(self):
        try:
            self._save_state()
        except OSError:
            self.logger.warning("archive_state_write_failed")

    def status(self) -> dict:
        verification = (getattr(self.managed.gate, "verification_state", "pending")
                        if self.managed else None)
        banners = list(self.banner)
        backup = self.solo.status() if self.solo else None
        local_api = None
        if self.solo:
            base = f"http://127.0.0.1:{self.state['backend_port']}"
            local_api = {"base_url": base, "mcp_url": base + "/mcp/"}
            if self._retrying:
                banners.append("ChatGPT 연결을 다시 시도하고 있습니다. 앱의 다른 기능은 그대로 쓸 수 있습니다.")
            if backup["release_pending"] and not backup["result"]:
                banners.append("앱이 이 PC에 온라인 보관함 사용 권한이 남았는지 계속 확인하고, 남아 있으면 돌려줍니다.")
        if verification in {"unavailable", "response_unclear"}:
            banners.append("공유 실행 권한을 일시적으로 확인하지 못했습니다. 확인에 실패한 요청은 받지 않으며, "
                           "연결이 돌아오면 다음 요청에서 다시 확인합니다.")
        if verification == "response_unclear":
            banners.append("공유 서비스의 인증 응답 형식은 미확인입니다. 계속되면 앱을 종료한 뒤 "
                           "시작 메뉴의 '크롤러 연결 설정 복구'에서 새 연결 파일을 가져올 수 있습니다.")
        return {"status": self.state["state"], "version": self.version,
                "build_id": self.state["build_id"], "backend_mode": self.state["backend_mode"],
                "backend_port": self.state["backend_port"], "ui_port": self.state["ui_port"],
                "backend_connected": self.backend_connected,
                "solo": self.solo is not None, "backup": backup,
                "local_api": local_api,
                "remote_connections_stop_with_app": self._solo_connection is not None or self.tunnel is not None
                or (not self.solo and self.state["backend_mode"] == "owned_8765"),
                "banners": banners, "logs": str(self.folder / "logs"),
                "sessions": len(self.sessions.sessions),
                "tunnel_checked": self.tunnel is not None or self._solo_connection is not None,
                "tunnel_ready": self._tunnel_ready or bool(self.tunnel and self.tunnel.ready),
                "shared_execution": self.managed is not None,
                "device_label": self.managed.label if self.managed else None,
                "shared_execution_verification": verification,
                "connection_transfer_available": self.connection_action is not None,
                "archive_sync": self.archive_sync.status() if self.archive_sync else None,
                "archive_error": self.archive_error,
                "keys_configured": {"openalex": bool(self.settings.openalex_api_key),
                                    "semantic_scholar": bool(self.settings.semantic_scholar_api_key),
                                    "kci": bool(self.settings.kci_api_key),
                                    "springer_nature": bool(self.settings.springer_nature_api_key),
                                    "core": bool(self.settings.core_api_key),
                                    "openai": bool(self.settings.openai_api_key)},
                "openai_decisions": self.settings.decisions_api_active,
                "openai_decisions_mode": self.settings.decisions_api,
                "openai_web_search": self.settings.openai_web_search_active,
                "openai_web_search_mode": self.settings.openai_web_search,
                "web_search_policy": self.settings.web_search_policy,
                "keyed_search_providers": list(self.settings.keyed_search_providers),
                "llm_enabled": self.settings.llm == "on",
                "ddgs_search": self.settings.ddgs_search == "on",
                "ddgs_search_mode": self.settings.ddgs_search,
                "browser_rendering": self.settings.browser}

    def shutdown(self, *, system_shutdown=False):
        if system_shutdown:
            self.system_shutdown = True
        if self.solo:
            self.solo.cancel()
        if self.managed:
            self.managed.block()
        if self.archive_sync:
            if self.state["state"] in {"preparing", "stopping"} or system_shutdown:
                self.archive_sync.cancel()
            if self.state["state"] in {"archive_pending", "archive_error"}:
                self._archive_dismiss.set()
        self.stop_event.set()

    async def _start_backend(self):
        from ..server import TOOL_NAMES
        from ..service import CrawlerService
        active, port = self.active_settings, self.backend_port
        if self.managed:
            # This token belongs only to this guarded server and its owned child.
            active = replace(active, bearer_token=secrets.token_urlsafe(48))
        else:
            try:
                token = active.require_http_token()
                valid = all(33 <= ord(c) <= 126 for c in token) and (not self.solo or len(token) <= 4096)
            except ValueError:
                valid = False
            if not valid:
                # A one-letter placeholder must not redact every occurrence of that letter.
                self.redactor.values.discard(active.bearer_token)
                key = self.solo.store.load_or_create_api_key() if self.solo else secrets.token_urlsafe(48)
                active = replace(active, bearer_token=key)
            if active.app_mcp == "off" or not (valid or self.solo):
                port = 0
                self.banner.append("앱 전용 서버로 시작했습니다. 터널용 서버는 시작하지 않았습니다.")
        self.redactor.add(active.bearer_token)
        if self.solo:
            self.active_settings = active
        try:
            listener = reserve_socket(port)
        except OSError:
            if self.managed:
                raise ValueError("기존 서버가 앱의 주소를 사용 중입니다. 기존 수동 서버와 터널을 정상 종료한 뒤 앱을 다시 여세요.") from None
            if not self.solo and port and await verify_backend(
                    port, BackendIdentity(active.bearer_token, active.db_path, TOOL_NAMES, settings=active)):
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
        service = (self.service_factory(active) if self.service_factory
                   else CrawlerService(active, allow_local_files=False))
        self.owned_service = service
        mcp_token = (lambda: self._tunnel_key) if self._solo_connection else None
        self._serve(_backend_app(active, service, self.managed, mcp_token), listener)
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
        if operation in {"backup_start", "backup_cancel", "local_api_key"}:
            if not self.solo:
                raise ProxyError("이 PC 전용 앱에서만 사용할 수 있습니다.", 409)
            if self.state["state"] != "ready" or self.stop_event.is_set():
                raise ProxyError("앱이 준비된 뒤 다시 시도해 주세요.", 409)
            if operation == "local_api_key":
                return {"key": self.active_settings.bearer_token}
            return self.solo.start() if operation == "backup_start" else self.solo.cancel()
        if self.archive_sync and operation in {"archive_cancel", "archive_resolve"}:
            if operation == "archive_cancel":
                if body:
                    raise ProxyError("잘못된 취소 요청입니다.", 422)
                self.archive_sync.cancel()
                if self.state["state"] != "stopping":
                    self.shutdown()
                return {"status": "cancelling"}
            if set(body) != {"choice"} or body["choice"] not in {"remote", "local"}:
                raise ProxyError("보관함 선택을 확인하세요.", 422)
            from .archive_sync import ArchiveSyncError
            try:
                await self.archive_sync.resolve_conflict(body["choice"])
            except ArchiveSyncError as exc:
                raise ProxyError(str(exc), 409) from None
            return {"status": "preparing"}
        if operation == "connection_export" and self.connection_action:
            return await self.connection_action(operation, body)
        if self.archive_sync and self.state["state"] != "ready" and operation != "open_logs":
            raise ProxyError("보관함 준비가 끝난 뒤 다시 시도하세요.", 503)
        login = operation in LOGIN_FIELDS
        if login and (self.state["state"] != "ready" or self.stop_event.is_set()):
            raise ProxyError("앱이 준비된 뒤 로그인 작업을 시작하세요.", 503)
        action = self._login if login else LocalActions(self.active_settings, self.folder / "logs")
        if (login or operation == "inbox_parse") and self.managed:
            entered = False
            try:
                async with self.managed.gate.admitted():
                    entered = True
                    return await action(operation, body)
            except (OwnershipLost, OwnershipUnavailable):
                if entered:
                    raise
                raise ProxyError("실행 권한을 확인하지 못해 이 요청을 받지 않았습니다. 앱 상태를 확인하세요.", 503) from None
        return await action(operation, body)

    async def _close_login(self):
        try:
            await self._login.aclose()
        except Exception:
            self._login_quiesced = False
            self.logger.warning("login_close_failed")
        return self._login_quiesced

    async def _verify_shared(self):
        try:
            return await self.managed.verify()
        except OwnershipUnavailable as exc:
            # Request admission remains fenced. A temporary coordinator outage
            # must not terminate a healthy owned server and tunnel.
            self.logger.warning("shared_ownership_verification_unavailable type=%s", type(exc).__name__)
            return False

    async def _connect_tunnel(self, active):
        return await self._until_stop(lambda: self.tunnel.start(active.bearer_token, self.state["backend_port"]))

    async def _maintain_tunnel(self):
        from .tunnel import ManagedTunnel
        tunnel, attempt = None, 0
        while not self.stop_event.is_set():
            try:
                if tunnel is None:
                    tunnel = ManagedTunnel(self._solo_connection, self.folder)
                    self._tunnel_key = secrets.token_urlsafe(48)
                    self.redactor.add(self._tunnel_key)
                    if not await self._until_stop(
                            lambda: tunnel.start(self._tunnel_key, self.state["backend_port"])):
                        return
                    connected = time.monotonic()
                    self._tunnel_ready, self._retrying = True, False
                    checked_at, failures = connected, 0
                    while not self.stop_event.is_set() and tunnel.is_running():
                        if time.monotonic() - checked_at >= _TUNNEL_CHECK_SECONDS:
                            ready = await tunnel.check_ready()
                            self._tunnel_ready, self._retrying = ready, not ready
                            failures = 0 if ready else failures + 1
                            if failures >= 3:
                                break
                            checked_at = time.monotonic()
                        await asyncio.sleep(.25)
                    if time.monotonic() - connected >= 600:
                        attempt = 0
            except Exception as exc:
                self.logger.warning("tunnel_connection_failed type=%s", type(exc).__name__)
            finally:
                self._tunnel_ready, self._retrying = False, True
                self.redactor.values.discard(self._tunnel_key)
                self._tunnel_key = None
                # Keep retrying stop on this exact process tree until confirmed.
                if tunnel is not None:
                    try:
                        # Cancelling to_thread would lose the process exit and handle cleanup.
                        stop = asyncio.create_task(tunnel.stop())
                        if await asyncio.shield(stop) is True:
                            tunnel = None
                    except asyncio.CancelledError:
                        await asyncio.gather(stop, return_exceptions=True)
                        raise
                    except Exception as exc:
                        self.logger.warning("tunnel_stop_failed type=%s", type(exc).__name__)
            try:
                await asyncio.wait_for(self.stop_event.wait(), _RETRY_DELAYS[attempt])
            except TimeoutError:
                attempt = min(attempt + 1, len(_RETRY_DELAYS) - 1)

    async def _until_stop(self, operation):
        if self.stop_event.is_set():
            return False
        startup = asyncio.create_task(operation())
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

    async def _open_archive_ui(self):
        try:
            ui = reserve_socket(self.ui_port)
        except OSError:
            ui = reserve_socket(0)
            self.banner.append("기본 앱 주소를 사용 중이라 새 주소로 화면을 열었습니다.")
        self.sockets.append(ui)
        self.state["ui_port"] = ui.getsockname()[1]
        self.proxy = _PreparingProxy(self)
        self._serve(create_ui_app(
            port=self.state["ui_port"], state=self.state, control_key=self.key,
            sessions=self.sessions, proxy=self.proxy, get_status=self.status,
            shutdown=self.shutdown, local_action=self._local_action), ui)
        self._ui_count = 1
        deadline = time.monotonic() + self.startup_timeout
        while not self.servers[0].started:
            if self.tasks[0].done() or time.monotonic() >= deadline:
                raise TimeoutError("앱 화면을 준비하지 못했습니다.")
            await asyncio.sleep(.02)
        self._save_state()
        code = self.sessions.issue()
        self.redactor.add(code)
        url = f"http://127.0.0.1:{self.state['ui_port']}/?b={code}"
        self._archive_url = url
        if self.bootstrap_out:
            atomic_json(Path(self.bootstrap_out), {"url": url, "instance_id": self.state["instance_id"],
                                                   "ui_port": self.state["ui_port"], "backend_port": 0})
        if self.open_mode == "default":
            if not await asyncio.to_thread(self.browser_opener, url):
                notify_background(self.notify, "브라우저를 열지 못했습니다",
                                  "앱 화면을 다음 주소에서 여세요:\n" + url, self.logger)

    async def _run_archive(self):
        """Keep the control screen available through preparation and publication."""
        try:
            self.state["state"] = "preparing"
            self.backend_connected = False
            self._save_state()
            if self.stop_event.is_set():
                return
            await self._open_archive_ui()
            if not await self._until_stop(self.managed.acquire):
                return

            async def prepare():
                path = await self.archive_sync.prepare()
                self.active_settings = replace(self.settings, db_path=path, local_dir=self.settings.db_path.parent)

            if not await self._until_stop(prepare):
                return
            await self.archive_sync.mark_running()
            if self.stop_event.is_set():
                return
            # The potentially large transfer is outside the backend start budget.
            deadline = time.monotonic() + self.startup_timeout
            active = await asyncio.wait_for(self._start_backend(), self.startup_timeout)
            from ..server import TOOL_NAMES
            identity = BackendIdentity(active.bearer_token, active.db_path, TOOL_NAMES, settings=active)
            self.proxy.target = OperationProxy(
                self.state["backend_port"], active.bearer_token, self.redactor, identity=identity,
                connection_state=lambda value: setattr(self, "backend_connected", value))
            while True:
                if self.stop_event.is_set():
                    return
                if any(task.done() for task in self.tasks):
                    raise OSError("앱 서버가 준비 전에 종료됐습니다.")
                if time.monotonic() >= deadline:
                    raise TimeoutError("앱 준비 시간이 초과됐습니다.")
                if all(server.started for server in self.servers):
                    if await verify_backend(self.state["backend_port"], identity):
                        break
                await asyncio.sleep(.05)
            self.backend_connected = True
            self._save_state()
            if not await self._connect_tunnel(active):
                return
            await self._verify_shared()
            if self.stop_event.is_set():
                return
            self.state["state"] = "ready"
            self._save_state()
            if self.bootstrap_out:
                atomic_json(Path(self.bootstrap_out), {
                    "url": self._archive_url, "instance_id": self.state["instance_id"],
                    "ui_port": self.state["ui_port"], "backend_port": self.state["backend_port"]})
            checked_at = time.monotonic()
            while not self.stop_event.is_set():
                if any(task.done() for task in self.tasks) or not self.tunnel.is_running():
                    raise OSError("앱 연결이 종료됐습니다.")
                if not self.managed.gate.accepting:
                    raise OwnershipLost("이 컴퓨터의 실행 권한이 종료됐습니다.")
                if time.monotonic() - checked_at >= _OWNERSHIP_CHECK_SECONDS:
                    await self._verify_shared()
                    checked_at = time.monotonic()
                try:
                    await asyncio.wait_for(self.stop_event.wait(), .25)
                except TimeoutError:
                    pass
        except OwnershipAuthenticationRejected:
            # Let the launcher reopen the existing credential-repair flow.
            self._archive_dismiss.set()
            raise
        except Exception as exc:
            from .archive_sync import ArchiveSyncError
            self.logger.warning("archive_host_failed type=%s", type(exc).__name__)
            self.archive_error = (str(exc) if isinstance(exc, (ArchiveSyncError, OwnershipBusy)) else
                                  "보관함 준비 또는 앱 실행을 완료하지 못했습니다. 기존 자료와 복구 기록은 보존합니다.")
            self.state["state"] = "archive_error"
            await self._close_login()
            self._save_archive_state()
            if self._ui_count and not self.stop_event.is_set():
                await self.stop_event.wait()
        finally:
            if self.system_shutdown:
                try:
                    async with asyncio.timeout(_SYSTEM_SHUTDOWN_BUDGET):
                        await self._cleanup_archive()
                except TimeoutError:
                    self.logger.warning("system_shutdown_incomplete_ownership_retained")
                    for server in self.servers:
                        server.should_exit = server.force_exit = True
                    for task in self.tasks:
                        if not task.done():
                            task.cancel()
                    for listener in self.sockets:
                        listener.close()
            else:
                await self._cleanup_archive()

    async def _cleanup_archive(self):
        self.managed.block()
        self.state["state"] = "stopping"
        self._save_archive_state()
        quiesced = await self._close_login()
        if self.managed.gate is not None:
            quiesced = await self.managed.gate.drained(timeout=.25 if self.system_shutdown else 12) and quiesced
        try:
            quiesced = await self.tunnel.stop() and quiesced
        except Exception:
            quiesced = False
        # The UI remains live while all writers and their owned transport stop.
        for server in self.servers[self._ui_count:]:
            if self.system_shutdown:
                server.config.timeout_graceful_shutdown = .2
            server.should_exit = True
        try:
            await asyncio.wait_for(asyncio.gather(
                *self.tasks[self._ui_count:], return_exceptions=True), 12)
        except TimeoutError:
            quiesced = False
        for resource in (self.proxy, self.owned_service):
            if resource is not None:
                try:
                    await resource.aclose()
                except Exception:
                    quiesced = False
        released = False
        if quiesced and self.managed.confirmed and not self.system_shutdown:
            try:
                await self.archive_sync.finish()
            except Exception as exc:
                self.logger.warning("archive_finish_failed type=%s", type(exc).__name__)
            if self.archive_sync.can_release:
                try:
                    released = await self.managed.finish(quiesced=True)
                except Exception as exc:
                    self.logger.warning("archive_release_failed type=%s", type(exc).__name__)
        if not released:
            try:
                # Close the client while retaining its durable ownership proof.
                await self.managed.finish(quiesced=False)
            except Exception as exc:
                self.logger.warning("archive_owner_close_failed type=%s", type(exc).__name__)
        try:
            await self.archive_sync.aclose()
        except Exception as exc:
            self.logger.warning("archive_client_close_failed type=%s", type(exc).__name__)
        if not released and not self.system_shutdown:
            self.archive_error = "보관함 저장 또는 실행 권한 반납을 확인하지 못했습니다. 자료와 복구 기록을 보존했습니다."
            self.state["state"] = "archive_pending"
            self._save_archive_state()
            if self._ui_count:
                await self._archive_dismiss.wait()
        self.state["state"] = "stopped"
        self._save_archive_state()
        if self._ui_count and not self.system_shutdown:
            # Allow the polling screen to observe the final result before closing.
            await asyncio.sleep(1)
        for server in self.servers[:self._ui_count]:
            server.should_exit = True
        try:
            if self._ui_count:
                await asyncio.wait_for(asyncio.gather(*self.tasks[:self._ui_count], return_exceptions=True), 12)
        finally:
            for listener in self.sockets:
                listener.close()
            try:
                (self.folder / "control.key").unlink(missing_ok=True)
            except OSError:
                self.logger.warning("stopped_state_cleanup_failed")
        self.logger.info("host_stopped")

    async def run(self):
        if self.archive_sync is not None:
            return await self._run_archive()
        try:
            self._save_state()
            self.logger.info("host_starting")
            if self.managed:
                if not await self._until_stop(self.managed.acquire):
                    return
            if self.stop_event.is_set():
                return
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
                await self._verify_shared()
            if self.stop_event.is_set():
                return
            self.state["state"] = "ready"
            self._save_state()
            if self.solo:
                self.solo.recover()
            if self._solo_connection:
                self._tunnel_task = asyncio.create_task(self._maintain_tunnel())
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
                        notify_background(self.notify, "브라우저를 열지 못했습니다",
                                          "앱은 준비됐습니다. 다음 주소를 복사해 여세요:\n" + url, self.logger)
            checked_at = time.monotonic()
            while not self.stop_event.is_set():
                if any(task.done() for task in self.tasks):
                    raise OSError("앱 서버가 예기치 않게 종료됐습니다.")
                if self.tunnel and not self.tunnel.is_running():
                    raise OSError("앱의 원격 연결이 종료됐습니다.")
                if self.managed and not self.managed.gate.accepting:
                    raise OwnershipLost("이 컴퓨터의 실행 권한이 종료됐습니다.")
                if self.managed and time.monotonic() - checked_at >= _OWNERSHIP_CHECK_SECONDS:
                    await self._verify_shared()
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
            if self.system_shutdown:
                try:
                    async with asyncio.timeout(_SYSTEM_SHUTDOWN_BUDGET):
                        await self._cleanup_resources()
                except TimeoutError:
                    # No release without completed quiescence. The durable proof
                    # survives forced OS termination, including response loss.
                    self.logger.warning("system_shutdown_incomplete_ownership_retained")
                    for server in self.servers:
                        server.should_exit = True
                        server.force_exit = True
                    for task in self.tasks:
                        if not task.done():
                            task.cancel()
                    for listener in self.sockets:
                        listener.close()
            else:
                await self._cleanup_resources()

    async def _cleanup_resources(self):
        if self.solo:
            self.stop_event.set()
            await self.solo.close(self.system_shutdown)
            if self._tunnel_task:
                grace = .1 if self.system_shutdown else .5
                await asyncio.wait({self._tunnel_task}, timeout=3 * grace)
                if not self._tunnel_task.done():
                    self._tunnel_task.cancel()
                    if (await asyncio.wait({self._tunnel_task}, timeout=grace))[1]:
                        self.logger.warning("managed_tunnel_stop_unconfirmed")
        if self.managed:
            self.managed.block()
        self.state["state"] = "stopping"
        quiesced = await self._close_login()
        try:
            self._save_state()
        except OSError:
            self.logger.warning("stopping_state_write_failed")
        if self.tunnel:
            try:
                quiesced = await self.tunnel.stop() and quiesced
            except Exception:
                quiesced = False
                self.logger.warning("managed_tunnel_stop_unconfirmed")
        if self.system_shutdown and self.managed:
            # Check before forcing short server shutdown. Cancelling a request
            # later must not turn unconfirmed in-flight work into a release.
            if not await self.managed.gate.drained(timeout=0.25):
                quiesced = False
        for server in self.servers:
            if self.system_shutdown:
                server.config.timeout_graceful_shutdown = 0.2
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
            release_needed = self.managed.confirmed
            released = False
            try:
                released = await self.managed.finish(quiesced=quiesced)
                if not released:
                    self.logger.warning("shared_ownership_retained_for_recovery")
            except Exception:
                self.logger.warning("shared_ownership_release_unconfirmed")
            if release_needed and not released and self.notify and not self.system_shutdown:
                try:
                    await asyncio.to_thread(self.notify, "실행 권한 반납을 확인하지 못했습니다",
                                            "공유 실행 권한 기록을 보존했습니다. 연결이 가능한 상태에서 "
                                            "이 PC의 앱을 다시 열었다가 '앱 종료'로 닫아주세요.")
                except Exception:
                    self.logger.warning("shared_ownership_recovery_notice_failed")
        self.state["state"] = "stopped"
        try:
            self._save_state()
            (self.folder / "control.key").unlink(missing_ok=True)
        except OSError:
            self.logger.warning("stopped_state_cleanup_failed")
        self.logger.info("host_stopped")
