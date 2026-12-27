"""A fake visitor exercises all exits. Chrome visits only the loopback TLS fixture."""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import hashlib
import importlib.util
import os
import secrets
import shutil
import ssl
import traceback
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from cryptography import x509
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from local_crawler import login_window
from local_crawler.browser import PlaywrightDriver, discover_browser
from local_crawler.login_profiles import LoginProfiles, ProfileProblem
from local_crawler.login_window import LoginWindow, _Chrome
from local_crawler.render_egress import EgressProxy

URL = "https://login.example.test/start"
SECRET = secrets.token_hex(18)
COOKIE = {"name": "session", "value": SECRET, "domain": "login.example.test", "secure": True}
ORIGIN = {"origin": "https://login.example.test", "localStorage": [{"name": "token", "value": SECRET}]}


class Protector:
    def __init__(self):
        key = Fernet(Fernet.generate_key())
        self.protect = key.encrypt
        self.unprotect = key.decrypt


@pytest.fixture
def profiles(tmp_path):
    return LoginProfiles(tmp_path / "saved", protector=Protector())


class Driver:
    def __init__(self):
        self.reads = self.closes = 0
        self.entered = asyncio.Event()
        self.reading = asyncio.Event()
        self.stall = ""
        self.fail = ""
        self.state = {"cookies": [COOKIE], "origins": [ORIGIN]}

    async def open(self, url, folder, proxy, closed):
        assert url == URL and folder.is_dir()
        assert proxy["server"].startswith("http://127.0.0.1:") and proxy["bypass"] == "<-loopback>"
        assert proxy["username"] and proxy["password"]
        self.closed, self.folder = closed, folder
        (folder / "test").write_bytes(b"temporary")
        self.entered.set()
        await self._step("open")

    async def _step(self, name):
        if self.stall == name:
            await asyncio.Event().wait()
        if self.fail == name:
            raise ProfileProblem(SECRET)

    async def storage_state(self):
        self.reads += 1
        self.reading.set()
        await self._step("read")
        return self.state

    async def close(self):
        self.closes += 1
        self.closed()


async def test_only_once_and_only_on_finish(profiles):
    driver = Driver()
    window = LoginWindow(profiles, driver)
    key = await window.open(URL, "연구용")
    assert window.status(key) == {"state": "open", "site": "example.test", "profile_id": "", "detail": ""}
    assert not driver.reads and not profiles.list()
    with pytest.raises(ProfileProblem):
        await window.open(URL, "추가")
    other = LoginWindow(profiles, Driver())
    assert driver.folder.is_dir()
    blocked = await other.open(URL, "추가")
    assert other.status(blocked)["state"] == "failed"
    outcomes = await asyncio.gather(window.finish(key), window.finish(key), return_exceptions=True)
    profile, = profiles.list()
    assert outcomes.count(profile) == 1 and sum(isinstance(x, ProfileProblem) for x in outcomes) == 1
    assert window.status(key) == {"state": "saved", "site": "example.test", "profile_id": profile.id, "detail": ""}
    await window.cancel(key)
    assert driver.reads == driver.closes == 1 and not driver.folder.exists()
    assert SECRET not in repr((window, profile, window.status(key)))


@pytest.mark.parametrize("phase", ["opening", "open", "finishing"])
async def test_aclose_waits_for_this_attempt(profiles, monkeypatch, phase):
    closing, release = asyncio.Event(), asyncio.Event()

    class Visitor(Driver):
        async def _step(self, name):
            try:
                await super()._step(name)
            except asyncio.CancelledError:
                if name == "open":
                    raise OSError(SECRET) from None
                # A browser may return the state just as its caller cancels the read.

        async def close(self):
            await super().close()
            closing.set()
            await release.wait()
            raise OSError(SECRET)

    session = SimpleNamespace(server="http://127.0.0.1:1234", username="test", password=SECRET, aclose=AsyncMock())
    proxy = SimpleNamespace(open_session=AsyncMock(return_value=session), aclose=AsyncMock())
    monkeypatch.setattr(login_window, "EgressProxy", lambda: proxy)
    driver = Visitor()
    driver.stall = {"opening": "open", "open": "", "finishing": "read"}[phase]
    window = LoginWindow(profiles, driver)
    shutdown = window.aclose
    async with asyncio.timeout(8):
        opening = asyncio.create_task(window.open(URL, "종료"))
        await driver.entered.wait()
        if phase != "opening":
            key = await opening
        if phase == "finishing":
            finishing = asyncio.create_task(window.finish(key))
            await driver.reading.wait()
        first = asyncio.create_task(shutdown())
        await closing.wait()
        second = asyncio.create_task(shutdown())
        await asyncio.sleep(0)
        try:
            assert not first.done() and not second.done() and driver.folder.exists()
        finally:
            release.set()
        await asyncio.gather(first, second)
        key = await opening
        if phase == "finishing":
            with pytest.raises(ProfileProblem):
                await finishing
        assert window.status(key)["state"] == "cancelled"
        assert SECRET not in repr(window.status(key))
        with pytest.raises(ProfileProblem):
            await window.finish(key)
        with pytest.raises(ProfileProblem):
            await window.open(URL, "다시")
        await window.aclose()
    assert not profiles.list() and driver.closes == 1 and driver.reads == int(phase == "finishing")
    assert not driver.folder.parent.exists()
    session.aclose.assert_awaited_once()
    proxy.aclose.assert_awaited_once()


