"""No real profile, browser, tunnel, Windows notification, listener or production archive."""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from local_crawler.config import Settings
from local_crawler.desktop.host import DesktopHost
from local_crawler.desktop.ownership import OwnershipLost
from local_crawler.desktop.ui_app import create_ui_app
from local_crawler.desktop.verified_transport import ProxyError

BASE = "http://127.0.0.1:8766"
URL = "https://a.example.org/guide"
PROFILE = {"id": "id", "name": "나의 자료", "site": "example.org", "created_at": 111,
           "used_at": None, "expires_at": None}


class Pages:
    def __init__(self):
        self.calls = []
        self.closed = 0
        self.started = asyncio.Event()
        self.pending = False

    async def call(self, op, params):
        self.calls.append((op, params))
        if self.pending:
            self.started.set()
            await asyncio.Event().wait()
        return {
            "login_list": {"available": True, "profiles": [PROFILE | {"cookies": "sensitive"}], "problems": []},
            "login_open": {"attempt_id": "one"},
            "login_finish": {"profile": PROFILE},
            "login_status": {"state": "open", "detail": "", "profile_id": "", "site": "example.org"},
            "login_cancel": {"cancelled": True},
            "login_read": {"private": True, "url": URL, "title": "서식", "markdown": "<p>비공개</p>", "warning": "다시 로그인",
                           "storage": "sensitive", "html": "sensitive"},
            "login_delete": {"deleted": True},
        }[op]

    async def aclose(self):
        self.closed += 1


def desktop(tmp_path, **kwargs):
    pages = Pages()
    settings = Settings(db_path=tmp_path / "archive.db")
    factory = Mock(return_value=pages)
    host = DesktopHost(settings, tmp_path, b"a" * 32, Mock(), Mock(), open_mode="none",
                       local_pages_factory=factory, **kwargs)
    host.state["state"] = "ready"
    return host, pages, factory


async def test_local_session_limits_and_no_proxy_or_storage(tmp_path, caplog):
    host, pages, factory = desktop(tmp_path)
    proxy = SimpleNamespace(call=AsyncMock(return_value=({"monitors": []}, 200)))
    app = create_ui_app(port=8766, state=host.state, control_key=host.key, sessions=host.sessions, proxy=proxy,
                        local_action=host._local_action, shutdown=host.shutdown, get_status=host.status)
    token = host.sessions.consume(host.sessions.issue())
    token2 = host.sessions.consume(host.sessions.issue())
    async with httpx.AsyncClient(base_url=BASE, transport=httpx.ASGITransport(app)) as client:
        async def call(op, body=None, **custom):
            headers = {"Origin": BASE, "X-LRC-Session": token} | custom
            return await client.post("/ui/api/" + op, headers=headers, json=body or {})

        assert (await call("login_list", Origin="http://foreign")).status_code == 403
        assert (await call("login_list", Host="localhost")).status_code == 421
        assert (await call("login_list", **{"X-LRC-Session": "bad"})).status_code == 401
        assert (await call("login_read", {"extra": "x" * 65536})).status_code == 413
        assert (await call("login_read", {"url": URL, "profile_id": "id", "actions": []})).status_code == 422
        assert (await call("login_open", {"url": URL, "name": "x", "password": "sensitive"})).status_code == 422
        assert (await call("login_unknown")).status_code == 404
        factory.assert_not_called()
        response = await call("login_list")
        assert response.json()["profiles"] == [PROFILE]
        attempt = (await call("login_open", {"url": URL, "name": "안내"})).json()
        assert (await call("login_finish", attempt, **{"X-LRC-Session": token2})).status_code == 403
        assert (await call("login_status", attempt)).json()["state"] == "open"
        assert (await call("login_finish", attempt)).json() == {"profile": PROFILE}
        response = await call("login_read", {"url": URL, "profile_id": "id"})
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == {"private": True, "url": URL, "title": "서식",
                                   "markdown": "<p>비공개</p>", "warning": "다시 로그인"}
        assert (await call("login_delete", {"profile_id": "id"})).json()["deleted"]
        pages.call = AsyncMock(side_effect=RuntimeError("sensitive"))
        assert "sensitive" not in (await call("login_list")).text
        pages.call = AsyncMock(return_value={"markdown": "sensitive", "private": False})
        assert (await call("login_read", {"url": URL, "profile_id": "id"})).is_error
        pages.call = AsyncMock(return_value={"private": True, "url": URL, "title": "", "markdown": "x" * 4194304})
        assert (await call("login_read", {"url": URL, "profile_id": "id"})).is_error
        proxy.call.assert_not_awaited()
        request = {"operation": "list", "params": {}}
        assert (await call("manage_monitors", request)).json() == {"monitors": []}
        proxy.call.assert_awaited_once_with("manage_monitors", request)
        factory.assert_called_once_with(host.settings)
        assert not host.settings.db_path.exists() and not list(tmp_path.iterdir())
        assert "비공개" not in caplog.text and "sensitive" not in caplog.text
    host.shutdown()
    await host.run()
    assert pages.closed == 1


