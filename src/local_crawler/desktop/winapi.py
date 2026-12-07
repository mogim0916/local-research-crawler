"""Small Windows APIs; importing on another OS is harmless."""
from __future__ import annotations

from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import uuid

_FOLDERS = {
    "desktop": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641",
    "programs": "A77F5D77-2E2B-44C3-A6A2-ABA601054A51",
    "local_app_data": "F1B32785-6FBA-4FCF-9D55-7B8E7F157091",
}


class GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16),
                ("Data3", ctypes.c_uint16), ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def make(cls, value: str):
        return cls.from_buffer_copy(uuid.UUID(value).bytes_le)


def _windows():
    if os.name != "nt":
        raise OSError("이 작업은 Windows에서 지원합니다.")


def _check(result):
    if result < 0:
        raise OSError(f"Windows API failed (HRESULT {result & 0xffffffff:08x})")


def known_folder(name: str) -> Path:
    _windows()
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    ole = ctypes.OleDLL("ole32")
    shell.SHGetKnownFolderPath.argtypes = [ctypes.POINTER(GUID), wintypes.DWORD,
                                          wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
    shell.SHGetKnownFolderPath.restype = ctypes.c_long
    ole.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    pointer = ctypes.c_void_p()
    _check(shell.SHGetKnownFolderPath(ctypes.byref(GUID.make(_FOLDERS[name])), 0,
                                      None, ctypes.byref(pointer)))
    try:
        return Path(ctypes.wstring_at(pointer.value))
    finally:
        ole.CoTaskMemFree(pointer)


def process_created(pid: int) -> str | None:
    _windows()
    if type(pid) is not int or not 0 < pid <= 0xffffffff:
        return None
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel.GetProcessTimes.restype = wintypes.BOOL
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    handle = kernel.OpenProcess(0x1000 | 0x100000, False, pid)
    if not handle:
        return None
    try:
        # A retained Popen HANDLE can keep an exited process object queryable.
        # Creation time alone does not prove that the process is still alive.
        if kernel.WaitForSingleObject(handle, 0) != 258:  # WAIT_TIMEOUT = running
            return None
        values = [wintypes.FILETIME() for _ in range(4)]
        if not kernel.GetProcessTimes(handle, *(ctypes.byref(v) for v in values)):
            return None
        return str((values[0].dwHighDateTime << 32) | values[0].dwLowDateTime)
    finally:
        kernel.CloseHandle(handle)


def message(title: str, text: str, *, confirm: bool = False) -> bool:
    _windows()
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.MessageBoxW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT]
    user.MessageBoxW.restype = ctypes.c_int
    flags = (0x00000004 | 0x00000100 | 0x00000030) if confirm else 0x00000010
    result = user.MessageBoxW(None, text, title, flags)
    return result == 6 if confirm else True


@contextmanager
def _shell_link():
    _windows()
    ole = ctypes.OleDLL("ole32")
    ole.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    ole.CoInitializeEx.restype = ctypes.c_long
    initialized = ole.CoInitializeEx(None, 2)
    changed_mode = (initialized & 0xffffffff) == 0x80010106
    if not changed_mode:
        _check(initialized)
    ole.CoCreateInstance.argtypes = [ctypes.POINTER(GUID), ctypes.c_void_p, wintypes.DWORD,
                                    ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)]
    ole.CoCreateInstance.restype = ctypes.c_long
    pointer = ctypes.c_void_p()
    try:
        _check(ole.CoCreateInstance(ctypes.byref(GUID.make("00021401-0000-0000-C000-000000000046")),
                                    None, 1,
                                    ctypes.byref(GUID.make("000214F9-0000-0000-C000-000000000046")),
                                    ctypes.byref(pointer)))

        def call(index, *types):
            address = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents[index]
            return ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *types)(address)

        persist = ctypes.c_void_p()
        _check(call(0, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p))(
            pointer, ctypes.byref(GUID.make("0000010B-0000-0000-C000-000000000046")),
            ctypes.byref(persist)))

        def persist_call(index, *types):
            address = ctypes.cast(persist, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents[index]
            return ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *types)(address)

        try:
            yield pointer, call, persist, persist_call
        finally:
            persist_call(2)(persist)
    finally:
        if pointer.value:
            address = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents[2]
            ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(address)(pointer)
        if not changed_mode:
            ole.CoUninitialize()


def save_shortcut(path: Path, *, target: str, arguments: str, working_directory: str,
                  description: str, icon: str):
    with _shell_link() as (pointer, call, persist, persist_call):
        for index, value in ((20, target), (11, arguments), (9, working_directory), (7, description)):
            _check(call(index, ctypes.c_wchar_p)(pointer, value))
        _check(call(17, ctypes.c_wchar_p, ctypes.c_int)(pointer, icon, 0))
        _check(call(15, ctypes.c_int)(pointer, 1))
        _check(persist_call(6, ctypes.c_wchar_p, wintypes.BOOL)(persist, str(path), True))


def load_shortcut(path: Path) -> dict:
    with _shell_link() as (pointer, call, persist, persist_call):
        _check(persist_call(5, ctypes.c_wchar_p, wintypes.DWORD)(persist, str(path), 0))
        result = {}
        buffer = ctypes.create_unicode_buffer(32768)
        _check(call(3, ctypes.c_wchar_p, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)(
            pointer, buffer, len(buffer), None, 4))
        result["target"] = buffer.value
        for index, name in ((10, "arguments"), (8, "working_directory"), (6, "description")):
            _check(call(index, ctypes.c_wchar_p, ctypes.c_int)(pointer, buffer, len(buffer)))
            result[name] = buffer.value
        icon_index = ctypes.c_int()
        _check(call(16, ctypes.c_wchar_p, ctypes.c_int, ctypes.POINTER(ctypes.c_int))(
            pointer, buffer, len(buffer), ctypes.byref(icon_index)))
        result["icon"] = buffer.value
        result["icon_index"] = icon_index.value
        return result
