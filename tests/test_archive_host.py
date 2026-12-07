"""Automatic archive lifecycle with isolated SQLite and loopback listeners."""
import asyncio
from types import SimpleNamespace

import httpx
import pytest

from local_crawler.config import Settings
from local_crawler.desktop.host import DesktopHost
from local_crawler.desktop.identity import project_fingerprint
from local_crawler.desktop.instance import native_request, write_control_key
from local_crawler.desktop.logs import configure_logging
from local_crawler.desktop.managed import AdmissionGate
from local_crawler.desktop.proxy import ProxyError
from local_crawler.service import CrawlerService


class NoNetwork:
    async def fetch(self, *args, **kwargs):
        raise AssertionError("No external network")

    async def aclose(self):
        pass


class Manager:
    label = "Synthetic PC"
    confirmed = False
    gate = None

    def __init__(self, events):
        self.events = events
        self.acquire_wait = None

    async def acquire(self):
        self.events.append("claim")
        if self.acquire_wait:
            await self.acquire_wait.wait()
        self.confirmed = True
        owner = SimpleNamespace(owned=True)

        async def verify():
            return True

        owner.verify = verify
        self.gate = AdmissionGate(owner)
        self.gate.open()

    def block(self):
        if self.gate:
            self.gate.block()

    async def verify(self):
        return await self.gate.verify()

    async def finish(self, *, quiesced):
        self.events.append("release" if quiesced else "owner_close")
        return quiesced


class Tunnel:
    ready = False

    def __init__(self, events):
        self.events = events

    async def start(self, *args):
        self.ready = True

    def is_running(self):
        return self.ready

    async def stop(self):
        self.events.append("tunnel_stop")
        self.ready = False
        return True


class Sync:
    can_release = True

    def __init__(self, path, events):
        self.path, self.events = path, events
        self.prepare_wait = None
        self.finish_wait = None
        self.failure = False
        self.phase = "preparing"

    async def prepare(self):
        self.events.append("prepare")
        if self.prepare_wait:
            await self.prepare_wait.wait()
        return self.path

    async def mark_running(self):
        self.events.append("dirty")
        self.can_release = False
        self.phase = "running"

    async def finish(self):
        self.events.append("publish")
        self.phase = "publishing"
        if self.finish_wait:
            await self.finish_wait.wait()
        self.can_release = not self.failure
        self.phase = "pending" if self.failure else "clean"
        return self.can_release

    def status(self):
        return dict(phase=self.phase, message="Synthetic archive status", done=0, total=1, conflict=False)

    def cancel(self):
        self.events.append("cancel")

    async def resolve_conflict(self, choice):
        self.events.append("resolve_" + choice)

    async def aclose(self):
        self.events.append("sync_close")


def make_host(tmp_path):
    events = []
    settings = Settings(db_path=tmp_path / "configured.db")
    logger, redactor = configure_logging(tmp_path / "logs", settings)
    manager = Manager(events)
    sync = Sync(tmp_path / "active.db", events)

    def factory(active):
        assert "dirty" in events
        assert active.db_path == sync.path
        events.append("service_start")
        service = CrawlerService(active, fetcher=NoNetwork())
        close = service.aclose

        async def closing():
            await close()
            events.append("service_close")

        service.aclose = closing
        return service

    host = DesktopHost(settings, tmp_path, write_control_key(tmp_path), logger, redactor,
                       ui_port=0, backend_port=0, managed=manager, tunnel=Tunnel(events),
                       archive_sync=sync, service_factory=factory, open_mode="none")
    return host, sync, events


async def wait_for(host, task, state):
    async with asyncio.timeout(10):
        while host.state["state"] != state:
            if task.done():
                await task
                pytest.fail("Host exited before requested state")
            await asyncio.sleep(.01)


async def close(host, task):
    host.shutdown()
    if host.state["state"] == "archive_pending":
        host.shutdown()
    await asyncio.wait_for(task, 5)


async def test_preparing_ui_native_controls_and_denied_operations_before_claim(tmp_path):
    host, sync, events = make_host(tmp_path)
    host.managed.acquire_wait = asyncio.Event()
    opened = []
    host.open_mode = "default"
    host.browser_opener = lambda url: opened.append(url) or True
    task = asyncio.create_task(host.run())
    try:
        async with asyncio.timeout(5):
            while "claim" not in events:
                await asyncio.sleep(.01)
        assert opened and host.owned_service is None
        fp = project_fingerprint(host.settings.db_path)
        status = await native_request(tmp_path, fp, "status", wait=.5)
        assert status["status"] == "preparing" and status["version"]
        assert (await native_request(tmp_path, fp, "open", wait=.5))["url"]
        with pytest.raises(ProxyError) as exc:
            await host.proxy.call("search_archive", {"query": "synthetic"})
        assert exc.value.status == 503
        assert (await native_request(tmp_path, fp, "stop", wait=.5))["status"] == "stopping"
        await wait_for(host, task, "archive_pending")
        host.shutdown()
        await asyncio.wait_for(task, 5)
        assert "cancel" in events and "service_start" not in events
    finally:
        if not task.done():
            await close(host, task)


