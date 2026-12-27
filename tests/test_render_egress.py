"""Tests for the pinned HTTP/CONNECT egress proxy (`render_egress.py`).

Uses raw TCP sockets against local loopback upstreams (connector injection redirects a
"public" IP to a local server) plus one Playwright test driving real Chrome through the
proxy with `bypass: "<-loopback>"`. No external internet access is required.
"""

from __future__ import annotations

import asyncio
import base64
import gc
import hashlib
import json
import struct
import time
from contextlib import suppress

import pytest

from local_crawler.render_contract import Egress, EgressSession
from local_crawler.render_egress import DEFAULT_ALLOWED_PORTS, EgressProxy, _default_connector

PUBLIC_IP = "93.184.216.34"
PUBLIC_IP_2 = "93.184.216.35"
PUBLIC_IPV6 = "2606:2800:220:1:248:1893:25c8:1946"


def basic_auth(username: str, password: str) -> bytes:
    token = base64.b64encode(f"{username}:{password}".encode("utf-8"))
    return b"Basic " + token


def proxy_port(session: EgressSession) -> int:
    assert session.server.startswith("http://127.0.0.1:")
    return int(session.server.rsplit(":", 1)[1])


async def open_proxy_socket(session: EgressSession) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    return await asyncio.open_connection("127.0.0.1", proxy_port(session))


async def read_http_response(
    reader: asyncio.StreamReader, *, expect_body: bool = True,
) -> tuple[int, dict[str, str], list[tuple[str, str]], bytes]:
    head = await reader.readuntil(b"\r\n\r\n")
    lines = head[:-4].split(b"\r\n")
    status = int(lines[0].split(b" ")[1])
    raw_headers: list[tuple[str, str]] = []
    headers: dict[str, str] = {}
    for line in lines[1:]:
        name, val = line.split(b":", 1)
        k = name.decode("latin-1").lower()
        v = val.strip().decode("latin-1")
        raw_headers.append((k, v))
        headers[k] = v
    body = b""
    if not expect_body or status in (204, 304) or 100 <= status < 200:
        return status, headers, raw_headers, body
    if headers.get("transfer-encoding", "").lower() == "chunked":
        chunks = []
        while True:
            size_line = await reader.readuntil(b"\r\n")
            size = int(size_line[:-2].split(b";", 1)[0], 16)
            if size == 0:
                await reader.readuntil(b"\r\n")
                break
            chunks.append(await reader.readexactly(size))
            assert await reader.readexactly(2) == b"\r\n"
        body = b"".join(chunks)
    elif "content-length" in headers:
        length = int(headers["content-length"])
        if length > 0:
            body = await reader.readexactly(length)
    return status, headers, raw_headers, body


async def send_raw(
    session: EgressSession, payload: bytes, *, read_body: bool = True,
) -> tuple[int, dict[str, str], bytes]:
    reader, writer = await open_proxy_socket(session)
    try:
        writer.write(payload)
        await writer.drain()
        if not read_body:
            head = await reader.readuntil(b"\r\n\r\n")
            lines = head[:-4].split(b"\r\n")
            status = int(lines[0].split(b" ")[1])
            headers = {}
            for line in lines[1:]:
                k, v = line.split(b":", 1)
                headers[k.decode("latin-1").lower()] = v.strip().decode("latin-1")
            return status, headers, b""
        status, headers, _, body = await read_http_response(reader)
        return status, headers, body
    finally:
        writer.close()
        with suppress(OSError):
            await asyncio.wait_for(writer.wait_closed(), 2.0)


async def start_local_server(handler):
    server = await asyncio.start_server(handler, host="127.0.0.1", port=0)
    port = server.sockets[0].getsockname()[1]
    return server, port


async def stop_server(server: asyncio.Server) -> None:
    server.close()
    with suppress(OSError, TimeoutError):
        await asyncio.wait_for(server.wait_closed(), 2.0)


def mapping_connector(route_map: dict[tuple[str, int], int], calls: list[tuple[str, int]] | None = None):
    async def connector(address: str, port: int):
        if calls is not None:
            calls.append((address, port))
        target_port = route_map.get((address, port))
        if target_port is None:
            raise OSError(f"Unmapped address: {address}:{port}")
        return await asyncio.open_connection("127.0.0.1", target_port)

    return connector


def make_http_upstream(responses=None):
    seen: list[dict] = []

    async def handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            lines = head[:-4].split(b"\r\n")
            method, target, version = lines[0].decode("latin-1").split(" ", 2)
            headers: list[tuple[str, str]] = []
            hmap: dict[str, str] = {}
            for line in lines[1:]:
                k, v = line.split(b":", 1)
                key = k.decode("latin-1").lower()
                val = v.strip().decode("latin-1")
                headers.append((key, val))
                hmap[key] = val
            body = b""
            if hmap.get("transfer-encoding", "").lower() == "chunked":
                parts = []
                while True:
                    sz_line = await reader.readuntil(b"\r\n")
                    sz = int(sz_line[:-2].split(b";", 1)[0], 16)
                    if sz == 0:
                        while True:
                            tr = await reader.readuntil(b"\r\n")
                            if tr == b"\r\n":
                                break
                        break
                    parts.append(await reader.readexactly(sz))
                    await reader.readexactly(2)
                body = b"".join(parts)
            elif "content-length" in hmap:
                cl = int(hmap["content-length"])
                if cl > 0:
                    body = await reader.readexactly(cl)
            req = {"method": method, "target": target, "version": version,
                   "headers": headers, "hmap": hmap, "body": body}
            seen.append(req)
            if callable(responses):
                raw = responses(req)
            elif responses is not None:
                raw = responses
            else:
                payload = json.dumps({"target": target, "host": hmap.get("host"), "body": body.decode("utf-8", "replace")}).encode("utf-8")
                raw = (
                    b"HTTP/1.1 200 OK\r\nContent-Type: application/json; charset=utf-8\r\n"
                    + f"Content-Length: {len(payload)}\r\n".encode("ascii")
                    + b"\r\n"
                    + payload
                )
            if isinstance(raw, tuple):
                # Allow scripted partial writes/closes.
                writer.write(raw[0])
                await writer.drain()
            else:
                writer.write(raw)
                await writer.drain()
        except (asyncio.IncompleteReadError, OSError):
            pass
        finally:
            writer.close()
            with suppress(OSError):
                await asyncio.wait_for(writer.wait_closed(), 2.0)

    return handler, seen


