"""Windows first-run handoff using real DPAPI/loopback and synthetic services."""
import asyncio
import json
import os
import sys
from types import SimpleNamespace

import httpx
import pytest

from local_crawler.config import Settings
from local_crawler.desktop import __main__ as launcher, connection, managed, tunnel
from local_crawler.desktop.identity import project_fingerprint
from local_crawler.desktop.instance import native_request
from local_crawler.desktop.instance_lock import InstanceLock
from local_crawler.desktop.logs import configure_logging
from local_crawler.desktop.ownership import SharedOwnership
from local_crawler.desktop.profile import ConnectionSettings, PrivateProfileStore, export_activation


@pytest.fixture(autouse=True)
def archive_lifecycle_double(monkeypatch):
    """Keep these tests about setup/native/repair, not archive transfer semantics.

    The real v2 ownership client, DPAPI, UI and backend remain in use. Separate
    archive tests exercise actual publication and restoration. This double only
    models an uninitialized library, with an explicit no-library release fence.
    """
    class ArchiveLifecycle:
        def __init__(self, settings, folder, store, manager, connection, *, seed=False):
            assert not seed
            self.settings, self.manager = settings, manager
            self.can_release = False

        def status(self):
            return {"state": "synthetic_uninitialized"}

        async def prepare(self):
            assert self.manager.confirmed and self.manager.library is None
            return self.settings.db_path

        async def mark_running(self):
            assert self.manager.confirmed

        def cancel(self):
            pass

        async def finish(self):
            if self.manager.confirmed:
                self.manager.set_archive_release(None, 0)
                self.can_release = True

    monkeypatch.setitem(sys.modules, "local_crawler.desktop.archive_sync",
                        SimpleNamespace(ArchiveSync=ArchiveLifecycle))


