"""Serialize real parser work independently of the lifetime of its caller."""

import asyncio
from collections import deque
from concurrent.futures import Future
from threading import Lock


class ParserSlot:
    """One FIFO slot per service and parser kind, usable across event loops.

    Only waiting callers are queued. No executor threads wait for a permit.
    A worker may finish after the submitting event loop has closed, so it
    must be able to return its permit directly from the worker thread.
    """

    def __init__(self):
        self._lock = Lock()
        self._value = 1
        self._waiters = deque()

    def locked(self):
        with self._lock:
            return not self._value

    async def acquire(self):
        with self._lock:
            if self._value:
                self._value = 0
                return True
            waiter = Future()
            self._waiters.append(waiter)
        try:
            # Only the queue owner may settle this thread-safe handoff.
            await asyncio.shield(asyncio.wrap_future(waiter))
        except BaseException:
            with self._lock:
                if waiter.done():  # The grant raced cancellation.
                    self._release()
                else:
                    self._waiters.remove(waiter)
                    waiter.cancel()
            raise
        return True

    def _release(self):
        if self._waiters:
            self._waiters.popleft().set_result(None)
        else:
            self._value = 1

    def release(self):
        with self._lock:
            self._release()

    async def drain(self):
        """Wait behind current submissions without shutting down a shared executor."""
        await self.acquire()
        self.release()

    async def __aenter__(self):
        await self.acquire()

    async def __aexit__(self, *exc):
        self.release()


async def run_parser(slot, function, /, *args, **kwargs):
    """Return promptly on cancellation, without releasing a running parser."""
    loop = asyncio.get_running_loop()
    claimed = Future()

    def run():
        # Cancellation before dispatch (including an occupied default executor)
        # returns the slot immediately. A late dispatch must then do nothing.
        if not claimed.set_running_or_notify_cancel():
            return
        try:
            return function(*args, **kwargs)
        finally:
            if isinstance(slot, ParserSlot):
                slot.release()
            else:  # DevDocs also accepts an injected asyncio.Semaphore.
                try:
                    loop.call_soon_threadsafe(slot.release)
                except RuntimeError:  # The injecting loop has already exited.
                    slot.release()

    await slot.acquire()
    try:
        return await asyncio.to_thread(run)
    except BaseException:
        # Submission failure or cancellation before the worker took ownership.
        if claimed.cancel():
            slot.release()
        raise