async def wait_for_idle(proxy: EgressProxy, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while proxy.active_connections > 0 and time.monotonic() < deadline:
        await asyncio.sleep(0.01)
    assert proxy.active_connections == 0, f"Leaked connections: {proxy.active_connections}"


def test_default_allowed_ports_policy():
    assert {80, 443} <= DEFAULT_ALLOWED_PORTS
    for forbidden in (21, 22, 23, 25, 53, 110, 143, 445, 465, 587, 993, 995, 3306, 3389, 5432, 6379, 9200, 11211, 27017):
        assert forbidden not in DEFAULT_ALLOWED_PORTS


@pytest.mark.parametrize("kwargs", [
    {"allowed_ports": []},
    {"allowed_ports": [0]},
    {"allowed_ports": [65536]},
    {"allowed_ports": [True]},
    {"allowed_ports": "80"},
    {"max_head_bytes": 0},
    {"max_head_bytes": True},
    {"max_header_count": 0},
    {"max_connections": 0},
    {"max_connections_per_session": 0},
    {"max_request_body_bytes": 0},
    {"connect_timeout": 0},
    {"connect_timeout": float("inf")},
    {"resolve_timeout": float("nan")},
    {"head_timeout": -1},
    {"idle_timeout": False},
    {"dns_cache_ttl": -0.1},
    {"max_cache_entries": -1},
])
def test_constructor_rejects_invalid_limits(kwargs):
    with pytest.raises(ValueError):
        EgressProxy(**kwargs)


async def test_protocol_lazy_start_and_lifecycle():
    proxy = EgressProxy()
    e: Egress = proxy  # structural check
    assert proxy.server == ""
    await proxy.aclose()
    await proxy.aclose()  # idempotent
    with pytest.raises(RuntimeError, match="closed"):
        await e.open_session(max_total_bytes=1024)

    proxy2 = EgressProxy()
    try:
        s1, s2 = await asyncio.gather(
            proxy2.open_session(max_total_bytes=1024),
            proxy2.open_session(max_total_bytes=2048),
        )
        es: EgressSession = s1
        assert es.server == s2.server
        assert es.server.startswith("http://127.0.0.1:")
        assert s1.username != s2.username and s1.password != s2.password
        assert len(s1.username) >= 32 and len(s1.password) >= 40
        assert s1.username not in repr(s1) and s1.password not in repr(s1)
        assert s1.username not in repr(proxy2)
        with pytest.raises(ValueError):
            await proxy2.open_session(max_total_bytes=0)
        with pytest.raises(ValueError):
            await proxy2.open_session(max_total_bytes=True)
        # Returned refused mapping is a copy.
        r = s1.refused
        assert r == {}
    finally:
        await proxy2.aclose()


# ---- authentication & session isolation -------------------------------------------------

async def test_auth_required_and_constant_time_rejection():
    resolved: list[str] = []
    connected: list[tuple[str, int]] = []

    async def resolver(host, port):
        resolved.append(host)
        return [PUBLIC_IP]

    async def connector(addr, port):
        connected.append((addr, port))
        raise OSError("should not connect")

    async with EgressProxy(resolver=resolver, connector=connector) as proxy:
        session = await proxy.open_session(max_total_bytes=10_000)
        bad_headers = [
            b"",
            b"Proxy-Authorization: Digest foo=bar\r\n",
            b"Proxy-Authorization: Basic !!!notbase64!!!\r\n",
            b"Proxy-Authorization: Basic " + base64.b64encode(b"\xff\xfe:pw") + b"\r\n",
            b"Proxy-Authorization: Basic " + base64.b64encode(b"nocolon") + b"\r\n",
            b"Proxy-Authorization: Basic " + base64.b64encode(f"{session.username}:wrong".encode()) + b"\r\n",
            b"Proxy-Authorization: Basic " + base64.b64encode(f"wrong:{session.password}".encode()) + b"\r\n",
            (
                b"Proxy-Authorization: " + basic_auth(session.username, session.password) + b"\r\n"
                b"Proxy-Authorization: " + basic_auth(session.username, session.password) + b"\r\n"
            ),
            # Private target without auth must return 407, never reveal policy.
            b"",
        ]
        for idx, hdr in enumerate(bad_headers):
            target = b"http://127.0.0.1/secret" if idx == len(bad_headers) - 1 else b"http://public.test/a?secret=123"
            req = b"GET " + target + b" HTTP/1.1\r\nHost: public.test\r\n" + hdr + b"\r\n"
            status, headers, body = await send_raw(session, req)
            assert status == 407
            assert "basic" in headers.get("proxy-authenticate", "").lower()
            assert body == b""
            assert b"secret" not in body
        assert proxy.refused["auth_failed"] == len(bad_headers)
        assert resolved == [] and connected == []
        assert session.refused == {}
        await wait_for_idle(proxy)


async def test_credentials_invalidated_and_tunnels_closed_after_session_aclose():
    async def echo_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            while data := await reader.read(4096):
                writer.write(data)
                await writer.drain()
        except OSError:
            pass
        finally:
            writer.close()
            with suppress(OSError):
                await asyncio.wait_for(writer.wait_closed(), 2.0)

    upstream, uport = await start_local_server(echo_handler)
    async def resolver(host, port):
        return [PUBLIC_IP]

    try:
        async with EgressProxy(
            resolver=resolver,
            connector=mapping_connector({(PUBLIC_IP, 443): uport}),
        ) as proxy:
            s1 = await proxy.open_session(max_total_bytes=100_000)
            s2 = await proxy.open_session(max_total_bytes=100_000)
            auth1 = basic_auth(s1.username, s1.password)
            auth2 = basic_auth(s2.username, s2.password)

            r1, w1 = await open_proxy_socket(s1)
            r2, w2 = await open_proxy_socket(s2)
            for r, w, a in ((r1, w1, auth1), (r2, w2, auth2)):
                w.write(b"CONNECT echo.test:443 HTTP/1.1\r\nHost: echo.test:443\r\nProxy-Authorization: " + a + b"\r\n\r\n")
                await w.drain()
                assert b"200 Connection Established" in await r.readuntil(b"\r\n\r\n")

            w1.write(b"ping1")
            w2.write(b"ping2")
            await asyncio.gather(w1.drain(), w2.drain())
            assert await r1.readexactly(5) == b"ping1"
            assert await r2.readexactly(5) == b"ping2"

            # Close session 1: tunnel 1 must close, tunnel 2 stays alive.
            await s1.aclose()
            assert await asyncio.wait_for(r1.read(10), 2.0) == b""
            w2.write(b"still-alive")
            await w2.drain()
            assert await asyncio.wait_for(r2.readexactly(11), 2.0) == b"still-alive"

            # Reusing s1 credentials fails with 407.
            status, _, _ = await send_raw(
                s1,
                b"CONNECT echo.test:443 HTTP/1.1\r\nHost: echo.test:443\r\nProxy-Authorization: " + auth1 + b"\r\n\r\n",
            )
            assert status == 407

            w1.close()
            w2.close()
            with suppress(OSError):
                await asyncio.wait_for(w1.wait_closed(), 2.0)
                await asyncio.wait_for(w2.wait_closed(), 2.0)
            await s2.aclose()
            await wait_for_idle(proxy)
    finally:
        await stop_server(upstream)


async def test_session_switch_on_keep_alive_refused():
    handler, _ = make_http_upstream()
    upstream, uport = await start_local_server(handler)

    async def resolver(host, port):
        return [PUBLIC_IP]

    try:
        async with EgressProxy(
            resolver=resolver,
            connector=mapping_connector({(PUBLIC_IP, 80): uport}),
        ) as proxy:
            s1 = await proxy.open_session(max_total_bytes=100_000)
            s2 = await proxy.open_session(max_total_bytes=100_000)
            r, w = await open_proxy_socket(s1)
            try:
                w.write(
                    b"GET http://a.test/1 HTTP/1.1\r\nHost: a.test\r\n"
                    b"Proxy-Authorization: " + basic_auth(s1.username, s1.password) + b"\r\n\r\n"
                )
                await w.drain()
                status, _, _, _ = await read_http_response(r)
                assert status == 200
                w.write(
                    b"GET http://a.test/2 HTTP/1.1\r\nHost: a.test\r\n"
                    b"Proxy-Authorization: " + basic_auth(s2.username, s2.password) + b"\r\n\r\n"
                )
                await w.drain()
                status, _, _, _ = await read_http_response(r)
                assert status == 407
            finally:
                w.close()
                with suppress(OSError):
                    await asyncio.wait_for(w.wait_closed(), 2.0)
            await wait_for_idle(proxy)
    finally:
        await stop_server(upstream)


# ---- DNS pinning, rebinding, IPv4 preference, fallback ----------------------------------

async def test_rebinding_resolver_pinned_once_and_caught_on_next_request():
    handler, seen = make_http_upstream()
    upstream, uport = await start_local_server(handler)
    connect_calls: list[tuple[str, int]] = []
    resolve_calls = 0

    async def rebind_resolver(host, port):
        nonlocal resolve_calls
        resolve_calls += 1
        return [PUBLIC_IP] if resolve_calls == 1 else ["127.0.0.1"]

    try:
        async with EgressProxy(
            resolver=rebind_resolver,
            connector=mapping_connector({(PUBLIC_IP, 80): uport}, connect_calls),
        ) as proxy:
            session = await proxy.open_session(max_total_bytes=100_000)
            auth = basic_auth(session.username, session.password)
            req = b"GET http://rebind.test/x HTTP/1.1\r\nHost: rebind.test\r\nProxy-Authorization: " + auth + b"\r\n\r\n"
            status1, _, _ = await send_raw(session, req)
            assert status1 == 200
            assert resolve_calls == 1
            assert connect_calls == [(PUBLIC_IP, 80)]

            # Default dns_cache_ttl=0.0 resolves fresh and blocks the rebound private IP.
            status2, _, _ = await send_raw(session, req)
            assert status2 == 403
            assert resolve_calls == 2
            assert connect_calls == [(PUBLIC_IP, 80)]
            assert session.refused["non_public"] == 1
            assert len(seen) == 1
            await wait_for_idle(proxy)
    finally:
        await stop_server(upstream)


async def test_positive_dns_cache_pins_per_session_and_respects_lru():
    handler, _ = make_http_upstream()
    upstream, uport = await start_local_server(handler)
    connect_calls: list[tuple[str, int]] = []
    counts: dict[str, int] = {}

    async def resolver(host, port):
        counts[host] = counts.get(host, 0) + 1
        if counts[host] == 1:
            return [PUBLIC_IP]
        return ["127.0.0.1"]

    try:
        async with EgressProxy(
            resolver=resolver,
            connector=mapping_connector({(PUBLIC_IP, 80): uport}, connect_calls),
            dns_cache_ttl=10.0,
            max_cache_entries=1,
        ) as proxy:
            s1 = await proxy.open_session(max_total_bytes=100_000)
            s2 = await proxy.open_session(max_total_bytes=100_000)
            a1 = basic_auth(s1.username, s1.password)
            a2 = basic_auth(s2.username, s2.password)
            req_a = b"GET http://a.test/ HTTP/1.1\r\nHost: a.test\r\nProxy-Authorization: " + a1 + b"\r\n\r\n"
            req_b = b"GET http://b.test/ HTTP/1.1\r\nHost: b.test\r\nProxy-Authorization: " + a1 + b"\r\n\r\n"
            assert (await send_raw(s1, req_a))[0] == 200
            # Cached in s1: still hits PUBLIC_IP without re-resolving.
            assert (await send_raw(s1, req_a))[0] == 200
            assert counts["a.test"] == 1
            # Separate session s2 resolves fresh and sees private IP.
            assert (await send_raw(s2, b"GET http://a.test/ HTTP/1.1\r\nHost: a.test\r\nProxy-Authorization: " + a2 + b"\r\n\r\n"))[0] == 403
            assert s2.refused["non_public"] == 1
            # Inserting b.test evicts a.test from s1's 1-entry cache.
            assert (await send_raw(s1, req_b))[0] == 200
            counts["a.test"] = 1
            assert (await send_raw(s1, req_a))[0] == 403
            await wait_for_idle(proxy)
    finally:
        await stop_server(upstream)


async def test_ipv4_preferred_and_fallback_only_to_checked_addresses():
    handler, _ = make_http_upstream()
    upstream, uport = await start_local_server(handler)
    resolve_calls = 0
    connect_calls: list[tuple[str, int]] = []

    async def resolver(host, port):
        nonlocal resolve_calls
        resolve_calls += 1
        return [PUBLIC_IPV6, PUBLIC_IP, PUBLIC_IP_2]

    try:
        # PUBLIC_IP fails, falls back to PUBLIC_IP_2 (IPv4 preferred over PUBLIC_IPV6).
        async with EgressProxy(
            resolver=resolver,
            connector=mapping_connector({(PUBLIC_IP_2, 80): uport}, connect_calls),
        ) as proxy:
            session = await proxy.open_session(max_total_bytes=100_000)
            req = (
                b"GET http://multi.test/ HTTP/1.1\r\nHost: multi.test\r\n"
                b"Proxy-Authorization: " + basic_auth(session.username, session.password) + b"\r\n\r\n"
            )
            status, _, _ = await send_raw(session, req)
            assert status == 200
            assert resolve_calls == 1
            assert connect_calls == [(PUBLIC_IP, 80), (PUBLIC_IP_2, 80)]
            await wait_for_idle(proxy)
    finally:
        await stop_server(upstream)


@pytest.mark.parametrize("bad_result", [
    [],
    "93.184.216.34",
    OSError("nxdomain"),
    ValueError("bad"),
    asyncio.TimeoutError(),
])
async def test_resolver_failures_report_dns_error(bad_result):
    async def resolver(host, port):
        if isinstance(bad_result, BaseException):
            raise bad_result
        return bad_result

    async with EgressProxy(resolver=resolver) as proxy:
        session = await proxy.open_session(max_total_bytes=10_000)
        req = (
            b"GET http://fail.test/ HTTP/1.1\r\nHost: fail.test\r\n"
            b"Proxy-Authorization: " + basic_auth(session.username, session.password) + b"\r\n\r\n"
        )
        status, _, _ = await send_raw(session, req)
        assert status == 502
        assert session.refused["dns_error"] == 1
        await wait_for_idle(proxy)


async def test_connect_timeout_reports_504():
    async def resolver(host, port):
        return [PUBLIC_IP]

    async def slow_connector(addr, port):
        await asyncio.sleep(5)

    async with EgressProxy(resolver=resolver, connector=slow_connector, connect_timeout=0.05) as proxy:
        session = await proxy.open_session(max_total_bytes=10_000)
        req = (
            b"CONNECT slow.test:443 HTTP/1.1\r\nHost: slow.test:443\r\n"
            b"Proxy-Authorization: " + basic_auth(session.username, session.password) + b"\r\n\r\n"
        )
        status, _, _ = await send_raw(session, req)
        assert status == 504
        assert session.refused["connect_failed"] == 1
        await wait_for_idle(proxy)


# ---- refused addresses, odd spellings, IDN, ports ---------------------------------------

@pytest.mark.parametrize("addresses", [
    ["127.0.0.1"], ["10.0.0.1"], ["172.16.0.5"], ["192.168.1.1"], ["169.254.169.254"],
    ["100.64.0.1"], ["0.0.0.0"], ["224.0.0.1"], ["240.0.0.1"], ["192.0.2.1"],
    ["::"], ["::1"], ["fe80::1"], ["fc00::1"], ["fd12::1"], ["ff02::1"],
    ["::ffff:127.0.0.1"], ["::ffff:93.184.216.34"],
    ["2002:5db8:d822::1"], ["2001:0000:4136:e378:8000:63bf:3fff:fdd2"],
    ["64:ff9b::93.184.216.34"], ["64:ff9b:1::1"],
    ["fe80::1%eth0"], [PUBLIC_IP, "10.0.0.2"], [PUBLIC_IP, "0177.0.0.1"],
    [PUBLIC_IP, "2130706433"], [PUBLIC_IP, "::ffff:93.184.216.34"],
])
async def test_mixed_or_non_public_dns_answers_are_refused(addresses):
    connected = []

    async def resolver(host, port):
        return addresses

    async def connector(addr, port):
        connected.append((addr, port))
        raise AssertionError("must not connect")

    async with EgressProxy(resolver=resolver, connector=connector) as proxy:
        session = await proxy.open_session(max_total_bytes=10_000)
        req = (
            b"GET http://evil.test/ HTTP/1.1\r\nHost: evil.test\r\n"
            b"Proxy-Authorization: " + basic_auth(session.username, session.password) + b"\r\n\r\n"
        )
        status, _, _ = await send_raw(session, req)
        assert status == 403
        assert session.refused["non_public"] == 1
        assert connected == []
        await wait_for_idle(proxy)


@pytest.mark.parametrize("authority,expected_status,expected_reason", [
    ("127.0.0.1", 403, "non_public"),
    ("169.254.169.254", 403, "non_public"),
    ("100.64.0.1", 403, "non_public"),
    ("224.0.0.1", 403, "non_public"),
    ("0.0.0.0", 403, "non_public"),
    ("localhost", 403, "non_public"),
    ("api.localhost", 403, "non_public"),
    ("[::1]", 403, "non_public"),
    ("[::ffff:127.0.0.1]", 403, "non_public"),
    ("[::ffff:93.184.216.34]", 403, "non_public"),
    ("[2002:5db8:d822::1]", 403, "non_public"),
    ("[2001:0000:4136:e378:8000:63bf:3fff:fdd2]", 403, "non_public"),
    ("[64:ff9b::93.184.216.34]", 403, "non_public"),
    ("[64:ff9b:1::1]", 403, "non_public"),
    # Odd IP spellings & malformed authorities
    ("2130706433", 400, "invalid_host"),
    ("1572395042", 400, "invalid_host"),
    ("0x7f000001", 400, "invalid_host"),
    ("0x5db8d822", 400, "invalid_host"),
    ("017700000001", 400, "invalid_host"),
    ("0177.0.0.1", 400, "invalid_host"),
    ("93.184.216.034", 400, "invalid_host"),
    ("93.184.216.0x22", 400, "invalid_host"),
    ("127.1", 400, "invalid_host"),
    ("127.0.1", 400, "invalid_host"),
    ("93.12113954", 400, "invalid_host"),
    ("127.0.0.1.", 400, "invalid_host"),
    ("93.184.216.34.", 400, "invalid_host"),
    ("example.com.", 400, "invalid_host"),
    (".example.com", 400, "invalid_host"),
    ("example..com", 400, "invalid_host"),
    ("[93.184.216.34]", 400, "invalid_host"),
    ("[127.0.0.1]", 400, "invalid_host"),
    ("[example.com]", 400, "invalid_host"),
    ("[]", 400, "invalid_host"),
    ("[::1", 400, "invalid_host"),
    ("::1]", 400, "invalid_host"),
    ("[fe80::1%25eth0]", 400, "invalid_host"),
    ("[fe80::1%eth0]", 400, "invalid_host"),
    ("2606:2800:220:1:248:1893:25c8:1946", 400, "invalid_host"),
    ("user:pw@public.test", 400, "invalid_host"),
    ("@public.test", 400, "invalid_host"),
    ("public.test@127.0.0.1", 400, "invalid_host"),
    ("127.0.0.1\\@public.test", 400, "invalid_host"),
    ("%31%32%37.0.0.1", 400, "invalid_host"),
    ("", 400, "invalid_host"),
    (":80", 400, "invalid_host"),
    ("public.test:", 400, "invalid_host"),
    ("public.test:080", 400, "invalid_host"),
    ("public.test:0", 400, "invalid_host"),
    ("public.test:65536", 400, "invalid_host"),
    # IDN spoofing & invalid punycode
    ("１２７.０.０.１", 400, "invalid_host"),
    ("127。0。0。1", 400, "invalid_host"),
    ("¹²⁷.0.0.1", 400, "invalid_host"),
    ("127.0.0.①", 400, "invalid_host"),
    ("pub\u202elic.test", 400, "invalid_host"),
    ("xn--99999999.test", 400, "invalid_host"),
])
async def test_bad_and_non_public_authorities_are_refused(authority, expected_status, expected_reason):
    async def resolver(host, port):
        return [PUBLIC_IP]

    async def connector(addr, port):
        raise AssertionError("must not connect")

    async with EgressProxy(resolver=resolver, connector=connector) as proxy:
        session = await proxy.open_session(max_total_bytes=10_000)
        raw_auth = authority.encode("utf-8")
        req = (
            b"GET http://" + raw_auth + b"/path HTTP/1.1\r\n"
            b"Host: " + raw_auth + b"\r\n"
            b"Proxy-Authorization: " + basic_auth(session.username, session.password) + b"\r\n\r\n"
        )
        status, _, _ = await send_raw(session, req)
        assert status == expected_status, f"authority={authority!r} got {status}"
        assert session.refused[expected_reason] == 1
        await wait_for_idle(proxy)


async def test_public_ip_literals_and_idn_consistency():
    handler, seen = make_http_upstream()
    upstream, uport = await start_local_server(handler)
    resolved: list[str] = []
    connect_calls: list[tuple[str, int]] = []

    async def resolver(host, port):
        resolved.append(host)
        return [PUBLIC_IP]

    try:
        async with EgressProxy(
            resolver=resolver,
            connector=mapping_connector(
                {(PUBLIC_IP, 80): uport, (PUBLIC_IPV6, 80): uport},
                connect_calls,
            ),
        ) as proxy:
            session = await proxy.open_session(max_total_bytes=100_000)
            auth = basic_auth(session.username, session.password)

            # Public IPv4 and bracketed IPv6 literals skip DNS and pin directly.
            s1, _, _ = await send_raw(
                session,
                f"GET http://{PUBLIC_IP}/v4 HTTP/1.1\r\nHost: {PUBLIC_IP}\r\n".encode()
                + b"Proxy-Authorization: " + auth + b"\r\n\r\n",
            )
            s2, _, _ = await send_raw(
                session,
                f"GET http://[{PUBLIC_IPV6}]/v6 HTTP/1.1\r\nHost: [{PUBLIC_IPV6}]\r\n".encode()
                + b"Proxy-Authorization: " + auth + b"\r\n\r\n",
            )
            assert s1 == 200 and s2 == 200
            assert resolved == []
            assert connect_calls == [(PUBLIC_IP, 80), (PUBLIC_IPV6, 80)]

            # Korean IDN and its punycode normalize identically.
            puny = "한글.test".encode("idna")
            s3, _, _ = await send_raw(
                session,
                b"GET http://" + "한글.test".encode("utf-8") + b"/ko HTTP/1.1\r\n"
                b"Host: " + puny + b"\r\n"
                b"Proxy-Authorization: " + auth + b"\r\n\r\n",
            )
            assert s3 == 200
            assert resolved == [puny.decode("ascii")]
            assert seen[-1]["hmap"]["host"] == puny.decode("ascii")
            await wait_for_idle(proxy)
    finally:
        await stop_server(upstream)


@pytest.mark.parametrize("port", [22, 25, 53, 445, 587, 3306, 5432, 6379, 8888, 27017])
async def test_disallowed_ports_refused_for_http_and_connect(port):
    async def resolver(host, port):
        raise AssertionError("must not resolve disallowed port")

    async with EgressProxy(resolver=resolver) as proxy:
        session = await proxy.open_session(max_total_bytes=10_000)
        auth = basic_auth(session.username, session.password)
        for req in (
            f"CONNECT pub.test:{port} HTTP/1.1\r\nHost: pub.test:{port}\r\n".encode()
            + b"Proxy-Authorization: " + auth + b"\r\n\r\n",
            f"GET http://pub.test:{port}/ HTTP/1.1\r\nHost: pub.test:{port}\r\n".encode()
            + b"Proxy-Authorization: " + auth + b"\r\n\r\n",
        ):
            status, _, _ = await send_raw(session, req)
            assert status == 403
        assert session.refused["port_not_allowed"] == 2
        await wait_for_idle(proxy)


@pytest.mark.parametrize("target", [
    b"https://pub.test/", b"ftp://pub.test/", b"ws://pub.test/", b"file:///etc/passwd",
    b"/origin-form", b"*", b"http://pub.test/a#frag",
])
async def test_invalid_http_request_targets_refused(target):
    async with EgressProxy() as proxy:
        session = await proxy.open_session(max_total_bytes=10_000)
        req = (
            b"GET " + target + b" HTTP/1.1\r\nHost: pub.test\r\n"
            b"Proxy-Authorization: " + basic_auth(session.username, session.password) + b"\r\n\r\n"
        )
        status, _, _ = await send_raw(session, req)
        assert status == 400
        assert session.refused["malformed_request"] == 1
        await wait_for_idle(proxy)


# ---- CONNECT tunnel, SNI independence, half-close ---------------------------------------

async def test_connect_sni_does_not_change_pinned_destination_and_half_close_works():
    received_bytes = bytearray()
    connect_calls: list[tuple[str, int]] = []

    async def upstream_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            data = await reader.read()
            received_bytes.extend(data)
            writer.write(b"server-reply-after-eof")
            await writer.drain()
        finally:
            writer.close()
            with suppress(OSError):
                await asyncio.wait_for(writer.wait_closed(), 2.0)

    upstream, uport = await start_local_server(upstream_handler)

    async def resolver(host, port):
        assert host == "pinned.test"
        return [PUBLIC_IP]

    try:
        async with EgressProxy(
            resolver=resolver,
            connector=mapping_connector({(PUBLIC_IP, 443): uport}, connect_calls),
        ) as proxy:
            session = await proxy.open_session(max_total_bytes=100_000)
            r, w = await open_proxy_socket(session)
            try:
                # Send CONNECT plus pipelined bytes with a fake TLS-like SNI string.
                w.write(
                    b"CONNECT pinned.test:443 HTTP/1.1\r\nHost: pinned.test:443\r\n"
                    b"Proxy-Authorization: " + basic_auth(session.username, session.password) + b"\r\n\r\n"
                    b"\x16\x03\x01SNI=evil.internal.test"
                )
                await w.drain()
                resp = await r.readuntil(b"\r\n\r\n")
                assert resp.startswith(b"HTTP/1.1 200 Connection Established")
                # Half-close client write side; upstream response must still arrive.
                w.write_eof()
                reply = await asyncio.wait_for(r.read(), 2.0)
                assert reply == b"server-reply-after-eof"
                assert bytes(received_bytes) == b"\x16\x03\x01SNI=evil.internal.test"
                assert connect_calls == [(PUBLIC_IP, 443)]
                assert session.bytes_received == len(b"server-reply-after-eof")
                assert session.bytes_sent == len(b"\x16\x03\x01SNI=evil.internal.test")
            finally:
                w.close()
                with suppress(OSError):
                    await asyncio.wait_for(w.wait_closed(), 2.0)
            await wait_for_idle(proxy)
    finally:
        await stop_server(upstream)


@pytest.mark.parametrize("extra", [
    b"Content-Length: 5\r\n",
    b"Transfer-Encoding: chunked\r\n",
])
async def test_connect_rejects_request_body_framing(extra):
    async with EgressProxy() as proxy:
        session = await proxy.open_session(max_total_bytes=10_000)
        req = (
            b"CONNECT pub.test:443 HTTP/1.1\r\nHost: pub.test:443\r\n"
            + extra
            + b"Proxy-Authorization: " + basic_auth(session.username, session.password) + b"\r\n\r\n"
        )
        status, _, _ = await send_raw(session, req)
        assert status == 400
        assert session.refused["request_smuggling"] == 1
        await wait_for_idle(proxy)


# ---- plain HTTP semantics & header stripping --------------------------------------------

async def test_keep_alive_multiple_targets_bodies_no_body_and_header_stripping():
    korean_text = "한국어 본문과 특수 문자 — 테스트 12345"
    korean_bytes = korean_text.encode("utf-8")

    def responder(req):
        target = req["target"]
        if target == "/a":
            return (
                b"HTTP/1.1 200 OK\r\n"
                b"Content-Length: " + str(len(korean_bytes)).encode("ascii") + b"\r\n"
                b"Set-Cookie: a=1\r\nSet-Cookie: b=2\r\n"
                b"Connection: keep-alive, X-Upstream-Hop\r\n"
                b"X-Upstream-Hop: drop-me\r\n"
                b"Proxy-Authenticate: Basic realm=evil\r\n"
                b"Keep-Alive: timeout=5\r\n"
                b"Upgrade: h2c\r\n"
                b"\r\n" + korean_bytes
            )
        if target == "/chunked":
            return (
                b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
                b"5;ext=1\r\nhello\r\n6\r\n world\r\n0\r\nX-Trailer: dropped\r\n\r\n"
            )
        if target == "/head":
            return b"HTTP/1.1 200 OK\r\nContent-Length: 99999\r\n\r\n"
        if target == "/204":
            return b"HTTP/1.1 204 No Content\r\nContent-Length: 5\r\n\r\n"
        if target == "/304":
            return b"HTTP/1.1 304 Not Modified\r\nETag: \"v1\"\r\n\r\n"
        if target == "/early":
            return (
                b"HTTP/1.1 103 Early Hints\r\nLink: <a>\r\n\r\n"
                b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok"
            )
        if target == "/eof":
            return b"HTTP/1.1 200 OK\r\n\r\neof-body"
        if target.startswith("/upload"):
            return (
                b"HTTP/1.1 200 OK\r\nContent-Length: " + str(len(req["body"])).encode("ascii") + b"\r\n\r\n"
                + req["body"]
            )
        return b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n"

    handler, seen = make_http_upstream(responder)
    upstream, uport = await start_local_server(handler)

    async def resolver(host, port):
        return [PUBLIC_IP] if host == "a.test" else [PUBLIC_IP_2]

    try:
        async with EgressProxy(
            resolver=resolver,
            connector=mapping_connector({(PUBLIC_IP, 80): uport, (PUBLIC_IP_2, 80): uport}),
        ) as proxy:
            session = await proxy.open_session(max_total_bytes=200_000)
            auth = basic_auth(session.username, session.password)
            r, w = await open_proxy_socket(session)
            try:
                # 1. Target a.test with Korean response and hop-by-hop headers stripped.
                w.write(
                    b"GET http://a.test/a HTTP/1.1\r\nHost: a.test\r\n"
                    b"Proxy-Authorization: " + auth + b"\r\n"
                    b"Proxy-Connection: keep-alive\r\n"
                    b"Connection: X-Client-Hop\r\n"
                    b"X-Client-Hop: secret\r\n"
                    b"TE: trailers\r\n"
                    b"Upgrade: websocket\r\n\r\n"
                )
                await w.drain()
                st, hdrs, raw_hdrs, body = await read_http_response(r)
                assert st == 200 and body == korean_bytes
                assert [v for k, v in raw_hdrs if k == "set-cookie"] == ["a=1", "b=2"]
                for stripped in ("x-upstream-hop", "proxy-authenticate", "keep-alive", "upgrade"):
                    assert stripped not in hdrs
                up_hdrs = seen[-1]["hmap"]
                assert up_hdrs["connection"] == "close"
                for stripped in ("proxy-authorization", "proxy-connection", "x-client-hop", "te", "upgrade"):
                    assert stripped not in up_hdrs

                # 2. Target b.test chunked response.
                w.write(b"GET http://b.test/chunked HTTP/1.1\r\nHost: b.test\r\nProxy-Authorization: " + auth + b"\r\n\r\n")
                await w.drain()
                st, hdrs, _, body = await read_http_response(r)
                assert st == 200 and body == b"hello world"

                # 3. HEAD / 204 / 304 / 103 Early Hints on same keep-alive socket.
                w.write(b"HEAD http://a.test/head HTTP/1.1\r\nHost: a.test\r\nProxy-Authorization: " + auth + b"\r\n\r\n")
                await w.drain()
                st, hdrs, _, body = await read_http_response(r, expect_body=False)
                assert st == 200 and hdrs["content-length"] == "99999" and body == b""

                w.write(b"GET http://b.test/204 HTTP/1.1\r\nHost: b.test\r\nProxy-Authorization: " + auth + b"\r\n\r\n")
                await w.drain()
                st, hdrs, _, body = await read_http_response(r)
                assert st == 204 and "content-length" not in hdrs and body == b""

                w.write(b"GET http://a.test/304 HTTP/1.1\r\nHost: a.test\r\nProxy-Authorization: " + auth + b"\r\n\r\n")
                await w.drain()
                st, hdrs, _, body = await read_http_response(r)
                assert st == 304 and hdrs["etag"] == '"v1"' and body == b""

                w.write(b"GET http://b.test/early HTTP/1.1\r\nHost: b.test\r\nProxy-Authorization: " + auth + b"\r\n\r\n")
                await w.drain()
                st, hdrs, _, body = await read_http_response(r)
                assert st == 200 and body == b"ok"

                # 4. Chunked POST request with extension and trailer.
                w.write(
                    b"POST http://a.test/upload HTTP/1.1\r\nHost: a.test\r\n"
                    b"Transfer-Encoding: chunked\r\n"
                    b"Proxy-Authorization: " + auth + b"\r\n\r\n"
                    b"3;foo=bar\r\nabc\r\n2\r\nde\r\n0\r\nX-Tr: 1\r\n\r\n"
                )
                await w.drain()
                st, _, _, body = await read_http_response(r)
                assert st == 200 and body == b"abcde"

                w.write(b"POST http://a.test/upload HTTP/1.1\r\nHost: a.test\r\nProxy-Authorization: " + auth
                        + b"\r\nContent-Length: 5\r\n\r\na\x00bcd")
                await w.drain()
                st, _, _, body = await read_http_response(r)
                assert st == 200 and body == b"a\x00bcd"
                assert [v for k, v in seen[-1]["headers"] if k == "content-length"] == ["5"]

                # 5. EOF-delimited body closes client socket.
                w.write(b"GET http://a.test/eof HTTP/1.1\r\nHost: a.test\r\nProxy-Authorization: " + auth + b"\r\n\r\n")
                await w.drain()
                st, hdrs, _, _ = await read_http_response(r)
                assert st == 200 and hdrs["connection"] == "close"
                assert await r.read() == b"eof-body"
            finally:
                w.close()
                with suppress(OSError):
                    await asyncio.wait_for(w.wait_closed(), 2.0)

            # 6. HTTP/1.0 without Host and receiving decoded chunked response.
            r10, w10 = await open_proxy_socket(session)
            try:
                w10.write(b"GET http://a.test/chunked HTTP/1.0\r\nProxy-Authorization: " + auth + b"\r\n\r\n")
                await w10.drain()
                head = await r10.readuntil(b"\r\n\r\n")
                assert head.startswith(b"HTTP/1.0 200")
                assert b"transfer-encoding" not in head.lower()
                assert await r10.read() == b"hello world"
            finally:
                w10.close()
                with suppress(OSError):
                    await asyncio.wait_for(w10.wait_closed(), 2.0)

            await wait_for_idle(proxy)
    finally:
        await stop_server(upstream)


async def test_expect_100_continue_and_417():
    handler, seen = make_http_upstream()
    upstream, uport = await start_local_server(handler)

    async def resolver(host, port):
        return [PUBLIC_IP]

    try:
        async with EgressProxy(
            resolver=resolver,
            connector=mapping_connector({(PUBLIC_IP, 80): uport}),
        ) as proxy:
            session = await proxy.open_session(max_total_bytes=100_000)
            auth = basic_auth(session.username, session.password)

            # Valid Expect: 100-continue receives 100 before sending body.
            r, w = await open_proxy_socket(session)
            try:
                w.write(
                    b"POST http://pub.test/up HTTP/1.1\r\nHost: pub.test\r\n"
                    b"Content-Length: 5\r\nExpect: 100-continue\r\n"
                    b"Proxy-Authorization: " + auth + b"\r\n\r\n"
                )
                await w.drain()
                cont = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 2.0)
                assert cont.startswith(b"HTTP/1.1 100 Continue")
                w.write(b"hello")
                await w.drain()
                st, _, _, body = await read_http_response(r)
                assert st == 200 and json.loads(body)["body"] == "hello"
                assert "expect" not in seen[-1]["hmap"]
            finally:
                w.close()
                with suppress(OSError):
                    await asyncio.wait_for(w.wait_closed(), 2.0)

            # Unknown Expect returns 417.
            st, _, _ = await send_raw(
                session,
                b"POST http://pub.test/up HTTP/1.1\r\nHost: pub.test\r\n"
                b"Content-Length: 0\r\nExpect: magic\r\n"
                b"Proxy-Authorization: " + auth + b"\r\n\r\n",
            )
            assert st == 417
            assert session.refused["unsupported_expectation"] == 1

            # Private target with Expect: 100-continue is refused without 100 Continue.
            st, _, _ = await send_raw(
                session,
                b"POST http://127.0.0.1/up HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                b"Content-Length: 5\r\nExpect: 100-continue\r\n"
                b"Proxy-Authorization: " + auth + b"\r\n\r\n",
            )
            assert st == 403
            await wait_for_idle(proxy)
    finally:
        await stop_server(upstream)


