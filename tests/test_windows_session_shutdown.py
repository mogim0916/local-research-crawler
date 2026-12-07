"""Synthetic session notifications and only windows created by these tests.

No system shutdown API, broadcast, profile, service, process or external network.
"""

import asyncio
import ctypes
from ctypes import wintypes
import gc
import os
import queue
import threading
import time

import pytest

from local_crawler.desktop import windows_shutdown as module
from local_crawler.desktop.windows_shutdown import (
    SessionShutdownRequest, WindowsSessionShutdown, WindowsSessionShutdownError,
    WM_ENDSESSION, WM_QUERYENDSESSION,
)


class QueuedLoop:
    def __init__(self):
        self.pending = []
        self.errors = []
        self.closed = False
        self.scheduled = threading.Event()

    def call_soon_threadsafe(self, callback, *args):
        if self.closed:
            raise RuntimeError("private diagnostic must not escape")
        self.pending.append((callback, args, threading.get_ident()))
        self.scheduled.set()

    def call_exception_handler(self, context):
        self.errors.append(context)

    def deliver(self):
        while self.pending:
            callback, args, _ = self.pending.pop(0)
            callback(*args)


class PendingMessage:
    def __init__(self):
        self.result = []
        self.done = threading.Event()

    def wait(self, timeout=1):
        assert self.done.wait(timeout), "Synthetic WndProc did not return within its budget"
        return self.result[0]


class FakeWindow:
    def __init__(self, *, create_failure=False):
        self.queue = queue.Queue()
        self.events = []
        self.create_failure = create_failure
        self.allow_close = True
        self.cleaned = threading.Event()
        self.reason_failure = False

    def create(self, callback):
        self.owner_thread = threading.get_ident()
        self.events.append("create")
        self.callback = callback
        if self.create_failure:
            raise RuntimeError("private profile path must not escape")

    def pump(self):
        while True:
            item = self.queue.get(timeout=5)
            if item is None:
                return
            if item == "fail":
                raise RuntimeError("private pump diagnostic")
            message, wparam, lparam, result, done = item
            try:
                result.append(self.callback(message, wparam, lparam))
            finally:
                done.set()

    def post(self, message, wparam=0, lparam=0):
        response = PendingMessage()
        self.queue.put((message, wparam, lparam, response.result, response.done))
        return response

    def send(self, message, wparam=0, lparam=0):
        return self.post(message, wparam, lparam).wait(timeout=3)

    def begin_reason(self):
        assert threading.get_ident() == self.owner_thread
        self.events.append("begin_reason")
        if self.reason_failure:
            raise RuntimeError("private reason diagnostic")

    def end_reason(self):
        assert threading.get_ident() == self.owner_thread
        self.events.append("end_reason")

    def post_close(self):
        self.events.append("post_close")
        if self.allow_close:
            self.queue.put(None)
        return self.allow_close

    def close(self):
        assert threading.get_ident() == self.owner_thread
        self.events.append("close")
        self.cleaned.set()


def make_listener(callback=None, *, window=None, loop=None):
    window = window or FakeWindow()
    loop = loop or QueuedLoop()
    listener = WindowsSessionShutdown(loop, _window_factory=lambda: window)
    listener.register(callback or (lambda request: None))
    return listener, window, loop


def test_cancelled_query_does_not_stop_then_confirmed_end_runs_once():
    requests = []
    listener, window, loop = make_listener(requests.append)
    try:
        assert window.send(WM_QUERYENDSESSION) == 1
        assert window.send(WM_QUERYENDSESSION) == 1
        assert window.send(WM_ENDSESSION, 0) == 0
        assert requests == [] and loop.pending == []
        assert "begin_reason" not in window.events
        assert window.send(WM_QUERYENDSESSION, lparam=0xc0000001) == 1
        ending = window.post(WM_ENDSESSION, 1, 0xc0000001)
        assert loop.scheduled.wait(1)
        assert not ending.done.is_set()
        assert requests == []  # WndProc only schedules work, never runs it.
        assert len(loop.pending) == 1
        assert loop.pending[0][2] == window.owner_thread
        loop.deliver()
        listener.complete_shutdown()
        assert ending.wait() == 0
        assert window.send(WM_ENDSESSION, 1, 0xc0000001) == 0
        assert window.send(WM_QUERYENDSESSION) == 1
        assert window.send(WM_ENDSESSION, 0) == 0
        assert requests == [SessionShutdownRequest(0xc0000001)]
        assert requests[0].logoff and requests[0].critical and requests[0].close_app
        assert window.events.count("begin_reason") == 1
    finally:
        assert listener.close()
    assert window.events[-1] == "close"
    assert not listener.failed


