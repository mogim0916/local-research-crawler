"""Bound interactive writes while keeping publication and its receipt together."""

from __future__ import annotations

import asyncio
from concurrent.futures import Future
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from threading import Lock
import time
from weakref import WeakValueDictionary


_WRITE_SECONDS = 3.0


class _CaptureWrite:
    def __init__(self, deadline):
        self.deadline = min(deadline, time.monotonic() + _WRITE_SECONDS)
        # Exactly one side wins: cancel the pending write or start publication.
        self.publication = Future()

    def remaining(self):
        seconds = self.deadline - time.monotonic()
        if seconds <= 0 or self.publication.cancelled():
            raise TimeoutError
        return seconds

    def publish(self):
        # An original and its provenance sidecars form one publication.
        if not self.publication.running():
            self.remaining()
            if not self.publication.set_running_or_notify_cancel():
                raise TimeoutError


current_write: ContextVar[_CaptureWrite | None] = ContextVar("capture_write", default=None)


class _LiveURL:
    """Only overlapping live responses need a shared, process-local order."""

    def __init__(self):
        self.writer = Lock()
        self.issued = 0
        self.committed = None


_live_urls = WeakValueDictionary()
_registration = Lock()


class _PendingPage(dict):
    """Keep the receipt outside the keys of the serializable page."""


class Acquisition:
    """Observe a response before parsing, independent of request or save order."""

    def __init__(self, path, url):
        self.key = path, url
        with _registration:
            self.live = _live_urls.get(self.key)
            if self.live is None:
                self.live = _live_urls[self.key] = _LiveURL()
            self.live.issued += 1
            self.number = self.live.issued

    def bind(self, page):
        pending = _PendingPage(page)
        pending.acquisition = self
        return pending

    def __deepcopy__(self, memo):
        # Copies of one pending extraction still describe the same acquisition.
        return self


@contextmanager
def capture_publication(path, page, stamp):
    """Break ties only against another successful live save, never an import.

    This lock spans COMMIT and recording its success. Registration never waits
    on I/O. Once all pending responses for the key disappear so does the order.
    """
    if not isinstance(page, _PendingPage) or page.acquisition.key != (path, page["url"]):
        yield False
        return
    receipt = page.acquisition
    live = receipt.live
    write = current_write.get()
    if not live.writer.acquire(timeout=min(.25, write.remaining()) if write else 15):
        raise TimeoutError
    try:
        prior = live.committed
        yield prior is not None and prior[0] == stamp and prior[1] > receipt.number
        live.committed = stamp, receipt.number
    finally:
        live.writer.release()


async def run_capture_write(function, /, *args, deadline, **kwargs):
    """Run one original or one DB transaction, never both under a single permit.

    A queued or preparing worker can finish cleanup after cancellation but
    cannot publish. Once an atomic rename or COMMIT starts, join the operation
    even on repeated cancellation. A timeout must not hide a committed result.
    """
    write = _CaptureWrite(deadline)

    def run():
        write.remaining()
        current_write.set(write)
        return function(*args, **kwargs)

    timeout = write.remaining()
    worker = asyncio.get_running_loop().run_in_executor(None, copy_context().run, run)
    cancelled = None
    while not worker.done():
        try:
            await asyncio.wait({worker}, timeout=timeout)
        except asyncio.CancelledError as exc:
            cancelled = exc
        if not worker.done() and write.publication.cancel():
            worker.cancel()
            raise cancelled or TimeoutError()
        timeout = None
    if cancelled is not None:
        if not worker.cancelled():
            worker.exception()
        raise cancelled
    return worker.result()


async def run_write(function, /, *args, **kwargs):
    """Run a write in a thread. A cancelled caller stops it before it starts, or waits for it to end.

    So nothing is saved behind the back of a read that has already been given up.
    """
    begun = Future()

    def run():
        if begun.set_running_or_notify_cancel():
            return function(*args, **kwargs)

    worker, cancelled = asyncio.ensure_future(asyncio.to_thread(run)), None
    while not worker.done():
        try:
            await asyncio.wait({worker})
        except asyncio.CancelledError as exc:
            if begun.cancel():
                raise
            cancelled = exc
    if cancelled is not None:
        worker.exception()      # retrieved: the cancellation is what the caller hears about
        raise cancelled
    return worker.result()
