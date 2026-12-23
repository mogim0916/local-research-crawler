"""Tests for safe, non-blocking Firecrawl v2 webhook validation and delivery."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import sqlite3
import time
from pathlib import Path

import httpx
import pytest

from local_crawler.webhooks import (
    ALL_WEBHOOK_EVENTS,
    WebhookDispatcher,
    build_webhook_payload,
    sign_payload,
    validate_webhook_config,
    validate_webhook_destination,
)


def _resolver(mapping: dict[str, list[str]]):
    async def lookup(host: str, _port: int) -> list[str]:
        if host not in mapping:
            raise OSError(f"unknown host {host}")
        return list(mapping[host])
    return lookup


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def test_validate_webhook_config_accepts_valid_korean_metadata_and_headers():
    cfg = validate_webhook_config({
        "url": "https://hooks.example.com:8443/cb?utm_source=test&keep=1",
        "headers": {"Authorization": "Bearer tok-123", "X-Custom": "abc"},
        "metadata": {"환경": "테스트", "count": 3, "nested": {"ok": True}},
        "events": ["started", "page", "completed"],
    })
    assert cfg.url == "https://hooks.example.com:8443/cb?keep=1"
    assert cfg.headers == (("Authorization", "Bearer tok-123"), ("X-Custom", "abc"))
    assert cfg.metadata == {"환경": "테스트", "count": 3, "nested": {"ok": True}}
    assert cfg.events == frozenset({"started", "page", "completed"})
    summary = cfg.safe_summary()
    assert "tok-123" not in json.dumps(summary)
    assert summary["headerNames"] == ["Authorization", "X-Custom"]


@pytest.mark.parametrize("bad_header", [
    "Connection",
    "connection",
    "Keep-Alive",
    "Proxy-Authenticate",
    "Proxy-Authorization",
    "TE",
    "Trailer",
    "Trailers",
    "Transfer-Encoding",
    "Upgrade",
    "Host",
    "host",
    "Content-Length",
    "content-length",
    "Content-Type",
    "User-Agent",
    "X-Firecrawl-Event",
    "X-Firecrawl-Signature",
])
def test_validate_webhook_config_refuses_forbidden_headers(bad_header: str):
    with pytest.raises(ValueError, match="does not allow"):
        validate_webhook_config({"url": "https://hooks.example.com/cb", "headers": {bad_header: "x"}})


@pytest.mark.parametrize("bad_payload", [
    "not-a-dict",
    {},
    {"url": ""},
    {"url": "ftp://hooks.example.com/cb"},
    {"url": "javascript:alert(1)"},
    {"url": "https://user:pass@hooks.example.com/cb"},
    {"url": "https://hooks.example.com/\r\nbad"},
    {"url": "https://hooks.example.com/" + "a" * 5000},
    {"url": "https://hooks.example.com/cb", "unknown": 1},
    {"url": "https://hooks.example.com/cb", "headers": {"X-A": "ok\r\nEvil: 1"}},
    {"url": "https://hooks.example.com/cb", "headers": {"X-A": "한글"}},
    {"url": "https://hooks.example.com/cb", "headers": {"X-Dup": "1", "x-dup": "2"}},
    {"url": "https://hooks.example.com/cb", "headers": {"Bad Name": "1"}},
    {"url": "https://hooks.example.com/cb", "headers": {f"X-H-{i}": "v" for i in range(33)}},
    {"url": "https://hooks.example.com/cb", "headers": {"X-Big": "a" * 4097}},
    {"url": "https://hooks.example.com/cb", "metadata": "not-an-object"},
    {"url": "https://hooks.example.com/cb", "metadata": {"x": float("nan")}},
    {"url": "https://hooks.example.com/cb", "metadata": {"x": float("inf")}},
    {"url": "https://hooks.example.com/cb", "metadata": {"big": "x" * 70_000}},
    {"url": "https://hooks.example.com/cb", "events": []},
    {"url": "https://hooks.example.com/cb", "events": ["unknown"]},
    {"url": "https://hooks.example.com/cb", "events": "started"},
])
def test_validate_webhook_config_rejects_malformed_inputs(bad_payload):
    with pytest.raises(ValueError):
        validate_webhook_config(bad_payload)


def test_validate_webhook_config_rejects_deeply_nested_metadata():
    node: dict = {"leaf": 1}
    for _ in range(15):
        node = {"n": node}
    with pytest.raises(ValueError, match="depth"):
        validate_webhook_config({"url": "https://hooks.example.com/cb", "metadata": node})


def test_build_webhook_payload_truncates_oversized_data():
    event_type, body = build_webhook_payload(
        kind="batch",
        event="page",
        job_id="job-1",
        success=True,
        data=({"markdown": "가" * 5000},),
        metadata={"tag": "큰문서"},
        max_bytes=512,
    )
    assert event_type == "batch_scrape.page"
    parsed = json.loads(body.decode("utf-8"))
    assert parsed["truncated"] is True
    assert parsed["data"] == []
    assert parsed["metadata"] == {"tag": "큰문서"}
    assert "warning" in parsed


# ---------------------------------------------------------------------------
# SSRF, DNS pinning, rebinding, redirects
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("ip", [
    "127.0.0.1",
    "10.0.0.5",
    "172.16.0.1",
    "192.168.1.20",
    "169.254.169.254",
    "::1",
    "::ffff:127.0.0.1",
    "64:ff9b::127.0.0.1",
    "64:ff9b:1::1",
    "2002:7f00:0001::",
    "2001:0000::",
    "224.0.0.1",
])
def test_validate_webhook_destination_blocks_non_public_ips(ip: str):
    async def run():
        with pytest.raises(ValueError):
            await validate_webhook_destination(
                "https://hooks.example.com/cb",
                resolver=_resolver({"hooks.example.com": [ip]}),
            )
    asyncio.run(run())


def test_validate_webhook_destination_blocks_mixed_public_and_private_and_empty():
    async def run():
        with pytest.raises(ValueError):
            await validate_webhook_destination(
                "https://hooks.example.com/cb",
                resolver=_resolver({"hooks.example.com": ["93.184.216.34", "10.0.0.1"]}),
            )
        with pytest.raises(ValueError):
            await validate_webhook_destination(
                "https://hooks.example.com/cb",
                resolver=_resolver({"hooks.example.com": []}),
            )
    asyncio.run(run())


def test_dns_pinning_signature_and_korean_idn():
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"ok": True})

    async def run():
        secret = "local-webhook-secret-123"
        transport = httpx.MockTransport(handler)
        dispatcher = WebhookDispatcher(
            secret=secret,
            resolver=_resolver({"xn--bj0bj06e.example": ["93.184.216.34"], "hooks.example.com": ["93.184.216.34"]}),
            transport=transport,
            retry_delays=(0.0, 0.0, 0.0),
        )
        cfg = validate_webhook_config({
            "url": "https://한글.example:8443/hook",
            "headers": {"Authorization": "Bearer custom-abc"},
            "metadata": {"출처": "한국어"},
        })
        assert dispatcher.enqueue(
            kind="crawl", event="page", job_id="j1", config=cfg,
            success=True, data=({"markdown": "# 안녕하세요"},),
        )
        assert await dispatcher.wait_idle(timeout_seconds=3.0)
        await dispatcher.aclose()

        assert len(captured) == 1
        req = captured[0]
        assert req.url.host == "93.184.216.34"
        assert req.url.port == 8443
        assert req.headers["host"] == "xn--bj0bj06e.example:8443"
        assert req.extensions["sni_hostname"] == "xn--bj0bj06e.example"
        assert req.headers["authorization"] == "Bearer custom-abc"
        assert req.headers["x-firecrawl-event"] == "crawl.page"
        expected_sig = "sha256=" + hmac.new(secret.encode("utf-8"), req.content, hashlib.sha256).hexdigest()
        assert req.headers["x-firecrawl-signature"] == expected_sig
        assert sign_payload(req.content, secret) == expected_sig
        body = json.loads(req.content.decode("utf-8"))
        assert body == {
            "success": True,
            "type": "crawl.page",
            "id": "j1",
            "data": [{"markdown": "# 안녕하세요"}],
            "metadata": {"출처": "한국어"},
        }

    asyncio.run(run())


def test_dns_rebinding_stops_retry_immediately():
    calls = 0
    resolve_count = 0

    async def rebinding_resolver(_host: str, _port: int) -> list[str]:
        nonlocal resolve_count
        resolve_count += 1
        return ["93.184.216.34"] if resolve_count == 1 else ["127.0.0.1"]

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(503)

    async def run():
        dispatcher = WebhookDispatcher(
            resolver=rebinding_resolver,
            transport=httpx.MockTransport(handler),
            retry_delays=(0.0, 0.0, 0.0),
        )
        cfg = validate_webhook_config({"url": "https://rebind.example/hook"})
        dispatcher.enqueue(kind="crawl", event="completed", job_id="reb", config=cfg, success=True)
        assert await dispatcher.wait_idle(timeout_seconds=3.0)
        await dispatcher.aclose()

        assert calls == 1
        assert resolve_count == 2
        attempt = dispatcher.recent_attempts[-1]
        assert attempt.status == "failed"
        assert attempt.error_code == "non_public_destination"
        assert attempt.attempts == 2

    asyncio.run(run())


@pytest.mark.parametrize("code", [301, 302, 307, 308])
def test_redirects_are_never_followed_or_retried(code: int):
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(code, headers={"Location": "http://127.0.0.1/internal"})

    async def run():
        dispatcher = WebhookDispatcher(
            resolver=_resolver({"hooks.example.com": ["93.184.216.34"]}),
            transport=httpx.MockTransport(handler),
            retry_delays=(0.0, 0.0, 0.0),
        )
        cfg = validate_webhook_config({"url": "https://hooks.example.com/cb"})
        dispatcher.enqueue(kind="crawl", event="started", job_id="redir", config=cfg, success=True)
        assert await dispatcher.wait_idle(timeout_seconds=3.0)
        await dispatcher.aclose()

        assert calls == 1
        attempt = dispatcher.recent_attempts[-1]
        assert attempt.status == "failed"
        assert attempt.error_code == "redirect_blocked"
        assert attempt.status_code == code
        assert attempt.attempts == 1

    asyncio.run(run())


# ---------------------------------------------------------------------------
# Ordering, retries, timeouts, queue bounds, secrets
# ---------------------------------------------------------------------------

def test_per_job_ordering_and_cross_job_concurrency():
    events_seen: list[tuple[str, str]] = []
    job_a_started = asyncio.Event()
    release_job_a = asyncio.Event()
    job_b_done = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        events_seen.append((payload["id"], payload["type"]))
        if payload["id"] == "job-a" and payload["type"] == "crawl.started":
            job_a_started.set()
            await release_job_a.wait()
        if payload["id"] == "job-b" and payload["type"] == "batch_scrape.completed":
            job_b_done.set()
        return httpx.Response(200)

    async def run():
        dispatcher = WebhookDispatcher(
            resolver=_resolver({"hooks.example.com": ["93.184.216.34"]}),
            transport=httpx.MockTransport(handler),
            max_concurrency=2,
            retry_delays=(0.0, 0.0, 0.0),
        )
        cfg = validate_webhook_config({"url": "https://hooks.example.com/cb"})
        for ev in ALL_WEBHOOK_EVENTS:
            if ev == "failed":
                continue
            dispatcher.enqueue(kind="crawl", event=ev, job_id="job-a", config=cfg, success=True)
        await asyncio.wait_for(job_a_started.wait(), timeout=2.0)

        for ev in ("started", "page", "completed"):
            dispatcher.enqueue(kind="batch", event=ev, job_id="job-b", config=cfg, success=True)
        # Job B must finish even while Job A is blocked on its first event.
        await asyncio.wait_for(job_b_done.wait(), timeout=2.0)
        release_job_a.set()
        assert await dispatcher.wait_idle(timeout_seconds=3.0)
        await dispatcher.aclose()

        assert [t for j, t in events_seen if j == "job-a"] == ["crawl.started", "crawl.page", "crawl.completed"]
        assert [t for j, t in events_seen if j == "job-b"] == [
            "batch_scrape.started", "batch_scrape.page", "batch_scrape.completed"
        ]

    asyncio.run(run())


def test_retries_three_times_then_succeeds_and_honors_retry_after():
    statuses = [500, 429, 408, 200]
    calls = 0
    delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        delays.append(delay)

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        code = statuses[calls]
        calls += 1
        hdrs = {"Retry-After": "999"} if code == 429 else {}
        return httpx.Response(code, headers=hdrs)

    async def run():
        dispatcher = WebhookDispatcher(
            resolver=_resolver({"hooks.example.com": ["93.184.216.34"]}),
            transport=httpx.MockTransport(handler),
            max_retries=3,
            retry_delays=(1.0, 2.0, 3.0),
            max_retry_after=5.0,
            sleep=fake_sleep,
        )
        cfg = validate_webhook_config({"url": "https://hooks.example.com/cb"})
        dispatcher.enqueue(kind="crawl", event="completed", job_id="r1", config=cfg, success=True)
        assert await dispatcher.wait_idle(timeout_seconds=3.0)
        await dispatcher.aclose()

        assert calls == 4
        assert delays == [1.0, 5.0, 3.0]
        assert dispatcher.recent_attempts[-1].status == "delivered"
        assert dispatcher.recent_attempts[-1].attempts == 4

    asyncio.run(run())


def test_retries_exhaust_and_permanent_4xx_does_not_retry():
    calls: dict[str, int] = {"500": 0, "404": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        kind = payload["id"]
        calls[kind] += 1
        return httpx.Response(int(kind))

    async def run():
        dispatcher = WebhookDispatcher(
            resolver=_resolver({"hooks.example.com": ["93.184.216.34"]}),
            transport=httpx.MockTransport(handler),
            max_retries=3,
            retry_delays=(0.0, 0.0, 0.0),
        )
        cfg = validate_webhook_config({"url": "https://hooks.example.com/cb"})
        dispatcher.enqueue(kind="crawl", event="failed", job_id="500", config=cfg, success=False, error="boom")
        dispatcher.enqueue(kind="crawl", event="failed", job_id="404", config=cfg, success=False, error="gone")
        assert await dispatcher.wait_idle(timeout_seconds=3.0)
        await dispatcher.aclose()

        assert calls == {"500": 4, "404": 1}

    asyncio.run(run())


def test_timeout_triggers_retry():
    calls = 0

    async def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            await asyncio.sleep(5.0)
        return httpx.Response(200)

    async def run():
        dispatcher = WebhookDispatcher(
            resolver=_resolver({"hooks.example.com": ["93.184.216.34"]}),
            transport=httpx.MockTransport(handler),
            timeout_seconds=0.1,
            max_retries=1,
            retry_delays=(0.0,),
        )
        cfg = validate_webhook_config({"url": "https://hooks.example.com/cb"})
        dispatcher.enqueue(kind="crawl", event="page", job_id="to", config=cfg, success=True)
        assert await dispatcher.wait_idle(timeout_seconds=3.0)
        await dispatcher.aclose()

        assert calls == 2
        assert dispatcher.recent_attempts[-1].status == "delivered"

    asyncio.run(run())


def test_bounded_queue_reserves_room_for_terminal_events():
    cfg = validate_webhook_config({"url": "https://hooks.example.com/cb"})
    dispatcher = WebhookDispatcher(
        resolver=_resolver({"hooks.example.com": ["93.184.216.34"]}),
        transport=httpx.MockTransport(lambda _r: httpx.Response(200)),
        max_queue=4,
        terminal_reserve=2,
    )
    # No running loop: items accumulate without executing.
    assert dispatcher.enqueue(kind="crawl", event="page", job_id="q", config=cfg, success=True) is True
    assert dispatcher.enqueue(kind="crawl", event="page", job_id="q", config=cfg, success=True) is True
    assert dispatcher.enqueue(kind="crawl", event="page", job_id="q", config=cfg, success=True) is False
    assert dispatcher.dropped_count == 1
    # Terminal events still fit in the reserved slots.
    assert dispatcher.enqueue(kind="crawl", event="completed", job_id="q", config=cfg, success=True) is True
    assert dispatcher.enqueue(kind="crawl", event="failed", job_id="q", config=cfg, success=False, error="x") is True
    assert dispatcher.enqueue(kind="crawl", event="failed", job_id="q", config=cfg, success=False, error="y") is False


def test_secrets_never_appear_in_logs(caplog: pytest.LogCaptureFixture):
    caplog.set_level(logging.DEBUG, logger="local_crawler.webhooks")
    secret = "hmac-top-secret-value-999"
    header_token = "bearer-header-secret-777"

    async def run():
        dispatcher = WebhookDispatcher(
            secret=secret,
            resolver=_resolver({"hooks.example.com": ["93.184.216.34"]}),
            transport=httpx.MockTransport(lambda _r: httpx.Response(500)),
            max_retries=1,
            retry_delays=(0.0,),
        )
        cfg = validate_webhook_config({
            "url": "https://hooks.example.com/cb",
            "headers": {"Authorization": f"Bearer {header_token}"},
        })
        dispatcher.enqueue(kind="crawl", event="completed", job_id="sec", config=cfg, success=True)
        assert await dispatcher.wait_idle(timeout_seconds=3.0)
        await dispatcher.aclose()

    asyncio.run(run())
    combined = caplog.text + repr(caplog.records)
    assert secret not in combined
    assert header_token not in combined


# ---------------------------------------------------------------------------
# Restart persistence for terminal events (headerless only)
# ---------------------------------------------------------------------------

def test_terminal_events_survive_restart_and_secret_headers_stay_memory_only(tmp_path: Path):
    outbox = tmp_path / "webhooks.db"
    cfg_plain = validate_webhook_config({"url": "https://hooks.example.com/plain", "metadata": {"m": 1}})
    cfg_secret = validate_webhook_config({
        "url": "https://hooks.example.com/secret",
        "headers": {"Authorization": "Bearer do-not-persist"},
    })

    # Enqueue outside an event loop to simulate process exit before delivery.
    first = WebhookDispatcher(outbox_path=outbox)
    assert first.persistent_terminal_events is True
    assert first.enqueue(kind="crawl", event="completed", job_id="persist-1", config=cfg_plain, success=True)
    assert first.enqueue(kind="batch", event="failed", job_id="persist-2", config=cfg_plain, success=False, error="err")
    assert first.enqueue(kind="crawl", event="completed", job_id="mem-only", config=cfg_secret, success=True)

    # Confirm plaintext header secret was never persisted to SQLite.
    with sqlite3.connect(outbox) as conn:
        rows = conn.execute("SELECT job_id, url, body FROM webhook_outbox").fetchall()
    assert {r[0] for r in rows} == {"persist-1", "persist-2"}
    assert b"do-not-persist" not in b"".join(r[2] for r in rows)

    # Insert an expired row to confirm cleanup on replay.
    with sqlite3.connect(outbox) as conn:
        conn.execute(
            "INSERT INTO webhook_outbox VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("old-ev", "old-job", "crawl", "completed", "crawl.completed",
             "https://hooks.example.com/old", b"{}", time.time() - 30 * 24 * 3600),
        )

    delivered: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        delivered.append(json.loads(request.content.decode("utf-8")))
        assert request.headers["x-firecrawl-signature"].startswith("sha256=")
        return httpx.Response(200)

    async def run_second():
        second = WebhookDispatcher(
            secret="restarted-secret",
            outbox_path=outbox,
            resolver=_resolver({"hooks.example.com": ["93.184.216.34"]}),
            transport=httpx.MockTransport(handler),
            retry_delays=(0.0,),
        )
        assert second.replay_pending() == 2
        assert await second.wait_idle(timeout_seconds=3.0)
        await second.aclose()

    asyncio.run(run_second())
    assert {d["id"] for d in delivered} == {"persist-1", "persist-2"}
    with sqlite3.connect(outbox) as conn:
        remaining = conn.execute("SELECT COUNT(*) FROM webhook_outbox").fetchone()[0]
    assert remaining == 0
