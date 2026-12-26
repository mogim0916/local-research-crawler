"""Transient coordinator failures refuse only the current admission; no remote IO."""
import asyncio
from types import SimpleNamespace

import httpx
import pytest

from local_crawler.desktop.managed import AdmissionGate
from local_crawler.desktop.ownership import OwnershipLost, OwnershipUnavailable, SharedOwnership


def owner_for(handler):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)
    return SharedOwnership("https://synthetic.invalid", "s" * 40, "k" * 40,
                           "a" * 32, "A" * 43, "Synthetic", client=client), client


def owned():
    return httpx.Response(200, json={"status": "owned", "generation": 1,
                                     "automatic_takeover": False})


@pytest.mark.parametrize("failure", ["network", "timeout", "5xx", "redirect", "html"])
async def test_transient_verification_refuses_one_request_then_recovers(failure):
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        if calls != 2:
            return owned()
        if failure == "network":
            raise httpx.ConnectError("synthetic secret must not escape", request=request)
        if failure == "timeout":
            raise httpx.ReadTimeout("synthetic", request=request)
        if failure == "5xx":
            return httpx.Response(503)
        if failure == "redirect":
            return httpx.Response(302, headers={"location": "https://untrusted.invalid"})
        return httpx.Response(200, text="<html>Sign in</html>")

    owner, client = owner_for(handler)
    async with client:
        await owner.claim()
        gate = AdmissionGate(owner)
        gate.open()
        with pytest.raises(OwnershipUnavailable):
            async with gate.admitted():
                pytest.fail("Unverified operation entered")
        assert gate.active == 0 and gate.accepting and owner.owned
        async with gate.admitted():
            assert gate.active == 1
        assert calls == 3


async def test_request_cancellation_preserves_owner_and_gate_without_admitting():
    entered, proceed = asyncio.Event(), asyncio.Event()

    async def handler(request):
        if request.url.path.endswith("/verify"):
            entered.set()
            await proceed.wait()
        return owned()

    owner, client = owner_for(handler)
    async with client:
        await owner.claim()
        gate = AdmissionGate(owner)
        gate.open()

        async def work():
            async with gate.admitted():
                pytest.fail("Cancelled verification admitted work")

        task = asyncio.create_task(work())
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert owner.owned and gate.accepting and gate.active == 0
        proceed.set()
        async with gate.admitted():
            pass


@pytest.mark.parametrize("status", [401, 403, 409])
async def test_confirmed_loss_is_permanent(status):
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return owned() if calls == 1 else httpx.Response(status, json={"error": "not_owned"})

    owner, client = owner_for(handler)
    async with client:
        await owner.claim()
        gate = AdmissionGate(owner)
        gate.open()
        with pytest.raises(OwnershipLost):
            async with gate.admitted():
                pytest.fail("Lost ownership entered")
        assert not owner.owned and not gate.accepting
        with pytest.raises(OwnershipLost):
            async with gate.admitted():
                pytest.fail("Permanently blocked gate reopened")
        assert calls == 2


async def test_stopped_gate_cannot_reopen_on_late_success_or_explicit_open():
    verifying, finish = asyncio.Event(), asyncio.Event()

    async def handler(request):
        if request.url.path.endswith("/verify"):
            verifying.set()
            await finish.wait()
        return owned()

    owner, client = owner_for(handler)
    async with client:
        await owner.claim()
        gate = AdmissionGate(owner)
        gate.open()
        task = asyncio.create_task(gate.verify())
        await verifying.wait()
        gate.block()
        finish.set()
        with pytest.raises(OwnershipLost):
            await task
        with pytest.raises(OwnershipLost):
            gate.open()
        assert gate.verification_state == "blocked" and gate.active == 0


