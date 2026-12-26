"""Desktop boundaries with synthetic payloads; never the operational server."""
from dataclasses import replace
import secrets
from urllib.parse import parse_qs

import httpx
import pytest
from fastapi.testclient import TestClient

from local_crawler.config import Settings
from local_crawler.desktop.identity import BackendIdentity, PROOF_PATH, nonce, sign, verify_backend
from local_crawler.desktop.instance import control_proof_payload
from local_crawler.desktop.logs import Redactor
from local_crawler.desktop.proxy import OperationProxy
from local_crawler.desktop.verified_transport import ProxyError
from local_crawler.desktop.session import Sessions
from local_crawler.desktop.ui_app import create_ui_app
from local_crawler.server import TOOL_NAMES, create_http_app
from local_crawler.service import CrawlerService

TOKEN = "synthetic-desktop-test-bearer-more-than-32-characters"


class NoNetwork:
    async def fetch(self, *_args, **_kwargs):
        raise AssertionError("No external requests allowed")

    async def aclose(self):
        pass


@pytest.fixture
async def backend(tmp_path):
    settings = Settings(db_path=tmp_path / "archive.db", document_root=tmp_path / "inbox",
                        bearer_token=TOKEN)
    service = CrawlerService(settings, fetcher=NoNetwork())
    app = create_http_app(settings, service)
    yield app, settings
    await service.aclose()


async def test_backend_proof_and_config_match_without_transmitting_token(backend):
    app, settings = backend
    identity = BackendIdentity(TOKEN, settings.db_path, TOOL_NAMES, settings=settings)
    transport = httpx.ASGITransport(app, client=("127.0.0.1", 1234))
    assert await verify_backend(8765, identity, transport=transport)
    changed = replace(settings, openalex_api_key="a-different-unexposed-api-key")
    mismatch = BackendIdentity(TOKEN, settings.db_path, TOOL_NAMES, settings=changed)
    assert not await verify_backend(8765, mismatch, transport=transport)
    wrong_project = BackendIdentity(TOKEN, settings.db_path.with_name("other.db"), TOOL_NAMES,
                                    settings=replace(settings, db_path=settings.db_path.with_name("other.db")))
    assert not await verify_backend(8765, wrong_project, transport=transport)


@pytest.mark.parametrize("kind", ["unknown", "redirect", "relay", "wrong_build", "too_large", "compressed"])
async def test_unknown_backend_never_receives_authorization(tmp_path, kind):
    settings = Settings(db_path=tmp_path / "a.db", bearer_token=TOKEN)
    identity = BackendIdentity(TOKEN, settings.db_path, TOOL_NAMES, settings=settings)
    calls = []

    def handler(request):
        calls.append(request)
        assert "authorization" not in request.headers
        if kind == "unknown":
            return httpx.Response(401)
        if kind == "redirect":
            return httpx.Response(307, headers={"Location": "http://127.0.0.1:54321/"})
        if kind == "too_large":
            return httpx.Response(200, content=b" " * 100000)
        if kind == "compressed":
            import gzip
            return httpx.Response(200, content=gzip.compress(b" " * 100000),
                                  headers={"Content-Encoding": "gzip"})
        challenge = parse_qs(request.url.query.decode())["nonce"][0]
        payload = identity.payload(challenge, 9999 if kind == "relay" else 8765)
        if kind == "wrong_build":
            payload["build_id"] = "f" * 64
        data = {k: payload[k] for k in ("app", "proof_version", "instance_id", "version",
                                       "tools_sha256", "build_id")}
        data["proof"] = sign(TOKEN, "backend-proof", payload)
        return httpx.Response(200, json=data)

    assert not await verify_backend(8765, identity, transport=httpx.MockTransport(handler))
    assert len(calls) == 1


@pytest.mark.parametrize("origin", ["http://127.0.0.1:8766", "null", ""])
async def test_backend_proof_rejects_every_browser_origin(backend, origin):
    app, _ = backend
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app, client=("127.0.0.1", 1)),
                                 base_url="http://127.0.0.1:8765") as client:
        result = await client.get(PROOF_PATH, params={"nonce": nonce()}, headers={"Origin": origin})
        assert result.status_code == 403


