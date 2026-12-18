"""Bound interactive writes while keeping publication and its receipt together."""

from __future__ import annotations

import asyncio
from concurrent.futures import Future
from contextvars import ContextVar, copy_context
import time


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