async def test_aclose_before_driver_starts(profiles):
    driver = Driver()
    window = LoginWindow(profiles, driver)
    shutdown = window.aclose
    async with asyncio.timeout(5):
        key, _ = await asyncio.gather(window.open(URL, "종료"), shutdown())
    assert window.status(key)["state"] == "cancelled" and not driver.entered.is_set()
    assert not profiles.list()


@pytest.mark.parametrize("fail", [False, True])
async def test_aclose_during_shared_egress_start(profiles, fail):
    started = asyncio.Event()
    session = SimpleNamespace(aclose=AsyncMock())

    async def start(**kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            if fail:
                raise ProfileProblem(SECRET) from None
            return session

    proxy = SimpleNamespace(open_session=start, aclose=AsyncMock())
    driver = Driver()
    window = LoginWindow(profiles, driver, egress=proxy)
    async with asyncio.timeout(5):
        opening = asyncio.create_task(window.open(URL, "시작 중"))
        await started.wait()
        await window.aclose()
        key = await opening
    assert window.status(key) == {"state": "cancelled", "profile_id": "", "site": "example.test", "detail": ""}
    assert not driver.entered.is_set() and not list(profiles.folder.rglob("window-*"))
    assert session.aclose.await_count == int(not fail)
    proxy.aclose.assert_not_awaited()


@pytest.mark.parametrize("step", ["cancel", "close", "time", "opening", "saving"])
async def test_cancel_close_timeout_and_task_cancellation(profiles, step):
    driver = Driver()
    window = LoginWindow(profiles, driver, timeout_seconds=0.15 if step == "time" else 600)
    if step == "opening":
        driver.stall = "open"
        task = asyncio.create_task(window.open(URL, "가"))
        await asyncio.wait_for(driver.entered.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        key = await window.open(URL, "가")
        if step == "saving":
            driver.stall = "read"
            task = asyncio.create_task(window.finish(key))
            await asyncio.wait_for(driver.reading.wait(), 5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        elif step == "cancel":
            await window.cancel(key)
        elif step == "close":
            driver.closed()
        async with asyncio.timeout(5):
            while not driver.closes or driver.folder.exists():
                await asyncio.sleep(0.02)
        assert window.status(key)["state"] == ("timed_out" if step == "time" else "cancelled")
        with pytest.raises(ProfileProblem):
            await window.finish(key)
    assert not profiles.list() and driver.closes == 1 and not driver.folder.exists()
    assert driver.reads == int(step == "saving")


@pytest.mark.parametrize("phase", ["open", "read"])
async def test_user_closes_during_driver_call(profiles, phase):
    class Closing(Driver):
        async def _step(self, name):
            if name == phase:
                self.closed()

    driver = Closing()
    window = LoginWindow(profiles, driver)
    async with asyncio.timeout(5):
        key = await window.open(URL, "닫기")
        with pytest.raises(ProfileProblem):
            await window.finish(key)
    assert window.status(key)["state"] == "cancelled"
    assert not profiles.list() and driver.closes == 1 and not driver.folder.exists()


async def test_deadline_during_read_never_saves(profiles):
    driver = Driver()
    driver.stall = "read"
    window = LoginWindow(profiles, driver, timeout_seconds=0.5)
    async with asyncio.timeout(5):
        key = await window.open(URL, "제한")
        with pytest.raises(ProfileProblem, match="시간"):
            await window.finish(key)
    assert window.status(key)["state"] == "timed_out"
    assert not profiles.list() and driver.reads == driver.closes == 1


@pytest.mark.parametrize("fail", ["open", "read", "empty"])
async def test_failure_cannot_disclose_state(profiles, caplog, fail):
    driver = Driver()
    driver.fail = fail
    driver.state = {"cookies": [dict(COOKIE, domain=".other.test")]}
    window = LoginWindow(profiles, driver)
    key = await window.open(URL, "연구용")
    with pytest.raises(ProfileProblem) as exc:
        await window.finish(key)
    status = window.status(key)
    assert status["state"] == "failed" and status["detail"] and not status["profile_id"]
    if fail == "empty":
        assert "찾지 못" in status["detail"]
    evidence = "".join(traceback.format_exception(exc.value)) + repr((window, status, exc.value)) + caplog.text
    assert SECRET not in evidence
    assert not profiles.list() and driver.closes == 1 and not driver.folder.exists()


async def test_sweep_only_abandoned_marked_directories(profiles):
    driver = Driver()
    window = LoginWindow(profiles, driver)
    key = await window.open(URL, "테스트")
    work = driver.folder.parent
    abandoned = shutil.copytree(work, work.with_name("window-" + secrets.token_hex(16)))
    unknown = work.with_name("window-" + secrets.token_hex(16))
    unknown.mkdir()
    (unknown / ".owner").write_bytes(b"foreign")
    (unknown / "profile").mkdir()
    (unknown / "profile" / "keep").write_text("keep", encoding="utf-8")
    LoginWindow(profiles, Driver())
    assert work.exists() and abandoned.exists()
    await window.cancel(key)
    LoginWindow(profiles, Driver())
    assert not work.exists() and not abandoned.exists()
    assert (unknown / "profile" / "keep").is_file()


async def test_bad_request_never_opens(profiles):
    driver = Driver()
    window = LoginWindow(profiles, driver)
    for url in ["file:///local", "https://127.1/", "https://localhost", "https://co.kr", "https://id@x.test/",
                "https://a.test\\@x.test/", "https://foo.test/" + "한" * 9000]:
        with pytest.raises(ProfileProblem):
            await window.open(url, "검사")
    with pytest.raises(ProfileProblem):
        await window.open(URL, " ")
    with pytest.raises(ProfileProblem):
        window.status("unknown")
    assert not driver.entered.is_set()


def test_headless_only_renderer_cannot_be_a_visible_login(monkeypatch):
    shell = "chrome-headless-shell.exe"
    monkeypatch.setattr(login_window, "discover_browser", lambda _: {"executable": shell, "found": True})
    assert login_window._browser_options("") == {"channel": "chrome"}
    with pytest.raises(ProfileProblem):
        login_window._browser_options(shell)


@pytest.mark.parametrize("failed", [False, True])
async def test_login_closes_its_driver_transport(monkeypatch, failed):
    driver = _Chrome("")
    api = SimpleNamespace(stop=AsyncMock(side_effect=OSError("closed") if failed else None))
    driver._startup = asyncio.get_running_loop().create_future()
    driver._startup.set_result(api)
    closed = []
    monkeypatch.setattr(login_window, "_close_driver_transport",
                        lambda p, force: closed.append((p, force)))
    await driver.close()
    await driver.close()
    assert closed == [(api, failed)]
    api.stop.assert_awaited_once()


@pytest.mark.parametrize("flag", ["DEBUGP", "SSLKEYLOGFILE", "PWDEBUG"])
async def test_debug_enabled_after_open_blocks_storage_read(monkeypatch, flag):
    driver = _Chrome("")
    session = SimpleNamespace(storage_state=AsyncMock(return_value={}))
    driver._context = session
    monkeypatch.setenv(flag, "1")
    with pytest.raises(ProfileProblem, match="디버그"):
        await driver.storage_state()
    session.storage_state.assert_not_awaited()


def test_signed_render_also_detects_tls_logging(monkeypatch):
    from local_crawler.browser import _protocol_debug

    monkeypatch.setenv("SSLKEYLOGFILE", "1")
    assert _protocol_debug()


def _tls(tmp_path):
    # Trust only the fixture's ephemeral TLS public key, only in the test browser.
    key = ec.generate_private_key(ec.SECP256R1())
    host = "login.example.test"
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(hours=1))
            .not_valid_after(now + dt.timedelta(days=1)).add_extension(
                x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False).sign(key, hashes.SHA256()))
    pem = tmp_path / "local-test.pem"
    pem.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()) + cert.public_bytes(serialization.Encoding.PEM))
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(pem)
    pem.unlink()
    spki = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return ctx, "--ignore-certificate-errors-spki-list=" + base64.b64encode(hashlib.sha256(spki).digest()).decode()