@pytest.mark.skipif(os.name != "nt", reason="First-run integration uses real current-user Windows DPAPI")
async def test_import_start_duplicate_icon_stop_and_release_without_operational_paths(tmp_path, monkeypatch):
    workspace = tmp_path / "다른 PC 연구실"
    workspace.mkdir()
    private, runtime = tmp_path / "private", tmp_path / "managed-runtime"
    bootstrap = tmp_path / "bootstrap.json"
    monkeypatch.setattr(connection, "managed_paths", lambda: (private, runtime))
    credentials = ConnectionSettings("https://coordinator.example.invalid", "s" * 40, "a" * 40,
                                     "tunnel_" + "b" * 32, "t" * 40)
    events, slot = [], {"owned": False}

    def coordinator(request):
        action = request.url.path.rsplit("/", 1)[1]
        assert request.url.path == ("/api/lock/verify" if action == "verify"
                                    else "/api/v2/lock/" + action)
        assert request.headers["OAI-Sites-Authorization"] == "Bearer " + credentials.coordinator_service_token
        assert request.headers["Authorization"] == "Bearer " + credentials.coordinator_api_key
        data = json.loads(request.content)
        events.append(action)
        if action == "claim":
            slot.update(owned=True, owner=data["owner_id"], proof=data["proof"])
        else:
            assert slot["owned"] and data["owner_id"] == slot["owner"] and data["proof"] == slot["proof"]
            assert data["generation"] == 7
        if action == "release":
            slot["owned"] = False
        if action == "release":
            assert data["key_id"] is None and data["known_revision"] == 0
        response = {"status": "released" if action == "release" else "owned",
                    "generation": 7, "automatic_takeover": False}
        if action == "claim":
            response["library"] = None
        return httpx.Response(200, json=response)

    client = httpx.AsyncClient(transport=httpx.MockTransport(coordinator), trust_env=False)
    original_manager = managed.ManagedExecution

    def make_manager(store, settings, label, *, archive_mode=False):
        assert store.load_claim() is None
        assert archive_mode
        return original_manager(store, settings, label, archive_mode=archive_mode,
                                ownership_factory=lambda *a, **kw: SharedOwnership(*a, client=client, **kw))

    monkeypatch.setattr(managed, "ManagedExecution", make_manager)

    class FakeTunnel:
        def __init__(self, settings, folder):
            assert settings == credentials and folder == runtime
            self.ready = False

        async def start(self, bearer, port):
            assert slot["owned"] and port > 0 and len(bearer) >= 32
            assert bearer not in {credentials.tunnel_api_key, credentials.coordinator_api_key}
            events.append("tunnel_started")
            self.ready = True

        def is_running(self):
            return self.ready

        async def stop(self):
            self.ready = False
            events.append("tunnel_stopped")
            return True

    monkeypatch.setattr(tunnel, "ManagedTunnel", FakeTunnel)
    settings = Settings(db_path=workspace / "data/synthetic.db", document_root=workspace / "inbox")
    args = launcher.parser().parse_args(["launch", "--managed", "--project-dir", str(workspace),
                                         "--backend-port", "0", "--ui-port", "0", "--open", "none",
                                         "--bootstrap-out", str(bootstrap)])
    logger, redactor = configure_logging(runtime / "logs", settings)
    task = asyncio.create_task(launcher._launch(args, settings, runtime, InstanceLock(runtime),
                                               logger, redactor, gui=False))
    fp = project_fingerprint(settings.db_path)

    async def wait_bootstrap(*, backend):
        async with asyncio.timeout(20):
            while True:
                if task.done():
                    await task
                    pytest.fail("Launcher exited before expected state")
                if bootstrap.exists():
                    data = json.loads(bootstrap.read_text(encoding="utf-8"))
                    if bool(data["backend_port"]) == backend:
                        return data
                await asyncio.sleep(.02)

    try:
        first = await wait_bootstrap(backend=False)
        assert events == [] and not settings.db_path.exists()
        assert not (private / "device.dpapi").exists()
        other_lock = InstanceLock(runtime)
        assert other_lock.acquire() is False
        from urllib.parse import parse_qs, urlsplit
        url = urlsplit(first["url"])
        origin = "http://" + url.netloc
        activation = export_activation(credentials, "synthetic-activation-password").decode()
        async with httpx.AsyncClient(base_url=origin, trust_env=False) as browser:
            headers = {"Origin": origin}
            response = await browser.post("/ui/api/session", headers=headers,
                                          json={"code": parse_qs(url.query)["b"][0]})
            headers["X-LRC-Session"] = response.json()["session"]
            response = await browser.post("/ui/api/connection_import", headers=headers,
                                          json={"activation": activation, "password": "synthetic-activation-password"})
            assert response.status_code == 200 and response.json() == {"configured": True}
        second = await wait_bootstrap(backend=True)
        assert second["ui_port"] > 0 and second["backend_port"] > 0
        assert events.index("claim") < events.index("tunnel_started")
        status = await native_request(runtime, fp, "status", wait=3)
        assert status["shared_execution"] and status["tunnel_ready"]
        saved = PrivateProfileStore(private)
        assert saved.load_settings() == credentials and saved.load_claim().phase == "owned"
        duplicate = await launcher._launch(args, settings, runtime, InstanceLock(runtime), logger, redactor, gui=False)
        assert duplicate == 0 and not task.done() and events.count("claim") == 1
        await native_request(runtime, fp, "stop", wait=3)
        assert await asyncio.wait_for(task, 15) == 0
        assert events.index("tunnel_stopped") < events.index("release")
        assert not slot["owned"] and saved.load_claim() is None
        assert saved.load_settings() == credentials
        assert (private / "device.dpapi").is_file()
        logs = "\n".join(p.read_text(encoding="utf-8") for p in (runtime / "logs").glob("*.log"))
        for secret in (credentials.coordinator_service_token, credentials.coordinator_api_key,
                       credentials.tunnel_api_key, "synthetic-activation-password"):
            assert secret not in logs
    finally:
        if not task.done():
            try:
                await native_request(runtime, fp, "stop", wait=3)
            except ValueError:
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await client.aclose()


