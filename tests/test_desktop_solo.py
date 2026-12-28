"""Solo uses the real local servers and only synthetic connection records."""
import asyncio
from dataclasses import replace
import json
from pathlib import Path
import secrets
from types import SimpleNamespace

import httpx
import pytest

from local_crawler.archive import Archive
from local_crawler.config import Settings
from local_crawler.desktop import __main__ as launcher, connection, host, managed, profile, setup_host, tunnel
from local_crawler.desktop.backup import Solo
from local_crawler.desktop.identity import project_fingerprint
from local_crawler.desktop.instance import native_request
from local_crawler.desktop.instance_lock import InstanceLock
from local_crawler.desktop.library import LibraryStore
from local_crawler.desktop.logs import configure_logging
from local_crawler.desktop.profile import ConnectionSettings, PrivateProfileStore, ProfileError
from local_crawler.monitor_tools import monitors
from local_crawler.network import SafeFetcher
from local_crawler.page_tools import LocalPages
from local_crawler.service import CrawlerService
from test_desktop_host import host_at, ready
from test_desktop_tunnel import runtime as _runtime
from test_page_reader import Site, URL, doc, public

runtime = _runtime


@pytest.fixture
def private(tmp_path, monkeypatch):
    vault = {}

    def protect(raw, purpose, *, decrypt=False):
        if decrypt:
            try:
                return vault[purpose, raw]
            except KeyError:
                raise ProfileError("잘못된 테스트 기록입니다.") from None
        token = secrets.token_bytes(32)
        vault[purpose, token] = raw
        return token

    monkeypatch.setattr(profile, "_dpapi", protect)
    monkeypatch.setattr(connection, "managed_paths", lambda: (tmp_path / "private", tmp_path))
    return PrivateProfileStore(tmp_path / "private")


@pytest.fixture
def settings(tmp_path):
    return Settings(app_sharing="off", db_path=tmp_path / "data/archive.db", browser=False, ui_port=0)


@pytest.fixture
def imported():
    return ConnectionSettings("https://example.invalid", "s" * 40, "a" * 40, "tunnel_" + "f" * 32, "t" * 40)