async def test_backend_proof_host_peer_method_and_nonce_boundaries(backend):
    app, _ = backend
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app, client=("127.0.0.1", 1)),
                                 base_url="http://127.0.0.1:8765") as client:
        assert (await client.get(PROOF_PATH, params={"nonce": nonce()}, headers={"Host": "evil.example"})).status_code == 421
        for query in ("nonce=short", "nonce=" + nonce() + "&extra=", "nonce=" + nonce() + "&nonce=" + nonce()):
            assert (await client.get(PROOF_PATH + "?" + query)).status_code == 400
        assert (await client.post(PROOF_PATH)).status_code == 401
        assert (await client.options(PROOF_PATH)).status_code == 401
        result = await client.get(PROOF_PATH, params={"nonce": nonce()})
        assert result.status_code == 200 and TOKEN not in result.text
        assert str(backend[1].db_path) not in result.text
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app, client=("203.0.113.3", 1)),
                                 base_url="http://127.0.0.1:8765") as client:
        assert (await client.get(PROOF_PATH, params={"nonce": nonce()})).status_code == 403


class FakeProxy:
    def __init__(self):
        self.calls = []

    async def call(self, operation, body):
        self.calls.append((operation, body))
        return {"operation": operation, "result": "<script>unsafe collected source</script>"}, 200


@pytest.fixture
def ui():
    sessions, proxy, stopped = Sessions(), FakeProxy(), []
    state = {"instance_id": "a" * 32, "project_fp": "b" * 64,
             "build_id": "c" * 64, "ui_port": 8766, "backend_mode": "owned_ephemeral"}
    key = secrets.token_bytes(32)
    app = create_ui_app(port=8766, state=state, control_key=key, sessions=sessions, proxy=proxy,
                        get_status=lambda: {"status": "ready"}, shutdown=lambda: stopped.append(True))
    with TestClient(app, base_url="http://127.0.0.1:8766", client=("127.0.0.1", 50000)) as client:
        code = sessions.issue()
        response = client.post("/ui/api/session", json={"code": code},
                               headers={"Origin": "http://127.0.0.1:8766"})
        assert response.status_code == 200
        token = response.json()["session"]
        yield client, sessions, proxy, stopped, state, key, code, token


def auth(ui):
    return {"Origin": "http://127.0.0.1:8766", "X-LRC-Session": ui[-1]}


@pytest.mark.parametrize("headers,expected", [
    ({}, 403), ({"Origin": "null"}, 403),
    ({"Origin": "http://evil.example"}, 403),
    ({"Origin": "http://127.0.0.1:8766"}, 401),
    ({"Origin": "http://127.0.0.1:8766", "X-LRC-Session": "wrong"}, 401),
])
def test_ui_session_and_same_origin_required(ui, headers, expected):
    assert ui[0].post("/ui/api/status", json={}, headers=headers).status_code == expected


def test_ui_bootstrap_replay_and_security_headers(ui):
    client, _, proxy, _, _, _, code, _ = ui
    assert client.post("/ui/api/session", json={"code": code}, headers=auth(ui)).status_code == 401
    assert client.get("/", headers={"Host": "evil.example"}).status_code == 421
    assert client.get("/ui/api/status", headers=auth(ui)).status_code == 403
    response = client.post("/ui/api/search_archive", json={"query": "source"}, headers=auth(ui))
    assert response.status_code == 200 and proxy.calls == [("search_archive", {"query": "source"})]
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert response.headers["referrer-policy"] == "no-referrer"
    assert "set-cookie" not in response.headers
    for path in ("/docs", "/openapi.json", "/static/../state.json", "/ui/control.key"):
        assert client.get(path).status_code == 404
    assert client.post("/ui/api/status", content="x" * 65537,
                       headers=auth(ui) | {"Content-Type": "application/json"}).status_code == 413
    assert client.post("/ui/api/status", content="{}", headers=auth(ui)).status_code == 415
    assert client.post("/ui/api/status", content="{{", headers=auth(ui) | {
        "Content-Type": "application/json"}).status_code == 400


