"""Exercise the eight SDK endpoints on a synthetic router."""
from types import SimpleNamespace

import httpx
import pytest
from fastapi import APIRouter, FastAPI

from local_crawler.api_v2 import _V2Route, _read_json_body
from local_crawler.config import Settings
from local_crawler.crawl_contract import PageRead, ReadProblem
from local_crawler.monitor_routes import install_monitor_routes
from local_crawler.monitor_tools import monitors

BASE = "/v2/monitor"
URL = "https://guide.example.org/"
CONFIG = {"name": "안내", "targets": [{"type": "scrape", "urls": [URL + str(i) for i in range(7)]}],
          "schedule": {"text": "30분마다", "timezone": "Asia/Seoul"}}


@pytest.fixture
def service(tmp_path):
    return SimpleNamespace(settings=Settings(db_path=tmp_path / "archive.db"))


@pytest.fixture
async def client(tmp_path, service):
    class Reader:
        async def read(self, url, options, *, scope):
            if url.endswith(("2", "4")):
                raise ReadProblem("private-data", code="robots_denied")
            return PageRead(url, url, 200, markdown="공지문")

    router = APIRouter(prefix="/v2", route_class=_V2Route)
    install_monitor_routes(router, service=service, settings=service.settings, reader=Reader(), read_json=_read_json_body)
    assert len(router.routes) == 8
    app = FastAPI()
    app.include_router(router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        try:
            assert not list(tmp_path.iterdir())
            yield client
        finally:
            await monitors(service).aclose()


async def test_monitor_lifecycle(client):
    first = (await client.post(BASE, json=CONFIG)).json()
    assert first["success"] and first["data"]["schedule"] == {"cron": "*/30 * * * *", "timezone": "Asia/Seoul"}
    path = BASE + "/" + first["data"]["id"]
    await client.post(BASE, json=CONFIG | {"name": "다음"})
    assert (await client.get(BASE + "?limit=1&offset=1")).json()["data"] == [first["data"]]
    assert (await client.get(path)).json() == first
    for status in ("paused", "active"):
        m = (await client.patch(path, json={"status": status})).json()["data"]
        assert m["status"] == status and bool(m["nextRunAt"]) == (status == "active")
    check = (await client.post(path + "/run", json={})).json()["data"]
    assert check["status"] == "partial" and check["summary"]["error"] == 2
    checks = path + "/checks"
    assert (await client.get(checks + "?limit=2&offset=0")).json()["data"] == [check]
    detail = checks + "/" + check["id"]
    for query, expected in [("limit=2", "0123456"), ("limit=2&skip=1&status=new", "1356"),
                            ("status=error&limit=1", "24"), ("status=same", "")]:
        address, items = detail + "?" + query, []
        while address:
            response = await client.get(address, headers={"Host": "untrusted", "Origin": "https://foreign"})
            assert "private-data" not in response.text
            result = response.json()
            items.extend(page["url"][-1] for page in result["data"]["pages"])
            address = result.get("next")
            if address:
                assert address.startswith(detail + "?") and len(items) < len(expected)
        assert "".join(items) == expected
    assert (await client.delete(path)).json()["success"]
    assert (await client.get(path)).status_code == 404


async def test_no_options_run_and_duplicate_key_redaction(client):
    path = BASE + "/" + (await client.post(BASE, json=CONFIG)).json()["data"]["id"]
    check = (await client.post(path + "/run")).json()
    assert check["success"] and check["data"]["summary"]["totalPages"] == 7
    response = await client.patch(path, content=b'{"sensitive-key":1,"sensitive-key":2}',
                                  headers={"Content-Type": "application/json"})
    assert response.status_code == 400 and "sensitive-key" not in response.text


async def test_safe_input_errors(client):
    path = BASE + "/" + (await client.post(BASE, json=CONFIG)).json()["data"]["id"]
    for method, endpoint, body, code in [
        ("POST", BASE, {"name": "bad" * 22000}, 413),
        ("POST", BASE, CONFIG | {"notification": {"email": {"recipients": ["user-data"]}}}, 400),
        ("POST", path + "/run", {"actions": ["user-data"]}, 400),
        ("PATCH", path, {"targets": [{"type": "search", "queries": ["user-data"]}]}, 400),
        ("GET", BASE + "?limit=0", None, 400),
        ("GET", BASE + "?limit=2&limit=3", None, 400),
        ("GET", path + "/checks?offset=-1", None, 400),
        ("GET", path + "/checks/" + "a" * 32 + "?status=user-data", None, 400),
        ("GET", path + "/checks/" + "b" * 32, None, 404),
    ]:
        response = await client.request(method, endpoint, json=body)
        assert response.status_code == code and not response.json()["success"] and "user-data" not in response.text


async def test_route_rejects_webhook_secret_without_echo_or_update(client, caplog):
    hook = {"url": "https://alerts.example.org/path?lang=ko&%2573ig=query-hidden9W8X7H2Vz0Q2"}
    initial = (await client.post(BASE, json=CONFIG)).json()
    path = BASE + "/" + initial["data"]["id"]
    for method, url in [("POST", BASE), ("PATCH", path)]:
        response = await client.request(method, url, json=CONFIG | {"name": "수정", "webhook": hook})
        assert response.status_code == 400
        assert "query-hidden" not in response.text + caplog.text
    assert (await client.get(path)).json() == initial
    assert (await client.get(BASE)).json()["data"] == [initial["data"]]


async def test_route_large_pages_fit_v2_budget(client, service):
    mid = (await client.post(BASE, json=CONFIG)).json()["data"]["id"]
    store = monitors(service)._runner.store
    _, check = store.start(mid, "fixture", 30, manual=True)
    cid = check["id"]
    for i in range(2):
        page = {"id": str(i), "url": URL + str(i), "targetId": "a", "status": "new",
                "snapshot": {"json": {"value": "가" * 1800000}}}
        store.save_page(cid, "fixture", page, None)
    store.finish(cid, "fixture", dict(check["summary"], totalPages=2, new=2), [])
    url = f"{BASE}/{mid}/checks/{cid}?status=new"
    for i in range(2):
        response = await client.get(url)
        assert response.status_code == 200 and 4 * 1024**2 < len(response.content) <= 10 * 1024**2
        result = response.json()
        assert [p["id"] for p in result["data"]["pages"]] == [str(i)]
        url = result.get("next")
    assert url is None