@pytest.mark.parametrize("archive", [False, True])
@pytest.mark.parametrize("system", [False, True])
async def test_login_cancellation_and_managed_paths(tmp_path, archive, system):
    class Gate:
        allowed = False

        @asynccontextmanager
        async def admitted(self):
            if not self.allowed:
                raise OwnershipLost("denied")
            yield

        async def drained(self, **kwargs):
            return True

    manager = Mock(gate=Gate(), confirmed=True, finish=AsyncMock(return_value=True))
    sync = Mock(finish=AsyncMock(), aclose=AsyncMock(), can_release=True) if archive else None
    tunnel = Mock(stop=AsyncMock(return_value=True))
    host, pages, factory = desktop(tmp_path, managed=manager, tunnel=tunnel, archive_sync=sync)
    with pytest.raises(ProxyError):
        await host._local_action("login_list", {})
    factory.assert_not_called()
    manager.gate.allowed = True
    host.state["state"] = "preparing"
    with pytest.raises(ProxyError):
        await host._local_action("login_list", {})
    host.state["state"] = "ready"
    await host._local_action("login_open", {"url": URL, "name": "준비"})
    pages.pending = True
    work = asyncio.create_task(host._local_action("login_read", {"url": URL, "profile_id": "id"}))
    await asyncio.wait_for(pages.started.wait(), 2)
    host.shutdown(system_shutdown=system)
    await asyncio.wait_for(host.run(), 3)
    await asyncio.gather(work, return_exceptions=True)
    assert pages.closed == 1 and work.cancelled()
    with pytest.raises(ProxyError):
        await host._local_action("login_list", {})
    factory.assert_called_once()


@pytest.mark.parametrize("operation,raw", [
    ("login_delete", b'{"profile_id":"primary","profile_id":"private-marker"}'),
    ("manage_monitors", b'{"operation":"list","operation":"delete","params":{"monitor_id":"private-marker"}}'),
    ("manage_monitors", b'{"operation":"create","params":{"config":{"notice":false,"notice":true}}}'),
    ("manage_monitors", rb'{"operation":"run","params":{"monitor_id":"\udddd"}}'),
    ("manage_monitors", b'{"operation":"list","params":{"offset":1e999}}'),
])
async def test_ambiguous_local_commands_never_reach_a_controller(tmp_path, operation, raw):
    host, _, factory = desktop(tmp_path)
    proxy = SimpleNamespace(call=AsyncMock(return_value=({"deleted": True}, 200)))
    app = create_ui_app(port=8766, state=host.state, control_key=host.key, sessions=host.sessions, proxy=proxy,
                        local_action=host._local_action, shutdown=host.shutdown, get_status=host.status)
    token = host.sessions.consume(host.sessions.issue())
    headers = {"Origin": BASE, "X-LRC-Session": token, "Content-Type": "application/json"}
    try:
        async with httpx.AsyncClient(base_url=BASE, transport=httpx.ASGITransport(app)) as client:
            result = await client.post("/ui/api/" + operation, headers=headers, content=raw)
        assert result.status_code == 400 and "private-marker" not in result.text
        factory.assert_not_called()
        proxy.call.assert_not_awaited()
    finally:
        await host._close_login()
