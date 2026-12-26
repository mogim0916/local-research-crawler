"""First-run setup using synthetic credentials, ASGI and owned loopback only."""
import asyncio
import json
from pathlib import Path
import secrets
import threading
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from local_crawler.config import Settings
from local_crawler.desktop.identity import project_fingerprint
from local_crawler.desktop.instance import native_request, write_control_key
from local_crawler.desktop.logs import configure_logging
from local_crawler.desktop.profile import ConnectionSettings, export_activation
from local_crawler.desktop.verified_transport import ProxyError
from local_crawler.desktop.setup_host import SetupHost, SetupProxy, _FinishSetup
from local_crawler.desktop.ui_app import create_ui_app

PASSWORD = "synthetic-passphrase-setup-2026"


class Store:
    def __init__(self):
        self.saved = []

    def save_settings(self, settings, *, overwrite):
        assert overwrite is False
        assert not self.saved
        self.saved.append(settings)


@pytest.fixture(scope="module")
def activation():
    settings = ConnectionSettings("https://synthetic-coordinator.example", "s" * 32,
                                  "a" * 32, "tunnel_" + "f" * 32, "t" * 32)
    return export_activation(settings, PASSWORD).decode("utf-8")


def make_host(tmp_path, **kwargs):
    settings = Settings(db_path=tmp_path / "never-created/archive.db")
    folder = tmp_path / "runtime"
    folder.mkdir()
    logger, redactor = configure_logging(folder / "logs", settings)
    store = kwargs.pop("store", Store())
    host = SetupHost(settings, folder, write_control_key(folder), logger, redactor, store,
                     ui_port=0, **kwargs)
    return host, store


async def ready(host, task):
    async with asyncio.timeout(10):
        while host.state["state"] != "ready":
            if task.done():
                await task
                raise AssertionError("Setup exited before ready")
            await asyncio.sleep(.01)


def asgi_app(host, *, shutdown=None):
    host.state["ui_port"] = 19123
    host.state["state"] = "ready"
    app = create_ui_app(port=19123, state=host.state, control_key=host.key,
                        sessions=host.sessions, proxy=host.proxy, get_status=host.status,
                        shutdown=host.shutdown,
                        assets_root=Path(__file__).parents[1] / "src/local_crawler/desktop/setup_static")
    app.add_middleware(_FinishSetup, shutdown=shutdown or host.finish_setup)
    return app


async def authenticated(client, host):
    response = await client.post("/ui/api/session", json={"code": host.sessions.issue()},
                                 headers={"Origin": str(client.base_url).rstrip("/")})
    assert response.status_code == 200
    return {"Origin": str(client.base_url).rstrip("/"), "X-LRC-Session": response.json()["session"]}


async def test_import_uses_password_crypto_and_no_clobber(activation):
    store = Store()
    proxy = SetupProxy(store)
    assert await proxy.call("connection_import", {"activation": activation, "password": PASSWORD}) == (
        {"configured": True}, 200)
    assert len(store.saved) == 1
    assert store.saved[0].coordinator_service_token == "s" * 32
    with pytest.raises(ProxyError) as caught:
        await proxy.call("connection_import", {"activation": activation, "password": PASSWORD})
    assert caught.value.status == 409 and len(store.saved) == 1


async def test_repair_import_uses_preserving_credentials_api(activation):
    class RepairStore:
        def __init__(self):
            self.repaired = []

        def repair_credentials(self, settings):
            self.repaired.append(settings)

        def save_settings(self, *args, **kwargs):
            pytest.fail("Repair must not use an unrestricted profile replacement")

    store = RepairStore()
    proxy = SetupProxy(store, repair=True)
    assert await proxy.call("connection_import", {"activation": activation, "password": PASSWORD}) == (
        {"configured": True}, 200)
    assert len(store.repaired) == 1 and proxy.configured


async def test_repair_store_rejection_stays_generic_and_does_not_finish_setup(activation):
    class WrongBinding:
        def repair_credentials(self, settings):
            raise ValueError("private-binding " + PASSWORD)

    proxy = SetupProxy(WrongBinding(), repair=True)
    with pytest.raises(ProxyError) as caught:
        await proxy.call("connection_import", {"activation": activation, "password": PASSWORD})
    assert caught.value.status == 422 and not proxy.configured
    assert PASSWORD not in str(caught.value) and "private-binding" not in str(caught.value)