async def test_http_operation_proxy_returns_503_then_200_without_running_rejected_work():
    from fastapi.responses import JSONResponse
    from local_crawler.desktop.managed import OwnershipMiddleware
    from local_crawler.desktop.proxy import OperationProxy

    calls, operations = 0, []

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(503) if calls == 2 else owned()

    async def app(scope, receive, send):
        operations.append(scope["path"])
        await JSONResponse({"synthetic": True})(scope, receive, send)

    owner, client = owner_for(handler)
    async with client:
        await owner.claim()
        gate = AdmissionGate(owner)
        gate.open()
        proxy = OperationProxy(12345, "synthetic", SimpleNamespace(contains_secret=lambda _: False),
                               transport=httpx.ASGITransport(app=OwnershipMiddleware(app, gate)))
        try:
            result, status = await proxy.call("list_sources", {})
            assert status == 503 and "error" in result and operations == []
            result, status = await proxy.call("list_sources", {})
            assert status == 200 and result == {"synthetic": True}
            assert operations == ["/api/sources"]
        finally:
            await proxy.aclose()


async def test_host_local_parse_unavailable_is_503_and_does_not_call_parser(tmp_path, monkeypatch):
    from local_crawler.desktop import host as module
    from local_crawler.desktop.verified_transport import ProxyError

    async def reject():
        raise OwnershipUnavailable("synthetic secret")

    gate = AdmissionGate(SimpleNamespace(owned=True, verify=reject))
    gate.open()
    host = module.DesktopHost.__new__(module.DesktopHost)
    host.settings, host.folder = None, tmp_path
    host.active_settings, host.archive_sync = None, None
    host.managed, host.connection_action = SimpleNamespace(gate=gate), None
    # Construction is harmless; admission must prevent actual invocation.
    invoked = []

    async def action(*args):
        invoked.append(args)

    monkeypatch.setattr(module, "LocalActions", lambda *args: action)
    with pytest.raises(ProxyError) as error:
        await host._local_action("inbox_parse", {})
    assert error.value.status == 503 and "secret" not in str(error.value)
    assert not invoked and gate.accepting


@pytest.mark.parametrize("response", [httpx.Response(302), httpx.Response(200, text="<html>login</html>")])
async def test_ambiguous_claim_has_diagnostic_and_never_grants_permission(response):
    from local_crawler.desktop.ownership import OwnershipResponseUnclear

    owner, client = owner_for(lambda request: response)
    async with client:
        with pytest.raises(OwnershipResponseUnclear, match="repair-connection"):
            await owner.claim()
        assert not owner.owned


async def test_host_periodic_verify_retains_transient_but_propagates_confirmed_loss(tmp_path):
    from local_crawler.config import Settings
    from local_crawler.desktop.host import DesktopHost
    from local_crawler.desktop.logs import configure_logging

    owner, client = owner_for(lambda request: owned())
    async with client:
        await owner.claim()
        gate = AdmissionGate(owner)
        gate.open()
        settings = Settings(db_path=tmp_path / "synthetic.db")
        logger, redactor = configure_logging(tmp_path / "logs", settings)
        host = DesktopHost(settings, tmp_path, b"k" * 32, logger, redactor,
                           managed=SimpleNamespace(gate=gate, verify=gate.verify, label="Synthetic PC"),
                           tunnel=SimpleNamespace(ready=True))
        host.version = "synthetic"

        async def transient():
            raise OwnershipUnavailable("synthetic secret")

        owner.verify = transient
        assert await host._verify_shared() is False
        assert gate.accepting and host.status()["shared_execution_verification"] == "unavailable"
        assert any("일시적으로" in banner for banner in host.status()["banners"])

        async def lost():
            raise OwnershipLost("synthetic secret")

        owner.verify = lost
        with pytest.raises(OwnershipLost):
            await host._verify_shared()
        assert not gate.accepting