# ---- request smuggling, malformed requests, upstream violations -------------------------

@pytest.mark.parametrize("raw_builder,expected_status,expected_reason", [
    (lambda a: b"GET http://pub.test/ HTTP/1.1\r\nHost: pub.test\r\nContent-Length: 4\r\nTransfer-Encoding: chunked\r\nProxy-Authorization: " + a + b"\r\n\r\n", 400, "request_smuggling"),
    (lambda a: b"GET http://pub.test/ HTTP/1.1\r\nHost: pub.test\r\nContent-Length: 4\r\nContent-Length: 5\r\nProxy-Authorization: " + a + b"\r\n\r\n", 400, "request_smuggling"),
    (lambda a: b"GET http://pub.test/ HTTP/1.1\r\nHost: pub.test\r\nContent-Length: 4, 4\r\nProxy-Authorization: " + a + b"\r\n\r\n", 400, "request_smuggling"),
    (lambda a: b"GET http://pub.test/ HTTP/1.1\r\nHost: pub.test\r\nContent-Length: +5\r\nProxy-Authorization: " + a + b"\r\n\r\n", 400, "request_smuggling"),
    (lambda a: b"GET http://pub.test/ HTTP/1.1\r\nHost: pub.test\r\nTransfer-Encoding: gzip\r\nProxy-Authorization: " + a + b"\r\n\r\n", 400, "request_smuggling"),
    (lambda a: b"GET http://pub.test/ HTTP/1.1\r\nHost: pub.test\r\nTransfer-Encoding: chunked, chunked\r\nProxy-Authorization: " + a + b"\r\n\r\n", 400, "request_smuggling"),
    (lambda a: b"POST http://pub.test/ HTTP/1.0\r\nTransfer-Encoding: chunked\r\nProxy-Authorization: " + a + b"\r\n\r\n", 400, "request_smuggling"),
    (lambda a: b"GET http://pub.test/ HTTP/1.1\r\nHost: pub.test\r\nConnection: Host\r\nProxy-Authorization: " + a + b"\r\n\r\n", 400, "request_smuggling"),
    (lambda a: b"GET http://pub.test/ HTTP/1.1\r\nHost: pub.test\r\nConnection: Content-Length\r\nProxy-Authorization: " + a + b"\r\n\r\n", 400, "request_smuggling"),
    (lambda a: b"GET http://pub.test/ HTTP/1.1\r\nHost: evil.test\r\nProxy-Authorization: " + a + b"\r\n\r\n", 400, "host_mismatch"),
    (lambda a: b"GET http://pub.test/ HTTP/1.1\r\nHost: pub.test\r\nHost: pub.test\r\nProxy-Authorization: " + a + b"\r\n\r\n", 400, "host_mismatch"),
    (lambda a: b"GET http://pub.test/ HTTP/1.1\r\nProxy-Authorization: " + a + b"\r\n\r\n", 400, "host_mismatch"),
    # Bare LF, bare CR, obs-fold, NUL, bad header syntax, bad version.
    (lambda a: b"GET http://pub.test/ HTTP/1.1\nHost: pub.test\r\nProxy-Authorization: " + a + b"\r\n\r\n", 400, "malformed_request"),
    (lambda a: b"GET http://pub.test/ HTTP/1.1\r\nHost: pub.test\r\r\nProxy-Authorization: " + a + b"\r\n\r\n", 400, "malformed_request"),
    (lambda a: b"GET http://pub.test/ HTTP/1.1\r\nHost: pub.test\r\n cont\r\nProxy-Authorization: " + a + b"\r\n\r\n", 400, "malformed_request"),
    (lambda a: b"GET http://pub.test/ HTTP/1.1\r\nHost: pub.test\r\nX-Nul: a\x00b\r\nProxy-Authorization: " + a + b"\r\n\r\n", 400, "malformed_request"),
    (lambda a: b"GET http://pub.test/ HTTP/1.1\r\nHost : pub.test\r\nProxy-Authorization: " + a + b"\r\n\r\n", 400, "malformed_request"),
    (lambda a: b"GET  http://pub.test/ HTTP/1.1\r\nHost: pub.test\r\nProxy-Authorization: " + a + b"\r\n\r\n", 400, "malformed_request"),
    (lambda a: b"GET http://pub.test/ HTTP/2.0\r\nHost: pub.test\r\nProxy-Authorization: " + a + b"\r\n\r\n", 505, "unsupported_version"),
    (lambda a: b"PRI * HTTP/2.0\r\n\r\n", 505, "unsupported_version"),
])
async def test_smuggling_and_malformed_requests_refused(raw_builder, expected_status, expected_reason):
    async with EgressProxy() as proxy:
        session = await proxy.open_session(max_total_bytes=10_000)
        status, _, body = await send_raw(session, raw_builder(basic_auth(session.username, session.password)))
        assert status == expected_status
        assert body == b""
        # Pre-auth syntax errors belong to global refused; post-auth to session.
        total = session.refused.get(expected_reason, 0) + proxy.refused.get(expected_reason, 0)
        assert total == 1
        await wait_for_idle(proxy)


