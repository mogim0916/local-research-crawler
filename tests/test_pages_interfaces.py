"""Public API, app and lifecycle contracts, with no actual network or credentials."""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastmcp import Client

from local_crawler import server
from local_crawler.config import Settings
from local_crawler.desktop.proxy import OperationProxy
from local_crawler.desktop.verified_transport import ProxyError

URL = "https://news.example.org/guide"
TOKEN = "isolated-test-token-" * 3


@pytest.fixture
def service(tmp_path):
    settings = Settings(bearer_token=TOKEN, db_path=tmp_path / "public.db", browser=True)
    fetcher = SimpleNamespace(fetch=AsyncMock(side_effect=AssertionError("network disabled")), aclose=AsyncMock())
    return server.CrawlerService(settings, fetcher=fetcher, allow_local_files=False)


@asynccontextmanager
async def _client(service, **kwargs):
    app = server.create_http_app(service.settings, service, **kwargs)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local",
                                     headers={"Authorization": "Bearer " + TOKEN}) as client:
            yield client


async def test_public_mcp_has_no_login_surface(service):
    async with Client(server.build_mcp(service)) as client:
        listed = {item.name: item for item in await client.list_tools()}
        assert {"interact_page", "manage_monitors"} <= listed.keys()
        assert not any(k.startswith("login_") for k in listed)
        for name, expected in (("interact_page", "sessions"), ("manage_monitors", "monitors")):
            tool = listed[name]
            assert tool.annotations.destructiveHint and not tool.annotations.readOnlyHint
            assert tool.annotations.openWorldHint and not tool.annotations.idempotentHint
            assert "login_read" not in str(tool.inputSchema)
            result = await client.call_tool(name, {"operation": "list", "params": {}})
            assert result.data == {expected: []}
            refused = await client.call_tool(name, {"operation": "login_read", "params": {}}, raise_on_error=False)
            assert refused.is_error or refused.data.get("error")
        before = service.settings.db_path.parent / "login-profiles"
        assert not before.exists()


@pytest.mark.parametrize("endpoint,key", [("page", "sessions"), ("monitors", "monitors")])
async def test_strict_rest_refuses_duplicates_and_private_inputs(service, endpoint, key):
    async with _client(service) as http:
        path = "/api/" + endpoint
        body = {"operation": "list", "params": {}}
        assert (await http.post(path, json=body, headers={"Authorization": ""})).status_code == 401
        assert (await http.post(path, json=body, headers={"Origin": "https://example.org"})).status_code == 403
        response = await http.post(path, json=body)
        assert response.status_code == 200 and response.json() == {key: []}
        assert response.headers["cache-control"] == "no-store"
        for bad in (dict(body, raw="private-canary"), dict(body, operation="private-canary"),
                    dict(body, params={"profile_id": "private-canary"}), dict(body, params="private-canary")):
            r = await http.post(path, json=bad)
            assert 400 <= r.status_code < 500 and "canary" not in r.text
        for raw in (b'{"operation":"delete","operation":"list","params":{}}',
                    b'{"operation":"list","params":{"private-canary":true},"params":{}}',
                    b'{"operation":"list","params": {"value": NaN}}', b'"private-canary"' + b" " * 65536,
                    b'{"operation":"list","params":{},"private-canary":"\\udfff"}'):
            r = await http.post(path, content=raw, headers={"Content-Type": "application/json"})
            assert 400 <= r.status_code < 500 and "canary" not in r.text


async def test_only_monitor_calls_cross_desktop_proxy(service):
    async with _client(service) as http:
        seen = []

        async def backend(req):
            seen.append(req.url.path)
            return await http.post(req.url.path, content=req.content, headers={"Content-Type": "application/json"})

        proxy = OperationProxy(9000, TOKEN, SimpleNamespace(contains_secret=lambda x: False),
                               transport=httpx.MockTransport(backend))
        try:
            assert await proxy.call("manage_monitors", {"operation": "list", "params": {}}) == ({"monitors": []}, 200)
            for operation in ("login_list", "login_read", "login_open"):
                with pytest.raises(ProxyError):
                    await proxy.call(operation, {})
            assert seen == ["/api/monitors"]
        finally:
            await proxy.aclose()


