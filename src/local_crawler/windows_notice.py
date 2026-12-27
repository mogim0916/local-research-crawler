"""A short-lived Windows tray balloon. Text is never a command, URL or markup."""

from __future__ import annotations

import asyncio
import ctypes
import sys
import unicodedata
from ctypes import wintypes as w


def plain_text(text: str) -> str:
    visible = "".join(" " if unicodedata.category(c).startswith("C") else c for c in text[:2048])
    # The shell's buffer counts UTF-16 code units, including surrogate pairs.
    return " ".join(visible.split())[:200].encode("utf-16-le")[:400].decode("utf-16-le", "ignore")


class _Icon(ctypes.Structure):
    # NOTIFYICONDATAW, version 2 (ends just before guidItem).
    _fields_ = [("cbSize", w.DWORD), ("hWnd", w.HWND), ("uID", w.UINT), ("uFlags", w.UINT),
                ("uCallbackMessage", w.UINT), ("hIcon", w.HICON), ("szTip", w.WCHAR * 128),
                ("dwState", w.DWORD), ("dwStateMask", w.DWORD), ("szInfo", w.WCHAR * 256),
                ("uTimeout", w.UINT), ("szInfoTitle", w.WCHAR * 64), ("dwInfoFlags", w.DWORD)]


class WindowsNotice:
    """Call on the runner's event loop. Keep the tray icon alive while Windows shows the message."""

    def __init__(self):
        self._active = {}

    def __call__(self, text: str) -> bool:
        message = plain_text(text)
        if not message or sys.platform != "win32" or len(self._active) >= 8:
            return False
        loop = asyncio.get_running_loop()
        ui = ctypes.WinDLL("user32")
        create = ui.CreateWindowExW
        create.argtypes = [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, ctypes.c_int, ctypes.c_int,
                           ctypes.c_int, ctypes.c_int, w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID]
        create.restype = w.HWND
        ui.DestroyWindow.argtypes = [w.HWND]
        ui.LoadIconW.argtypes = [w.HINSTANCE, w.LPVOID]
        ui.LoadIconW.restype = w.HICON
        send = ctypes.WinDLL("shell32").Shell_NotifyIconW
        send.argtypes = [w.DWORD, ctypes.POINTER(_Icon)]
        send.restype = w.BOOL
        hwnd = create(0, "STATIC", "", 0, 0, 0, 0, 0, -3, None, None, None)
        if not hwnd:
            return False
        icon = _Icon(cbSize=_Icon.dwInfoFlags.offset + 4, hWnd=hwnd, uID=1, uFlags=2,
                     hIcon=ui.LoadIconW(None, 32516))

        def remove():
            send(2, ctypes.byref(icon))
            ui.DestroyWindow(hwnd)
            self._active.pop(hwnd, None)

        if not send(0, ctypes.byref(icon)):
            ui.DestroyWindow(hwnd)
            return False
        icon.uFlags = 16  # NIF_INFO
        icon.szInfo, icon.szInfoTitle, icon.dwInfoFlags = message, "페이지 변경 알림", 1
        if not send(1, ctypes.byref(icon)):
            remove()
            return False
        self._active[hwnd] = (loop.call_later(15, remove), remove)
        return True

    def close(self):
        for timer, remove in list(self._active.values()):
            timer.cancel()
            remove()
