"""When a request to a host may start, and which open connections may carry it."""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import httpcore
import httpx

from .errors import CrawlerNetworkError

KEEP_SECONDS = 15.0     # how long an unused connection is offered again
_MAX_IDLE = 32
_MAX_HOSTS = 512


@dataclass
class HostState:
    turn: asyncio.Lock = field(default_factory=asyncio.Lock)          # who starts next: first come, first served
    robots_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    freed: asyncio.Event = field(default_factory=asyncio.Event)       # a request in flight has ended
    next_request: float = 0.0
    active: int = 0
    users: int = 0


class Hosts:
    """Per-host pacing. A lock is held only while waiting to start, never while a response is received."""

    def __init__(self, concurrency: int):
        self.slots = asyncio.Semaphore(concurrency)      # requests in flight over all hosts
        self._states: OrderedDict[str, HostState] = OrderedDict()

    def state(self, host: str) -> HostState:
        if host in self._states:
            self._states.move_to_end(host)
            return self._states[host]
        if len(self._states) >= _MAX_HOSTS:
            now = time.monotonic()
            for key, state in self._states.items():
                if not state.users and state.next_request <= now:
                    del self._states[key]
                    break
            else:
                raise CrawlerNetworkError("Too many active destination hosts; try again later.",
                                          code="network_error")
        state = self._states[host] = HostState()
        return state

    @asynccontextmanager
    async def slot(
        self, host: str, limits: Callable[[], tuple[float, int]], before_wait: Callable[[float], None],
    ) -> AsyncIterator[None]:
        """Wait for a start time and a free place on the host, then hold the place while the request runs.

        `limits` gives (seconds to the next start, requests in flight) and is asked again after every wait,
        because robots.txt may have been read meanwhile. `before_wait` may refuse a pacing wait by raising;
        the host's pacing slot is then untouched.
        """
        state = self.state(host)
        state.users += 1
        try:
            async with state.turn:
                while True:
                    interval, parallel = limits()
                    if state.active >= parallel:
                        state.freed.clear()
                        await state.freed.wait()
                        continue
                    target = state.next_request
                    if (wait := target - time.monotonic()) > 0:
                        before_wait(wait)
                        # asyncio.sleep can wake before time.monotonic() reaches the target (the Windows loop
                        # clock resolution is ~15.6 ms), which would shorten the interval or Crawl-delay.
                        while (remaining := target - time.monotonic()) > 0:
                            await asyncio.sleep(remaining)
                        continue
                    await self.slots.acquire()
                    if state.next_request <= time.monotonic():
                        break
                    self.slots.release()
                state.active += 1
                state.next_request = time.monotonic() + interval
            try:
                yield
            finally:
                state.active -= 1
                state.freed.set()
                self.slots.release()
        finally:
            state.users -= 1


async def _dispose(transport: httpx.AsyncBaseTransport, stream: httpcore.AsyncNetworkStream | None) -> None:
    try:
        await transport.aclose()
    finally:
        if stream is not None:
            await stream.aclose()


async def close_transport(
    transport: httpx.AsyncBaseTransport, stream: httpcore.AsyncNetworkStream | None = None,
) -> None:
    """Join transport teardown even when the request task is cancelled again."""
    cleanup = asyncio.create_task(_dispose(transport, stream))
    cancelled = None
    while True:
        try:
            await asyncio.shield(cleanup)
            break
        except asyncio.CancelledError as exc:
            if cleanup.cancelled():
                raise
            cancelled = exc
        except Exception:
            if cancelled is None:
                raise
            break
    if cancelled is not None:
        raise cancelled


class Connections:
    """Transports of one connection each, kept for a short time after a request that ended normally.

    The key holds the host name, the port, the checked address and the TLS context, so a connection is never
    offered to another host name or for an address that was not chosen now. A transport is in use by one
    request at a time. `aclose` waits for the requests in flight and closes everything.
    """

    def __init__(self) -> None:
        self.closed = False
        self._idle: list[tuple[tuple, httpx.AsyncBaseTransport, float]] = []      # oldest first
        self._busy = 0
        self._quiet = asyncio.Event()
        self._quiet.set()

    @property
    def quiet(self) -> bool:
        """No request is in flight and no connection is kept."""
        return self._quiet.is_set() and not self._idle

    @asynccontextmanager
    async def _working(self) -> AsyncIterator[None]:
        self._busy += 1
        self._quiet.clear()
        try:
            yield
        finally:
            self._busy -= 1
            if not self._busy:
                self._quiet.set()

    async def _drop(self, index: int) -> None:
        _, transport, _ = self._idle.pop(index)
        async with self._working():
            try:
                await close_transport(transport)
            except Exception:
                pass      # a stale socket that fails to close must not fail an unrelated request

    @asynccontextmanager
    async def lease(
        self, key: tuple, create: Callable[[], httpx.AsyncBaseTransport],
        unfinished: Callable[[], httpcore.AsyncNetworkStream | None],
    ) -> AsyncIterator[tuple[httpx.AsyncBaseTransport, bool]]:
        """(transport, whether it was used before). Kept only if the block ends normally.

        `unfinished` returns a stream that the transport does not own yet (a cancelled TLS handshake).
        """
        async with self._working():
            while self._idle and (self._idle[0][2] <= time.monotonic() or len(self._idle) > _MAX_IDLE):
                await self._drop(0)
            index = next((i for i in range(len(self._idle) - 1, -1, -1) if self._idle[i][0] == key), None)
            used = index is not None
            transport = self._idle.pop(index)[1] if used else create()
            keep = False
            try:
                yield transport, used
                keep = not self.closed
            finally:
                if keep:
                    self._idle.append((key, transport, time.monotonic() + KEEP_SECONDS))
                else:
                    await close_transport(transport, unfinished())
            if len(self._idle) > _MAX_IDLE:
                await self._drop(0)

    async def aclose(self) -> None:
        self.closed = True
        while self._idle:
            await self._drop(0)
        await self._quiet.wait()