async def _serve(reader, writer):
    try:
        header = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
        extra = ""
        if header.startswith(b"POST /sign-in "):
            extra = f"Set-Cookie: session={SECRET}; HttpOnly; Secure; Path=/; SameSite=Lax\r\n"
            page = f"<script>localStorage.setItem('token','{SECRET}')</script><h1>완료</h1>"
        elif header.startswith(b"GET /private "):
            page = "<h1>거절</h1>"
            if b"session=" + SECRET.encode() in header:
                page += (f"<script>if (localStorage.token === '{SECRET}')"
                         "document.querySelector('h1').textContent='자료'</script>")
        else:
            page = "<form action='/sign-in' method='post'><button>로그인</button></form>"
        reply = f"HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\n{extra}Connection: close\r\n\r\n"
        writer.write((reply + page).encode())
        await writer.drain()
    except (OSError, EOFError, TimeoutError):
        pass
    finally:
        writer.close()


@pytest.mark.skipif(importlib.util.find_spec("playwright") is None or not discover_browser()["found"],
                    reason="Chrome and Playwright are needed")
@pytest.mark.parametrize("visible", [False, pytest.param(True, marks=pytest.mark.skipif(
    os.getenv("CRAWLER_TEST_VISIBLE") != "1", reason="Visible browser requires explicit opt-in"))])
