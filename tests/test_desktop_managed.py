"""Synthetic ownership lifecycle; no credentials or external network."""
import asyncio
from types import SimpleNamespace

import httpx
import pytest

from local_crawler.config import Settings
from local_crawler.desktop.managed import AdmissionGate, ManagedExecution
from local_crawler.desktop.ownership import OwnershipLost, OwnershipUnavailable
from local_crawler.desktop.profile import ClaimState
from local_crawler.server import create_http_app
from local_crawler.service import CrawlerService


class Store:
    def __init__(self, events):
        self.events = events
        self.state = ClaimState("a" * 32, "A" * 43)

    def prepare_claim(self):
        self.events.append("persist_claim")
        return self.state

    def save_claim(self, state):
        self.events.append("persist_" + state.phase)
        self.state = state

    def clear_claim_after_release(self, **flags):
        assert flags == {"quiesced": True, "released": True}
        self.events.append("clear_claim")


class Owner:
    def __init__(self, events):
        self.events, self.owned, self.failure = events, False, None

    async def claim(self):
        self.events.append("claim")
        self.owned = True
        return {"generation": 3}

    async def verify(self):
        self.events.append("verify")
        if self.failure:
            if isinstance(self.failure, OwnershipLost):
                self.owned = False
            raise self.failure
        return True

    async def release_after_stop(self, *, quiesced):
        assert quiesced is True
        self.events.append("release")
        self.owned = False

    async def aclose(self):
        self.events.append("close")


async def test_claim_persisted_before_remote_and_release_after_draining():
    events = []
    owner = Owner(events)
    manager = ManagedExecution(Store(events), SimpleNamespace(
        coordinator_origin="https://private.test", coordinator_service_token="synthetic",
        coordinator_api_key="synthetic"), "PC A", ownership_factory=lambda *a: owner)
    await manager.acquire()
    assert events == ["persist_claim", "claim", "persist_owned"]
    entered, exit_work = asyncio.Event(), asyncio.Event()

    async def work():
        async with manager.gate.admitted():
            entered.set()
            await exit_work.wait()
            events.append("work_finished")

    active = asyncio.create_task(work())
    await entered.wait()
    finish = asyncio.create_task(manager.finish(quiesced=True))
    await asyncio.sleep(.02)
    assert "release" not in events
    with pytest.raises(OwnershipLost):
        async with manager.gate.admitted():
            pytest.fail("Blocked gate admitted new work")
    exit_work.set()
    await active
    assert await finish is True
    assert events.index("work_finished") < events.index("persist_releasing") < events.index("release")
    assert events[-2:] == ["clear_claim", "close"]


async def test_uncertain_response_preserves_gate_and_rechecks_every_new_work():
    owner = Owner([])
    owner.owned = True
    gate = AdmissionGate(owner)
    gate.open()
    owner.failure = OwnershipUnavailable("synthetic outage")
    with pytest.raises(OwnershipUnavailable):
        async with gate.admitted():
            pytest.fail("Unverified work")
    assert gate.active == 0 and gate.accepting
    owner.failure = None
    async with gate.admitted():
        assert gate.active == 1


async def test_late_verify_after_stop_cannot_admit():
    owner = Owner([])
    owner.owned = True
    gate = AdmissionGate(owner)
    gate.open()
    started, finish = asyncio.Event(), asyncio.Event()

    async def verify():
        started.set()
        await finish.wait()

    owner.verify = verify

    async def work():
        async with gate.admitted():
            pytest.fail("Stop raced with verification")

    task = asyncio.create_task(work())
    await started.wait()
    gate.block()
    finish.set()
    with pytest.raises(OwnershipLost):
        await task
    assert gate.active == 0


async def test_unstopped_server_keeps_ownership_and_recovery_record():
    events = []
    owner = Owner(events)
    manager = ManagedExecution(Store(events), SimpleNamespace(
        coordinator_origin="https://private.test", coordinator_service_token="synthetic",
        coordinator_api_key="synthetic"), "PC A", ownership_factory=lambda *a: owner)
    await manager.acquire()
    assert await manager.finish(quiesced=False) is False
    assert "release" not in events and "clear_claim" not in events


class NoNetwork:
    async def fetch(self, *a, **kw):
        raise AssertionError("No network in managed test")

    async def aclose(self):
        pass


async def test_http_gate_is_inside_auth_and_failed_owner_cannot_use_rest(tmp_path):
    owner = Owner([])
    owner.owned = True
    gate = AdmissionGate(owner)
    gate.open()
    settings = Settings(db_path=tmp_path / "synthetic.db", bearer_token="synthetic-token-" * 4)
    service = CrawlerService(settings, fetcher=NoNetwork())
    app = create_http_app(settings, service, admission=gate)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.get("/health")).status_code == 401
            assert not owner.events
            headers = {"Authorization": "Bearer " + settings.bearer_token}
            assert (await client.get("/health", headers=headers)).status_code == 200
            owner.failure = OwnershipUnavailable("synthetic outage")
            assert (await client.get("/health", headers=headers)).status_code == 503
            assert gate.active == 0 and gate.accepting
            owner.failure = None
            assert (await client.get("/health", headers=headers)).status_code == 200
    finally:
        await service.aclose()


class Tunnel:
    def __init__(self, events, *, stops=True):
        self.events, self.ready, self.stops = events, False, stops

    async def start(self, bearer, port):
        assert len(bearer) >= 32 and port > 0
        self.events.append("tunnel_started")
        self.ready = True

    def is_running(self):
        return self.ready

    async def stop(self):
        self.events.append("tunnel_stopped" if self.stops else "tunnel_stop_uncertain")
        self.ready = False
        return self.stops