@pytest.mark.parametrize("body", [
    {}, {"activation": "{}", "password": PASSWORD, "extra": "sensitive"},
    {"activation": None, "password": PASSWORD},
    {"activation": "{}", "password": []},
    {"activation": "{}", "password": "short"},
    {"activation": "{}", "password": "x" * 1025},
    {"activation": "x" * (48 * 1024 + 1), "password": PASSWORD},
    {"activation": "가" * (16 * 1024 + 1), "password": PASSWORD},
    {"activation": "\ud800", "password": PASSWORD},
])
async def test_invalid_import_rejected_before_crypto(body, monkeypatch):
    def forbidden(*_args):
        raise AssertionError("Malformed input must not reach crypto")

    monkeypatch.setattr("local_crawler.desktop.setup_host.import_activation", forbidden)
    store = Store()
    with pytest.raises(ProxyError) as caught:
        await SetupProxy(store).call("connection_import", body)
    assert caught.value.status == 422 and PASSWORD not in str(caught.value)
    assert not store.saved


@pytest.mark.parametrize("operation", ["search_archive", "open_logs", "connection_export", "../health"])
async def test_setup_proxy_has_one_operation(operation):
    with pytest.raises(ProxyError) as caught:
        await SetupProxy(Store()).call(operation, {})
    assert caught.value.status == 404


async def test_wrong_password_and_store_failure_are_generic(activation):
    proxy = SetupProxy(Store())
    with pytest.raises(ProxyError) as wrong:
        await proxy.call("connection_import", {"activation": activation, "password": "incorrect-password"})
    assert not proxy.configured

    class BrokenStore:
        def save_settings(self, *_args, **_kwargs):
            raise OSError("private-path " + PASSWORD + activation)

    with pytest.raises(ProxyError) as broken:
        await SetupProxy(BrokenStore()).call("connection_import", {"activation": activation, "password": PASSWORD})
    assert str(wrong.value) == str(broken.value)
    assert PASSWORD not in str(broken.value) and activation not in str(broken.value)


@pytest.mark.parametrize("cancel_first", [False, True])
async def test_crypto_thread_does_not_block_loop_and_imports_are_serialized(monkeypatch, cancel_first):
    started, release = threading.Event(), threading.Event()
    threads = []
    value = object()

    def decrypt(*_args):
        threads.append(threading.get_ident())
        started.set()
        assert release.wait(5)
        return value

    monkeypatch.setattr("local_crawler.desktop.setup_host.import_activation", decrypt)
    store = Store()
    proxy = SetupProxy(store)
    body = {"activation": "{}", "password": PASSWORD}
    first = asyncio.create_task(proxy.call("connection_import", body))
    try:
        async with asyncio.timeout(3):
            while not started.is_set():
                await asyncio.sleep(.01)
        assert threads == [threads[0]] and threads[0] != threading.get_ident()
        if cancel_first:
            first.cancel()
        second = asyncio.create_task(proxy.call("connection_import", body))
        await asyncio.sleep(.03)
        assert not first.done() and not second.done() and len(threads) == 1
        if cancel_first:
            first.cancel()
            await asyncio.sleep(.01)
            assert not first.done() and not second.done()
        release.set()
        if cancel_first:
            with pytest.raises(asyncio.CancelledError):
                await first
        else:
            await first
        with pytest.raises(ProxyError) as caught:
            await second
        assert caught.value.status == 409 and store.saved == [value]
    finally:
        release.set()
        if not first.done():
            await first


async def test_shutdown_blocks_new_imports_before_the_store_is_released(monkeypatch):
    def forbidden(*_args):
        raise AssertionError("Stopped setup must not decrypt or save")

    monkeypatch.setattr("local_crawler.desktop.setup_host.import_activation", forbidden)
    proxy = SetupProxy(Store())
    proxy.stop_accepting()
    with pytest.raises(ProxyError) as caught:
        await proxy.call("connection_import", {"activation": "{}", "password": PASSWORD})
    assert caught.value.status == 409
    await proxy.settle()