async def test_chrome_login(tmp_path, profiles, monkeypatch, visible):
    from playwright.async_api import BrowserType, async_playwright

    # A completed API call alone does not establish that the driver subprocess exited.
    start_process = asyncio.create_subprocess_exec
    processes = []

    async def start(*args, **kwargs):
        process = await start_process(*args, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", start)

    tls, trust_key = _tls(tmp_path)
    server = await asyncio.start_server(_serve, "127.0.0.1", 0, ssl=tls)
    port = server.sockets[0].getsockname()[1]

    async def resolve(host, target_port):
        return ["93.184.216.34"] if host == "login.example.test" and target_port == 443 else []

    async def connect(address, target_port):
        assert (address, target_port) == ("93.184.216.34", 443)
        return await asyncio.open_connection("127.0.0.1", port)

    sandbox = os.getenv("CRAWLER_TEST_CHROME_BARE") != "1"
    real_launch = BrowserType.launch_persistent_context

    async def launch(self, user_data_dir, **kwargs):
        assert kwargs["headless"] is False and kwargs["chromium_sandbox"] is True
        assert user_data_dir.is_relative_to(profiles.folder)
        kwargs["args"].append(trust_key)
        return await real_launch(self, user_data_dir, **dict(kwargs, headless=not visible, chromium_sandbox=sandbox))

    monkeypatch.setattr(BrowserType, "launch_persistent_context", launch)
    async with server, EgressProxy(resolver=resolve, connector=connect) as egress, asyncio.timeout(85):
        driver = _Chrome("")
        window = LoginWindow(profiles, driver, egress=egress)
        attempt = await window.open(URL, "연구")
        try:
            assert window.status(attempt)["state"] == "open", window.status(attempt)
            page, = driver._context.pages
            await page.get_by_role("button").click(timeout=10000)
            await page.get_by_text("완료").wait_for(timeout=10000)
            profile = await window.finish(attempt)
        finally:
            await window.cancel(attempt)
        assert len(processes) == 1 and processes[0].returncode is not None
        assert not list(profiles.folder.rglob("window-*"))
        for path in profiles.folder.rglob("*"):
            if path.is_file():
                assert SECRET.encode() not in path.read_bytes()
        private = URL.replace("start", "private")
        with pytest.raises(ProfileProblem):
            profiles.state_for(profile.id, "https://other.test/private")
        async with await egress.open_session(max_total_bytes=1024 * 1024) as session:
            proxy = dict(server=session.server, username=session.username,
                         password=session.password, bypass="<-loopback>")
            async with async_playwright() as api:
                fresh = await api.chromium.launch(
                    **login_window._browser_options(""), headless=True, chromium_sandbox=sandbox, proxy=proxy,
                    args=[*PlaywrightDriver._ARGS, trust_key], timeout=30000,
                )
                try:
                    context = await fresh.new_context(storage_state=profiles.state_for(profile.id, private))
                    page = await context.new_page()
                    await page.goto(private, timeout=10000)
                    assert await page.locator("h1").inner_text(timeout=5000) == "자료"
                    await context.close()
                finally:
                    await fresh.close()
            assert len(processes) == 2 and processes[1].returncode is not None