@pytest.mark.parametrize("stops", [True, False])
async def test_owned_host_claim_before_server_and_release_after_owned_tunnel_stop(tmp_path, stops):
    from local_crawler.desktop.host import DesktopHost
    from local_crawler.desktop.instance import write_control_key
    from local_crawler.desktop.logs import configure_logging
    events = []
    owner = Owner(events)
    manager = ManagedExecution(Store(events), SimpleNamespace(
        coordinator_origin="https://private.test", coordinator_service_token="synthetic",
        coordinator_api_key="synthetic"), "PC A", ownership_factory=lambda *a: owner)
    settings = Settings(db_path=tmp_path / "synthetic.db")
    logger, redactor = configure_logging(tmp_path / "logs", settings)

    def service_factory(settings):
        assert manager.gate.accepting and owner.owned
        events.append("server_created")
        return CrawlerService(settings, fetcher=NoNetwork())

    host = DesktopHost(settings, tmp_path, write_control_key(tmp_path), logger, redactor,
                       backend_port=0, ui_port=0, open_mode="none", managed=manager,
                       tunnel=Tunnel(events, stops=stops), service_factory=service_factory)
    task = asyncio.create_task(host.run())
    try:
        async with asyncio.timeout(15):
            while host.state["state"] != "ready":
                if task.done():
                    await task
                    pytest.fail("Host exited before ready")
                await asyncio.sleep(.02)
        assert host.status()["shared_execution"] is True
        assert host.status()["remote_connections_stop_with_app"] is True
        assert host.status()["tunnel_ready"] is True
        assert events.index("claim") < events.index("server_created") < events.index("tunnel_started")
        host.shutdown()
        await asyncio.wait_for(task, 15)
        if stops:
            assert events.index("tunnel_stopped") < events.index("release")
            assert events[-2:] == ["clear_claim", "close"]
        else:
            assert "release" not in events and "clear_claim" not in events
    finally:
        host.shutdown()
        if not task.done():
            await asyncio.wait_for(task, 15)


async def test_managed_host_never_reuses_or_probes_an_external_listener(tmp_path):
    from local_crawler.desktop.host import DesktopHost
    from local_crawler.desktop.instance import write_control_key
    from local_crawler.desktop.logs import configure_logging
    captured = []

    async def external(reader, writer):
        captured.append(await reader.read(4096))
        writer.close()
        await writer.wait_closed()

    other = await asyncio.start_server(external, "127.0.0.1", 0)
    events = []
    owner = Owner(events)
    manager = ManagedExecution(Store(events), SimpleNamespace(
        coordinator_origin="https://private.test", coordinator_service_token="synthetic",
        coordinator_api_key="synthetic"), "PC A", ownership_factory=lambda *a: owner)
    settings = Settings(db_path=tmp_path / "synthetic.db")
    logger, redactor = configure_logging(tmp_path / "logs", settings)
    host = DesktopHost(settings, tmp_path, write_control_key(tmp_path), logger, redactor,
                       backend_port=other.sockets[0].getsockname()[1], ui_port=0, open_mode="none",
                       managed=manager, tunnel=Tunnel(events))
    try:
        with pytest.raises(ValueError, match="기존 서버"):
            await host.run()
        assert captured == [] and other.is_serving()
        assert host.owned_service is None and not host.servers
        assert "tunnel_started" not in events and "release" in events
    finally:
        other.close()
        await other.wait_closed()


async def test_native_stop_can_cancel_a_tunnel_still_starting(tmp_path):
    from local_crawler.desktop.host import DesktopHost
    from local_crawler.desktop.identity import project_fingerprint
    from local_crawler.desktop.instance import native_request, write_control_key
    from local_crawler.desktop.logs import configure_logging
    events = []
    entered, release, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()

    class SlowTunnel(Tunnel):
        async def start(self, bearer, port):
            entered.set()
            try:
                await release.wait()
                self.ready = True
            except asyncio.CancelledError:
                cancelled.set()
                raise

    owner = Owner(events)
    manager = ManagedExecution(Store(events), SimpleNamespace(
        coordinator_origin="https://private.test", coordinator_service_token="synthetic",
        coordinator_api_key="synthetic"), "PC A", ownership_factory=lambda *a: owner)
    settings = Settings(db_path=tmp_path / "synthetic.db")
    logger, redactor = configure_logging(tmp_path / "logs", settings)
    host = DesktopHost(settings, tmp_path, write_control_key(tmp_path), logger, redactor,
                       backend_port=0, ui_port=0, open_mode="none", managed=manager,
                       bootstrap_out=tmp_path / "should-not-open.json", tunnel=SlowTunnel(events),
                       service_factory=lambda s: CrawlerService(s, fetcher=NoNetwork()))
    task = asyncio.create_task(host.run())
    try:
        await asyncio.wait_for(entered.wait(), 10)
        fp = project_fingerprint(settings.db_path)
        assert (await native_request(tmp_path, fp, "status", wait=.5))["status"] == "starting"
        assert (await native_request(tmp_path, fp, "stop", wait=.5))["status"] == "stopping"
        await asyncio.wait_for(task, 3)
        assert cancelled.is_set() and not (tmp_path / "should-not-open.json").exists()
        assert events.index("tunnel_stopped") < events.index("release")
    finally:
        release.set()
        host.shutdown()
        await asyncio.gather(task, return_exceptions=True)
