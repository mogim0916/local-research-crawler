"""Cancellation tests using installed HTTPX/httpcore and an offline fake backend."""

import asyncio
import ssl

import httpcore
import httpx
import pytest
from httpcore._backends.base import AsyncNetworkBackend, AsyncNetworkStream

from local_crawler.network import CrawlerNetworkError, SafeFetcher


class Stream(AsyncNetworkStream):
    def __init__(self, *, cancel_after_tls=False, tls_gate=None, read_gate=None, close_gate=None):
        self.cancel_after_tls = cancel_after_tls
        self.tls_gate = tls_gate
        self.read_gate = read_gate
        self.close_gate = close_gate
        self.tls_started = asyncio.Event()
        self.read_started = asyncio.Event()
        self.close_started = asyncio.Event()
        self.close_calls = 0
        self.sent = False
        self.closed = False
        self.sni = None
        self.ssl_context = None

    async def read(self, max_bytes, timeout=None):
        self.read_started.set()
        if self.read_gate is not None:
            await self.read_gate.wait()
        if self.sent:
            return b""
        self.sent = True
        return b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\nContent-Type: text/plain\r\n\r\nbody"

    async def write(self, buffer, timeout=None):
        pass

    async def aclose(self):
        self.close_calls += 1
        self.close_started.set()
        if self.close_gate is not None:
            await self.close_gate.wait()
        self.closed = True

    async def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        self.ssl_context = ssl_context
        self.sni = server_hostname
        self.tls_started.set()
        if self.tls_gate is not None:
            await self.tls_gate.wait()
        if self.cancel_after_tls:
            asyncio.current_task().cancel()
        return self

    def get_extra_info(self, info):
        return None


class Backend(AsyncNetworkBackend):
    def __init__(self, stream):
        self.stream = stream
        self.destinations = []

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        self.destinations.append((host, port))
        return self.stream


class ObservedTransport(httpx.AsyncHTTPTransport):
    def __init__(self, stream, context, *, pause_response=False):
        super().__init__(verify=context, trust_env=False)
        self.backend = Backend(stream)
        # The test substitutes the network backend to exercise real pool/H11
        # behavior with zero DNS, sockets, or TLS network traffic.
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=context, network_backend=self.backend, max_connections=1,
            max_keepalive_connections=0, http2=False,
        )
        self.response = None
        self.request = None
        self.response_ready = asyncio.Event()
        self.release_response = asyncio.Event() if pause_response else None
        self.close_calls = 0
        self.close_start_state = None

    async def handle_async_request(self, request):
        self.request = request
        self.response = await super().handle_async_request(request)
        self.response_ready.set()
        if self.release_response is not None:
            await self.release_response.wait()
        return self.response

    async def aclose(self):
        self.close_calls += 1
        self.close_start_state = ([connection._connection._state.name for connection in self._pool.connections],
                                  len(self._pool._requests))
        await super().aclose()


async def resolve_public(host, port):
    return ["93.184.215.14"]


def with_backend(monkeypatch, plans, *, concurrency=1, timeout=2):
    fetcher = SafeFetcher(concurrency=concurrency, interval=0, timeout=timeout, resolver=resolve_public)
    transports = []
    plans = iter(plans)

    def new_transport():
        stream, pause_response = next(plans)
        transport = ObservedTransport(stream, fetcher._ssl_context, pause_response=pause_response)
        transports.append(transport)
        return transport

    monkeypatch.setattr(fetcher, "_new_transport", new_transport)
    return fetcher, transports


