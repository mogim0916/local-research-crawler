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
from local_crawler.desktop.verified_transport import ProxyError
from local_crawler.model_provider import ModelLedger
from local_crawler.page_tracking import _history_path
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


def make_host(tmp_path, configured="configured.db"):
    events = []
    settings = Settings(db_path=tmp_path / configured)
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
    async with asyncio.timeout(40):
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
    host.managed.acquire_wait = asyncio.Event()
    task = asyncio.create_task(host.run())
    try:
        async with asyncio.timeout(40):
            while "claim" not in events:
                await asyncio.sleep(.01)
            # The screen, which has the same limit, is open now.
            host.startup_timeout = .1
            host.managed.acquire_wait.set()
            while "prepare" not in events:
                await asyncio.sleep(.01)
        # Preparation is independent of the backend's timeout.
        await asyncio.sleep(.15)
        host.startup_timeout = 30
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


async def test_data_of_this_pc_is_found_again_after_another_pc_saved_a_newer_archive(tmp_path):
    """The archive then opens in a new folder. Watched pages, money spent today and research runs do not move."""
    found = []
    for version in ("first", "second"):
        host, sync, _ = make_host(tmp_path, "workspace/data/archive.db")
        sync.path = tmp_path / version / "archive.db"
        task = asyncio.create_task(host.run())
        try:
            await wait_for(host, task, "ready")
            service, ledger = host.owned_service, ModelLedger(host.owned_service.settings.model_usage_path)
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{host.state['backend_port']}",
                                         headers={"Authorization": "Bearer " + service.settings.bearer_token}) as client:
                async def monitors(operation, **params):
                    reply = await client.post("/api/monitors", json={"operation": operation, "params": params})
                    assert reply.status_code == 200, reply.text
                    return reply.json()

                if version == "first":
                    await monitors("create", config={"name": "공지", "schedule": {"text": "every 30 minutes"},
                                                     "targets": [{"type": "scrape", "urls": ["https://example.org/"]}]})
                    assert ledger.reserve(purpose="extract", model="m", host="h", usd=.75, daily_limit=1)
                listed = (await monitors("list"))["monitors"]
            assert ledger.reserve(purpose="extract", model="m", host="h", usd=.5, daily_limit=1) is None
            assert service.settings.db_path == sync.path and sync.path.is_file()
            found.append(([m["name"] for m in listed], _history_path(service.settings), service.settings.crawl_jobs_path))
        finally:
            await close(host, task)
    assert found[0] == found[1] and found[0][0] == ["공지"]
    assert not host.settings.db_path.exists()       # an empty archive here would look like data to publish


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