async def test_all_monitor_paths_use_the_shared_guarded_backend(service):
    async with _client(service, manager=server.build_manager(service.settings, service)) as client:
        path = "/v2/monitor"
        config = {"name": "공고", "targets": [{"type": "scrape", "url": URL}], "schedule": {"text": "매일 9시"}}
        assert (await client.post(path, json=config, headers={"Origin": "https://example.net"})).status_code == 403
        assert (await client.get(path, headers={"Authorization": ""})).status_code == 401
        invalid = dict(config, targets=[{"type": "search", "queries": ["private-canary"]}])
        failed = await client.post(path, json=invalid)
        assert failed.status_code == 400 and "canary" not in failed.text
        created = (await client.post(path, json=config)).json()
        assert created["success"]
        mid = created["data"]["id"]
        item = f"{path}/{mid}"
        assert (await client.get(path)).json()["data"] == [created["data"]]
        assert (await client.get(item)).json() == created
        assert (await client.patch(item, json={"name": "지원 공고"})).json()["data"]["name"] == "지원 공고"
        from local_crawler.crawl_contract import PageRead
        from local_crawler.monitor_tools import monitors

        reader = AsyncMock(return_value=PageRead(URL, URL, 200, markdown="지원 기간은 7월입니다."))
        monitors(service).reader = SimpleNamespace(read=reader)
        check = (await client.post(item + "/run", json={})).json()["data"]
        assert check["summary"]["new"] == 1
        reader.assert_awaited_once()
        assert (await client.get(item + "/checks")).json()["data"] == [check]
        record = (await client.get(item + "/checks/" + check["id"])).json()["data"]
        assert record["pages"][0]["url"] == URL and record["pages"][0]["status"] == "new"
        linked = (await client.post("/api/monitors", json={"operation": "get", "params": {"monitor_id": mid}})).json()
        assert linked["monitor"]["name"] == "지원 공고" and linked["monitor"]["lastRunAt"]
        assert (await client.delete(item)).json()["success"] and (await client.get(item)).status_code == 404


async def test_monitor_scheduler_starts_and_joins_in_owned_lifespan(service):
    from local_crawler.monitor_tools import monitors

    manager = server.build_manager(service.settings, service)
    controller = monitors(service)
    assert controller._scheduler is None and not service.settings.db_path.with_name("monitors.db").exists()
    async with _client(service, manager=manager):
        task = controller._scheduler
        assert task is not None and not task.done()
    assert task.done()
    assert controller._closing.done()


async def test_managed_session_cannot_outlive_request(service, monkeypatch):
    from local_crawler.monitor_tools import monitors
    from local_crawler.page_tools import pages

    @asynccontextmanager
    async def admitted():
        yield

    handle = pages(service)
    call = AsyncMock(side_effect=AssertionError("no browser outside the gate"))
    monkeypatch.setattr(handle, "call", call)
    controller = monitors(service)
    async with _client(service, admission=SimpleNamespace(admitted=admitted)) as http:
        assert controller._scheduler is None
        for op in ("open", "act"):
            denied = await http.post("/api/page", json={"operation": op, "params": {"url": URL}})
            assert denied.status_code == 503
        call.assert_not_awaited()
        assert (await http.post("/api/monitors", json={"operation": "list", "params": {}})).status_code == 200
    assert controller._scheduler is None and controller._closing.done()
    assert handle.closed


async def test_startup_failure_releases_every_owner(service, monkeypatch):
    from local_crawler.monitor_tools import monitors

    manager = server.build_manager(service.settings, service)
    controller = monitors(service)
    monkeypatch.setattr(controller, "start", AsyncMock(side_effect=RuntimeError("start failed")))
    for component in (service, controller, manager):
        monkeypatch.setattr(component, "aclose", AsyncMock(wraps=component.aclose))
    with pytest.raises((RuntimeError, BaseExceptionGroup)):
        async with _client(service, manager=manager):
            pytest.fail("startup ignored the error")
    for component in (controller, manager, service):
        component.aclose.assert_awaited_once()


async def test_manual_monitor_releases_its_delivery_queue_inside_admission(service, monkeypatch):
    from local_crawler import monitor_tools

    events = []

    @asynccontextmanager
    async def admitted():
        events.append("enter")
        try:
            yield
        finally:
            events.append("leave")

    class Runner:
        def __init__(self, store, *args, **kwargs):
            self.store = store

        async def run(self, mid):
            events.append("run")
            return {"id": mid}

        async def aclose(self):
            events.append("close")

    monkeypatch.setattr(monitor_tools, "WatchRunner", Runner)
    async with _client(service, admission=SimpleNamespace(admitted=admitted)) as http:
        params = {"monitor_id": "1" * 32}
        r = await http.post("/api/monitors", json={"operation": "run", "params": params})
        assert r.status_code == 200 and r.json()["check"]["id"] == params["monitor_id"]
        assert events == ["enter", "run", "close", "leave"]
    assert events[-1] == "close"


