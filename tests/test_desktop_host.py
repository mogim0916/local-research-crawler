"""Real loopback servers; only the listeners created by each test are stopped."""
import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from local_crawler.config import Settings
from local_crawler.desktop.host import DesktopHost, _OwnedServer
from local_crawler.desktop.instance import write_control_key
from local_crawler.desktop.logs import configure_logging
from local_crawler.desktop.sockets import reserve_socket
from local_crawler.server import create_http_app
from local_crawler.service import CrawlerService
import uvicorn


class NoNetwork:
    def __init__(self):
        self.closed = False

    async def fetch(self, *_args, **_kwargs):
        raise AssertionError("External network is not part of a host test")

    async def aclose(self):
        self.closed = True


async def ready(host, task):
    async with asyncio.timeout(20):
        while host.state["state"] != "ready":
            if task.done():
                await task
                raise AssertionError("Host exited")
            await asyncio.sleep(.02)


def host_at(tmp_path, settings, **kwargs):
    tmp_path.mkdir(parents=True, exist_ok=True)
    logger, redactor = configure_logging(tmp_path / "logs", settings)
    return DesktopHost(settings, tmp_path, write_control_key(tmp_path), logger, redactor,
                       ui_port=0, open_mode="none",
                       service_factory=lambda s: CrawlerService(s, fetcher=NoNetwork()), **kwargs)


@pytest.mark.parametrize("reply", ["unauthorized", "nested_json"])
async def test_unknown_listener_never_gets_bearer_and_survives_shutdown(tmp_path, reply):
    captured = []

    async def unknown(reader, writer):
        data = await reader.readuntil(b"\r\n\r\n")
        captured.append(data.lower())
        writer.write(b"HTTP/1.1 401 Unauthorized\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                     if reply == "unauthorized" else
                     b"HTTP/1.1 200 OK\r\nContent-Length: 4096\r\nConnection: close\r\n\r\n" + b"[" * 4096)
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    other = await asyncio.start_server(unknown, "127.0.0.1", 0)
    port = other.sockets[0].getsockname()[1]
    settings = Settings(db_path=tmp_path / "db/archive.db", bearer_token="synthetic-test-token-" * 3)
    host = host_at(tmp_path / "runtime", settings, backend_port=port)
    task = asyncio.create_task(host.run())
    try:
        await ready(host, task)
        assert host.state["backend_mode"] == "owned_ephemeral"
        assert host.state["backend_port"] != port
        assert captured and all(b"authorization:" not in item for item in captured)
        host.shutdown()
        await asyncio.wait_for(task, 15)
        assert other.is_serving()
        async with httpx.AsyncClient(trust_env=False) as client:
            assert (await client.get(f"http://127.0.0.1:{port}/health")).status_code == (401 if reply == "unauthorized" else 200)
        assert all(b"authorization:" not in item for item in captured)
    finally:
        host.shutdown()
        if not task.done():
            await asyncio.wait_for(task, 15)
        other.close()
        await other.wait_closed()


async def test_verified_external_backend_is_reused_and_not_stopped(tmp_path):
    settings = Settings(db_path=tmp_path / "archive.db", bearer_token="synthetic-reusable-token-" * 3)
    service = CrawlerService(settings, fetcher=NoNetwork())
    listener = reserve_socket(0)
    port = listener.getsockname()[1]
    server = _OwnedServer(uvicorn.Config(create_http_app(settings, service), host="127.0.0.1", port=port,
                                        access_log=False, log_config=None, proxy_headers=False))
    external = asyncio.create_task(server.serve(sockets=[listener]))
    host = None
    task = None
    try:
        async with asyncio.timeout(10):
            while not server.started:
                await asyncio.sleep(.01)
        host = host_at(tmp_path / "runtime", settings, backend_port=port)
        task = asyncio.create_task(host.run())
        await ready(host, task)
        assert host.state["backend_mode"] == "reused" and host.owned_service is None
        host.shutdown()
        await asyncio.wait_for(task, 15)
        assert not external.done()
        async with httpx.AsyncClient(trust_env=False) as client:
            result = await client.get(f"http://127.0.0.1:{port}/health",
                                      headers={"Authorization": "Bearer " + settings.bearer_token})
            assert result.status_code == 200
    finally:
        if host:
            host.shutdown()
        if task and not task.done():
            await asyncio.wait_for(task, 15)
        server.should_exit = True
        await asyncio.wait_for(external, 15)
        listener.close()


async def test_reused_backend_replaced_by_unknown_listener_never_gets_bearer(tmp_path):
    settings = Settings(db_path=tmp_path / "archive.db", bearer_token="synthetic-reuse-restart-" * 3)
    service = CrawlerService(settings, fetcher=NoNetwork())
    listener = reserve_socket(0)
    port = listener.getsockname()[1]
    server = _OwnedServer(uvicorn.Config(create_http_app(settings, service), host="127.0.0.1", port=port,
                                        access_log=False, log_config=None, proxy_headers=False))
    external = asyncio.create_task(server.serve(sockets=[listener]))
    host = host_at(tmp_path / "runtime", settings, backend_port=port)
    task = None
    replacement = None
    captured = []

    async def unknown(reader, writer):
        captured.append((await reader.readuntil(b"\r\n\r\n")).lower())
        writer.write(b"HTTP/1.1 401 Unauthorized\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    try:
        async with asyncio.timeout(10):
            while not server.started:
                await asyncio.sleep(.01)
        task = asyncio.create_task(host.run())
        await ready(host, task)
        assert host.state["backend_mode"] == "reused"
        server.should_exit = True
        await asyncio.wait_for(external, 15)
        listener.close()
        replacement = await asyncio.start_server(unknown, "127.0.0.1", port)
        from local_crawler.desktop.verified_transport import ProxyError
        with pytest.raises(ProxyError) as error:
            await host.proxy.call("search_archive", {"query": "synthetic"})
        assert error.value.status == 502 and host.backend_connected is False
        assert captured and all(b"authorization:" not in item for item in captured)
    finally:
        host.shutdown()
        if task and not task.done():
            await asyncio.wait_for(task, 15)
        server.should_exit = True
        if not external.done():
            await asyncio.wait_for(external, 15)
        if replacement:
            replacement.close()
            await replacement.wait_closed()
        listener.close()
        await service.aclose()


async def test_startup_timeout_closes_owned_resources_and_records_stopped(tmp_path, monkeypatch):
    settings = Settings(db_path=tmp_path / "archive.db", app_mcp="off")
    host = host_at(tmp_path / "runtime", settings, startup_timeout=.15)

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
    assert host.owned_service.fetcher.closed
    assert all(sock.fileno() == -1 for sock in host.sockets)
    assert not (tmp_path / "runtime/control.key").exists()
    assert json.loads((tmp_path / "runtime/state.json").read_text(encoding="utf-8"))["state"] == "stopped"


async def test_browser_failure_keeps_ready_host_and_offers_copyable_ui_url(tmp_path):
    settings = Settings(db_path=tmp_path / "archive.db", app_mcp="off")
    notices = []
    host = host_at(tmp_path / "runtime", settings, browser_opener=lambda _url: False,
                   notify=lambda title, text: notices.append((title, text)))
    host.open_mode = "default"
    task = asyncio.create_task(host.run())
    try:
        await ready(host, task)
        async with asyncio.timeout(3):
            while not notices:
                await asyncio.sleep(.02)
        assert "http://127.0.0.1:" in notices[0][1] and "?b=" in notices[0][1]
        assert not task.done()
    finally:
        host.shutdown()
        await asyncio.wait_for(task, 15)
