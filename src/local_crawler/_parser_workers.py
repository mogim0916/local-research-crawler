"""Bound real parser work independently of the lifetime of its caller."""

import asyncio
from collections import deque
from concurrent.futures import Future
import os
from threading import Lock, local

_MAX_BYTES = 64 * 1024 * 1024
_running_here = local()


def only_waiting() -> None:
    """For a parser that from now on waits for another process: the next one may begin.

    What it still does itself after that must be short. Outside `run_parser` this does nothing.
    """
    if give_back := getattr(_running_here, "give_back", None):
        give_back()


def default_permits(*, documents: bool = False) -> int:
    """How many parsers of one kind may run at once on this computer."""
    return 2 if documents else max(1, min(4, (os.cpu_count() or 1) // 2))


class ParserSlot:
    """A few FIFO permits per service and parser kind, usable across event loops.

    The calls in progress together keep at most `max_bytes` in memory. A larger
    call runs alone. The oldest waiting call is always the next one, so neither
    a large nor a small call can be overtaken for ever.

    Only waiting callers are queued. No executor threads wait for a permit.
    A worker may finish after the submitting event loop has closed, so it
    must be able to return its permit directly from the worker thread.
    """

    def __init__(self, permits: int = 1, *, max_bytes: int = _MAX_BYTES):
        if permits < 1 or max_bytes < 1:
            raise ValueError("permits and max_bytes must be positive.")
        self._lock = Lock()
        self._permits = permits
        self._max_bytes = max_bytes
        self._running = 0
        self._bytes = 0
        self._waiters = deque()

    def _fits(self, size):
        return not self._running or (self._running < self._permits and self._bytes + size <= self._max_bytes)

    def _take(self, size):
        self._running += 1
        self._bytes += size

    def _admit(self):
        while self._waiters and self._fits(self._waiters[0][1]):
            waiter, size = self._waiters.popleft()
            self._take(size)
            waiter.set_result(None)

    def locked(self):
        """Whether even a call without a size would have to wait."""
        with self._lock:
            return bool(self._waiters) or not self._fits(0)

    async def acquire(self, size: int = 0):
        with self._lock:
            if not self._waiters and self._fits(size):
                self._take(size)
                return True
            waiter = Future()
            self._waiters.append((waiter, size))
        try:
            # Only the queue owner may settle this thread-safe handoff.
            await asyncio.shield(asyncio.wrap_future(waiter))
        except BaseException:
            with self._lock:
                if waiter.done():  # The grant raced cancellation.
                    self._release(size)
                else:
                    self._waiters.remove((waiter, size))
                    waiter.cancel()
                    self._admit()  # The next ones may fit where this one did not.
            raise
        return True

    def _release(self, size):
        self._running -= 1
        self._bytes -= size
        self._admit()

    def release(self, size: int = 0):
        """Return one permit, with the size it was acquired with."""
        with self._lock:
            self._release(size)

    async def drain(self):
        """Wait behind current submissions without shutting down a shared executor."""
        whole = self._max_bytes + 1  # Such a call runs only when nothing else does.
        await self.acquire(whole)
        self.release(whole)

    async def __aenter__(self):
        await self.acquire()

    async def __aexit__(self, *exc):
        self.release()


async def run_parser(slot, function, /, *args, size: int = 0, **kwargs):
    """Return promptly on cancellation, without releasing a running parser.

    `size` is the number of bytes this call keeps in memory, for a ParserSlot to bound.
    """
    # DevDocs also accepts an injected asyncio.Semaphore, which counts calls only.
    sized = (size,) if size and isinstance(slot, ParserSlot) else ()
    loop = asyncio.get_running_loop()
    claimed = Future()
    held = True

    def give_back():  # by the worker thread alone, at its end or before
        nonlocal held
        if not held:
            return
        held = False
        if isinstance(slot, ParserSlot):
            slot.release(*sized)
        else:
            try:
                loop.call_soon_threadsafe(slot.release)
            except RuntimeError:  # The injecting loop has already exited.
                slot.release()

    def run():
        # Cancellation before dispatch (including an occupied default executor)
        # returns the slot immediately. A late dispatch must then do nothing.
        if not claimed.set_running_or_notify_cancel():
            return
        _running_here.give_back = give_back
        try:
            return function(*args, **kwargs)
        finally:
            _running_here.give_back = None
            give_back()

    await slot.acquire(*sized)
    try:
        return await asyncio.to_thread(run)
    except BaseException:
        # Submission failure or cancellation before the worker took ownership.
        if claimed.cancel():
            slot.release(*sized)
        raise
