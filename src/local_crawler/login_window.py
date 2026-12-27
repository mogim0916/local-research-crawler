"""A person signs in by hand in a separate browser. Only their explicit finish reads state."""

from __future__ import annotations

import asyncio
import re
import secrets
import shutil
from collections.abc import Callable, Mapping
from contextlib import AsyncExitStack, contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from .browser import (
    PlaywrightDriver, _close_driver_transport, _protocol_debug, _run_cleanup, discover_browser,
)
from .desktop.profile import _safe_path
from .login_profiles import LoginProfiles, Profile, ProfileProblem, _locked, login_site, profile_name
from .network import USER_AGENT
from .render_contract import Egress
from .render_egress import EgressProxy

_MARK = b"local-research-crawler/login-window/v1"
_FAILED = "로그인 창을 사용할 수 없습니다. 브라우저와 인터넷 연결을 확인해 주세요."
_BUSY = "이미 로그인 창이 열려 있습니다. 먼저 열린 창에서 로그인을 마치거나 취소해 주세요."


class LoginDriver(Protocol):
    async def open(self, url: str, folder: Path, proxy: Mapping[str, str], closed: Callable[[], None]) -> None: ...
    async def storage_state(self) -> Mapping: ...
    async def close(self) -> None: ...


class _LaunchProblem(ProfileProblem):
    """Only our own launch diagnostics are safe to forward."""


def _browser_options(executable: str) -> dict[str, str]:
    browser = discover_browser(executable)
    if not browser["found"]:
        raise _LaunchProblem("로그인에 사용할 Chrome을 찾지 못했습니다.")
    # Discovery for rendering may return a headless-only Playwright installation.
    if Path(browser["executable"]).stem.lower() == "chrome-headless-shell":
        if executable:
            raise _LaunchProblem("로그인 창을 표시할 수 있는 Chrome을 지정해 주세요.")
        return {"channel": "chrome"}
    if browser["channel"]:
        return {"channel": browser["channel"]}
    return {"executable_path": browser["executable"]}


class _Chrome:
    def __init__(self, executable_path: str):
        self._executable = executable_path
        self._startup = self._shell = self._context = None

    async def open(self, url, folder, proxy, closed):
        from playwright.async_api import async_playwright

        # Playwright protocol diagnostics can include the entire state response.
        if _protocol_debug():
            raise _LaunchProblem("브라우저 디버그 기록을 끈 뒤 다시 시도해 주세요.")
        launch = _browser_options(self._executable)
        # A cancelled opener still needs the driver handle to shut its subprocess down.
        self._startup = asyncio.create_task(async_playwright().start())
        playwright = await asyncio.shield(self._startup)
        self._shell = await playwright.chromium.launch_persistent_context(
            folder / "chrome", **launch, headless=False, chromium_sandbox=True,
            args=[*PlaywrightDriver._ARGS, "--disable-quic", "--disable-breakpad", "--disable-crash-reporter"],
            handle_sigint=False, handle_sigterm=False, handle_sighup=False, no_viewport=True,
            accept_downloads=False, artifacts_dir=folder / "artifacts", proxy=proxy, timeout=30000,
        )
        # The persistent context only owns the disposable data directory. Never visit a site in it.
        self._context = await self._shell.browser.new_context(
            proxy=proxy, no_viewport=True, user_agent=USER_AGENT, accept_downloads=False, service_workers="block",
        )
        page = await self._context.new_page()
        for blank in self._shell.pages:
            await blank.close()
        page.on("close", lambda *_: closed())
        page.on("crash", lambda *_: closed())
        self._context.on("close", lambda *_: closed())
        await page.goto(url, wait_until="commit", timeout=30000)

    async def storage_state(self):
        if _protocol_debug():
            raise _LaunchProblem("디버그 기록이 켜져 로그인 정보를 저장하지 않았습니다.")
        return await self._context.storage_state(indexed_db=False, opfs=False, credentials=False)

    async def close(self):
        try:
            if self._context:
                await _run_cleanup(self._context.close(), timeout=4)
            if self._shell:
                await _run_cleanup(self._shell.close(), timeout=6)
            if self._startup:
                playwright = await asyncio.wait_for(self._startup, 5)
                stopped = await _run_cleanup(playwright.stop(), timeout=8)
                _close_driver_transport(playwright, force=not stopped)
        finally:
            self._startup = self._shell = self._context = None


def _remove_window(root: Path, folder: Path) -> None:
    if folder.parent != root or not re.fullmatch(r"window-[a-f0-9]{32}", folder.name):
        return
    marker = folder / ".owner"
    _safe_path(marker)
    if not marker.is_file() or marker.stat().st_size != len(_MARK) or marker.read_bytes() != _MARK:
        return
    # Keep the mark until Chrome has actually released the directory. Retry on the next start.
    data = folder / "profile"
    _safe_path(data)
    if data.exists():
        shutil.rmtree(data)
    marker.unlink()
    folder.rmdir()


def _sweep(root: Path):
    for folder in root.glob("window-*"):
        with suppress(OSError, ValueError):
            _remove_window(root, folder)


@contextmanager
def _window_folder(root: Path):
    with _locked(root, wait=0):
        _sweep(root)
        folder = root / ("window-" + secrets.token_hex(16))
        folder.mkdir(mode=0o700)
        with (folder / ".owner").open("xb") as marker:
            marker.write(_MARK)
        try:
            data = folder / "profile"
            data.mkdir(mode=0o700)
            yield data
        finally:
            _remove_window(root, folder)