async def test_setup_asgi_reuses_all_security_boundaries_and_static_assets(tmp_path, activation):
    host, store = make_host(tmp_path, open_mode="none")
    app = asgi_app(host)
    base = "http://127.0.0.1:19123"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app, client=("127.0.0.1", 1)),
                                 base_url=base) as client:
        headers = await authenticated(client, host)
        payload = {"activation": activation, "password": PASSWORD}
        assert (await client.post("/ui/api/connection_import", json=payload)).status_code == 403
        assert (await client.post("/ui/api/connection_import", json=payload, headers={"Origin": base})).status_code == 401
        assert (await client.post("/ui/api/connection_import", json=payload,
                                  headers=headers | {"Origin": "null"})).status_code == 403
        assert (await client.post("/ui/api/connection_import", json=payload,
                                  headers=headers | {"Host": "evil.example"})).status_code == 421
        assert (await client.post("/ui/api/connection_import", json=payload,
                                  headers=headers | {"Sec-Fetch-Site": "cross-site"})).status_code == 403
        assert (await client.post("/ui/api/connection_import", content=b"x" * 65537,
                                  headers=headers | {"Content-Type": "application/json"})).status_code == 413
        assert not store.saved
        status = await client.post("/ui/api/status", json={}, headers=headers)
        assert status.json()["status"] == "setup"
        assert status.json()["remote_connections_stop_with_app"] is False
        for operation in ("search_archive", "connection_export", "open_inbox"):
            assert (await client.post("/ui/api/" + operation, json={}, headers=headers)).status_code == 404
        page = await client.get("/")
        script = (await client.get("/app.js")).text
        style = (await client.get("/app.css")).text
        assert 'lang="ko"' in page.text and "연결 설정 가져오기" in page.text
        assert "font-size: 17px" in style
        assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
        assert page.headers["cache-control"] == "no-store"
        for forbidden in ("localStorage", "sessionStorage", "innerHTML", "eval(", "console."):
            assert forbidden not in script
        assert "file.size > 48 * 1024" in script and "payload.password = \"\"" in script
        assert "history.replaceState" in script and "new TextDecoder" in script
        for path in ("/docs", "/openapi.json", "/profile.dpapi", "/setup_host.py"):
            assert (await client.get(path)).status_code == 404
        result = await client.post("/ui/api/connection_import", json=payload, headers=headers)
        assert result.json() == {"configured": True} and host.stop_event.is_set()
        assert PASSWORD not in result.text and activation not in result.text
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app, client=("203.0.113.1", 1)),
                                 base_url=base) as client:
        assert (await client.get("/")).status_code == 403


async def test_success_shutdown_occurs_after_response_body_send():
    events = []

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b'{"configured":true}'})

    async def send(message):
        events.append(message["type"])

    await _FinishSetup(app, lambda: events.append("shutdown"))(
        {"type": "http", "path": "/ui/api/connection_import"}, None, send)
    assert events == ["http.response.start", "http.response.body", "shutdown"]


@pytest.mark.parametrize("import_file", [False, True])
async def test_owned_loopback_setup_native_reopen_stop_and_handoff(tmp_path, activation, monkeypatch, import_file):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("Setup must never start or verify a backend")

    monkeypatch.setattr("local_crawler.desktop.host.DesktopHost._start_backend", forbidden)
    monkeypatch.setattr("local_crawler.desktop.host.verify_backend", forbidden)
    opened = []
    bootstrap = tmp_path / "bootstrap.json"
    host, store = make_host(tmp_path, browser_opener=lambda url: opened.append(url) or True,
                            bootstrap_out=bootstrap)
    task = asyncio.create_task(host.run())
    try:
        await ready(host, task)
        async with asyncio.timeout(3):
            while not opened:
                await asyncio.sleep(.01)
        assert len(host.sockets) == 1 and host.state["backend_port"] == 0
        assert not host.settings.db_path.exists()
        assert all(sock.getsockname()[0] == "127.0.0.1" for sock in host.sockets)
        assert json.loads(bootstrap.read_text(encoding="utf-8"))["backend_port"] == 0
        fp = project_fingerprint(host.settings.db_path)
        status = await native_request(host.folder, fp, "status", wait=2)
        assert status["status"] == "setup" and status["backend_mode"] == "setup"
        reopened = await native_request(host.folder, fp, "open", wait=2)
        assert reopened["url"] != opened[0]
        base = "http://127.0.0.1:" + str(host.state["ui_port"])
        async with httpx.AsyncClient(base_url=base, trust_env=False) as client:
            code = parse_qs(urlsplit(reopened["url"]).query)["b"][0]
            headers = {"Origin": base}
            session = await client.post("/ui/api/session", json={"code": code}, headers=headers)
            headers["X-LRC-Session"] = session.json()["session"]
            if import_file:
                result = await client.post("/ui/api/connection_import", headers=headers,
                                           json={"activation": activation, "password": PASSWORD})
                assert result.status_code == 200 and result.json() == {"configured": True}
            else:
                assert (await native_request(host.folder, fp, "stop", wait=2))["status"] == "stopping"
        assert await asyncio.wait_for(task, 15) is import_file
        assert len(store.saved) == int(import_file)
        assert all(sock.fileno() == -1 for sock in host.sockets)
        assert host.state["state"] == "stopped"
        assert (host.folder / "control.key").read_bytes() == host.key
        persisted = (host.folder / "state.json").read_text(encoding="utf-8")
        logs = (host.folder / "logs/host.log").read_text(encoding="utf-8")
        assert PASSWORD not in persisted + logs and activation not in persisted + logs
        assert not host.settings.db_path.exists()
    finally:
        host.shutdown()
        if not task.done():
            await asyncio.wait_for(task, 15)