async def test_active_database_dirty_order_and_ui_alive_until_publish_and_release(tmp_path, monkeypatch):
    host, sync, events = make_host(tmp_path)
    sync.finish_wait = asyncio.Event()
    sync.prepare_wait = asyncio.Event()
    host.startup_timeout = .1
    task = asyncio.create_task(host.run())
    try:
        async with asyncio.timeout(5):
            while "prepare" not in events:
                await asyncio.sleep(.01)
        # Preparation is independent of the backend's timeout.
        await asyncio.sleep(.15)
        host.startup_timeout = 5
        sync.prepare_wait.set()
        await wait_for(host, task, "ready")
        assert host.state["project_fp"] == project_fingerprint(host.settings.db_path)
        assert host.settings.db_path != host.active_settings.db_path == sync.path
        seen = []

        class Actions:
            def __init__(self, settings, logs):
                seen.append(settings.db_path)

            async def __call__(self, *args):
                return {"files": []}

        monkeypatch.setattr("local_crawler.desktop.host.LocalActions", Actions)
        await host._local_action("inbox_list", {})
        assert seen == [sync.path]
        host.shutdown()
        async with asyncio.timeout(5):
            while "publish" not in events:
                await asyncio.sleep(.01)
        assert "release" not in events
        assert events.index("tunnel_stop") < events.index("service_close") < events.index("publish")
        fp = project_fingerprint(host.settings.db_path)
        assert (await native_request(tmp_path, fp, "status", wait=.5))["status"] == "stopping"
        assert not host.tasks[0].done() and all(t.done() for t in host.tasks[1:])
        sync.finish_wait.set()
        await asyncio.wait_for(task, 5)
        assert events.index("publish") < events.index("release")
        assert "cancel" not in events
    finally:
        sync.prepare_wait.set()
        sync.finish_wait.set()
        if not task.done():
            await close(host, task)


async def test_failed_publish_preserves_claim_and_reports_pending_until_dismissed(tmp_path):
    host, sync, events = make_host(tmp_path)
    sync.failure = True
    task = asyncio.create_task(host.run())
    try:
        await wait_for(host, task, "ready")
        host.shutdown()
        await wait_for(host, task, "archive_pending")
        assert "release" not in events and host.status()["archive_error"]
        assert not host.tasks[0].done()
        host.shutdown()
        await asyncio.wait_for(task, 5)
        assert "release" not in events
    finally:
        if not task.done():
            await close(host, task)


async def test_os_shutdown_skips_large_sync_and_retains_dirty_claim(tmp_path):
    host, sync, events = make_host(tmp_path)
    task = asyncio.create_task(host.run())
    try:
        await wait_for(host, task, "ready")
        host.shutdown(system_shutdown=True)
        await asyncio.wait_for(task, 3)
        assert "publish" not in events and "release" not in events
        assert "service_close" in events
    finally:
        if not task.done():
            await close(host, task)


async def test_explicit_auth_rejection_closes_preparing_ui_and_reaches_launcher(tmp_path):
    from local_crawler.desktop.ownership import OwnershipAuthenticationRejected
    host, sync, events = make_host(tmp_path)

    async def rejected():
        raise OwnershipAuthenticationRejected("Synthetic credential rejection")

    host.managed.acquire = rejected
    with pytest.raises(OwnershipAuthenticationRejected):
        await asyncio.wait_for(host.run(), 5)
    assert all(task.done() for task in host.tasks)
    assert "publish" not in events and "release" not in events


async def test_archive_actions_keep_session_origin_and_strict_body_boundary(tmp_path):
    host, sync, events = make_host(tmp_path)
    from local_crawler.desktop.ui_app import create_ui_app
    app = create_ui_app(port=12345, state=host.state, control_key=host.key, sessions=host.sessions,
                        proxy=None, get_status=host.status, shutdown=host.shutdown,
                        local_action=host._local_action)
    code = host.sessions.issue()
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 123))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:12345") as client:
        headers = {"Origin": "http://127.0.0.1:12345"}
        session = (await client.post("/ui/api/session", json={"code": code}, headers=headers)).json()["session"]
        headers["X-LRC-Session"] = session
        assert (await client.post("/ui/api/archive_resolve", json={"choice": "remote"}, headers=headers)).status_code == 200
        assert "resolve_remote" in events
        assert (await client.post("/ui/api/archive_resolve", json={"choice": "other"}, headers=headers)).status_code == 422
        assert (await client.post("/ui/api/archive_cancel", json={"extra": 1}, headers=headers)).status_code == 422
        assert (await client.post("/ui/api/archive_cancel", json={}, headers={"X-LRC-Session": session})).status_code == 403
        assert (await client.post("/ui/api/archive_cancel", content=b"x" * 65537,
                                  headers=dict(headers, **{"Content-Type": "application/json"}))).status_code == 413