async def test_real_asyncio_delivery_is_on_event_loop_not_window_thread():
    delivered = asyncio.Event()
    calls = []
    loop_thread = threading.get_ident()

    def callback(request):
        calls.append((threading.get_ident(), request))
        delivered.set()
        listener.complete_shutdown()

    listener, window, _ = make_listener(callback, loop=asyncio.get_running_loop())
    try:
        assert await asyncio.to_thread(window.send, WM_ENDSESSION, 1, -0x80000000) == 0
        await asyncio.wait_for(delivered.wait(), 1)
        assert calls == [(loop_thread, SessionShutdownRequest(0x80000000))]
        assert window.owner_thread != loop_thread
    finally:
        assert listener.close()


@pytest.mark.parametrize("outcome", ["released", "timeout"])
async def test_host_cleanup_signals_end_early_and_completion_does_not_imply_release(outcome):
    events, cleanup_tasks = [], []
    proof = {"retained": True}
    started = asyncio.Event()

    async def cleanup():
        try:
            events.extend(["gate_block", "job_stop", "server_stop"])
            started.set()
            await asyncio.sleep(.05)  # Async drain must run while WndProc waits.
            events.append("drain")
            if outcome == "released":
                events.append("release")
                proof["retained"] = False
            else:
                events.append("timeout_keep_proof")
        finally:
            events.append("attempt_complete")
            listener.complete_shutdown()
            listener.complete_shutdown()  # Idempotent even in nested finally.

    def request_shutdown(request):
        cleanup_tasks.append(asyncio.create_task(cleanup()))

    listener, window, _ = make_listener(request_shutdown, loop=asyncio.get_running_loop())
    sent_at = time.monotonic()
    sending = asyncio.create_task(asyncio.to_thread(window.send, WM_ENDSESSION, 1))
    try:
        await asyncio.wait_for(started.wait(), 1)
        assert not sending.done()
        await asyncio.sleep(.01)
        assert not sending.done()  # The loop advances while the owner thread waits.
        assert await asyncio.wait_for(sending, 1) == 0
        assert time.monotonic() - sent_at < 1
        assert events == ["gate_block", "job_stop", "server_stop", "drain",
                          "release" if outcome == "released" else "timeout_keep_proof",
                          "attempt_complete"]
        assert proof["retained"] == (outcome != "released")
        assert window.events[-1] == "end_reason"
    finally:
        listener.complete_shutdown()
        await asyncio.gather(*cleanup_tasks, return_exceptions=True)
        await sending
        assert listener.close()


async def test_end_wait_is_capped_at_1_8_seconds_without_blocking_asyncio():
    requests = []
    listener, window, _ = make_listener(requests.append, loop=asyncio.get_running_loop())
    before = time.monotonic()
    sending = asyncio.create_task(asyncio.to_thread(window.send, WM_ENDSESSION, 1))
    try:
        ticks = 0
        while not sending.done():
            await asyncio.sleep(.02)
            ticks += 1
        assert await sending == 0
        elapsed = time.monotonic() - before
        assert 1.65 <= elapsed < 2.35
        assert ticks > 10
        assert requests == [SessionShutdownRequest(0)]
        assert window.events[-2:] == ["begin_reason", "end_reason"]
    finally:
        listener.complete_shutdown()
        await sending
        assert listener.close()


def test_close_discards_queued_request_and_is_idempotent():
    requests = []
    listener, window, loop = make_listener(requests.append)
    ending = window.post(WM_ENDSESSION, 1)
    assert loop.scheduled.wait(1)
    assert listener.close()
    assert ending.wait() == 0
    loop.deliver()
    assert requests == []
    assert listener.close()
    assert window.events.count("close") == 1
    assert window.events.count("post_close") == 1
    with pytest.raises(WindowsSessionShutdownError, match="registered twice"):
        listener.register(requests.append)


def test_closed_loop_retains_no_scheduled_shutdown_and_clears_reason():
    listener, window, loop = make_listener()
    try:
        loop.closed = True
        assert window.send(WM_ENDSESSION, 1) == 0
        assert listener.failed
        assert loop.pending == []
        assert window.events[-2:] == ["begin_reason", "end_reason"]
    finally:
        assert listener.close()


def test_reason_failure_does_not_prevent_shutdown_request():
    requests = []
    listener, window, loop = make_listener(requests.append)
    try:
        window.reason_failure = True
        ending = window.post(WM_ENDSESSION, 1)
        assert loop.scheduled.wait(1)
        loop.deliver()
        listener.complete_shutdown()
        assert ending.wait() == 0
        assert requests == [SessionShutdownRequest(0)]
        assert listener.failed
    finally:
        assert listener.close()