async def test_mcp_transport_does_not_discard_an_earlier_write_refusal(service):
    async with _client(service) as http:
        raw = b'{"jsonrpc":"2.0","method":"tools/call","id":1,"params":{"name":"interact_page","arguments":' \
              b'{"operation":"open","params":{"allow_writes":false,"allow_writes":true,"note":"private-canary"}}}}'
        response = await http.post("/mcp/", content=raw, headers={"Content-Type": "application/json"})
        assert response.status_code == 400 and "canary" not in response.text
        assert response.headers["cache-control"] == "no-store"


async def test_direct_service_close_stops_the_scheduler_without_a_server_lifespan(service):
    from local_crawler.monitor_tools import monitors

    controller = monitors(service)
    await controller.start()
    task = controller._scheduler
    try:
        assert task is not None and not task.done()
        await service.aclose()
        assert task.done() and controller._closing.done()
    finally:
        await controller.aclose()


@pytest.mark.parametrize("path", ["/v2/browser", "/v2/interact", "/v2/monitor"])
async def test_lists_of_sessions_and_monitors_cannot_be_cached(service, path):
    async with _client(service, manager=server.build_manager(service.settings, service)) as http:
        result = await http.get(path)
        assert result.status_code == 200
        assert result.headers.get("cache-control") == "no-store"
        if path.endswith("/monitor"):
            missing = await http.get(path + "/" + "a" * 32)
            assert missing.status_code == 404 and missing.headers.get("cache-control") == "no-store"
        else:
            created = await http.post(path, json={})
            assert created.status_code == 200 and created.headers.get("cache-control") == "no-store"
            closed = await http.delete(path + "/" + created.json()["id"])
            assert closed.status_code == 200 and closed.headers.get("cache-control") == "no-store"


@pytest.mark.parametrize("path", ["/v2/browser", "/v2/monitor"])
async def test_client_origin_is_validated_and_never_saved(service, path):
    params = {"ttl": 80} if "browser" in path else {
        "name": "지원 공고", "targets": [{"type": "scrape", "url": URL}], "schedule": {"text": "매일 9시"}}
    async with _client(service, manager=server.build_manager(service.settings, service)) as client:
        for value in ("x" * 129, {"secret": "canary"}, "hidden\ncanary"):
            r = await client.post(path, json=dict(params, origin=value))
            assert r.status_code == 400 and "canary" not in r.text
        r = await client.post(path, json=dict(params, origin="alternate-canary"))
        assert r.status_code == 200 and "canary" not in r.text
        assert "canary" not in (await client.get(path)).text
        if "monitor" in path:
            item = path + "/" + r.json()["data"]["id"]
            assert (await client.patch(item, json={"origin": "test"})).status_code == 400
            assert (await client.patch(item, json={"origin": "test", "name": "요금"})).status_code == 200


async def test_seoul_morning_schedule_in_mcp_rest_and_v2(service, monkeypatch):
    monkeypatch.setattr("tzlocal.get_localzone_name", lambda: "Asia/Seoul")
    config = {"name": "공고", "targets": [{"type": "scrape", "url": URL}], "schedule": {"text": "매일 9시"}}
    command = {"operation": "create", "params": {"config": config}}
    async with Client(server.build_mcp(service)) as mcp, _client(
            service, manager=server.build_manager(service.settings, service)) as http:
        local = (await mcp.call_tool("manage_monitors", command)).data["monitor"]
        rest = (await http.post("/api/monitors", json=command)).json()["monitor"]
        for monitor in (local, rest):
            assert monitor["schedule"] == {"cron": "0 9 * * *", "timezone": "Asia/Seoul"}
            assert monitor["nextRunAt"].endswith("00:00:00Z")
        wire = (await http.post("/v2/monitor", json=config)).json()["data"]
        assert wire["schedule"] == {"cron": "0 9 * * *", "timezone": "UTC"}
        assert wire["nextRunAt"].endswith("09:00:00Z")
