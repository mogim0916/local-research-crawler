from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from local_crawler.desktop import owned_process as module
from local_crawler.desktop.owned_process import OwnedProcess, OwnedProcessError


class FakeAPI:
    def __init__(self, fail_at=None):
        self.events = []
        self.fail_at = fail_at
        self.active = 1
        self.confirm_termination = True
        self.root_alive = True

    def event(self, name, *args):
        self.events.append((name, *args))
        if name == self.fail_at:
            raise RuntimeError("secret argv/environment should never appear")

    def create_job(self):
        self.event("create_job")
        return 100

    def configure_job(self, job):
        self.event("configure_job", job)

    def create_suspended(self, argv, env, cwd):
        self.event("create_suspended")
        self.configuration = (argv, env, cwd)
        return 200, 300

    def assign(self, job, process):
        self.event("assign", job, process)

    def resume(self, thread):
        self.event("resume", thread)

    def close(self, handle):
        self.event("close", handle)

    def active_count(self, job):
        self.event("active_count", job)
        return self.active

    def terminate_job(self, job):
        self.event("terminate_job", job)
        if self.confirm_termination:
            self.active = 0
            self.root_alive = False

    def terminate_process(self, process):
        self.event("terminate_process", process)
        self.root_alive = False

    def root_running(self, process):
        self.event("root_running", process)
        return self.root_alive