@pytest.mark.asyncio
async def test_cancel_after_tls_closes_new_connection_and_next_host_succeeds(monkeypatch):
    cancelled_stream, success_stream = Stream(cancel_after_tls=True), Stream()
    fetcher, transports = with_backend(monkeypatch, [(cancelled_stream, False), (success_stream, False)])
    first = asyncio.create_task(fetcher.fetch("https://first.example/", respect_robots=False))
    with pytest.raises(asyncio.CancelledError):
        await first
    assert transports[0].close_start_state == (["NEW"], 0)
    assert cancelled_stream.closed and not transports[0]._pool.connections
    result = await fetcher.fetch("https://next.example/", respect_robots=False)
    assert result.content == b"body" and success_stream.closed
    assert [transport.close_calls for transport in transports] == [1, 0]      # the second is kept for reuse
    assert [cancelled_stream.close_calls, success_stream.close_calls] == [1, 1]
    assert transports[1].backend.destinations == [("93.184.215.14", 443)]
    assert transports[1].request.headers["Host"] == "next.example"
    assert success_stream.sni == "next.example"
    assert cancelled_stream.ssl_context is success_stream.ssl_context
    assert success_stream.ssl_context.verify_mode == ssl.CERT_REQUIRED and success_stream.ssl_context.check_hostname
    await fetcher.aclose()
    await fetcher.aclose()
    assert [transport.close_calls for transport in transports] == [1, 1]


@pytest.mark.asyncio
async def test_cancel_during_tls_closes_tcp_before_pool_handoff(monkeypatch):
    blocked = Stream(tls_gate=asyncio.Event(), close_gate=asyncio.Event())
    next_stream = Stream()
    fetcher, transports = with_backend(monkeypatch, [(blocked, False), (next_stream, False)])
    first = asyncio.create_task(fetcher.fetch("https://handshake.example/", respect_robots=False))
    await asyncio.wait_for(blocked.tls_started.wait(), 1)
    first.cancel()
    await asyncio.wait_for(blocked.close_started.wait(), 1)
    assert transports[0].close_start_state == ([], 0)
    first.cancel()
    await asyncio.sleep(0)
    assert not first.done() and not blocked.closed
    blocked.close_gate.set()
    with pytest.raises(asyncio.CancelledError):
        await first
    assert blocked.closed and blocked.close_calls == 1
    assert (await fetcher.fetch("https://next.example/", respect_robots=False)).content == b"body"
    assert next_stream.closed and transports[0] is not transports[1]
    await fetcher.aclose()