async def test_oversized_head_too_many_headers_and_body_cap():
    async with EgressProxy(max_head_bytes=512, max_header_count=5, max_request_body_bytes=100) as proxy:
        session = await proxy.open_session(max_total_bytes=10_000)
        auth = basic_auth(session.username, session.password)

        big_head = b"GET http://pub.test/ HTTP/1.1\r\nHost: pub.test\r\nX-Big: " + b"a" * 600 + b"\r\n\r\n"
        assert (await send_raw(session, big_head))[0] == 431
        assert proxy.refused["head_too_large"] == 1

        many = b"GET http://pub.test/ HTTP/1.1\r\nHost: pub.test\r\n" + b"".join(f"X-{i}: 1\r\n".encode() for i in range(6)) + b"\r\n"
        assert (await send_raw(session, many))[0] == 431
        assert proxy.refused["too_many_headers"] == 1

        big_body = (
            b"POST http://pub.test/ HTTP/1.1\r\nHost: pub.test\r\nContent-Length: 200\r\n"
            b"Proxy-Authorization: " + auth + b"\r\n\r\n"
        )
        assert (await send_raw(session, big_body))[0] == 413
        assert session.refused["request_too_large"] == 1
        await wait_for_idle(proxy)


@pytest.mark.parametrize("bad_response", [
    b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\nTransfer-Encoding: chunked\r\n\r\nhello",
    b"HTTP/1.1 200 OK\nContent-Length: 2\r\n\r\nok",
    b"HTTP/1.1 200 OK\r\nX-Leak: secret-upstream-detail\x00\r\n\r\n",
    b"HTTP/1.1 200 OK\r\nConnection: Content-Length\r\nContent-Length: 2\r\n\r\nok",
    b"HTTP/1.1 101 Switching Protocols\r\n\r\n",
    b"GARBAGE RESPONSE\r\n\r\n",
])
async def test_bad_upstream_responses_rejected_without_leaking_text(bad_response):
    handler, _ = make_http_upstream(bad_response)
    upstream, uport = await start_local_server(handler)

    async def resolver(host, port):
        return [PUBLIC_IP]

    try:
        async with EgressProxy(
            resolver=resolver,
            connector=mapping_connector({(PUBLIC_IP, 80): uport}),
        ) as proxy:
            session = await proxy.open_session(max_total_bytes=10_000)
            req = (
                b"GET http://pub.test/?token=supersecret HTTP/1.1\r\nHost: pub.test\r\n"
                b"Proxy-Authorization: " + basic_auth(session.username, session.password) + b"\r\n\r\n"
            )
            status, _, body = await send_raw(session, req)
            assert status == 502
            assert b"supersecret" not in body and b"secret-upstream-detail" not in body
            assert session.refused["bad_upstream"] == 1
            await wait_for_idle(proxy)
    finally:
        await stop_server(upstream)


