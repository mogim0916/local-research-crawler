"""Synthetic tab-session capacity and in-flight request protections."""

import asyncio
import secrets

import httpx
import pytest

from local_crawler.desktop.verified_transport import ProxyError
from local_crawler.desktop.session import SessionCapacityError, Sessions, _digest
from local_crawler.desktop.ui_app import create_ui_app


def test_seventeenth_icon_open_gets_a_new_session_instead_of_lockout():
    sessions = Sessions()
    opened = [sessions.consume(sessions.issue()) for _ in range(17)]
    assert all(opened)
    assert not sessions.authorized(opened[0])
    assert all(sessions.authorized(token) for token in opened[1:])
    assert len(sessions.sessions) == 16


def test_recently_used_tab_survives_lru_eviction():
    now = [0.0]
    sessions = Sessions(clock=lambda: now[0], maximum=2)
    first = sessions.consume(sessions.issue())
    now[0] += 1
    second = sessions.consume(sessions.issue())
    now[0] += 1
    assert sessions.authorized(first)
    newest = sessions.consume(sessions.issue())
    assert sessions.authorized(first) and sessions.authorized(newest)
    assert not sessions.authorized(second)


def test_all_busy_retains_one_use_code_until_capacity_is_available():
    sessions = Sessions(maximum=1)
    token = sessions.consume(sessions.issue())
    code = sessions.issue()
    with sessions.pin(token) as accepted:
        assert accepted
        with sessions.pin(token):
            assert sessions.sessions[_digest(token)].active_requests == 2
            with pytest.raises(SessionCapacityError):
                sessions.consume(code)
        assert sessions.sessions[_digest(token)].active_requests == 1
        assert sessions.consume("invalid") is None
    replacement = sessions.consume(code)
    assert replacement and not sessions.authorized(token)
    assert sessions.consume(code) is None


def test_expiration_does_not_remove_in_flight_session_or_refresh_absolute_ttl():
    now = [0.0]
    sessions = Sessions(clock=lambda: now[0], maximum=1)
    token = sessions.consume(sessions.issue())
    with sessions.pin(token):
        now[0] = 24 * 3600 + 1
        code = sessions.issue()
        assert _digest(token) in sessions.sessions
        assert not sessions.authorized(token)
        with pytest.raises(SessionCapacityError):
            sessions.consume(code)
    assert not sessions.authorized(token)
    assert _digest(token) not in sessions.sessions
    assert sessions.consume(code)


def test_idle_sessions_and_bootstrap_codes_still_expire():
    now = [0.0]
    sessions = Sessions(clock=lambda: now[0], maximum=1)
    token = sessions.consume(sessions.issue())
    code = sessions.issue()
    now[0] = 120
    assert sessions.consume(code) is None
    now[0] = 8 * 3600
    assert not sessions.authorized(token)
    assert not sessions.sessions


def app_for(sessions, proxy):
    return create_ui_app(port=8766, state={"instance_id": "a" * 32, "build_id": "b" * 64},
                         control_key=secrets.token_bytes(32), sessions=sessions, proxy=proxy,
                         get_status=lambda: {"status": "ready"}, shutdown=lambda: None)


def headers(token=None):
    return {"Origin": "http://127.0.0.1:8766", **({"X-LRC-Session": token} if token else {})}


class BlockingProxy:
    def __init__(self):
        self.entered = asyncio.Queue()
        self.release = asyncio.Event()
        self.active = 0
        self.maximum_active = 0

    async def call(self, operation, body):
        self.active += 1
        self.maximum_active = max(self.maximum_active, self.active)
        self.entered.put_nowait(body.get("n"))
        try:
            await self.release.wait()
            return {"status": "ok"}, 200
        finally:
            self.active -= 1