def test_sharing_default_and_env(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CRAWLER_APP_SHARING", raising=False)
    assert Settings().app_sharing == Settings.from_env().app_sharing == "on"
    monkeypatch.setenv("CRAWLER_APP_SHARING", " OFF ")
    assert Settings.from_env().app_sharing == "off"
    monkeypatch.setenv("CRAWLER_APP_SHARING", "disabled")
    with pytest.raises(ValueError, match="CRAWLER_APP_SHARING"):
        Settings.from_env()


def test_private_key_is_independent_and_fails_closed(tmp_path, private, imported):
    key = private.load_or_create_api_key()
    private.save_settings(imported)
    again = PrivateProfileStore(tmp_path / "private")
    assert again.load_or_create_api_key() == key
    record = tmp_path / "private/local-api.dpapi"
    assert key.encode() not in record.read_bytes()
    record.write_bytes(b"invalid")
    with pytest.raises(ProfileError):
        again.load_or_create_api_key()
    assert record.read_bytes() == b"invalid" and again.load_settings() == imported


@pytest.mark.parametrize("broken", ["unreadable", "configured", "version"])
def test_never_fall_back_to_empty_archive(tmp_path, private, settings, broken):
    root = tmp_path / "archive"
    lib = LibraryStore(root, settings.db_path, project_fingerprint(settings.db_path))
    state = lib.load()
    if broken == "unreadable":
        (root / "sync.json").write_bytes(b"{" * (1024 * 1024 + 1))
    else:
        if broken == "version":
            state.update(active="a" * 32, key_id="b" * 64, base_revision=1, base_object="d" * 32)
        lib.save(state)
    before = (root / "sync.json").read_bytes()
    with pytest.raises(ValueError, match="기존 자료"):
        Solo(settings, root, private, None)
    assert not settings.db_path.exists() and (root / "sync.json").read_bytes() == before


async def _ui(app, client):
    origin = f"http://127.0.0.1:{app.state['ui_port']}"
    url = origin + "/ui/api/"
    headers = {"Origin": origin}
    session = await client.post(url + "session", headers=headers, json={"code": app.sessions.issue()})
    headers["X-LRC-Session"] = session.json()["session"]
    return url, headers


async def _completed(client, base, api, job):
    async with asyncio.timeout(12):
        while True:
            reply = await client.post(base + "/api/crawl-jobs/status", headers=api, json={"job_id": job})
            result = reply.json()
            if result["status"] not in {"scraping", "paused"}:
                assert result["counts"]["completed"] == 1, result
                return
            await asyncio.sleep(.03)


def test_sign_ins_stay_with_this_pc_in_both_ways_of_running(tmp_path, private, settings):
    lib = LibraryStore(tmp_path / "archive", settings.db_path, project_fingerprint(settings.db_path))
    version, folder = lib.new_version()
    folder.mkdir()
    Archive(folder / "archive.db")
    lib.save(dict(lib.load(), active=version, phase="running", key_id="b" * 64, base_revision=1, base_object="c" * 32))
    solo = Solo(settings, tmp_path / "archive", private, None).settings
    assert solo.db_path.parent == folder
    own, shared = (LocalPages(s, browser=SimpleNamespace(aclose=None)).profiles.folder for s in (solo, settings))
    assert own == shared == (settings.db_path.parent / "login-profiles").absolute()


async def test_launch_without_profile_uses_last_db_and_resumes_jobs(tmp_path, private, settings, monkeypatch):
    fp = project_fingerprint(settings.db_path)
    lib = LibraryStore(tmp_path / "archive", settings.db_path, fp)
    version, folder = lib.new_version()
    folder.mkdir()
    db = folder / "archive.db"
    Archive(db)
    lib.save(dict(lib.load(), active=version, phase="running", key_id="b" * 64, base_revision=1, base_object="c" * 32))
    logger, redactor = configure_logging(tmp_path / "logs", settings)
    monkeypatch.setattr(managed.ManagedExecution, "acquire", lambda *_: pytest.fail("unexpected claim"))
    monkeypatch.setattr(setup_host.SetupHost, "run", lambda *_: pytest.fail("unexpected setup"))
    args = launcher.parser().parse_args(["--managed", "--backend-port", "0", "--open", "none"])
    held = asyncio.Event()

    async def interrupted(_):
        held.set()
        await asyncio.sleep(60)

    site = Site({"/docs/page": doc(), "/held": interrupted})
    keys, suspended = [], []

    async def check(app, *_):
        def factory(active):
            assert active.db_path == db and active.local_dir == settings.db_path.parent
            fetcher = SafeFetcher(transport=httpx.MockTransport(site), resolver=public, interval=0)
            return CrawlerService(active, fetcher=fetcher)

        app.service_factory = factory
        task = asyncio.create_task(app.run())
        try:
            await ready(app, task)
            assert app.state["project_fp"] == fp
            assert (await native_request(tmp_path, fp, "status"))["solo"]
            assert (await native_request(tmp_path, fp, "open"))["url"]
            scheduler = monitors(app.owned_service)._scheduler
            assert scheduler is not None and not scheduler.done()
            async with httpx.AsyncClient(trust_env=False, timeout=10) as client:
                ui, headers = await _ui(app, client)
                for op in ("local_api_key", "backup_start", "backup_cancel"):
                    assert (await client.post(ui + op, headers={"Origin": headers["Origin"]}, json={})).status_code == 401
                    assert (await client.post(ui + op, headers=headers | {"Origin": "null"}, json={})).status_code == 403
                    assert (await client.post(ui + op, headers=headers, json={"x": 1})).status_code == 422

                async def call(op):
                    return await client.post(ui + op, headers=headers, json={})

                status = (await call("status")).json()
                assert status["solo"] and not status["shared_execution"] and not status["tunnel_checked"]
                assert status["archive_sync"] is status["device_label"] is status["archive_error"] is None
                assert not status["connection_transfer_available"] and not status["backup"]["available"]
                assert (await call("backup_start")).status_code == 409
                assert (await call("backup_cancel")).json() == {"status": "idle"}
                base = f"http://127.0.0.1:{status['backend_port']}"
                assert status["local_api"] == {"base_url": base, "mcp_url": base + "/mcp/"}
                key = (await call("local_api_key")).json()["key"]
                keys.append(key)
                assert key not in json.dumps(status) and redactor.contains_secret(key)
                api = {"Authorization": "Bearer " + key}
                bad = await client.post(base + "/v2/scrape", headers={"Authorization": "Bearer wrong"}, json={"url": URL})
                assert bad.status_code == 401
                good = await client.post(base + "/v2/scrape", headers=api, json={"url": URL})
                assert good.status_code == 200 and good.json()["success"]
                for action in ("open", "act"):
                    result = await client.post(base + "/api/page", headers=api, json={"operation": action, "params": {}})
                    assert result.status_code == 400
                if suspended:
                    await _completed(client, base, api, suspended[0])
                else:
                    async def start(url):
                        reply = await client.post(base + "/api/crawl-jobs/start", headers=api, json={"urls": [url]})
                        return reply.json()["job_id"]
                    await _completed(client, base, api, await start(URL))
                    suspended.append(await start("https://site.example/held"))
                    await asyncio.wait_for(held.wait(), 10)
                assert (await call("shutdown")).json() == {"status": "stopping"}
        finally:
            app.shutdown()
            await asyncio.wait_for(task, 10)

    monkeypatch.setattr(launcher, "_run_host_with_windows_shutdown", check)
    for _ in range(2):
        assert await launcher._launch(args, settings, tmp_path, InstanceLock(tmp_path), logger, redactor, gui=False) == 0
        site.routes["/held"] = doc()
    assert keys[0] == keys[1] and not settings.db_path.exists()
    assert settings.crawl_jobs_path.is_file()
    for path in [tmp_path / "state.json", *(tmp_path / "logs").glob("*.log")]:
        assert keys[0].encode() not in path.read_bytes()


async def test_solo_ignores_seed_shortcut_and_repair_imports_first_profile(tmp_path, settings, private, imported, monkeypatch):
    args = launcher.parser().parse_args(["--managed", "--open", "none", "--archive-seed"])
    logger, redactor = configure_logging(tmp_path / "logs", settings)

    async def launch():
        return await launcher._launch(args, settings, tmp_path, InstanceLock(tmp_path), logger, redactor, gui=False)

    async def first(app, *_):
        assert app.solo and app.solo.connection is None
        assert app.managed is app.archive_sync is None

    monkeypatch.setattr(launcher, "_run_host_with_windows_shutdown", first)
    assert await launch() == 0
    assert private.load_claim() is None and private.load_archive_credentials() is None
    args.action, args.archive_seed = "repair-connection", False

    async def setup(instance):
        assert not instance.proxy.repair
        private.save_settings(imported)
        return True

    async def check(app, *_):
        assert app.solo.connection == imported and app.status()["connection_transfer_available"]
        assert app.managed is app.archive_sync is None
        assert "CRAWLER_APP_SHARING=on" in app.status()["backup"]["reason"]

    monkeypatch.setattr(setup_host.SetupHost, "run", setup)
    monkeypatch.setattr(launcher, "_run_host_with_windows_shutdown", check)
    assert await launch() == 0


@pytest.mark.parametrize("off", [True, False])
async def test_keep_configured_key_and_never_probe_busy_port(tmp_path, private, imported, settings, off):
    attempts = []
    listener = await asyncio.start_server(lambda *_: attempts.append(True), "127.0.0.1", 0)
    port = listener.sockets[0].getsockname()[1]
    settings = replace(settings, bearer_token="synthetic-local-" * 3, app_mcp="off" if off else "auto")
    solo = Solo(settings, tmp_path / "archive", private, imported if off else None)
    app = host_at(tmp_path, settings, backend_port=port, solo=solo)
    task = asyncio.create_task(app.run())
    try:
        await ready(app, task)
        assert app.status()["backend_port"] != port and app.status()["banners"]
        assert not app.status()["tunnel_checked"]
        assert (await app._local_action("local_api_key", {}))["key"] == settings.bearer_token
        assert not (tmp_path / "private/local-api.dpapi").exists()
    finally:
        app.shutdown()
        await asyncio.wait_for(task, 4)
        listener.close()
        await listener.wait_closed()
    assert not attempts


async def test_solo_tunnel_key_is_scoped_and_rotates_per_child(
        tmp_path, private, imported, settings, monkeypatch, runtime):
    started, children = asyncio.Queue(), []

    class Tunnel:
        running = True

        def __init__(self, *_):
            children.append(self)

        async def start(self, key, port):
            _, env = tunnel.tunnel_command(runtime, imported, key, port, tmp_path / "health")
            started.put_nowait({"Authorization": env["CRAWLER_UPSTREAM_AUTHORIZATION"]})

        def is_running(self):
            return self.running

        async def stop(self):
            self.running = False
            return True

    monkeypatch.setattr(tunnel, "ManagedTunnel", Tunnel)
    monkeypatch.setattr(host, "_RETRY_DELAYS", (0,))
    solo = Solo(settings, tmp_path / "archive", private, imported)
    app = host_at(tmp_path, settings, backend_port=0, solo=solo)
    task = asyncio.create_task(app.run())
    try:
        await ready(app, task)
        upstream = await asyncio.wait_for(started.get(), 3)
        local = {"Authorization": "Bearer " + private.load_or_create_api_key()}
        assert upstream != local and app.redactor.contains_secret(upstream["Authorization"])
        base = app.status()["local_api"]["base_url"]
        async with httpx.AsyncClient(base_url=base, trust_env=False) as client:
            for path in ("/v2/crawl/active", "/openapi.json", "/health"):
                assert (await client.get(path, headers=local)).status_code == 200
                assert (await client.get(path, headers=upstream)).status_code == 401
            for path in ("/api/crawl-jobs/list", "/mcp%2f..%2fv2/scrape", "/mcp/%2e%2e/api/document",
                         "/mcp//api", "/mcp/%252e%252e%252f", "/mcp%5c..%5cv2", "/mcp-other"):
                assert (await client.post(path, headers=upstream, json={})).status_code == 401
            assert (await client.get("/mcp", headers=upstream)).status_code == 307
            assert (await client.get("/mcp/", headers=upstream | {"Origin": "null"})).status_code == 403
            response = await client.post("/mcp/", headers=upstream | {"Accept": "application/json, text/event-stream"},
                                         json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
            assert response.status_code == 200 and "tools" in response.text
            mounted = httpx.ASGITransport(app=app.servers[0].config.app, root_path="/mcp")
            async with httpx.AsyncClient(transport=mounted, base_url=base) as nested:
                assert (await nested.get("/mcp/health", headers=upstream)).status_code == 401
            children[0].running = False
            new = await asyncio.wait_for(started.get(), 3)
            assert new != upstream and new != local
            assert (await client.get("/mcp", headers=upstream)).status_code == 401
            assert (await client.get("/mcp", headers=new)).status_code == 307
    finally:
        app.shutdown()
        await asyncio.wait_for(task, 10)


@pytest.mark.parametrize("system", [False, True])
async def test_solo_tunnel_cancel_waits_for_finalizer_inside_shutdown_budget(
        tmp_path, private, imported, settings, monkeypatch, system):
    solo = Solo(settings, tmp_path / "archive", private, imported)
    app = host_at(tmp_path, settings, solo=solo)
    stopped, waits = asyncio.Event(), []
    wait = asyncio.wait

    async def child():
        try:
            await asyncio.Future()
        finally:
            await asyncio.sleep(0)
            stopped.set()

    async def expire_first(tasks, *, timeout):
        waits.append(timeout)
        if len(waits) == 1:
            return set(), tasks
        return await wait(tasks, timeout=timeout)

    app._tunnel_task = asyncio.create_task(child())
    await asyncio.sleep(0)
    monkeypatch.setattr(host.asyncio, "wait", expire_first)
    app.shutdown(system_shutdown=system)
    await app._cleanup_resources()
    assert stopped.is_set() and app._tunnel_task.done()
    assert len(waits) == 2 and sum(waits) <= (.4 if system else 2)


@pytest.mark.parametrize("stop_at", ["starting", "retry", "reconnected"])
async def test_tunnel_lifecycle_is_independent_of_server(tmp_path, private, imported, settings, monkeypatch, stop_at):
    created = []
    first = asyncio.Event()
    started = asyncio.Event()
    assert host._RETRY_DELAYS == (5, 15, 60, 300)
    monkeypatch.setattr(host, "_RETRY_DELAYS", (.08, .08, .08, .08))

    class Tunnel:
        ready = stopped = False
        stops = 0

        def __init__(self, *_):
            assert all(previous.stopped for previous in created)
            self.index = len(created)
            created.append(self)

        async def start(self, *_):
            if self.index == 0:
                first.set()
                if stop_at == "starting":
                    await asyncio.sleep(60)
                raise OSError("synthetic")
            self.ready = True
            started.set()

        def is_running(self):
            return self.ready

        async def stop(self):
            self.stops += 1
            self.ready = False
            self.stopped = self.index != 0 or self.stops > 1 or stop_at != "reconnected"
            return self.stopped

    monkeypatch.setattr(tunnel, "ManagedTunnel", Tunnel)
    solo = Solo(settings, tmp_path / "archive", private, imported)
    app = host_at(tmp_path, settings, backend_port=0, solo=solo)
    task = asyncio.create_task(app.run())
    try:
        await ready(app, task)
        await asyncio.wait_for(first.wait(), 2)
        assert app.status()["tunnel_checked"] and app.status()["remote_connections_stop_with_app"]
        if stop_at != "starting":
            async with asyncio.timeout(3):
                while not any("다시 시도" in text for text in app.status()["banners"]):
                    await asyncio.sleep(.005)
        if stop_at == "reconnected":
            await asyncio.wait_for(started.wait(), 3)
            assert created[0].stops == 2
            created[1].ready = False
            async with asyncio.timeout(3):
                while len(created) < 3 or not app.status()["tunnel_ready"]:
                    await asyncio.sleep(.01)
            assert not app.status()["banners"]
        assert app.status()["status"] == "ready"
    finally:
        app.shutdown(system_shutdown=stop_at == "starting")
        await asyncio.wait_for(task, 3)
    assert all(item.stopped for item in created)


async def test_backoff_resets_after_ten_minutes_of_connection(tmp_path, private, imported, settings, monkeypatch):
    solo = Solo(settings, tmp_path / "archive", private, imported)
    app = host_at(tmp_path, settings, solo=solo)
    waits = []

    class Delays(tuple):
        def __getitem__(self, index):
            waits.append(super().__getitem__(index))
            return .001

    class Clock:
        now = 1

        @classmethod
        def monotonic(cls):
            return cls.now

    class Tunnel:
        ready = True

        def __init__(self, *_):
            pass

        async def start(self, *_):
            if len(waits) == 6:
                app.shutdown()
            elif len(waits) != 5:
                raise OSError

        def is_running(self):
            Clock.now += 600
            return False

        async def stop(self):
            return True

    monkeypatch.setattr(tunnel, "ManagedTunnel", Tunnel)
    monkeypatch.setattr(host, "time", Clock)
    monkeypatch.setattr(host, "_RETRY_DELAYS", Delays(host._RETRY_DELAYS))
    await asyncio.wait_for(app._maintain_tunnel(), 3)
    assert waits == [5, 15, 60, 300, 300, 5]


async def test_running_tunnel_checks_readiness_and_only_restarts_after_three_failures(
        tmp_path, private, imported, settings, monkeypatch, runtime):
    clock = SimpleNamespace(now=0)
    monkeypatch.setattr(host, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(host, "_RETRY_DELAYS", (.2,))
    probes, children = [], []
    responses = asyncio.Queue()

    class Process:
        running = False

        def __init__(self, args, **kwargs):
            assert all(not child.running for child in children)
            children.append(self)
            self.file = Path(next(arg.split("=", 1)[1] for arg in args if arg.startswith("--health.url-file=")))

        def start(self):
            self.running = True
            self.file.write_bytes(b"http://127.0.0.1:12345")

        def is_running(self):
            return self.running

        is_root_running = is_running

        def stop(self, *, timeout):
            self.running = False
            return True

        def close(self):
            return not self.running

    async def probe(request):
        assert str(request.url) == "http://127.0.0.1:12345/readyz"
        assert "authorization" not in request.headers
        code = await responses.get()
        probes.append(code)
        return httpx.Response(code)

    managed_tunnel = tunnel.ManagedTunnel
    async with httpx.AsyncClient(transport=httpx.MockTransport(probe)) as client:
        def create(*args):
            return managed_tunnel(*args, process_factory=Process, client=client, runtime=runtime)

        monkeypatch.setattr(tunnel, "ManagedTunnel", create)
        solo = Solo(settings, tmp_path / "archive", private, imported)
        app = host_at(tmp_path, settings, solo=solo)
        app.state.update(backend_port=1234, state="ready")
        task = asyncio.create_task(app._maintain_tunnel())
        try:
            async with asyncio.timeout(8):
                for i, response in enumerate([200, 503, 503, 200, 503, 503, 503], start=1):
                    if i > 1:
                        clock.now += 30
                    responses.put_nowait(response)
                    while len(probes) < i or app.status()["tunnel_ready"] != (response == 200):
                        await asyncio.sleep(.005)
                    assert len(children) == 1 and app.status()["status"] == "ready"
                responses.put_nowait(200)
                while len(children) < 2 or not app.status()["tunnel_ready"]:
                    await asyncio.sleep(.005)
                assert not app.status()["banners"]
        finally:
            app.shutdown()
            await asyncio.wait_for(task, 3)
    assert all(not child.running for child in children)
