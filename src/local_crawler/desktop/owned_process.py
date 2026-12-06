"""Windows child trees owned by this launcher, never discovered by PID.

The Job handle is private and non-inheritable. Windows closes it even when the
launcher crashes, killing its entire child tree. Assignment happens while the
first thread is suspended, so descendants cannot escape the job during startup.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import math
import os
from pathlib import Path
import subprocess
import threading
import time


class OwnedProcessError(RuntimeError):
    """A deliberately value-free error: argv and environment may contain secrets."""


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint64) for name in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
    )]


class _BASIC_LIMIT(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64), ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD), ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD),
    ]


class _EXTENDED_LIMIT(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BASIC_LIMIT), ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class _ACCOUNTING(ctypes.Structure):
    _fields_ = [
        ("TotalUserTime", ctypes.c_int64), ("TotalKernelTime", ctypes.c_int64),
        ("ThisPeriodTotalUserTime", ctypes.c_int64),
        ("ThisPeriodTotalKernelTime", ctypes.c_int64),
        ("TotalPageFaultCount", wintypes.DWORD), ("TotalProcesses", wintypes.DWORD),
        ("ActiveProcesses", wintypes.DWORD),
        ("TotalTerminatedProcesses", wintypes.DWORD),
    ]


class _STARTUPINFO(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR), ("lpTitle", wintypes.LPWSTR),
        *[(name, wintypes.DWORD) for name in (
            "dwX", "dwY", "dwXSize", "dwYSize", "dwXCountChars",
            "dwYCountChars", "dwFillAttribute", "dwFlags",
        )],
        ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.POINTER(wintypes.BYTE)),
        ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
    ]


class _PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD),
    ]


class _WindowsAPI:
    def __init__(self):
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        signatures = {
            "CreateJobObjectW": ([ctypes.c_void_p, wintypes.LPCWSTR], wintypes.HANDLE),
            "SetInformationJobObject": ([wintypes.HANDLE, ctypes.c_int,
                                          ctypes.c_void_p, wintypes.DWORD], wintypes.BOOL),
            "CreateProcessW": ([wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p,
                                ctypes.c_void_p, wintypes.BOOL, wintypes.DWORD,
                                ctypes.c_void_p, wintypes.LPCWSTR,
                                ctypes.POINTER(_STARTUPINFO),
                                ctypes.POINTER(_PROCESS_INFORMATION)], wintypes.BOOL),
            "AssignProcessToJobObject": ([wintypes.HANDLE, wintypes.HANDLE], wintypes.BOOL),
            "ResumeThread": ([wintypes.HANDLE], wintypes.DWORD),
            "TerminateProcess": ([wintypes.HANDLE, wintypes.UINT], wintypes.BOOL),
            "TerminateJobObject": ([wintypes.HANDLE, wintypes.UINT], wintypes.BOOL),
            "QueryInformationJobObject": ([wintypes.HANDLE, ctypes.c_int,
                                            ctypes.c_void_p, wintypes.DWORD,
                                            ctypes.c_void_p], wintypes.BOOL),
            "WaitForSingleObject": ([wintypes.HANDLE, wintypes.DWORD], wintypes.DWORD),
            "CloseHandle": ([wintypes.HANDLE], wintypes.BOOL),
        }
        for name, (args, result) in signatures.items():
            function = getattr(self.kernel, name)
            function.argtypes = args
            function.restype = result

    @staticmethod
    def fail(operation):
        raise OwnedProcessError(f"{operation} failed (Windows error {ctypes.get_last_error()})")

    def create_job(self):
        job = self.kernel.CreateJobObjectW(None, None)
        if not job:
            self.fail("CreateJobObject")
        return job

    def configure_job(self, job):
        limits = _EXTENDED_LIMIT()
        # Deliberately no BREAKAWAY_OK or SILENT_BREAKAWAY_OK.
        limits.BasicLimitInformation.LimitFlags = 0x00002000  # KILL_ON_JOB_CLOSE
        if not self.kernel.SetInformationJobObject(job, 9, ctypes.byref(limits),
                                                   ctypes.sizeof(limits)):
            self.fail("SetInformationJobObject")

    def create_suspended(self, argv, env, cwd):
        command = ctypes.create_unicode_buffer(subprocess.list2cmdline(argv))
        # Windows requires two terminal NULs, including for an empty environment.
        block = "\0".join(f"{key}={value}" for key, value in
                          sorted(env.items(), key=lambda item: item[0].upper())) + "\0\0"
        environment = ctypes.create_unicode_buffer(block)
        startup = _STARTUPINFO()
        startup.cb = ctypes.sizeof(startup)
        # Explicit NULL streams, no console window, and no inherited handles: children
        # cannot emit command-line credentials to the launcher's logs.
        startup.dwFlags = 0x00000100  # STARTF_USESTDHANDLES
        info = _PROCESS_INFORMATION()
        if not self.kernel.CreateProcessW(
            argv[0], command, None, None, False,
            0x00000004 | 0x08000000 | 0x00000400,  # SUSPENDED | NO_WINDOW | UNICODE_ENV
            environment, str(cwd), ctypes.byref(startup), ctypes.byref(info),
        ):
            self.fail("CreateProcess")
        return info.hProcess, info.hThread

    def assign(self, job, process):
        if not self.kernel.AssignProcessToJobObject(job, process):
            self.fail("AssignProcessToJobObject")

    def resume(self, thread):
        if self.kernel.ResumeThread(thread) == 0xFFFFFFFF:
            self.fail("ResumeThread")

    def active_count(self, job):
        accounting = _ACCOUNTING()
        if not self.kernel.QueryInformationJobObject(
            job, 1, ctypes.byref(accounting), ctypes.sizeof(accounting), None,
        ):
            self.fail("QueryInformationJobObject")
        return accounting.ActiveProcesses

    def terminate_job(self, job):
        if not self.kernel.TerminateJobObject(job, 1):
            self.fail("TerminateJobObject")

    def root_running(self, process):
        result = self.kernel.WaitForSingleObject(process, 0)
        if result == 258:  # WAIT_TIMEOUT: the exact creation handle is not signaled.
            return True
        if result == 0:  # WAIT_OBJECT_0
            return False
        self.fail("WaitForSingleObject")

    def terminate_process(self, process):
        if self.kernel.WaitForSingleObject(process, 0) == 0:
            return
        if not self.kernel.TerminateProcess(process, 1):
            if self.kernel.WaitForSingleObject(process, 0) != 0:
                self.fail("TerminateProcess")
        if self.kernel.WaitForSingleObject(process, 5000) != 0:
            self.fail("WaitForSingleObject")

    def close(self, handle):
        if not self.kernel.CloseHandle(handle):
            self.fail("CloseHandle")


class OwnedProcess:
    """One Windows launch with an owned Job. Instantiate again to restart.

    The caller supplies the entire child environment (including any whitelist).
    ``is_running`` includes descendants after the original executable exits.
    ``is_root_running`` checks only the original creation handle.
    ``stop``/``close`` return False when tree termination cannot be confirmed;
    callers must retain shared ownership in that case.
    """

    def __init__(self, argv: list[str], *, env: dict[str, str], cwd: Path):
        self._lock = threading.RLock()
        self._job = self._process = self._thread = None
        self._api = None
        self._assigned = False
        self._started = self._closed = False
        try:
            valid = (
                isinstance(argv, list) and bool(argv)
                and all(isinstance(arg, str) and "\0" not in arg for arg in argv)
                and Path(argv[0]).is_absolute()
                and Path(argv[0]).suffix.lower() == ".exe"
                and isinstance(env, dict)
                and all(isinstance(key, str) and key and "=" not in key and "\0" not in key
                        and isinstance(value, str) and "\0" not in value
                        for key, value in env.items())
                and len({key.upper() for key in env}) == len(env)
                and isinstance(cwd, Path) and cwd.is_absolute() and "\0" not in str(cwd)
            )
        except Exception:
            valid = False
        if not valid:
            raise OwnedProcessError("Invalid owned process configuration") from None
        self._argv, self._env, self._cwd = argv.copy(), env.copy(), cwd

    def start(self) -> OwnedProcess:
        with self._lock:
            if os.name != "nt":
                raise OwnedProcessError("Owned processes require Windows")
            if self._closed or self._started:
                if not self._closed and self.is_running():
                    return self
                raise OwnedProcessError("Owned process cannot be restarted")
            try:
                self._api = _WindowsAPI()
                self._job = self._api.create_job()
                self._api.configure_job(self._job)
                self._process, self._thread = self._api.create_suspended(
                    self._argv, self._env, self._cwd,
                )
                self._api.assign(self._job, self._process)
                self._assigned = True
                self._api.resume(self._thread)
                self._api.close(self._thread)
                self._thread = None
                self._started = True
                return self
            except Exception:
                # Keep handles when termination cannot be confirmed, permitting
                # close() retries. In particular, a failed job assignment must
                # not abandon a still-suspended, unassigned child.
                self._closed = True
                if self._process:
                    try:
                        self._api.terminate_process(self._process)
                    except Exception:
                        pass
                self.close()
                raise OwnedProcessError("Owned process startup failed") from None

    def is_running(self) -> bool:
        with self._lock:
            if not self._job:
                return False
            # A query error must not be mistaken for a stopped tree.
            try:
                return self._api.active_count(self._job) > 0
            except Exception:
                raise OwnedProcessError("Owned process status unavailable") from None

    def is_root_running(self) -> bool:
        """Whether the exact original process is alive, excluding descendants."""
        with self._lock:
            if not self._process:
                return False
            try:
                return self._api.root_running(self._process)
            except Exception:
                raise OwnedProcessError("Owned root process status unavailable") from None

    def stop(self, timeout: float = 5) -> bool:
        with self._lock:
            if not self._job and not self._process:
                return True
            try:
                timeout = float(timeout)
                if not math.isfinite(timeout) or timeout < 0:
                    return False
                deadline = time.monotonic() + timeout
                if self._process and not self._assigned:
                    # Assignment failed: target only the exact creation handle.
                    self._api.terminate_process(self._process)
                if not self._job:
                    return True
                if self._api.active_count(self._job):
                    self._api.terminate_job(self._job)
                # Job accounting can reach zero just before the original
                # process handle becomes signaled. Confirm both conditions.
                while (self._api.active_count(self._job)
                       or (self._process and self._api.root_running(self._process))):
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return False
                    time.sleep(min(0.01, remaining))
                return True
            except Exception:
                return False

    def close(self) -> bool:
        with self._lock:
            if not self.stop():
                return False
            try:
                for attribute in ("_thread", "_process", "_job"):
                    handle = getattr(self, attribute)
                    if handle:
                        self._api.close(handle)
                        setattr(self, attribute, None)
            except Exception:
                return False
            self._closed = True
            return True

    def __del__(self):
        # No wait during GC/interpreter teardown. Closing the job enforces the
        # same kill policy as an abrupt launcher exit.
        # An assignment failure can leave an unassigned suspended process only
        # when an OS cleanup call also failed. Retry its exact handle first.
        if getattr(self, "_process", None) and not getattr(self, "_assigned", False):
            try:
                self._api.terminate_process(self._process)
            except Exception:
                pass
        for handle in (getattr(self, "_job", None), getattr(self, "_thread", None),
                       getattr(self, "_process", None)):
            if handle:
                try:
                    self._api.close(handle)
                except Exception:
                    pass