def test_callback_failure_is_reported_without_values():
    def fail(request):
        raise RuntimeError("private callback diagnostic")

    listener, window, loop = make_listener(fail)
    try:
        ending = window.post(WM_ENDSESSION, 1)
        assert loop.scheduled.wait(1)
        loop.deliver()
        assert ending.wait() == 0
        assert listener.failed
        assert loop.errors == [{"message": "Windows session shutdown callback failed"}]
    finally:
        assert listener.close()


def test_startup_error_cleans_partial_resources_and_redacts_diagnostic():
    window = FakeWindow(create_failure=True)
    listener = WindowsSessionShutdown(QueuedLoop(), _window_factory=lambda: window)
    with pytest.raises(WindowsSessionShutdownError) as caught:
        listener.register(lambda request: None)
    assert str(caught.value) == "Session listener startup failed"
    assert caught.value.__suppress_context__
    assert window.cleaned.wait(1)
    assert listener.failed and listener.close()
    assert window.events == ["create", "close"]


def test_pump_failure_retires_thread_without_posting_to_other_threads():
    listener, window, loop = make_listener()
    window.queue.put("fail")
    assert window.cleaned.wait(1)
    assert listener.close()
    assert listener.failed and loop.pending == []
    assert window.events == ["create", "close"]


def test_unexpected_clean_pump_exit_is_reported_as_inactive():
    listener, window, _ = make_listener()
    window.queue.put(None)
    assert window.cleaned.wait(1)
    assert listener.close()
    assert listener.failed


def test_cleanup_failure_retains_callback_lifetime_and_is_not_success(monkeypatch):
    class Unclosed(FakeWindow):
        def close(self):
            super().close()
            raise RuntimeError("private native cleanup failure")

    retained = []
    monkeypatch.setattr(module, "_UNCLOSED_WINDOWS", retained)
    window = Unclosed()
    listener, _, _ = make_listener(window=window)
    assert not listener.close()
    assert listener.failed
    assert retained == [window]


def test_late_window_creation_after_registration_timeout_is_cleaned(monkeypatch):
    entered, finish_create = threading.Event(), threading.Event()

    class SlowCreate(FakeWindow):
        def create(self, callback):
            super().create(callback)
            entered.set()
            assert finish_create.wait(3)

    window = SlowCreate()
    listener = WindowsSessionShutdown(QueuedLoop(), _window_factory=lambda: window)
    monkeypatch.setattr(listener._ready, "wait", lambda timeout: False)
    try:
        with pytest.raises(WindowsSessionShutdownError, match="startup failed"):
            listener.register(lambda request: None)
        assert entered.is_set()
        assert not window.cleaned.is_set()
    finally:
        finish_create.set()
        assert listener.close()
    assert window.events == ["create", "close"]


def test_native_pump_error_is_not_dispatched_as_a_message():
    class BadGetMessage:
        def GetMessageW(self, *args):
            return -1

    native = module._WindowsWindow.__new__(module._WindowsWindow)
    native.user = BadGetMessage()
    with pytest.raises(WindowsSessionShutdownError, match="message pump failed"):
        native.pump()


@pytest.mark.parametrize("timer_ok,reason_ok", [(False, True), (True, False)])
def test_optional_reason_failures_do_not_leave_a_timer_or_permanent_reason(timer_ok, reason_ok):
    events = []

    class ReasonAPI:
        def SetTimer(self, *args):
            events.append("timer")
            return timer_ok

        def ShutdownBlockReasonCreate(self, *args):
            events.append("reason")
            return reason_ok

        def KillTimer(self, *args):
            events.append("kill_timer")
            return True

    native = module._WindowsWindow.__new__(module._WindowsWindow)
    native.user, native.hwnd = ReasonAPI(), 12345
    native._reason = native._timer = False
    native.begin_reason()
    assert events == (["timer"] if not timer_ok else ["timer", "reason", "kill_timer"])
    assert not native._reason and not native._timer


def test_close_timeout_is_not_claimed_as_cleanup_and_can_be_retried():
    listener, window, _ = make_listener()
    try:
        window.allow_close = False
        assert not listener.close(timeout=0)
        assert not window.cleaned.is_set()
        window.allow_close = True
        assert listener.close()
    finally:
        window.queue.put(None)
        listener.close()


