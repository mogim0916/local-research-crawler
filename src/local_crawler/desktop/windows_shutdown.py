"""Best-effort Windows session-end notification, without vetoing shutdown.

The private top-level window is never shown. Message-only windows do not receive
session broadcasts. QUERY is acknowledged immediately; only a confirmed END
requests host cleanup. Its window thread waits at most 1.8 seconds for an explicit
completion signal while the asyncio loop performs cleanup. A shutdown reason
describes that operation; power loss and forced termination can still interrupt
it. This module never releases an ownership claim.
"""

from __future__ import annotations

import asyncio
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import os
import secrets
import threading
import uuid


WM_QUERYENDSESSION = 0x0011
WM_ENDSESSION = 0x0016
_WM_TIMER = 0x0113
_WM_STOP_THREAD = 0x8000 + 73
_REASON_TIMER = 1
_SHUTDOWN_GRACE_SECONDS = 1.8
_REASON_MILLISECONDS = 1800
_REASON = "크롤러의 연결과 진행 중 작업을 안전하게 마무리하고 있습니다."
# A native cleanup failure must not free a callback still registered with USER32.
# Such failures are reported, and these rare references live until process exit.
_UNCLOSED_WINDOWS = []


class WindowsSessionShutdownError(RuntimeError):
    """Value-free error suitable for launcher diagnostics."""


@dataclass(frozen=True)
class SessionShutdownRequest:
    """Confirmed OS request; shutdown and restart cannot be distinguished."""

    flags: int

    @property
    def logoff(self) -> bool:
        return bool(self.flags & 0x80000000)

    @property
    def critical(self) -> bool:
        return bool(self.flags & 0x40000000)

    @property
    def close_app(self) -> bool:
        return bool(self.flags & 1)


class _MSG(ctypes.Structure):
    # Include lPrivate explicitly: Python's wintypes.MSG omits it on some builds.
    _fields_ = [("hwnd", wintypes.HWND), ("message", wintypes.UINT),
                ("wParam", ctypes.c_size_t), ("lParam", ctypes.c_ssize_t),
                ("time", wintypes.DWORD), ("pt", wintypes.POINT),
                ("lPrivate", wintypes.DWORD)]