def test_native_control_signature_replay_and_browser_rejection(ui):
    client, sessions, _, stopped, state, key, _, _ = ui
    challenge = nonce()
    response = client.get("/ui/control/proof", params={"nonce": challenge})
    assert response.json()["proof"] == sign(key, "control-proof", control_proof_payload(state, challenge))
    assert client.get("/ui/control/proof", params={"nonce": nonce()}, headers=auth(ui)).status_code == 403
    import time
    body = {"action": "open", "nonce": nonce(), "timestamp": int(time.time()),
            "instance_id": state["instance_id"], "client_build": state["build_id"]}
    headers = {"X-LRC-Control": sign(key, "control-request", body)}
    assert client.post("/ui/control/request", json=body).status_code == 401
    assert client.post("/ui/control/request", json=body, headers=headers).status_code == 200
    assert len(sessions.codes) == 1
    assert client.post("/ui/control/request", json=body, headers=headers).status_code == 401
    assert not stopped


def test_ui_shutdown_only_after_remote_disconnect_confirmation(ui):
    client, _, _, stopped, state, *_ = ui
    state["backend_mode"] = "owned_8765"
    assert client.post("/ui/api/shutdown", json={}, headers=auth(ui)).status_code == 409
    assert not stopped
    assert client.post("/ui/api/shutdown", json={"confirm_remote_disconnect": True}, headers=auth(ui)).status_code == 200
    assert stopped == [True]


def test_ui_unexpected_errors_are_bounded_json_with_security_headers(ui, monkeypatch):
    async def broken(_operation, _body):
        raise RuntimeError("not-for-display " + TOKEN)

    monkeypatch.setattr(ui[2], "call", broken)
    response = ui[0].post("/ui/api/search_archive", json={"query": "source"}, headers=auth(ui))
    assert response.status_code == 500 and TOKEN not in response.text
    assert "error" in response.json()
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]


def test_static_ui_never_executes_collected_markup(ui):
    script = ui[0].get("/app.js").text
    for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
        assert forbidden not in script
    assert "textContent" in script
    assert TOKEN not in ui[0].get("/").text


async def test_proxy_fixed_path_headers_and_validation():
    calls = []

    def handler(request):
        calls.append(request)
        assert str(request.url) == "http://127.0.0.1:8765/api/archive/read"
        assert request.headers["authorization"] == "Bearer " + TOKEN
        assert "origin" not in request.headers and "referer" not in request.headers
        return httpx.Response(200, json={"markdown": "preserved source"})

    proxy = OperationProxy(8765, TOKEN, Redactor([TOKEN]), transport=httpx.MockTransport(handler))
    try:
        data, status = await proxy.call("read_archive", {"url": "https://example.org/paper"})
        assert status == 200 and data["markdown"] == "preserved source"
        for op, params in (("../health", {}), ("read_archive", {"url": "https://example.org", "upstream": "http://evil.example"})):
            with pytest.raises(ProxyError):
                await proxy.call(op, params)
        assert len(calls) == 1
    finally:
        await proxy.aclose()


@pytest.mark.parametrize("kind", ["redirect", "secret", "too_large", "invalid_json"])
async def test_proxy_limits_and_secret_non_disclosure(kind):
    calls = []

    def handler(request):
        calls.append(request)
        if kind == "redirect":
            return httpx.Response(307, headers={"Location": "http://127.0.0.1:9999/"})
        if kind == "secret":
            return httpx.Response(200, json={"body": TOKEN})
        if kind == "too_large":
            return httpx.Response(200, content=b" " * (4 * 1024 * 1024 + 1))
        return httpx.Response(200, content=b"{{")

    proxy = OperationProxy(8765, TOKEN, Redactor([TOKEN]), transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(ProxyError) as caught:
            await proxy.call("read_archive", {"url": "https://example.org/paper"})
        assert TOKEN not in str(caught.value) and len(calls) == 1
    finally:
        await proxy.aclose()


def test_sessions_expiry_replay_capacity_and_no_plaintext_index():
    now = [0.0]
    sessions = Sessions(clock=lambda: now[0], maximum=2)
    code = sessions.issue()
    assert code not in sessions.codes
    token = sessions.consume(code)
    assert sessions.consume(code) is None and sessions.authorized(token)
    second = sessions.consume(sessions.issue())
    assert sessions.authorized(second)
    third = sessions.consume(sessions.issue())
    assert sessions.authorized(third) and sessions.authorized(second)
    assert not sessions.authorized(token)
    now[0] = 8 * 3600
    assert not sessions.authorized(token)
    new_code = sessions.issue()
    now[0] += 120
    assert sessions.consume(new_code) is None