@pytest.mark.skipif(os.name != "nt", reason="Credential repair integration uses actual current-user DPAPI")
async def test_failed_start_offers_gui_repair_then_reconfirms_same_device(tmp_path, monkeypatch):
    from dataclasses import replace
    from local_crawler.desktop import host as host_module, setup_host, winapi

    private, runtime = tmp_path / "private", tmp_path / "runtime"
    monkeypatch.setattr(connection, "managed_paths", lambda: (private, runtime))
    original = ConnectionSettings("https://synthetic.invalid", "s" * 40, "a" * 40,
                                  "tunnel_" + "b" * 32, "t" * 40)
    corrected = replace(original, coordinator_service_token="r" * 40)
    lock = InstanceLock(runtime)
    assert lock.acquire()
    try:
        PrivateProfileStore(private).save_settings(original)
    finally:
        lock.release()
    events, proofs = [], []

    def coordinator(request):
        action = request.url.path.rsplit("/", 1)[1]
        body = json.loads(request.content)
        events.append(action)
        if request.headers["OAI-Sites-Authorization"] != "Bearer " + corrected.coordinator_service_token:
            return httpx.Response(401, json={"error": "unauthorized"})
        proofs.append(body["proof"])
        response = {"status": "released" if action == "release" else "owned",
                    "generation": 8, "automatic_takeover": False}
        if action == "claim":
            response["library"] = None
        return httpx.Response(200, json=response)

    async with httpx.AsyncClient(transport=httpx.MockTransport(coordinator)) as client:
        original_manager = managed.ManagedExecution
        monkeypatch.setattr(managed, "ManagedExecution", lambda store, settings, label, **kwargs:
            original_manager(store, settings, label, **kwargs,
                             ownership_factory=lambda *a, **kw: SharedOwnership(*a, client=client, **kw)))

        class NoServersHost:
            def __init__(self, *_args, **kwargs):
                self.managed = kwargs["managed"]
                self.owned_service, self.sockets = None, []

            async def run(self):
                try:
                    await self.managed.acquire()
                    self.managed.set_archive_release(None, 0)
                finally:
                    await self.managed.finish(quiesced=True)

        class RepairScreen:
            def __init__(self, _settings, _folder, _key, _logger, _redactor, store, **kwargs):
                assert kwargs["repair"] is True
                other = InstanceLock(runtime)
                assert not other.acquire()
                self.store = store

            async def run(self):
                before = self.store.load_claim()
                assert before.generation is None
                proxy = setup_host.SetupProxy(self.store, repair=True)
                activation = export_activation(corrected, "synthetic-repair-password").decode()
                await proxy.call("connection_import", {"activation": activation,
                                                        "password": "synthetic-repair-password"})
                assert self.store.load_claim() == before
                events.append("repaired")
                return True

        confirmations = []
        monkeypatch.setattr(winapi, "message", lambda *a, **kw: confirmations.append(kw) or True)
        monkeypatch.setattr(host_module, "DesktopHost", NoServersHost)
        monkeypatch.setattr(setup_host, "SetupHost", RepairScreen)
        settings = Settings(db_path=tmp_path / "never-opened.db")
        args = launcher.parser().parse_args(["launch", "--managed", "--open", "none"])
        logger, redactor = configure_logging(runtime / "logs", settings)
        assert await launcher._launch(args, settings, runtime, InstanceLock(runtime), logger, redactor, gui=True) == 0
    assert events == ["claim", "repaired", "claim", "release"]
    assert len(confirmations) == 1 and confirmations[0]["confirm"] is True
    assert len(set(proofs)) == 1
    assert PrivateProfileStore(private).load_settings() == corrected
    assert PrivateProfileStore(private).load_claim() is None
    assert not settings.db_path.exists()