class _WindowsWindow:
    """Only the creating thread destroys this window, class and reason."""

    def __init__(self):
        if os.name != "nt":
            raise OSError("Windows session notifications require Windows")
        self.user = ctypes.WinDLL("user32", use_last_error=True)
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self._wndproc_type = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
            ctypes.c_size_t, ctypes.c_ssize_t,
        )

        class WNDCLASS(ctypes.Structure):
            _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", self._wndproc_type),
                        ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                        ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HANDLE),
                        ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HANDLE),
                        ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]

        self._class_type = WNDCLASS
        signatures = {
            "RegisterClassW": ([ctypes.POINTER(WNDCLASS)], wintypes.ATOM),
            "UnregisterClassW": ([wintypes.LPCWSTR, wintypes.HINSTANCE], wintypes.BOOL),
            "CreateWindowExW": ([wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                  wintypes.DWORD, *([ctypes.c_int] * 4), wintypes.HWND,
                                  wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p], wintypes.HWND),
            "DefWindowProcW": ([wintypes.HWND, wintypes.UINT, ctypes.c_size_t,
                                 ctypes.c_ssize_t], ctypes.c_ssize_t),
            "DestroyWindow": ([wintypes.HWND], wintypes.BOOL),
            "GetMessageW": ([ctypes.POINTER(_MSG), wintypes.HWND,
                              wintypes.UINT, wintypes.UINT], wintypes.BOOL),
            "TranslateMessage": ([ctypes.POINTER(_MSG)], wintypes.BOOL),
            "DispatchMessageW": ([ctypes.POINTER(_MSG)], ctypes.c_ssize_t),
            "PostThreadMessageW": ([wintypes.DWORD, wintypes.UINT, ctypes.c_size_t,
                                     ctypes.c_ssize_t], wintypes.BOOL),
            "PostQuitMessage": ([ctypes.c_int], None),
            "ShutdownBlockReasonCreate": ([wintypes.HWND, wintypes.LPCWSTR], wintypes.BOOL),
            "ShutdownBlockReasonDestroy": ([wintypes.HWND], wintypes.BOOL),
            "SetTimer": ([wintypes.HWND, ctypes.c_size_t, wintypes.UINT,
                           ctypes.c_void_p], ctypes.c_size_t),
            "KillTimer": ([wintypes.HWND, ctypes.c_size_t], wintypes.BOOL),
        }
        for name, (args, result) in signatures.items():
            function = getattr(self.user, name)
            function.argtypes, function.restype = args, result
        self.kernel.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        self.kernel.GetModuleHandleW.restype = wintypes.HMODULE
        self.kernel.GetCurrentThreadId.argtypes = []
        self.kernel.GetCurrentThreadId.restype = wintypes.DWORD
        self.thread_id = self.kernel.GetCurrentThreadId()
        self._instance = self.kernel.GetModuleHandleW(None)
        self._class_name = "LocalCrawlerSession-" + uuid.uuid4().hex
        self._cookie = secrets.randbits(31) + 1
        self.hwnd = None
        self._registered = False
        self._reason = False
        self._timer = False
        self._wndproc = None

    def create(self, on_message):
        def dispatch(hwnd, message, wparam, lparam):
            try:
                if message == 0x0082 and hwnd == self.hwnd:  # WM_NCDESTROY
                    # An independently closed owned window cannot leave a stale
                    # HWND for later close() to use after handle reuse.
                    self.hwnd = None
                    self._reason = self._timer = False
                    self.user.PostQuitMessage(0)
                if message == _WM_TIMER and wparam == _REASON_TIMER:
                    self.end_reason()
                    return 0
                result = on_message(message, wparam, lparam)
                if result is not None:
                    return result
            except Exception:
                # Never let a Python exception escape a ctypes callback or veto
                # shutdown. Unexpected callback failures cannot authorize release.
                if message == WM_QUERYENDSESSION:
                    return 1
                if message == WM_ENDSESSION:
                    return 0
            return self.user.DefWindowProcW(hwnd, message, wparam, lparam)

        # Retained until the window is destroyed and its class unregistered.
        self._wndproc = self._wndproc_type(dispatch)
        window_class = self._class_type()
        window_class.lpfnWndProc = self._wndproc
        window_class.hInstance = self._instance
        window_class.lpszClassName = self._class_name
        if not self.user.RegisterClassW(ctypes.byref(window_class)):
            raise WindowsSessionShutdownError("Session window registration failed")
        self._registered = True
        # WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE; no WS_VISIBLE, WS_CHILD or owner.
        # NULL parent creates a top-level window, not HWND_MESSAGE (-3).
        self.hwnd = self.user.CreateWindowExW(
            0x00000080 | 0x08000000, self._class_name, "Local Crawler", 0,
            0, 0, 0, 0, None, None, self._instance, None,
        )
        if not self.hwnd:
            raise WindowsSessionShutdownError("Session window creation failed")

    def begin_reason(self):
        # A failed timer must not leave a reason registered indefinitely.
        if not self.user.SetTimer(self.hwnd, _REASON_TIMER, _REASON_MILLISECONDS, None):
            return
        self._timer = True
        self._reason = bool(self.user.ShutdownBlockReasonCreate(self.hwnd, _REASON))
        if not self._reason:
            self.end_reason()

    def end_reason(self):
        if not self.hwnd:
            self._reason = self._timer = False
            return
        if self._reason:
            if not self.user.ShutdownBlockReasonDestroy(self.hwnd):
                # Keep the timer so a transient failure is retried. Destroying
                # our window in close() also removes its associated resources.
                return
            self._reason = False
        if self._timer:
            self.user.KillTimer(self.hwnd, _REASON_TIMER)
            self._timer = False

    def pump(self):
        message = _MSG()
        while True:
            result = self.user.GetMessageW(ctypes.byref(message), None, 0, 0)
            if result == -1:
                raise WindowsSessionShutdownError("Session message pump failed")
            if result == 0:
                return
            if (not message.hwnd and message.message == _WM_STOP_THREAD
                    and message.wParam == self._cookie):
                return
            self.user.TranslateMessage(ctypes.byref(message))
            self.user.DispatchMessageW(ctypes.byref(message))

    def post_close(self):
        # The listener lock prevents this thread ID being retired/reused while
        # posting. No process/window discovery and no HWND_BROADCAST are used.
        return bool(self.user.PostThreadMessageW(
            self.thread_id, _WM_STOP_THREAD, self._cookie, 0,
        ))

    def close(self):
        self.end_reason()
        if self.hwnd:
            if not self.user.DestroyWindow(self.hwnd):
                raise WindowsSessionShutdownError("Session window cleanup failed")
            self.hwnd = None
        if self._registered:
            if not self.user.UnregisterClassW(self._class_name, self._instance):
                raise WindowsSessionShutdownError("Session window class cleanup failed")
            self._registered = False
        self._wndproc = None