@pytest.mark.asyncio
async def test_owned_trace_preserves_existing_hook_during_tls_handoff(monkeypatch):
    stream = Stream()
    fetcher, transports = with_backend(monkeypatch, [(stream, False)])
    saw_tls = asyncio.Event()
    events = []

    async def previous_trace(event, info):
        events.append(event)
        if event == "connection.start_tls.complete":
            assert info["return_value"] is stream
            saw_tls.set()
            await asyncio.Event().wait()

    request = httpx.Request("GET", "https://93.184.215.14/", extensions={"trace": previous_trace})

    async def send():
        async with fetcher._hop_transport(request) as transport:
            await transport.handle_async_request(request)

    task = asyncio.create_task(send())
    await asyncio.wait_for(saw_tls.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert request.extensions["trace"] is previous_trace
    assert events == ["connection.connect_tcp.started", "connection.connect_tcp.complete",
                      "connection.start_tls.started", "connection.start_tls.complete"]
    assert transports[0].close_start_state == ([], 0)
    assert stream.closed and stream.close_calls == 1
    await fetcher.aclose()


@pytest.mark.asyncio
async def test_cancel_at_real_response_close_lock_is_contained_and_next_host_succeeds(monkeypatch):
    first_stream, second_stream = Stream(), Stream()
    fetcher, transports = with_backend(monkeypatch, [(first_stream, True), (second_stream, False)])
    task = asyncio.create_task(fetcher.fetch("http://first.example/", respect_robots=False))
    async with asyncio.timeout(1):
        while not transports:
            await asyncio.sleep(0)
        transport = transports[0]
        await transport.response_ready.wait()
        h11 = transport._pool.connections[0]._connection
        async with h11._state_lock:
            transport.release_response.set()
            while not transport.response.is_closed:
                await asyncio.sleep(0)
            stream = transport.response.stream._httpcore_stream
            assert stream._closed and stream._stream._closed
            assert not first_stream.closed
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    assert transport.close_start_state == (["ACTIVE"], 1)
    assert first_stream.closed and not transport._pool.connections
    assert (await fetcher.fetch("http://other.example/", respect_robots=False)).content == b"body"
    assert second_stream.closed and transports[1] is not transport
    await fetcher.aclose()


@pytest.mark.asyncio
async def test_repeated_native_cancel_keeps_permit_until_owned_close_finishes(monkeypatch):
    close_gate = asyncio.Event()
    first = Stream(cancel_after_tls=True, close_gate=close_gate)
    next_stream = Stream()
    fetcher, transports = with_backend(monkeypatch, [(first, False), (next_stream, False)])
    cancelled = asyncio.create_task(fetcher.fetch("https://first.example/", respect_robots=False))
    await asyncio.wait_for(first.close_started.wait(), 1)
    for _ in range(2):
        cancelled.cancel()
        await asyncio.sleep(0)
    next_task = asyncio.create_task(fetcher.fetch("https://next.example/", respect_robots=False))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert len(transports) == 1 and not cancelled.done() and not first.closed
    close_gate.set()
    with pytest.raises(asyncio.CancelledError):
        await cancelled
    assert (await next_task).content == b"body"
    assert first.closed and next_stream.closed
    await fetcher.aclose()
    assert [transport.close_calls for transport in transports] == [1, 1]


@pytest.mark.asyncio
async def test_cancel_one_request_and_close_waiter_keeps_healthy_inflight_request(monkeypatch):
    read_gate = asyncio.Event()
    healthy, abort = Stream(read_gate=read_gate), Stream(cancel_after_tls=True)
    fetcher, transports = with_backend(monkeypatch, [(healthy, False), (abort, False)], concurrency=2)
    supported = asyncio.create_task(fetcher.fetch("https://healthy.example/", respect_robots=False))
    await asyncio.wait_for(healthy.read_started.wait(), 1)
    cancelled = asyncio.create_task(fetcher.fetch("https://cancel.example/", respect_robots=False))
    with pytest.raises(asyncio.CancelledError):
        await cancelled
    assert abort.closed and not healthy.closed and not supported.done()
    waiting_close = asyncio.create_task(fetcher.aclose())
    await asyncio.sleep(0)
    assert not waiting_close.done()
    with pytest.raises(CrawlerNetworkError, match="closed"):
        await fetcher.fetch("https://no-new.example/", respect_robots=False)
    waiting_close.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting_close
    read_gate.set()
    assert (await supported).content == b"body"
    await fetcher.aclose()
    assert healthy.closed and [transport.close_calls for transport in transports] == [1, 1]


@pytest.mark.asyncio
async def test_total_timeout_disposes_only_owned_attempt_and_next_attempt_succeeds(monkeypatch):
    blocked, healthy = Stream(read_gate=asyncio.Event()), Stream()
    fetcher, transports = with_backend(monkeypatch, [(blocked, False), (healthy, False)], timeout=0.075)
    with pytest.raises(CrawlerNetworkError, match="total time limit"):
        await fetcher.fetch("https://blocked.example/", respect_robots=False)
    assert blocked.closed and transports[0].close_calls == 1
    assert (await fetcher.fetch("https://next.example/", respect_robots=False)).content == b"body"
    await fetcher.aclose()


@pytest.mark.asyncio
async def test_injected_transport_remains_caller_owned_and_shared(monkeypatch):
    close_calls = 0

    class SharedMock(httpx.MockTransport):
        async def aclose(self):
            nonlocal close_calls
            close_calls += 1
            await super().aclose()

    external = SharedMock(lambda request: httpx.Response(200, content=b"offline"))

    def no_real_transport(_):
        raise AssertionError("Injected transport must not create production network transport")

    monkeypatch.setattr(SafeFetcher, "_new_transport", no_real_transport)
    fetcher = SafeFetcher(transport=external, resolver=resolve_public, interval=0)
    other = SafeFetcher(transport=external, resolver=resolve_public, interval=0)
    assert (await fetcher.fetch("https://shared.example/", respect_robots=False)).content == b"offline"
    await fetcher.aclose()
    await fetcher.aclose()
    assert close_calls == 0
    assert (await other.fetch("https://shared.example/", respect_robots=False)).content == b"offline"
    await other.aclose()
    assert close_calls == 0
    await external.aclose()
    assert close_calls == 1