async def test_truncated_upstream_response_closes_client_early():
    handler, _ = make_http_upstream((b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\nshort",))
    upstream, uport = await start_local_server(handler)

    async def resolver(host, port):
        return [PUBLIC_IP]

    try:
        async with EgressProxy(
            resolver=resolver,
            connector=mapping_connector({(PUBLIC_IP, 80): uport}),
        ) as proxy:
            session = await proxy.open_session(max_total_bytes=10_000)
            r, w = await open_proxy_socket(session)
            try:
                w.write(
                    b"GET http://pub.test/ HTTP/1.1\r\nHost: pub.test\r\n"
                    b"Proxy-Authorization: " + basic_auth(session.username, session.password) + b"\r\n\r\n"
                )
                await w.drain()
                await r.readuntil(b"\r\n\r\n")
                rest = await r.read()
                assert rest == b"short"
            finally:
                w.close()
                with suppress(OSError):
                    await asyncio.wait_for(w.wait_closed(), 2.0)
            await wait_for_idle(proxy)
    finally:
        await stop_server(upstream)


# ---- byte caps, limits, timeouts, backpressure, concurrency, leaks ----------------------

async def test_byte_caps_enforced_both_directions_and_exact_fit_allowed():
    async def tunnel_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            data = await reader.read(2000)
            writer.write(b"R" * len(data))
            await writer.drain()
        except OSError:
            pass
        finally:
            writer.close()
            with suppress(OSError):
                await asyncio.wait_for(writer.wait_closed(), 2.0)

    upstream, uport = await start_local_server(tunnel_handler)

    async def resolver(host, port):
        return [PUBLIC_IP]

    try:
        async with EgressProxy(
            resolver=resolver,
            connector=mapping_connector({(PUBLIC_IP, 443): uport}),
        ) as proxy:
            # Exact fit: 50 sent + 50 received = 100.
            s_exact = await proxy.open_session(max_total_bytes=100)
            r, w = await open_proxy_socket(s_exact)
            w.write(
                b"CONNECT t.test:443 HTTP/1.1\r\nHost: t.test:443\r\n"
                b"Proxy-Authorization: " + basic_auth(s_exact.username, s_exact.password) + b"\r\n\r\n"
            )
            await w.drain()
            await r.readuntil(b"\r\n\r\n")
            w.write(b"X" * 50)
            await w.drain()
            w.write_eof()
            assert await r.read() == b"R" * 50
            assert s_exact.bytes_total == 100 and s_exact.refused == {}
            w.close()
            with suppress(OSError):
                await asyncio.wait_for(w.wait_closed(), 2.0)

            # Over cap on upload (client->upstream).
            s_up = await proxy.open_session(max_total_bytes=100)
            r, w = await open_proxy_socket(s_up)
            w.write(
                b"CONNECT t.test:443 HTTP/1.1\r\nHost: t.test:443\r\n"
                b"Proxy-Authorization: " + basic_auth(s_up.username, s_up.password) + b"\r\n\r\n"
            )
            await w.drain()
            await r.readuntil(b"\r\n\r\n")
            w.write(b"U" * 500)
            await w.drain()
            assert await asyncio.wait_for(r.read(), 2.0) in (b"", b"R" * 100)
            assert s_up.bytes_total <= 100
            assert s_up.refused["total_bytes"] >= 1
            w.close()
            with suppress(OSError):
                await asyncio.wait_for(w.wait_closed(), 2.0)

            # Subsequent CONNECT after cap exhausted is refused immediately.
            st, _, _ = await send_raw(
                s_up,
                b"CONNECT t.test:443 HTTP/1.1\r\nHost: t.test:443\r\n"
                b"Proxy-Authorization: " + basic_auth(s_up.username, s_up.password) + b"\r\n\r\n",
            )
            assert st == 403

            # Over cap on download (upstream->client).
            s_down = await proxy.open_session(max_total_bytes=120)
            r, w = await open_proxy_socket(s_down)
            w.write(
                b"CONNECT t.test:443 HTTP/1.1\r\nHost: t.test:443\r\n"
                b"Proxy-Authorization: " + basic_auth(s_down.username, s_down.password) + b"\r\n\r\n"
            )
            await w.drain()
            await r.readuntil(b"\r\n\r\n")
            w.write(b"D" * 100)
            await w.drain()
            w.write_eof()
            got = await asyncio.wait_for(r.read(), 2.0)
            assert len(got) <= 20
            assert s_down.bytes_total <= 120
            assert s_down.refused["total_bytes"] >= 1
            w.close()
            with suppress(OSError):
                await asyncio.wait_for(w.wait_closed(), 2.0)

            await wait_for_idle(proxy)
    finally:
        await stop_server(upstream)


async def test_slow_loris_idle_timeout_one_way_stream_and_connection_limits():
    async def one_way_upstream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            for _ in range(5):
                writer.write(b"chunk")
                await writer.drain()
                await asyncio.sleep(0.06)
        except OSError:
            pass
        finally:
            writer.close()
            with suppress(OSError):
                await asyncio.wait_for(writer.wait_closed(), 2.0)

    upstream, uport = await start_local_server(one_way_upstream)

    async def resolver(host, port):
        return [PUBLIC_IP]

    try:
        async with EgressProxy(
            resolver=resolver,
            connector=mapping_connector({(PUBLIC_IP, 443): uport}),
            head_timeout=0.15,
            idle_timeout=0.18,
            max_connections_per_session=1,
            max_connections=2,
        ) as proxy:
            session = await proxy.open_session(max_total_bytes=100_000)
            auth = basic_auth(session.username, session.password)

            # Slow-loris partial request head hits head_timeout (408).
            r, w = await open_proxy_socket(session)
            w.write(b"GET http://pub.test/ HTTP/1.1\r\n")
            await w.drain()
            await asyncio.sleep(0.06)
            w.write(b"Host: ")
            await w.drain()
            st, _, _, _ = await read_http_response(r)
            assert st == 408
            assert proxy.refused["head_timeout"] == 1
            w.close()
            with suppress(OSError):
                await asyncio.wait_for(w.wait_closed(), 2.0)
            await wait_for_idle(proxy)

            # One-way streaming stays alive past idle_timeout (~0.30s > 0.18s).
            r, w = await open_proxy_socket(session)
            w.write(b"CONNECT s.test:443 HTTP/1.1\r\nHost: s.test:443\r\nProxy-Authorization: " + auth + b"\r\n\r\n")
            await w.drain()
            await r.readuntil(b"\r\n\r\n")

            # While tunnel 1 is active, session connection cap blocks tunnel 2 with 429.
            st2, _, _ = await send_raw(
                session,
                b"CONNECT s.test:443 HTTP/1.1\r\nHost: s.test:443\r\nProxy-Authorization: " + auth + b"\r\n\r\n",
            )
            assert st2 == 429
            assert session.refused["session_connection_limit"] == 1

            data = await asyncio.wait_for(r.read(), 2.0)
            assert data == b"chunk" * 5
            w.close()
            with suppress(OSError):
                await asyncio.wait_for(w.wait_closed(), 2.0)
            await wait_for_idle(proxy)

            # Truly idle tunnel is torn down with idle_timeout.
            silent_srv, silent_port = await start_local_server(lambda rd, wr: asyncio.sleep(5))
            try:
                async with EgressProxy(
                    resolver=resolver,
                    connector=mapping_connector({(PUBLIC_IP, 443): silent_port}),
                    idle_timeout=0.12,
                ) as proxy_idle:
                    s_idle = await proxy_idle.open_session(max_total_bytes=10_000)
                    ri, wi = await open_proxy_socket(s_idle)
                    wi.write(
                        b"CONNECT idle.test:443 HTTP/1.1\r\nHost: idle.test:443\r\n"
                        b"Proxy-Authorization: " + basic_auth(s_idle.username, s_idle.password) + b"\r\n\r\n"
                    )
                    await wi.drain()
                    await ri.readuntil(b"\r\n\r\n")
                    assert await asyncio.wait_for(ri.read(), 2.0) == b""
                    assert s_idle.refused["idle_timeout"] == 1
                    wi.close()
                    with suppress(OSError):
                        await asyncio.wait_for(wi.wait_closed(), 2.0)
                    await wait_for_idle(proxy_idle)
            finally:
                await stop_server(silent_srv)
    finally:
        await stop_server(upstream)


async def test_backpressure_cancellation_concurrency_and_no_leaks():
    big_payload = b"K" * (1024 * 1024)

    async def big_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            writer.write(big_payload)
            await writer.drain()
        except OSError:
            pass
        finally:
            writer.close()
            with suppress(OSError):
                await asyncio.wait_for(writer.wait_closed(), 2.0)

    upstream, uport = await start_local_server(big_handler)

    async def resolver(host, port):
        return [PUBLIC_IP]

    try:
        before_tasks = {t for t in asyncio.all_tasks() if not t.done()}
        async with EgressProxy(
            resolver=resolver,
            connector=mapping_connector({(PUBLIC_IP, 443): uport}),
        ) as proxy:
            # Backpressure: pause reading briefly while upstream writes 1 MiB.
            s_bp = await proxy.open_session(max_total_bytes=2 * 1024 * 1024)
            r, w = await open_proxy_socket(s_bp)
            w.write(
                b"CONNECT bp.test:443 HTTP/1.1\r\nHost: bp.test:443\r\n"
                b"Proxy-Authorization: " + basic_auth(s_bp.username, s_bp.password) + b"\r\n\r\n"
            )
            await w.drain()
            await r.readuntil(b"\r\n\r\n")
            await asyncio.sleep(0.1)
            received = await asyncio.wait_for(r.read(), 5.0)
            assert len(received) == len(big_payload) and s_bp.bytes_received == len(big_payload)
            w.close()
            with suppress(OSError):
                await asyncio.wait_for(w.wait_closed(), 2.0)

            # Mid-transfer cancellation & concurrent multi-session transfers.
            async def run_one(idx: int) -> None:
                sess = await proxy.open_session(max_total_bytes=2 * 1024 * 1024)
                try:
                    rd, wr = await open_proxy_socket(sess)
                    wr.write(
                        b"CONNECT c.test:443 HTTP/1.1\r\nHost: c.test:443\r\n"
                        b"Proxy-Authorization: " + basic_auth(sess.username, sess.password) + b"\r\n\r\n"
                    )
                    await wr.drain()
                    await rd.readuntil(b"\r\n\r\n")
                    if idx % 2 == 0:
                        await rd.read(16384)
                        wr.transport.abort()
                    else:
                        got = await rd.read()
                        assert len(got) == len(big_payload)
                        wr.close()
                        with suppress(OSError):
                            await asyncio.wait_for(wr.wait_closed(), 2.0)
                finally:
                    await sess.aclose()

            await asyncio.gather(*(run_one(i) for i in range(6)))
            # Explicitly cancel an in-flight proxy task via proxy.aclose().
            s_cancel = await proxy.open_session(max_total_bytes=100_000)
            rc, wc = await open_proxy_socket(s_cancel)
            wc.write(b"GET http://c.test/ HTTP/1.1\r\n")  # incomplete head held open
            await wc.drain()
            await asyncio.sleep(0.02)
            assert proxy.active_connections >= 1
            await proxy.aclose()
            assert proxy.active_connections == 0
            wc.close()
            with suppress(OSError):
                await asyncio.wait_for(wc.wait_closed(), 2.0)
    finally:
        await stop_server(upstream)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    gc.collect()
    after_tasks = {t for t in asyncio.all_tasks() if not t.done()}
    leaked = {
        t for t in (after_tasks - before_tasks)
        if "accept_coro" not in repr(t)
    }
    assert leaked == set()


# ---- real Chrome via Playwright ---------------------------------------------------------

def _make_ws_accept(key: str) -> str:
    magic = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
    return base64.b64encode(hashlib.sha1((key + magic).encode("ascii")).digest()).decode("ascii")


async def _ws_echo_server(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
    try:
        head = await reader.readuntil(b"\r\n\r\n")
        key = ""
        for line in head[:-4].split(b"\r\n")[1:]:
            k, v = line.split(b":", 1)
            if k.strip().lower() == b"sec-websocket-key":
                key = v.strip().decode("ascii")
        if not key:
            writer.write(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
            await writer.drain()
            return
        writer.write(
            b"HTTP/1.1 101 Switching Protocols\r\n"
            b"Upgrade: websocket\r\nConnection: Upgrade\r\n"
            b"Sec-WebSocket-Accept: " + _make_ws_accept(key).encode("ascii") + b"\r\n\r\n"
        )
        await writer.drain()
        # Read one masked text frame and echo it unmasked.
        header = await reader.readexactly(2)
        opcode = header[0] & 0x0F
        masked = bool(header[1] & 0x80)
        length = header[1] & 0x7F
        if length == 126:
            length = struct.unpack("!H", await reader.readexactly(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", await reader.readexactly(8))[0]
        mask = await reader.readexactly(4) if masked else b"\x00\x00\x00\x00"
        raw = await reader.readexactly(length)
        payload = bytes(b ^ mask[i % 4] for i, b in enumerate(raw)) if masked else raw
        if opcode == 0x1:
            if len(payload) < 126:
                frame = bytes([0x81, len(payload)]) + payload
            else:
                frame = bytes([0x81, 126]) + struct.pack("!H", len(payload)) + payload
            writer.write(frame)
            await writer.drain()
            await asyncio.sleep(0.1)
    except (asyncio.IncompleteReadError, OSError):
        pass
    finally:
        writer.close()
        with suppress(OSError):
            await asyncio.wait_for(writer.wait_closed(), 2.0)


async def test_real_chrome_through_egress_proxy():
    pw_mod = pytest.importorskip("playwright.async_api")
    secret_hits: list[str] = []

    async def secret_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            secret_hits.append(head.split(b"\r\n", 1)[0].decode("latin-1"))
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 6\r\n\r\nSECRET")
            await writer.drain()
        except (asyncio.IncompleteReadError, OSError):
            pass
        finally:
            writer.close()
            with suppress(OSError):
                await asyncio.wait_for(writer.wait_closed(), 2.0)

    secret_srv, secret_port = await start_local_server(secret_handler)
    ws_srv, ws_port = await start_local_server(_ws_echo_server)

    svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"><rect width="8" height="8" fill="green"/></svg>'

    def page_responder(req):
        target = req["target"]
        if target == "/":
            html = (
                "<!doctype html><html><head><meta charset='utf-8'></head><body>"
                "<img id='ok-img' src='http://page.test/img.svg'>"
                f"<img id='bad-img' src='http://127.0.0.1:{secret_port}/img.svg'>"
                "</body></html>"
            ).encode("utf-8")
            return (
                b"HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\n"
                + f"Content-Length: {len(html)}\r\n\r\n".encode("ascii") + html
            )
        if target == "/img.svg":
            return (
                b"HTTP/1.1 200 OK\r\nContent-Type: image/svg+xml\r\n"
                + f"Content-Length: {len(svg)}\r\n\r\n".encode("ascii") + svg
            )
        if target == "/api":
            data = json.dumps({"ok": True, "text": "한글 응답"}).encode("utf-8")
            return (
                b"HTTP/1.1 200 OK\r\nContent-Type: application/json; charset=utf-8\r\n"
                + f"Content-Length: {len(data)}\r\n\r\n".encode("ascii") + data
            )
        if target == "/redir-ok":
            return b"HTTP/1.1 302 Found\r\nLocation: http://page.test/target\r\nContent-Length: 0\r\n\r\n"
        if target == "/target":
            return b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: 6\r\n\r\nTARGET"
        if target == "/redir-secret":
            return (
                f"HTTP/1.1 302 Found\r\nLocation: http://127.0.0.1:{secret_port}/stolen\r\n"
                "Content-Length: 0\r\n\r\n"
            ).encode("ascii")
        return b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n"

    page_handler, _ = make_http_upstream(page_responder)
    page_srv, page_port = await start_local_server(page_handler)

    async def resolver(host, port):
        if host == "page.test":
            return [PUBLIC_IP]
        if host == "ws.test":
            return [PUBLIC_IP_2]
        if host == "private.test":
            return ["127.0.0.1"]
        return []

    try:
        async with EgressProxy(
            resolver=resolver,
            connector=mapping_connector({(PUBLIC_IP, 80): page_port, (PUBLIC_IP_2, 80): ws_port}),
        ) as proxy:
            session = await proxy.open_session(max_total_bytes=2 * 1024 * 1024)
            async with pw_mod.async_playwright() as pw:
                try:
                    browser = await pw.chromium.launch(
                        channel="chrome",
                        headless=True,
                        args=["--disable-extensions", "--no-first-run"],
                    )
                except Exception as exc:
                    pytest.skip(f"Installed Chrome unavailable: {type(exc).__name__}")
                try:
                    context = await browser.new_context(
                        proxy={
                            "server": session.server,
                            "username": session.username,
                            "password": session.password,
                            "bypass": "<-loopback>",
                        },
                    )
                    page = await context.new_page()
                    await page.goto("http://page.test/", wait_until="load", timeout=15_000)
                    result = await page.evaluate(
                        """async (secretPort) => {
                            const okImg = document.getElementById('ok-img');
                            const badImg = document.getElementById('bad-img');
                            const api = await (await fetch('http://page.test/api')).json();
                            const redirOk = await (await fetch('http://page.test/redir-ok')).text();
                            const tryFail = async (url) => {
                                try {
                                    const r = await fetch(url);
                                    return {ok: true, status: r.status};
                                } catch (e) {
                                    return {ok: false};
                                }
                            };
                            const badFetch = await tryFail(`http://127.0.0.1:${secretPort}/f`);
                            const badRedir = await tryFail('http://page.test/redir-secret');
                            const badPrivate = await tryFail('http://private.test/p');
                            const tryWs = (url, msg) => new Promise((resolve) => {
                                const ws = new WebSocket(url);
                                const timer = setTimeout(() => { ws.close(); resolve({ok: false, reason: 'timeout'}); }, 5000);
                                ws.onopen = () => ws.send(msg);
                                ws.onmessage = (ev) => { clearTimeout(timer); resolve({ok: true, data: ev.data}); ws.close(); };
                                ws.onerror = () => { clearTimeout(timer); resolve({ok: false, reason: 'error'}); };
                            });
                            const wsOk = await tryWs('ws://ws.test/ws', '안녕-ws');
                            const wsBad = await tryWs(`ws://127.0.0.1:${secretPort}/ws`, 'secret');
                            return {
                                okImgLoaded: okImg.complete && okImg.naturalWidth > 0,
                                badImgLoaded: badImg.complete && badImg.naturalWidth > 0,
                                api,
                                redirOk,
                                badFetch,
                                badRedir,
                                badPrivate,
                                wsOk,
                                wsBad,
                            };
                        }""",
                        secret_port,
                    )
                    assert result["okImgLoaded"] is True
                    assert result["badImgLoaded"] is False
                    assert result["api"] == {"ok": True, "text": "한글 응답"}
                    assert result["redirOk"] == "TARGET"
                    assert result["badFetch"]["ok"] is False or result["badFetch"]["status"] == 403
                    assert result["badRedir"]["ok"] is False or result["badRedir"]["status"] == 403
                    assert result["badPrivate"]["ok"] is False or result["badPrivate"]["status"] == 403
                    assert result["wsOk"] == {"ok": True, "data": "안녕-ws"}
                    assert result["wsBad"]["ok"] is False
                    assert secret_hits == []
                    assert session.refused.get("non_public", 0) >= 4
                    assert session.bytes_received > 0
                    # Closing the session invalidates Chrome's proxy credentials too.
                    await session.aclose()
                    failed_after_close = False
                    try:
                        await page.goto("http://page.test/after-close", wait_until="load", timeout=5_000)
                    except Exception:
                        failed_after_close = True
                    assert failed_after_close is True
                    await context.close()
                finally:
                    await browser.close()
            await wait_for_idle(proxy)
    finally:
        await asyncio.gather(stop_server(secret_srv), stop_server(ws_srv), stop_server(page_srv))


async def test_global_connection_cap_and_extra_http_edge_cases():
    handler, _ = make_http_upstream()
    upstream, uport = await start_local_server(handler)
    resolve_calls = 0

    async def resolver(host, port):
        nonlocal resolve_calls
        resolve_calls += 1
        if host == "neg.test":
            return ["127.0.0.1"] if resolve_calls == 1 else [PUBLIC_IP]
        return [PUBLIC_IP]

    try:
        async with EgressProxy(
            resolver=resolver,
            connector=mapping_connector({(PUBLIC_IP, 80): uport}),
            max_connections=2,
            head_timeout=2.0,
            dns_cache_ttl=10.0,
        ) as proxy:
            session = await proxy.open_session(max_total_bytes=100_000)
            auth = basic_auth(session.username, session.password)

            # Negative DNS results are never cached even when dns_cache_ttl > 0.
            neg_req = (
                b"GET http://neg.test/ HTTP/1.1\r\nHost: neg.test\r\n"
                b"Proxy-Authorization: " + auth + b"\r\n\r\n"
            )
            assert (await send_raw(session, neg_req))[0] == 403
            assert (await send_raw(session, neg_req))[0] == 200
            assert resolve_calls == 2

            # Global max_connections drops a 3rd simultaneous socket cleanly.
            r1, w1 = await open_proxy_socket(session)
            r2, w2 = await open_proxy_socket(session)
            w1.write(b"GET http://a.test/ HTTP/1.1\r\n")
            w2.write(b"GET http://a.test/ HTTP/1.1\r\n")
            await asyncio.gather(w1.drain(), w2.drain())
            await asyncio.sleep(0.03)
            r3, w3 = await open_proxy_socket(session)
            assert await asyncio.wait_for(r3.read(10), 2.0) == b""
            assert proxy.refused["max_connections"] == 1
            for w in (w1, w2, w3):
                w.close()
                with suppress(OSError):
                    await asyncio.wait_for(w.wait_closed(), 2.0)
            await wait_for_idle(proxy)

            # CONNECT host mismatch / missing Host / missing port / extra path.
            for bad_connect in (
                b"CONNECT a.test:443 HTTP/1.1\r\nHost: b.test:443\r\nProxy-Authorization: " + auth + b"\r\n\r\n",
                b"CONNECT a.test:443 HTTP/1.1\r\nProxy-Authorization: " + auth + b"\r\n\r\n",
                b"CONNECT a.test HTTP/1.1\r\nHost: a.test\r\nProxy-Authorization: " + auth + b"\r\n\r\n",
                b"CONNECT a.test:443/path HTTP/1.1\r\nHost: a.test:443\r\nProxy-Authorization: " + auth + b"\r\n\r\n",
            ):
                assert (await send_raw(session, bad_connect))[0] == 400

            # HTTP/1.0 ignores Expect: 100-continue and honors Proxy-Connection: keep-alive.
            r10, w10 = await open_proxy_socket(session)
            try:
                w10.write(
                    b"POST http://a.test/1 HTTP/1.0\r\nProxy-Connection: keep-alive\r\n"
                    b"Content-Length: 2\r\nExpect: 100-continue\r\n"
                    b"Proxy-Authorization: " + auth + b"\r\n\r\nhi"
                )
                await w10.drain()
                st, hdrs, _, _ = await read_http_response(r10)
                assert st == 200 and hdrs.get("connection") == "keep-alive"
                w10.write(
                    b"GET http://a.test/2 HTTP/1.0\r\nProxy-Authorization: " + auth + b"\r\n\r\n"
                )
                await w10.drain()
                st2, hdrs2, _, _ = await read_http_response(r10)
                assert st2 == 200 and hdrs2.get("connection") == "close"
            finally:
                w10.close()
                with suppress(OSError):
                    await asyncio.wait_for(w10.wait_closed(), 2.0)

            # Malformed chunked request body closes connection and records request_smuggling.
            rc, wc = await open_proxy_socket(session)
            try:
                wc.write(
                    b"POST http://a.test/badchunk HTTP/1.1\r\nHost: a.test\r\n"
                    b"Transfer-Encoding: chunked\r\nProxy-Authorization: " + auth + b"\r\n\r\n"
                    b"ZZZ\r\nabc\r\n0\r\n\r\n"
                )
                await wc.drain()
                assert await asyncio.wait_for(rc.read(), 2.0) == b""
                assert session.refused["request_smuggling"] >= 1
            finally:
                wc.close()
                with suppress(OSError):
                    await asyncio.wait_for(wc.wait_closed(), 2.0)

            # Plain HTTP download exceeding max_total_bytes truncates and records total_bytes.
            s_http_cap = await proxy.open_session(max_total_bytes=200)
            rh, wh = await open_proxy_socket(s_http_cap)
            try:
                wh.write(
                    b"POST http://a.test/big HTTP/1.1\r\nHost: a.test\r\n"
                    b"Content-Length: 10\r\nProxy-Authorization: "
                    + basic_auth(s_http_cap.username, s_http_cap.password) + b"\r\n\r\n"
                    + b"0123456789"
                )
                await wh.drain()
                assert await asyncio.wait_for(rh.read(), 2.0) in (b"",) or s_http_cap.bytes_total <= 200
                assert s_http_cap.bytes_total <= 200
                assert s_http_cap.refused["total_bytes"] >= 1
            finally:
                wh.close()
                with suppress(OSError):
                    await asyncio.wait_for(wh.wait_closed(), 2.0)

            await wait_for_idle(proxy)
    finally:
        await stop_server(upstream)


async def test_plain_http_upload_over_cap_refused_before_connect():
    # Ensure plain HTTP upload exceeding max_total_bytes is refused before connecting.
    connected = []

    async def resolver(host, port):
        return [PUBLIC_IP]

    async def connector(addr, port):
        connected.append((addr, port))
        raise AssertionError("must not connect when request exceeds max_total_bytes")

    async with EgressProxy(resolver=resolver, connector=connector) as proxy:
        session = await proxy.open_session(max_total_bytes=50)
        st, _, _ = await send_raw(
            session,
            b"POST http://a.test/big HTTP/1.1\r\nHost: a.test\r\n"
            b"Content-Length: 100\r\nProxy-Authorization: "
            + basic_auth(session.username, session.password) + b"\r\n\r\n"
            + b"x" * 100,
        )
        assert st == 403
        assert session.refused["total_bytes"] == 1
        assert connected == []
        await wait_for_idle(proxy)


async def test_default_connector_uses_numeric_ip():
    async def echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            data = await reader.readexactly(4)
            writer.write(data)
            await writer.drain()
        finally:
            writer.close()
            with suppress(OSError):
                await asyncio.wait_for(writer.wait_closed(), 2.0)

    server, port = await start_local_server(echo)
    try:
        reader, writer = await _default_connector("127.0.0.1", port)
        try:
            writer.write(b"ping")
            await writer.drain()
            assert await asyncio.wait_for(reader.readexactly(4), 2.0) == b"ping"
        finally:
            writer.close()
            with suppress(OSError):
                await asyncio.wait_for(writer.wait_closed(), 2.0)
        # Non-literal hostname must fail before connecting (never invokes DNS).
        with pytest.raises(ValueError):
            await _default_connector("localhost", port)
    finally:
        await stop_server(server)