@pytest.mark.parametrize("failure", ["network", "5xx", "redirect", "html"])
async def test_gui_transient_or_unclear_claim_does_not_offer_credential_import(tmp_path, monkeypatch, failure):
    import sys
    from local_crawler.config import Settings
    from local_crawler.desktop import __main__ as launcher, connection, host, profile, tunnel, winapi
    from local_crawler.desktop.instance_lock import InstanceLock
    from local_crawler.desktop.logs import configure_logging
    from local_crawler.desktop.profile import ClaimState, ConnectionSettings

    credentials = ConnectionSettings("https://synthetic.invalid", "s" * 40, "a" * 40,
                                     "tunnel_" + "b" * 32, "t" * 40)
    claim = ClaimState("a" * 32, "A" * 43)
    store = SimpleNamespace(load_settings=lambda: credentials, prepare_claim=lambda: claim,
                            load_archive_credentials=lambda: None)
    # Claim fails before the archive lifecycle can run; keep this test focused on
    # transient authentication classification and the absence of a repair offer.
    monkeypatch.setitem(sys.modules, "local_crawler.desktop.archive_sync",
                        SimpleNamespace(ArchiveSync=lambda *a, **kw: object()))
    monkeypatch.setattr(connection, "managed_paths", lambda: (tmp_path / "private", tmp_path))
    monkeypatch.setattr(profile, "PrivateProfileStore", lambda path: store)
    monkeypatch.setattr(tunnel, "ManagedTunnel", lambda *args: None)
    monkeypatch.setattr(winapi, "message", lambda *a, **kw: pytest.fail("Unexpected repair offer"))

    def handler(request):
        if failure == "network":
            raise httpx.ConnectError("synthetic secret", request=request)
        if failure == "5xx":
            return httpx.Response(503)
        if failure == "redirect":
            return httpx.Response(302, headers={"location": "https://outside.invalid"})
        return httpx.Response(200, text="<html>login</html>")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        class ClaimOnlyHost:
            def __init__(self, *args, **kwargs):
                self.managed = kwargs["managed"]
                self.managed.factory = lambda *a, **kw: SharedOwnership(*a, client=client, **kw)
                self.owned_service, self.sockets = None, []

            async def run(self):
                await self.managed.acquire()

        monkeypatch.setattr(host, "DesktopHost", ClaimOnlyHost)
        settings = Settings(db_path=tmp_path / "never-created.db")
        logger, redactor = configure_logging(tmp_path / "logs", settings)
        args = launcher.parser().parse_args(["launch", "--managed", "--open", "none"])
        with pytest.raises(OwnershipUnavailable):
            await launcher._launch(args, settings, tmp_path, InstanceLock(tmp_path), logger, redactor, gui=True)
        assert not settings.db_path.exists()


@pytest.mark.parametrize("configured", [True, False])
async def test_manual_connection_repair_uses_same_lock_and_preserves_claim(tmp_path, monkeypatch, configured):
    import sys
    from local_crawler.config import Settings
    from local_crawler.desktop import __main__ as launcher, connection, host, profile, setup_host, tunnel
    from local_crawler.desktop.instance_lock import InstanceLock
    from local_crawler.desktop.logs import configure_logging

    credentials = SimpleNamespace(coordinator_service_token="s" * 40, coordinator_api_key="a" * 40,
                                  tunnel_api_key="t" * 40)
    saved = [credentials if configured else None]
    store = SimpleNamespace(load_settings=lambda: saved[0], load_archive_credentials=lambda: None)
    # This test never executes a backend or sync: it checks repair under the one
    # fixed mutex, followed by normal host handoff with the saved credentials.
    monkeypatch.setitem(sys.modules, "local_crawler.desktop.archive_sync",
                        SimpleNamespace(ArchiveSync=lambda *a, **kw: object()))
    events = []
    monkeypatch.setattr(connection, "managed_paths", lambda: (tmp_path / "private", tmp_path))
    monkeypatch.setattr(profile, "PrivateProfileStore", lambda path: store)
    monkeypatch.setattr(tunnel, "ManagedTunnel", lambda *args: None)

    class Repair:
        def __init__(self, *args, **kwargs):
            assert kwargs["repair"] is configured
            assert args[5] is store
            assert InstanceLock(tmp_path).acquire() is False

        async def run(self):
            events.append("manual_repair")
            saved[0] = credentials
            return True

    class Host:
        def __init__(self, *args, **kwargs):
            pass

        async def run(self):
            events.append("host")

    monkeypatch.setattr(setup_host, "SetupHost", Repair)
    monkeypatch.setattr(host, "DesktopHost", Host)
    settings = Settings(db_path=tmp_path / "never-created.db")
    logger, redactor = configure_logging(tmp_path / "logs", settings)
    args = launcher.parser().parse_args(["repair-connection", "--managed", "--open", "none"])
    assert await launcher._launch(args, settings, tmp_path, InstanceLock(tmp_path), logger, redactor, gui=True) == 0
    assert events == ["manual_repair", "host"] and not settings.db_path.exists()