def test_registration_and_close_contract_validation():
    listener = WindowsSessionShutdown(QueuedLoop())
    async def callback(request):
        pass
    with pytest.raises(TypeError, match="regular callable"):
        listener.register(callback)
    for invalid in (-1, 3, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            listener.close(invalid)
    assert listener.close()
    with pytest.raises(WindowsSessionShutdownError):
        listener.register(lambda request: None)


@pytest.mark.skipif(os.name == "nt", reason="Non-Windows import/registration guard")
def test_non_windows_import_is_harmless_and_registration_is_explicit():
    listener = WindowsSessionShutdown(QueuedLoop())
    with pytest.raises(WindowsSessionShutdownError, match="startup failed"):
        listener.register(lambda request: None)
    assert listener.close()


@pytest.mark.skipif(os.name != "nt", reason="Owned hidden Windows windows only")
async def test_native_hidden_top_level_window_and_only_its_session_messages():
    created, requests = [], []
    requested = asyncio.Event()
    loop = asyncio.get_running_loop()

    def request_shutdown(request):
        requests.append(request)
        requested.set()

    def factory():
        native = module._WindowsWindow()
        created.append(native)
        return native

    listener = WindowsSessionShutdown(loop, _window_factory=factory).register(request_shutdown)
    other = WindowsSessionShutdown(loop, _window_factory=factory).register(request_shutdown)
    try:
        native, other_native = created
        hwnd, other_hwnd = native.hwnd, other_native.hwnd
        user = ctypes.WinDLL("user32", use_last_error=True)
        signatures = {
            "IsWindow": ([wintypes.HWND], wintypes.BOOL),
            "IsWindowVisible": ([wintypes.HWND], wintypes.BOOL),
            "GetParent": ([wintypes.HWND], wintypes.HWND),
            "GetAncestor": ([wintypes.HWND, wintypes.UINT], wintypes.HWND),
            "GetWindowThreadProcessId": ([wintypes.HWND,
                                           ctypes.POINTER(wintypes.DWORD)], wintypes.DWORD),
            "SendMessageTimeoutW": ([wintypes.HWND, wintypes.UINT, ctypes.c_size_t,
                                      ctypes.c_ssize_t, wintypes.UINT, wintypes.UINT,
                                      ctypes.POINTER(ctypes.c_size_t)], ctypes.c_ssize_t),
            "ShutdownBlockReasonQuery": ([wintypes.HWND, wintypes.LPWSTR,
                                           ctypes.POINTER(wintypes.DWORD)], wintypes.BOOL),
        }
        for name, (args, result) in signatures.items():
            function = getattr(user, name)
            function.argtypes, function.restype = args, result
        pid = wintypes.DWORD()
        assert user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) == native.thread_id
        assert pid.value == os.getpid()
        assert user.IsWindow(hwnd) and not user.IsWindowVisible(hwnd)
        assert not user.GetParent(hwnd)
        assert user.GetAncestor(hwnd, 2) == hwnd  # GA_ROOT, not HWND_MESSAGE.
        assert ctypes.sizeof(native._wndproc_type) == ctypes.sizeof(ctypes.c_void_p)
        assert ctypes.sizeof(module._MSG) == (48 if ctypes.sizeof(ctypes.c_void_p) == 8 else 32)
        gc.collect()  # The native callback must remain alive until close().

        def send_owned(target, message, wparam=0, lparam=0):
            # Deliberately never accept an arbitrary/system/broadcast HWND.
            assert target in (hwnd, other_hwnd)
            value = ctypes.c_size_t()
            assert user.SendMessageTimeoutW(target, message, wparam, lparam,
                                             2, 2500, ctypes.byref(value))
            return value.value

        assert await asyncio.to_thread(send_owned, hwnd, WM_QUERYENDSESSION) == 1
        assert await asyncio.to_thread(send_owned, hwnd, WM_ENDSESSION, 0) == 0
        assert not requests
        sent_at = time.monotonic()
        sending = asyncio.create_task(asyncio.to_thread(
            send_owned, hwnd, WM_ENDSESSION, 1, 0x80000000,
        ))
        await asyncio.wait_for(requested.wait(), 1)
        # The reason is present during the bounded native END handler wait.
        buffer = ctypes.create_unicode_buffer(512)
        length = wintypes.DWORD(len(buffer))
        assert user.ShutdownBlockReasonQuery(hwnd, buffer, ctypes.byref(length))
        assert buffer.value == module._REASON
        for _ in range(3):
            await asyncio.sleep(.01)
            assert not sending.done()  # asyncio progresses independently.
        listener.complete_shutdown()
        assert await asyncio.wait_for(sending, 1) == 0
        assert time.monotonic() - sent_at < 1
        assert await asyncio.to_thread(send_owned, hwnd, WM_ENDSESSION, 1, 0x80000000) == 0
        assert requests == [SessionShutdownRequest(0x80000000)]
        length.value = len(buffer)
        assert not user.ShutdownBlockReasonQuery(hwnd, buffer, ctypes.byref(length))
        assert listener.close()
        assert not user.IsWindow(hwnd)
        assert user.IsWindow(other_hwnd)  # Closing one listener cannot close another.
        assert await asyncio.to_thread(send_owned, other_hwnd, WM_QUERYENDSESSION) == 1
        assert other.close()
        assert not user.IsWindow(other_hwnd)
        assert not listener.failed and not other.failed
    finally:
        assert listener.close()
        assert other.close()