@dataclass(repr=False)
class _Attempt:
    name: str
    site: str
    state: str = "open"
    detail: str = ""
    profile: Profile | None = None
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    finish: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None
    started: bool = False

    def cancel(self):
        if self.state == "open":
            self.state = "cancelled"
            if self.started and self.task is not asyncio.current_task():
                self.task.cancel()


async def _close(close, timeout=5):
    await _run_cleanup(close(), timeout=timeout)


class LoginWindow:
    def __init__(
        self, profiles: LoginProfiles, driver: LoginDriver | None = None, *, executable_path: str = "",
        egress: Egress | None = None, timeout_seconds: float = 600,
    ):
        if not 0 < timeout_seconds <= 600:
            raise ValueError("로그인 제한 시간은 600초 이내여야 합니다.")
        self._profiles = profiles
        self._driver = driver or _Chrome(executable_path)
        self._egress = egress
        self._timeout = timeout_seconds
        self._attempts: dict[str, _Attempt] = {}
        self._active: str | None = None
        self._closed = False
        self._root = profiles.folder / ".login-windows"
        if self._root.exists():
            with suppress(OSError, ValueError), _locked(self._root, wait=0):
                _sweep(self._root)

    async def open(self, url: str, name: str) -> str:
        if self._closed:
            raise ProfileProblem("로그인 창이 종료되어 새 로그인을 시작할 수 없습니다.")
        if not self._profiles.available:
            raise ProfileProblem("이 컴퓨터에서 로그인 정보를 안전하게 보호할 수 없습니다.")
        if self._active:
            raise ProfileProblem(_BUSY)
        attempt = _Attempt(profile_name(name), login_site(url))
        key = secrets.token_hex(16)
        if len(self._attempts) >= 32:
            self._attempts.pop(next(iter(self._attempts)))
        self._active = key
        self._attempts[key] = attempt
        attempt.task = asyncio.create_task(self._run(attempt, url))
        try:
            await attempt.ready.wait()
        except asyncio.CancelledError:
            await self.cancel(key)
            raise
        return key

    def _attempt(self, key: str) -> _Attempt:
        if not isinstance(key, str) or key not in self._attempts:
            raise ProfileProblem("로그인 요청을 찾을 수 없습니다.")
        return self._attempts[key]

    def status(self, attempt_id: str) -> dict:
        a = self._attempt(attempt_id)
        return {"state": a.state, "profile_id": a.profile.id if a.profile else "", "site": a.site, "detail": a.detail}

    async def finish(self, attempt_id: str) -> Profile:
        a = self._attempt(attempt_id)
        if a.state != "open" or a.finish.is_set():
            raise ProfileProblem("이미 종료했거나 저장 중인 로그인 요청입니다.")
        a.finish.set()
        try:
            await asyncio.shield(a.task)
        except asyncio.CancelledError:
            await self.cancel(attempt_id)
            raise
        if not a.profile:
            raise ProfileProblem(a.detail or "로그인이 취소되었습니다.")
        return a.profile

    async def cancel(self, attempt_id: str) -> None:
        a = self._attempt(attempt_id)
        a.cancel()
        await asyncio.shield(a.task)

    async def aclose(self) -> None:
        self._closed = True
        if self._active is not None:
            await self.cancel(self._active)

    async def _run(self, a: _Attempt, url: str):
        a.started = True
        try:
            async with AsyncExitStack() as stack:
                try:
                    if a.state == "cancelled":
                        return
                    async with asyncio.timeout(self._timeout) as timer:
                        await self._sign_in(stack, a, url, timer)
                except asyncio.CancelledError:
                    a.state = "cancelled"
                except Exception as exc:
                    if a.state == "cancelled":
                        return
                    if isinstance(exc, TimeoutError):
                        a.state, a.detail = "timed_out", "로그인 제한 시간이 지났습니다."
                    else:
                        a.state, a.detail = "failed", str(exc) if isinstance(exc, ProfileProblem) else _FAILED
        except Exception:
            a.detail = "임시 로그인 폴더를 정리하지 못해 다음에 다시 시도합니다."
        finally:
            self._active = None
            a.ready.set()

    async def _sign_in(self, stack: AsyncExitStack, a: _Attempt, url: str, timer: asyncio.Timeout):
        try:
            folder = stack.enter_context(_window_folder(self._root))
        except ProfileProblem:
            raise ProfileProblem(_BUSY) from None
        proxy = self._egress or EgressProxy()
        if self._egress is None:
            stack.push_async_callback(_close, proxy.aclose)
        session = await proxy.open_session(max_total_bytes=128 * 1024 * 1024)
        stack.push_async_callback(_close, session.aclose)
        if a.state == "cancelled":
            return
        settings = {"server": session.server, "username": session.username,
                    "password": session.password, "bypass": "<-loopback>"}
        if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}", session.server) or not all(settings.values()):
            raise ProfileProblem(_FAILED)
        stack.push_async_callback(_close, self._driver.close, 20)
        try:
            async with asyncio.timeout(65):
                await self._driver.open(url, folder, settings, a.cancel)
            if a.state == "cancelled":
                return
            a.ready.set()
            await a.finish.wait()
            async with asyncio.timeout(15):
                state = await self._driver.storage_state()
        except _LaunchProblem:
            raise
        except Exception:
            raise ProfileProblem(_FAILED) from None
        if a.state == "cancelled":
            return
        if asyncio.get_running_loop().time() >= timer.when():
            raise TimeoutError
        a.profile = self._profiles.save(a.name, a.site, state)
        a.state = "saved"
