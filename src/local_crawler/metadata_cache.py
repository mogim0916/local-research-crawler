"""Short-lived reuse of complete provider metadata on one service event loop."""

from __future__ import annotations

import asyncio
import copy
import json
import math
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Hashable
from dataclasses import dataclass


ProviderResult = tuple[list[dict], dict, list[str]]


@dataclass
class _Flight:
    task: asyncio.Task[ProviderResult]
    waiters: int = 0


class MetadataCache:
    """Cache successful JSON metadata, and share work while requests overlap.

    There is no persistent storage or reuse across crawler service instances.
    The result timestamps belong to the original provider response.
    """

    def __init__(self, *, ttl_seconds: float = 300, max_entries: int = 64,
                 max_bytes: int = 4 * 1024 * 1024, max_entry_bytes: int = 512 * 1024,
                 max_inflight: int = 32, clock: Callable[[], float] = time.monotonic):
        if not math.isfinite(ttl_seconds) or ttl_seconds <= 0:
            raise ValueError("Metadata cache TTL must be positive and finite.")
        if min(max_entries, max_bytes, max_entry_bytes, max_inflight) < 1:
            raise ValueError("Metadata cache capacity must be positive.")
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries
        self.max_bytes = max_bytes
        self.max_entry_bytes = max_entry_bytes
        self.max_inflight = max_inflight
        self.clock = clock
        self._entries: OrderedDict[Hashable, tuple[float, bytes]] = OrderedDict()
        self._bytes = 0
        self._flights: dict[Hashable, _Flight] = {}
        self._active: set[asyncio.Task[ProviderResult]] = set()
        self._capacity_changed = asyncio.Event()
        self._closed = False

    def _remove(self, key: Hashable) -> None:
        _, encoded = self._entries.pop(key)
        self._bytes -= len(encoded)

    def _store(self, key: Hashable, value: ProviderResult) -> None:
        try:
            encoded = json.dumps(value, ensure_ascii=False, allow_nan=False,
                                 separators=(",", ":")).encode("utf-8")
        except (TypeError, ValueError, RecursionError):
            return
        if len(encoded) > min(self.max_bytes, self.max_entry_bytes):
            return
        now = self.clock()
        for old_key, (stored_at, _) in list(self._entries.items()):
            if now - stored_at >= self.ttl_seconds:
                self._remove(old_key)
        if key in self._entries:
            self._remove(key)
        while self._entries and (len(self._entries) >= self.max_entries
                                 or self._bytes + len(encoded) > self.max_bytes):
            self._remove(next(iter(self._entries)))
        self._entries[key] = (now, encoded)
        self._bytes += len(encoded)

    async def _load(self, key: Hashable, load: Callable[[], Awaitable[ProviderResult]],
                    cacheable: Callable[[ProviderResult], bool]) -> ProviderResult:
        value = await load()
        if not self._closed and not asyncio.current_task().cancelling() and cacheable(value):
            self._store(key, value)
        return value

    def _finish(self, key: Hashable, task: asyncio.Task[ProviderResult]) -> None:
        self._active.discard(task)
        current = self._flights.get(key)
        if current is not None and current.task is task:
            del self._flights[key]
        self._capacity_changed.set()
        if not task.cancelled():
            task.exception()

    async def get(self, key: Hashable, load: Callable[[], Awaitable[ProviderResult]],
                  *, cacheable: Callable[[ProviderResult], bool], refresh: bool = False,
                  ) -> tuple[ProviderResult, str, float | None]:
        if self._closed:
            raise RuntimeError("Scholarly metadata cache is closed.")
        while True:
            if key in self._entries:
                stored_at, encoded = self._entries[key]
                age = self.clock() - stored_at
                if not refresh and age < self.ttl_seconds:
                    self._entries.move_to_end(key)
                    records, status, warnings = json.loads(encoded)
                    return (records, status, warnings), "hit", age
                self._remove(key)

            flight = self._flights.get(key)
            if flight is not None:
                state = "coalesced"
                break
            if len(self._active) < self.max_inflight:
                task = asyncio.create_task(self._load(key, load, cacheable))
                task.add_done_callback(lambda done: self._finish(key, done))
                flight = self._flights[key] = _Flight(task)
                self._active.add(task)
                state = "refresh" if refresh else "miss"
                break

            # Queued callers own no provider tasks. There is no await between
            # the capacity check and arming this notification on the same loop.
            self._capacity_changed.clear()
            await self._capacity_changed.wait()
            if self._closed:
                raise asyncio.CancelledError

        flight.waiters += 1
        try:
            value = await asyncio.shield(flight.task)
            if self._closed:
                raise asyncio.CancelledError
            # Resolution and result assembly may annotate nested records in place.
            if flight.waiters > 1:
                value = copy.deepcopy(value)
            return value, state, None
        finally:
            flight.waiters -= 1
            if not flight.waiters and not flight.task.done():
                if self._flights.get(key) is flight:
                    del self._flights[key]
                if not flight.task.cancelling():
                    flight.task.cancel()

    async def aclose(self) -> None:
        tasks = tuple(self._active)
        if not self._closed:
            self._closed = True
            self._capacity_changed.set()
            self._entries.clear()
            self._bytes = 0
            for task in tasks:
                if not task.cancelling():
                    task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