class WindowsSessionShutdown:
    """Register one regular callback on the supplied/running asyncio loop.

    ``register(callback)`` returns this listener; callback(request) runs once for
    confirmed WM_ENDSESSION(TRUE), never for QUERY or ENDSESSION(FALSE). It must
    synchronously request the host's short shutdown mode, rather than return an
    un-awaited coroutine. The host must call ``complete_shutdown()`` in its short
    cleanup finally, including timeout/failure: that signal means its attempt
    ended, not that an ownership release succeeded. The END handler waits only
    on that event, for at most 1.8 seconds, without holding the listener lock or
    running network/async work on the window thread.

    ``close()`` wakes any END wait, detaches notifications and joins only our
    window thread for at most its timeout; False means cleanup is unconfirmed.
    Close before closing the asyncio loop. Non-Windows callers should skip
    registration. Registration failures are explicit and never imply shutdown.
    """

    def __init__(self, loop=None, *, _window_factory=_WindowsWindow):
        self._loop = loop
        self._window_factory = _window_factory
        self._lock = threading.RLock()
        self._closed = threading.Event()
        self._ready = threading.Event()
        self._failed = threading.Event()
        self._shutdown_complete = threading.Event()
        self._window = None
        self._thread = None
        self._callback = None
        self._confirmed = False
        self._cleanup_ok = False

    @property
    def failed(self) -> bool:
        return self._failed.is_set()

    def register(self, callback):
        if not callable(callback) or asyncio.iscoroutinefunction(callback):
            raise TypeError("Session shutdown callback must be a regular callable")
        with self._lock:
            if self._thread is not None or self._closed.is_set():
                raise WindowsSessionShutdownError("Session listener cannot be registered twice")
            self._loop = self._loop or asyncio.get_running_loop()
            self._callback = callback
            self._thread = threading.Thread(target=self._run, name="lrc-session-end", daemon=True)
            self._thread.start()
        if not self._ready.wait(2) or self.failed:
            self.close()
            raise WindowsSessionShutdownError("Session listener startup failed") from None
        return self

    def _run(self):
        window = None
        try:
            window = self._window_factory()
            window.create(self._message)
            with self._lock:
                # Creation may finish after register() timed out. In that case
                # leave immediately rather than orphaning a message thread.
                if self._closed.is_set():
                    return
                self._window = window
                self._ready.set()
            window.pump()
            if not self._closed.is_set():
                self._failed.set()  # Unexpected pump exit is not active monitoring.
        except Exception:
            self._failed.set()
        finally:
            # Retire our thread ID under the same lock used by close/post_close.
            with self._lock:
                self._window = None
            if window is not None:
                try:
                    window.close()
                    self._cleanup_ok = True
                except Exception:
                    self._failed.set()
                    _UNCLOSED_WINDOWS.append(window)
            else:
                self._cleanup_ok = True
            self._ready.set()

    def _message(self, message, wparam, lparam):
        if message == WM_QUERYENDSESSION:
            # In particular, do not stop/release on a query that may be cancelled.
            return 1
        if message != WM_ENDSESSION:
            return None
        if not wparam:
            if not self._confirmed and self._window is not None:
                self._window.end_reason()
            return 0
        with self._lock:
            if self._confirmed or self._closed.is_set():
                return 0
            self._confirmed = True
            if self._window is not None:
                try:
                    self._window.begin_reason()
                except Exception:
                    # An optional UI reason must not prevent host shutdown.
                    self._failed.set()
            request = SessionShutdownRequest(lparam & 0xffffffff)
            try:
                self._loop.call_soon_threadsafe(self._deliver, request)
            except RuntimeError:  # Loop already closed: retain all host proof.
                self._failed.set()
                if self._window is not None:
                    self._window.end_reason()
                return 0
        # The OS may terminate this process as soon as all END handlers return.
        # Give the independent asyncio thread a strictly bounded opportunity to
        # finish. Never hold _lock here: complete/close must remain callable.
        try:
            self._shutdown_complete.wait(_SHUTDOWN_GRACE_SECONDS)
        finally:
            if self._window is not None:
                self._window.end_reason()
        return 0

    def _deliver(self, request):
        if self._closed.is_set():
            return
        try:
            self._callback(request)
        except Exception:
            self._failed.set()
            self.complete_shutdown()
            self._loop.call_exception_handler({"message": "Windows session shutdown callback failed"})

    def complete_shutdown(self):
        """Thread-safe, idempotent end-of-attempt signal; never authorizes release.

        Call in the host cleanup finally, whether successful, timed out or failed.
        Claim/proof retention remains the host's responsibility. No Win32 calls
        occur here; reason cleanup happens on the window's creating thread.
        """
        self._shutdown_complete.set()

    def close(self, timeout=1.0) -> bool:
        if not 0 <= timeout <= 2:
            raise ValueError("Session listener close timeout must be between zero and two seconds")
        with self._lock:
            self._closed.set()
            self.complete_shutdown()
            thread = self._thread
            if thread is None:
                return True
            if self._window is not None:
                try:
                    self._window.post_close()
                except Exception:
                    self._failed.set()
        if thread is not threading.current_thread():
            thread.join(timeout)
        return not thread.is_alive() and self._cleanup_ok