@pytest.mark.parametrize("ending", ["lost", "release_unavailable", "not_quiesced"])
async def test_loopback_host_survives_outage_then_stops_and_reports_uncertain_release(tmp_path, monkeypatch, ending):
    from local_crawler.config import Settings
    from local_crawler.desktop import host as module
    from local_crawler.desktop.instance import write_control_key
    from local_crawler.desktop.logs import configure_logging
    from local_crawler.desktop.managed import ManagedExecution
    from local_crawler.desktop.profile import ClaimState
    from local_crawler.service import CrawlerService

    events, notices = [], []
    mode = {"verify": "ok", "release": "ok"}
    outage_checked = asyncio.Event()

    def handler(request):
        action = request.url.path.rsplit("/", 1)[1]
        events.append(action)
        if action == "verify" and mode["verify"] != "ok":
            outage_checked.set()
            return httpx.Response(503 if mode["verify"] == "outage" else 401,
                                  text="synthetic-secret-not-for-GUI")
        if action == "release":
            if mode["release"] == "outage":
                return httpx.Response(503, text="synthetic-secret-not-for-GUI")
            return httpx.Response(200, json={"status": "released", "generation": 1})
        return owned()

    class Store:
        state = ClaimState("a" * 32, "A" * 43)

        def prepare_claim(self):
            return self.state

        def save_claim(self, state):
            self.state = state

        def clear_claim_after_release(self, **kwargs):
            self.state = None

    class Tunnel:
        ready = False

        async def start(self, bearer, port):
            self.ready = True

        def is_running(self):
            return self.ready

        async def stop(self):
            events.append("tunnel_stop")
            self.ready = False
            return ending != "not_quiesced"

    class NoNetwork:
        async def fetch(self, *args, **kwargs):
            pytest.fail("External network in loopback test")

        async def aclose(self):
            pass

    monkeypatch.setattr(module, "_OWNERSHIP_CHECK_SECONDS", .01)
    owner, client = owner_for(handler)
    async with client:
        store = Store()
        manager = ManagedExecution(store, SimpleNamespace(
            coordinator_origin="https://synthetic.invalid", coordinator_service_token="s" * 40,
            coordinator_api_key="k" * 40), "Synthetic", ownership_factory=lambda *args: owner)
        settings = Settings(db_path=tmp_path / "synthetic.db")
        logger, redactor = configure_logging(tmp_path / "logs", settings)
        host = module.DesktopHost(settings, tmp_path, write_control_key(tmp_path), logger, redactor,
                                  backend_port=0, ui_port=0, open_mode="none", managed=manager,
                                  tunnel=Tunnel(), notify=lambda title, text: notices.append((title, text)),
                                  service_factory=lambda settings: CrawlerService(settings, fetcher=NoNetwork()))
        task = asyncio.create_task(host.run())
        try:
            async with asyncio.timeout(10):
                while host.state["state"] != "ready":
                    if task.done():
                        await task
                    await asyncio.sleep(.01)
            mode["verify"] = "outage"
            await asyncio.wait_for(outage_checked.wait(), 2)
            await asyncio.sleep(.1)
            assert not task.done() and host.tunnel.ready and manager.gate.accepting
            assert "release" not in events
            result, status = await host.proxy.call("list_sources", {})
            assert status == 503 and "error" in result
            assert manager.gate.active == 0 and host.status()["shared_execution_verification"] == "unavailable"
            mode["verify"] = "ok"
            async with asyncio.timeout(2):
                while manager.gate.verification_state != "verified":
                    await asyncio.sleep(.01)
            result, status = await host.proxy.call("list_sources", {})
            assert status == 200
            if ending == "lost":
                mode["verify"] = "lost"
                with pytest.raises(OwnershipLost):
                    await asyncio.wait_for(task, 5)
                assert not manager.gate.accepting and not host.tunnel.ready
            else:
                mode["release"] = "outage"
                host.shutdown()
                await asyncio.wait_for(task, 5)
                assert len(notices) == 1 and "이 PC" in notices[0][1]
                assert "synthetic-secret" not in str(notices)
                assert store.state is not None
            assert "tunnel_stop" in events
            if ending == "not_quiesced":
                assert "release" not in events
            else:
                assert events.index("tunnel_stop") < events.index("release")
        finally:
            host.shutdown()
            await asyncio.gather(task, return_exceptions=True)