async def test_cancel_button_shutdown_never_requires_remote_confirmation(tmp_path):
    host, store = make_host(tmp_path, open_mode="none")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(asgi_app(host), client=("127.0.0.1", 1)),
                                 base_url="http://127.0.0.1:19123") as client:
        response = await client.post("/ui/api/shutdown", json={}, headers=await authenticated(client, host))
        assert response.status_code == 200 and host.stop_event.is_set() and not store.saved


async def test_native_cancel_during_import_saves_config_but_does_not_launch(tmp_path, activation):
    persisted, release = threading.Event(), threading.Event()

    class BlockingStore(Store):
        def save_settings(self, settings, *, overwrite):
            super().save_settings(settings, overwrite=overwrite)
            persisted.set()
            assert release.wait(5)

    host, store = make_host(tmp_path, open_mode="none", store=BlockingStore())
    task = asyncio.create_task(host.run())
    request = None
    try:
        await ready(host, task)
        base = "http://127.0.0.1:" + str(host.state["ui_port"])
        async with httpx.AsyncClient(base_url=base, trust_env=False) as client:
            headers = await authenticated(client, host)
            request = asyncio.create_task(client.post("/ui/api/connection_import", headers=headers,
                                                       json={"activation": activation, "password": PASSWORD}))
            assert await asyncio.to_thread(persisted.wait, 3)
            fp = project_fingerprint(host.settings.db_path)
            assert (await native_request(host.folder, fp, "stop", wait=1))["status"] == "stopping"
            release.set()
            assert (await request).status_code == 200
        assert await asyncio.wait_for(task, 5) is False
        assert len(store.saved) == 1
    finally:
        release.set()
        host.shutdown()
        if request is not None:
            await asyncio.gather(request, return_exceptions=True)
        await asyncio.gather(task, return_exceptions=True)


async def test_remote_shutdown_confirmation_uses_status_flag_for_ephemeral_mode(tmp_path):
    host, _ = make_host(tmp_path, open_mode="none")
    host.state.update(ui_port=19123, backend_mode="owned_ephemeral")
    app = create_ui_app(port=19123, state=host.state, control_key=host.key,
                        sessions=host.sessions, proxy=host.proxy, shutdown=host.shutdown,
                        get_status=lambda: {"remote_connections_stop_with_app": True})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app, client=("127.0.0.1", 1)),
                                 base_url="http://127.0.0.1:19123") as client:
        headers = await authenticated(client, host)
        assert (await client.post("/ui/api/shutdown", json={}, headers=headers)).status_code == 409
        assert not host.stop_event.is_set()
        assert (await client.post("/ui/api/shutdown", json={"confirm_remote_disconnect": True},
                                  headers=headers)).status_code == 200


async def test_setup_startup_timeout_closes_only_its_listener(tmp_path, monkeypatch):
    host, _ = make_host(tmp_path, open_mode="none", startup_timeout=.1)

    def stalled(_app, _listener):
        server = SimpleNamespace(started=False, should_exit=False)
        host.servers.append(server)

        async def wait():
            while not server.should_exit:
                await asyncio.sleep(.01)

        host.tasks.append(asyncio.create_task(wait()))

    monkeypatch.setattr(host, "_serve", stalled)
    with pytest.raises(TimeoutError):
        await host.run()
    assert host.state["state"] == "stopped"
    assert all(sock.fileno() == -1 for sock in host.sockets)
    assert not host.settings.db_path.exists()


async def test_connection_export_is_fixed_local_action(tmp_path):
    host, _ = make_host(tmp_path, open_mode="none")
    host.state["ui_port"] = 19123
    calls = []

    async def action(operation, body):
        calls.append(operation)
        return {"activation": "synthetic-encrypted-only"}

    app = create_ui_app(port=19123, state=host.state, control_key=secrets.token_bytes(32),
                        sessions=host.sessions, proxy=host.proxy, get_status=host.status,
                        shutdown=host.shutdown, local_action=action)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app, client=("127.0.0.1", 1)),
                                 base_url="http://127.0.0.1:19123") as client:
        headers = await authenticated(client, host)
        assert (await client.post("/ui/api/connection_export", json={}, headers=headers)).status_code == 200
        assert calls == ["connection_export"]
        assert (await client.post("/ui/api/connection_import", json={}, headers=headers)).status_code == 422
        assert calls == ["connection_export"]