def fake_process(monkeypatch, tmp_path, *, fail_at=None):
    api = FakeAPI(fail_at)
    monkeypatch.setattr(module, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(module, "_WindowsAPI", lambda: api)
    process = OwnedProcess([str(tmp_path / "helper.exe"), "private argument"],
                           env={"TOKEN": "private token"}, cwd=tmp_path)
    return process, api


def test_assignment_precedes_first_thread_resume(monkeypatch, tmp_path):
    process, api = fake_process(monkeypatch, tmp_path)
    assert process.start() is process
    assert api.events[:6] == [
        ("create_job",), ("configure_job", 100), ("create_suspended",),
        ("assign", 100, 200), ("resume", 300), ("close", 300),
    ]
    assert process.start() is process
    assert sum(event[0] == "create_suspended" for event in api.events) == 1
    assert process.close()


@pytest.mark.parametrize("failure", ["create_job", "configure_job", "create_suspended",
                                     "assign", "resume"])
def test_start_failure_cleans_only_created_handles(monkeypatch, tmp_path, failure):
    process, api = fake_process(monkeypatch, tmp_path, fail_at=failure)
    with pytest.raises(OwnedProcessError) as caught:
        process.start()
    assert str(caught.value) == "Owned process startup failed"
    assert caught.value.__suppress_context__
    if failure in {"assign", "resume"}:
        assert ("terminate_process", 200) in api.events
        assert ("close", 200) in api.events
        assert ("close", 300) in api.events
    else:
        assert not any(event[0] == "terminate_process" for event in api.events)
    if failure != "create_job":
        assert ("close", 100) in api.events
    if failure == "assign":
        assert not any(event[0] == "resume" for event in api.events)
    assert process.close()


def test_stop_requires_confirmed_zero_and_close_is_repeatable(monkeypatch, tmp_path):
    process, api = fake_process(monkeypatch, tmp_path)
    process.start()
    api.confirm_termination = False
    assert process.is_running()
    assert not process.stop(timeout=0)
    assert process._job == 100
    api.confirm_termination = True
    assert process.stop()
    assert not process.is_running()
    assert process.close()
    assert process.close()
    assert api.events.count(("close", 100)) == 1
    assert api.events.count(("close", 200)) == 1
    with pytest.raises(OwnedProcessError, match="cannot be restarted"):
        process.start()


def test_status_failure_is_not_treated_as_successful_stop(monkeypatch, tmp_path):
    process, api = fake_process(monkeypatch, tmp_path)
    process.start()
    api.fail_at = "active_count"
    with pytest.raises(OwnedProcessError, match="status unavailable"):
        process.is_running()
    assert not process.stop()
    assert not process.close()
    assert process._job == 100
    api.fail_at = None
    assert process.close()


def test_root_liveness_uses_retained_creation_handle_and_redacts_errors(monkeypatch, tmp_path):
    process, api = fake_process(monkeypatch, tmp_path)
    assert not process.is_root_running()
    process.start()
    assert process.is_root_running()
    assert ("root_running", 200) in api.events
    api.root_alive = False
    assert not process.is_root_running()
    assert process.is_running()
    api.fail_at = "root_running"
    with pytest.raises(OwnedProcessError) as caught:
        process.is_root_running()
    assert str(caught.value) == "Owned root process status unavailable"
    assert caught.value.__suppress_context__
    api.fail_at = None
    assert process.close()
    assert not process.is_root_running()


def test_job_zero_is_insufficient_until_root_handle_is_signaled(monkeypatch, tmp_path):
    process, api = fake_process(monkeypatch, tmp_path)
    process.start()
    api.active = 0
    assert not process.is_running()
    assert process.is_root_running()
    assert not process.stop(timeout=0)
    assert process._job == 100
    api.root_alive = False
    assert process.stop(timeout=0)
    assert process.close()


@pytest.mark.parametrize("wait_result,expected", [(258, True), (0, False),
                                                  (0xFFFFFFFF, None), (128, None)])
def test_root_wait_accepts_only_live_or_exited_results(wait_result, expected):
    calls = []

    def wait(handle, milliseconds):
        calls.append((handle, milliseconds))
        return wait_result

    def fail(operation):
        raise OwnedProcessError(operation)

    api = object.__new__(module._WindowsAPI)
    api.kernel = SimpleNamespace(WaitForSingleObject=wait)
    api.fail = fail
    if expected is None:
        with pytest.raises(OwnedProcessError, match="WaitForSingleObject"):
            api.root_running(200)
    else:
        assert api.root_running(200) is expected
    assert calls == [(200, 0)]


@pytest.mark.parametrize("timeout", [-1, float("nan"), float("inf"), "secret"])
def test_invalid_timeout_is_fail_closed(monkeypatch, tmp_path, timeout):
    process, _ = fake_process(monkeypatch, tmp_path)
    process.start()
    assert not process.stop(timeout)
    assert process.close()


@pytest.mark.parametrize("argv,env", [
    ([], {}), (["relative.exe"], {}), (["/absolute.cmd"], {}),
    (["/helper.exe", "a\0secret"], {}), (["/helper.exe"], {"BAD=KEY": "secret"}),
    (["/helper.exe"], {"KEY": "a\0secret"}),
    (["/helper.exe"], {"key": "1", "KEY": "2"}),
    (["/helper.exe"], {"": "secret"}),
])
def test_configuration_errors_do_not_echo_secrets(tmp_path, argv, env):
    with pytest.raises(OwnedProcessError) as caught:
        OwnedProcess(argv, env=env, cwd=tmp_path)
    assert str(caught.value) == "Invalid owned process configuration"


def test_non_windows_is_unsupported(monkeypatch, tmp_path):
    monkeypatch.setattr(module, "os", SimpleNamespace(name="posix"))
    process = OwnedProcess([str(tmp_path / "helper.exe")], env={}, cwd=tmp_path)
    with pytest.raises(OwnedProcessError, match="require Windows"):
        process.start()
    assert process.close()


def test_win32_creation_uses_explicit_exe_private_streams_and_unicode_env(tmp_path):
    observed = {}

    def create(application, command, process_attributes, thread_attributes, inherit,
               flags, environment, cwd, startup_pointer, info_pointer):
        observed.update(application=application, command=command.value, inherit=inherit,
                        flags=flags, environment=environment[:], cwd=cwd,
                        process_attributes=process_attributes, thread_attributes=thread_attributes)
        startup = ctypes.cast(startup_pointer, ctypes.POINTER(module._STARTUPINFO)).contents
        observed["startup"] = (startup.dwFlags, startup.hStdInput, startup.hStdOutput,
                               startup.hStdError)
        info = ctypes.cast(info_pointer, ctypes.POINTER(module._PROCESS_INFORMATION)).contents
        info.hProcess, info.hThread = 200, 300
        return True

    api = object.__new__(module._WindowsAPI)
    api.kernel = SimpleNamespace(CreateProcessW=create)
    argv = [str(tmp_path / "한글 폴더" / "helper.exe"), "space and 한글", 'quote"value']
    assert api.create_suspended(argv, {"z": "last", "A": "한글"}, tmp_path) == (200, 300)
    assert observed["application"] == argv[0]
    assert observed["command"] == subprocess.list2cmdline(argv)
    assert observed["inherit"] is False
    assert observed["flags"] == 0x08000404
    assert observed["process_attributes"] is observed["thread_attributes"] is None
    assert observed["startup"] == (0x100, None, None, None)
    assert observed["environment"].startswith("A=한글\0z=last\0\0")
    assert observed["cwd"] == str(tmp_path)


def test_job_policy_kills_on_close_without_breakaway():
    observed = {}

    def configure(job, info_class, pointer, length):
        limits = ctypes.cast(pointer, ctypes.POINTER(module._EXTENDED_LIMIT)).contents
        observed.update(job=job, info_class=info_class, length=length,
                        flags=limits.BasicLimitInformation.LimitFlags)
        return True

    api = object.__new__(module._WindowsAPI)
    api.kernel = SimpleNamespace(SetInformationJobObject=configure)
    api.configure_job(100)
    assert observed == {"job": 100, "info_class": 9,
                        "length": ctypes.sizeof(module._EXTENDED_LIMIT), "flags": 0x2000}


def test_failed_cleanup_keeps_exact_unassigned_handle_for_retry(monkeypatch, tmp_path):
    process, api = fake_process(monkeypatch, tmp_path, fail_at="assign")
    original = api.terminate_process
    monkeypatch.setattr(api, "terminate_process", lambda handle: (_ for _ in ()).throw(
        RuntimeError("synthetic termination failure")))
    with pytest.raises(OwnedProcessError, match="startup failed"):
        process.start()
    assert process._process == 200
    assert process._thread == 300
    assert process._job == 100
    assert not process.close()
    monkeypatch.setattr(api, "terminate_process", original)
    assert process.close()
    assert ("terminate_process", 200) in api.events


@pytest.mark.parametrize("final_wait", [0, 258])
def test_unassigned_termination_requires_creation_handle_wait(final_wait):
    calls = []
    waits = iter([258, final_wait])

    def wait(handle, milliseconds):
        calls.append(("wait", handle, milliseconds))
        return next(waits)

    def terminate(handle, code):
        calls.append(("terminate", handle, code))
        return True

    def fail(operation):
        raise OwnedProcessError(operation)

    api = object.__new__(module._WindowsAPI)
    api.kernel = SimpleNamespace(WaitForSingleObject=wait, TerminateProcess=terminate)
    api.fail = fail
    if final_wait == 0:
        api.terminate_process(200)
    else:
        with pytest.raises(OwnedProcessError, match="WaitForSingleObject"):
            api.terminate_process(200)
    assert calls == [("wait", 200, 0), ("terminate", 200, 1), ("wait", 200, 5000)]


def child_environment():
    # No inherited credentials or .env. Parent helpers explicitly import src,
    # not the wheel installed in the separate build environment.
    env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR") if key in os.environ}
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    env["PYTHONUTF8"] = "1"
    return env


def wait_for(path, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                pass
        time.sleep(0.02)
    raise AssertionError("Synthetic child did not become ready")


def synthetic_tree(tmp_path, *, root_exits=False):
    ready = tmp_path / "tree-ready.json"
    script = tmp_path / "tree helper.py"
    script.write_text(
        "import json, os, pathlib, subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(45)'],\n"
        "    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,\n"
        "    creationflags=subprocess.CREATE_NO_WINDOW)\n"
        f"pathlib.Path({str(ready)!r}).write_text(json.dumps([os.getpid(), child.pid]), "
        "encoding='utf-8')\n"
        + ("sys.exit(0)\n" if root_exits else "time.sleep(45)\n"), encoding="utf-8",
    )
    return script, ready


def process_handles(pids):
    """Observe only PIDs written by our synthetic helpers; never terminate by PID."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    handles = [kernel.OpenProcess(0x00100000, False, pid) for pid in pids]
    assert all(handles), "Synthetic processes exited before observation"
    return kernel, handles


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Objects")
@pytest.mark.parametrize("root_exits", [False, True])
def test_real_stop_terminates_descendants_including_after_root_exit(tmp_path, root_exits):
    script, ready = synthetic_tree(tmp_path, root_exits=root_exits)
    process = OwnedProcess([sys.executable, str(script)], env=child_environment(), cwd=tmp_path)
    kernel, handles = None, []
    try:
        process.start()
        pids = wait_for(ready)
        # Root may already have exited; only its still-running descendant is
        # needed to prove that is_running/stop track the whole job.
        kernel, handles = process_handles(pids[1:])
        if root_exits:
            assert process._api.kernel.WaitForSingleObject(process._process, 5000) == 0
        assert process.is_root_running() is not root_exits
        assert process.is_running()
        assert process.stop()
        assert not process.is_root_running()
        assert all(kernel.WaitForSingleObject(handle, 5000) == 0 for handle in handles)
        assert not process.is_running()
        assert process.close()
        assert process.close()
    finally:
        if not process.close() and process._job:
            process._api.close(process._job)
            process._job = None
        for handle in handles:
            kernel.CloseHandle(handle)


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Objects")
def test_real_abrupt_owner_exit_kills_child_tree(tmp_path):
    script, ready = synthetic_tree(tmp_path)
    exit_request = tmp_path / "exit-now"
    owner_ready = tmp_path / "owner-ready.json"
    owner_script = tmp_path / "owner helper.py"
    owner_script.write_text(
        "import json, os, pathlib, sys, time\n"
        "from local_crawler.desktop.owned_process import OwnedProcess\n"
        f"p = OwnedProcess([sys.executable, {str(script)!r}], env=dict(os.environ), "
        f"cwd=pathlib.Path({str(tmp_path)!r})).start()\n"
        f"pathlib.Path({str(owner_ready)!r}).write_text('true', encoding='utf-8')\n"
        "deadline = time.monotonic() + 20\n"
        f"while not pathlib.Path({str(exit_request)!r}).exists() and time.monotonic() < deadline:\n"
        "    time.sleep(0.02)\n"
        "os._exit(23)\n", encoding="utf-8",
    )
    owner = subprocess.Popen(
        [sys.executable, str(owner_script)], env=child_environment(), cwd=tmp_path,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    kernel, handles = None, []
    try:
        assert wait_for(owner_ready) is True
        kernel, handles = process_handles(wait_for(ready))
        exit_request.touch()
        assert owner.wait(timeout=10) == 23
        assert all(kernel.WaitForSingleObject(handle, 5000) == 0 for handle in handles)
    finally:
        if owner.poll() is None:
            owner.kill()  # Popen's own creation handle, never a discovered process.
            owner.wait(timeout=10)
        for handle in handles:
            kernel.CloseHandle(handle)


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Objects")
def test_real_creation_failure_does_not_echo_values(tmp_path):
    process = OwnedProcess([str(tmp_path / "nonexistent.exe"), "private argument"],
                           env={"SECRET": "private value"}, cwd=tmp_path)
    with pytest.raises(OwnedProcessError) as caught:
        process.start()
    assert str(caught.value) == "Owned process startup failed"
    assert process._job is None
    assert process._process is None
    assert process.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Objects")
@pytest.mark.parametrize("failure", ["assign", "resume"])
def test_real_startup_failure_terminates_suspended_creation_handle(monkeypatch, tmp_path, failure):
    marker = tmp_path / "must-not-run"
    api = module._WindowsAPI()
    terminated = []
    original = api.terminate_process

    def terminate(process_handle):
        original(process_handle)
        assert api.kernel.WaitForSingleObject(process_handle, 0) == 0
        terminated.append(process_handle)

    def fail(*args):
        raise OwnedProcessError("synthetic startup failure")

    monkeypatch.setattr(api, "terminate_process", terminate)
    monkeypatch.setattr(api, failure, fail)
    monkeypatch.setattr(module, "_WindowsAPI", lambda: api)
    process = OwnedProcess(
        [sys.executable, "-c", f"from pathlib import Path; Path({str(marker)!r}).touch()"],
        env=child_environment(), cwd=tmp_path,
    )
    try:
        with pytest.raises(OwnedProcessError, match="startup failed"):
            process.start()
        assert terminated
        assert not marker.exists()
        assert process._job is process._process is process._thread is None
    finally:
        assert process.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Objects")
def test_real_unicode_arguments_environment_and_disconnected_output(tmp_path, monkeypatch):
    child_dir = tmp_path / "한글 폴더 with spaces"
    child_dir.mkdir()
    result = child_dir / "result.json"
    script = child_dir / "arguments helper.py"
    script.write_text(
        "import ctypes, json, msvcrt, os, pathlib, sys\n"
        "kind = ctypes.windll.kernel32.GetFileType\n"
        "kind.argtypes = [ctypes.c_void_p]\n"
        "window = ctypes.windll.kernel32.GetConsoleWindow\n"
        "window.restype = ctypes.c_void_p\n"
        "visible = ctypes.windll.user32.IsWindowVisible\n"
        "visible.argtypes = [ctypes.c_void_p]\n"
        "def disconnected(fd):\n"
        "    return kind(msvcrt.get_osfhandle(fd)) in (0, 2) and not visible(window())\n"
        "pathlib.Path(sys.argv[1]).write_text(json.dumps({\n"
        "    'args': sys.argv[2:], 'allowed': os.environ.get('ALLOWED'),\n"
        "    'inherited': os.environ.get('SYNTHETIC_PARENT_SECRET'),\n"
        "    'stdout': disconnected(1), 'stderr': disconnected(2)\n"
        "}), encoding='utf-8')\n", encoding="utf-8",
    )
    monkeypatch.setenv("SYNTHETIC_PARENT_SECRET", "should not reach child")
    env = child_environment()
    env["ALLOWED"] = "한글 value"
    arguments = ["space and 한글", 'literal"quote', "trailing slash\\"]
    process = OwnedProcess([sys.executable, str(script), str(result), *arguments],
                           env=env, cwd=child_dir)
    try:
        process.start()
        assert wait_for(result) == {
            "args": arguments, "allowed": "한글 value", "inherited": None,
            # Windows may supply character streams for a detached console.
            # Neither a log file/pipe nor a visible console window is allowed.
            "stdout": True, "stderr": True,
        }
    finally:
        assert process.close()