async def test_busy_host_shows_holder_without_starting_services_then_succeeds_after_release(tmp_path):
    import hashlib
    import json
    from pathlib import Path
    import sqlite3
    from local_crawler.desktop.managed import ManagedExecution
    from local_crawler.desktop.ownership import OwnershipAuthenticationRejected, SharedOwnership
    from local_crawler.desktop.profile import ClaimState

    root = Path(__file__).resolve().parents[1] / "services/pc-lock-coordinator"
    queries = json.loads((root / "queries.json").read_text(encoding="utf-8"))
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript((root / "schema.sql").read_text(encoding="utf-8"))
    key_id = "d" * 64
    head = {"key_id": key_id, "head_revision": 1, "head_object": "e" * 32, "head_kind": "seed",
            "head_owner_id": "a" * 32, "head_generation": 1, "updated_at": "2026-12-22T00:00:00.000Z"}
    db.execute(
        "INSERT INTO archive_library (slot,key_id,head_revision,head_object,head_kind,"
        "head_owner_id,head_generation,updated_at) VALUES ('crawler',?,?,?,?,?,?,?)",
        [head["key_id"], head["head_revision"], head["head_object"], head["head_kind"],
         head["head_owner_id"], head["head_generation"], head["updated_at"]])
    db.commit()
    creds = SimpleNamespace(coordinator_origin="https://coordinator.test",
                            coordinator_service_token="S" * 40, coordinator_api_key="K" * 40)
    http_calls = []
    force_status_auth_error = False

    def coordinator(request):
        http_calls.append((request.method, request.url.path))
        if request.url.path == "/api/lock/status":
            if force_status_auth_error:
                return httpx.Response(401, content=b"secret-status-auth")
            row = db.execute(queries["status"]).fetchone()
            return httpx.Response(200, json={
                "active": bool(row), "holder": dict(row) if row else None,
                "automatic_takeover": False})
        body = json.loads(request.content)
        ph = hashlib.sha256(body["proof"].encode()).hexdigest()
        if request.url.path == "/api/v2/lock/claim":
            row = db.execute(queries["claim_v2"], [body["owner_id"], ph, body["device_label"]]).fetchone()
            db.commit()
            if not row:
                return httpx.Response(409, json={"error": "in_use", "automatic_takeover": False})
            lib = db.execute(
                "SELECT key_id,head_revision,head_object,head_kind,head_owner_id,head_generation,updated_at "
                "FROM archive_library WHERE slot='crawler'").fetchone()
            return httpx.Response(200, json={
                "status": "owned", "generation": row["generation"],
                "automatic_takeover": False, "library": dict(lib) if lib else None})
        if request.url.path == "/api/lock/verify":
            row = db.execute(queries["verify"], [body["owner_id"], ph, body["generation"]]).fetchone()
            return (httpx.Response(200, json={"status": "owned", "generation": row["generation"],
                                              "automatic_takeover": False})
                    if row else httpx.Response(409, json={"error": "not_owned"}))
        row = db.execute(queries["release_v2"], [
            body["owner_id"], ph, body["generation"], body["key_id"], body["known_revision"]]).fetchone()
        db.commit()
        return (httpx.Response(200, json={"status": "released", "generation": row["generation"],
                                          "automatic_takeover": False})
                if row else httpx.Response(409, json={"error": "not_owned_or_conflict"}))

    class DurableStore:
        def __init__(self, owner_id, proof):
            self.state = ClaimState(owner_id, proof)
            self.events = []
            self.cleared = False

        def prepare_claim(self):
            self.events.append("prepare_claim")
            return self.state

        def save_claim(self, state):
            self.events.append("save_" + state.phase)
            self.state = state

        def clear_claim_after_release(self, **flags):
            assert flags == {"quiesced": True, "released": True}
            self.events.append("clear_claim")
            self.cleared = True

    class RecordingTunnel(Tunnel):
        async def start(self, *args):
            self.events.append("tunnel_start")
            await super().start(*args)

    def make_peer_host(name, owner_id, proof, events):
        folder = tmp_path / name
        folder.mkdir()
        settings = Settings(db_path=folder / "configured.db")
        logger, redactor = configure_logging(folder / "logs", settings)
        store = DurableStore(owner_id, proof)
        manager = ManagedExecution(
            store, creds, "크롤러 PC", archive_mode=True,
            ownership_factory=lambda *a, **kw: SharedOwnership(*a, client=client, **kw))
        sync = Sync(folder / "active.db", events)
        tunnel = RecordingTunnel(events)

        def factory(active):
            assert manager.confirmed and manager.library == head
            events.append("service_start")
            return CrawlerService(active, fetcher=NoNetwork())

        host = DesktopHost(settings, folder, write_control_key(folder), logger, redactor,
                           ui_port=0, backend_port=0, managed=manager, tunnel=tunnel,
                           archive_sync=sync, service_factory=factory, open_mode="none")
        return host, store, folder

    async def dismiss_host(host, task):
        host.shutdown()
        async with asyncio.timeout(5):
            while not task.done():
                if host.state["state"] == "archive_pending":
                    host.shutdown()
                await asyncio.sleep(.01)

    client = httpx.AsyncClient(transport=httpx.MockTransport(coordinator), trust_env=False)
    try:
        async with client:
            pc_a = SharedOwnership(creds.coordinator_origin, creds.coordinator_service_token,
                                   creds.coordinator_api_key, "a" * 32, "A" * 43,
                                   "크롤러 PC-aaaa", client=client, archive_mode=True)
            assert (await pc_a.claim())["generation"] == 1

            b_events = []
            host_b, store_b, folder_b = make_peer_host("pc_b_busy", "b" * 32, "B" * 43, b_events)
            task_b = asyncio.create_task(host_b.run())
            try:
                await wait_for(host_b, task_b, "archive_error")
                status = host_b.status()
                assert status["device_label"] == "크롤러 PC-bbbb"
                assert "크롤러 PC-aaaa가 보관함 사용 권한을 갖고 있습니다." in status["archive_error"]
                assert host_b.owned_service is None and not host_b.managed.confirmed
                assert not any(ev in b_events for ev in (
                    "prepare", "dirty", "service_start", "tunnel_start", "publish"))
                assert store_b.events == ["prepare_claim"] and not store_b.cleared
                assert http_calls == [
                    ("POST", "/api/v2/lock/claim"),
                    ("POST", "/api/v2/lock/claim"),
                    ("GET", "/api/lock/status"),
                ]
                await dismiss_host(host_b, task_b)
                assert store_b.events == ["prepare_claim"] and not store_b.cleared
                assert not any(ev in b_events for ev in (
                    "prepare", "dirty", "service_start", "tunnel_start", "publish"))
                assert not any(path.endswith("/release") for _, path in http_calls)
                log_files = [p for p in (folder_b / "logs").rglob("*") if p.is_file()]
                assert log_files
                logs_text = "\n".join(p.read_text(encoding="utf-8") for p in log_files)
                assert "archive_host_failed type=OwnershipBusy" in logs_text
                assert "크롤러 PC-aaaa" not in logs_text
                assert creds.coordinator_api_key not in logs_text
                assert creds.coordinator_service_token not in logs_text
            finally:
                if not task_b.done():
                    await dismiss_host(host_b, task_b)

            force_status_auth_error = True
            auth_events = []
            host_auth, store_auth, _ = make_peer_host("pc_b_auth", "b" * 32, "B" * 43, auth_events)
            with pytest.raises(OwnershipAuthenticationRejected):
                await asyncio.wait_for(host_auth.run(), 5)
            assert not store_auth.cleared and host_auth.owned_service is None
            assert not any(ev in auth_events for ev in (
                "prepare", "dirty", "service_start", "tunnel_start", "publish"))
            force_status_auth_error = False

            pc_a.set_archive_release(key_id, 1)
            assert await pc_a.release_after_stop(quiesced=True)

            b_next_events = []
            host_b2, store_b2, _ = make_peer_host("pc_b_ready", "b" * 32, "B" * 43, b_next_events)
            task_b2 = asyncio.create_task(host_b2.run())
            try:
                await wait_for(host_b2, task_b2, "ready")
                assert host_b2.managed.confirmed and host_b2.managed.library == head
                assert host_b2.status()["tunnel_ready"] is True
                assert store_b2.state.generation == 2
                assert b_next_events.index("prepare") < b_next_events.index("dirty") < b_next_events.index("service_start")
                assert "tunnel_start" in b_next_events
                await dismiss_host(host_b2, task_b2)
                assert store_b2.cleared or "publish" in b_next_events
            finally:
                if not task_b2.done():
                    await dismiss_host(host_b2, task_b2)
    finally:
        db.close()