@pytest.mark.asyncio
async def test_ui_repeated_open_lru_flow_and_invalid_old_tab_reopens():
    sessions = Sessions()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app_for(sessions, BlockingProxy()),
                                client=("127.0.0.1", 1)), base_url="http://127.0.0.1:8766") as client:
        tokens = []
        for _ in range(17):
            response = await client.post("/ui/api/session", json={"code": sessions.issue()}, headers=headers())
            assert response.status_code == 200
            tokens.append(response.json()["session"])
        assert (await client.post("/ui/api/status", json={}, headers=headers(tokens[0]))).status_code == 401
        assert (await client.post("/ui/api/status", json={}, headers=headers(tokens[-1]))).status_code == 200


@pytest.mark.asyncio
async def test_ui_busy_capacity_409_retains_code_and_active_request():
    sessions, proxy = Sessions(maximum=1), BlockingProxy()
    token = sessions.consume(sessions.issue())
    transport = httpx.ASGITransport(app_for(sessions, proxy), client=("127.0.0.1", 1))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8766") as client:
        task = asyncio.create_task(client.post("/ui/api/search_archive", json={}, headers=headers(token)))
        try:
            await asyncio.wait_for(proxy.entered.get(), 2)
            code = sessions.issue()
            busy = await client.post("/ui/api/session", json={"code": code}, headers=headers())
            assert busy.status_code == 409
            assert "작업" in busy.json()["error"] and "만료" not in busy.json()["error"]
            assert sessions.authorized(token)
            invalid = await client.post("/ui/api/session", json={"code": "invalid"}, headers=headers())
            assert invalid.status_code == 401
            proxy.release.set()
            assert (await asyncio.wait_for(task, 2)).status_code == 200
            retry = await client.post("/ui/api/session", json={"code": code}, headers=headers())
            assert retry.status_code == 200
            assert not sessions.authorized(token)
        finally:
            proxy.release.set()
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_lru_churn_cannot_reset_in_flight_per_session_concurrency_gate():
    sessions, proxy = Sessions(maximum=2), BlockingProxy()
    token = sessions.consume(sessions.issue())
    sessions.consume(sessions.issue())  # idle tab to replace repeatedly
    transport = httpx.ASGITransport(app_for(sessions, proxy), client=("127.0.0.1", 1))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8766") as client:
        tasks = [asyncio.create_task(client.post("/ui/api/search_archive", json={"n": i}, headers=headers(token)))
                 for i in range(3)]
        try:
            for _ in tasks:
                await asyncio.wait_for(proxy.entered.get(), 2)
            for _ in range(20):
                opened = await client.post("/ui/api/session", json={"code": sessions.issue()}, headers=headers())
                assert opened.status_code == 200
                new_token = opened.json()["session"]
                assert (await client.post("/ui/api/status", json={}, headers=headers(new_token))).status_code == 200
            fourth = await client.post("/ui/api/search_archive", json={}, headers=headers(token))
            assert fourth.status_code == 429
            assert sessions.sessions[_digest(token)].active_requests == 3
            assert proxy.maximum_active == 3
            proxy.release.set()
            assert all(response.status_code == 200 for response in await asyncio.wait_for(asyncio.gather(*tasks), 2))
            assert sessions.sessions[_digest(token)].active_requests == 0
        finally:
            proxy.release.set()
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_cancelled_and_failed_operations_release_session_pin():
    sessions, proxy = Sessions(maximum=1), BlockingProxy()
    token = sessions.consume(sessions.issue())
    transport = httpx.ASGITransport(app_for(sessions, proxy), client=("127.0.0.1", 1))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8766") as client:
        task = asyncio.create_task(client.post("/ui/api/search_archive", json={}, headers=headers(token)))
        await asyncio.wait_for(proxy.entered.get(), 2)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert sessions.sessions[_digest(token)].active_requests == 0

        async def broken(_operation, _body):
            raise ProxyError("synthetic failure", 502)

        proxy.call = broken
        failed = await client.post("/ui/api/search_archive", json={}, headers=headers(token))
        assert failed.status_code == 502
        assert sessions.sessions[_digest(token)].active_requests == 0
        malformed = await client.post("/ui/api/status", content="{", headers=headers(token) | {"Content-Type": "application/json"})
        assert malformed.status_code == 400
        assert sessions.sessions[_digest(token)].active_requests == 0
        assert sessions.consume(sessions.issue())
