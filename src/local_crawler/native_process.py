"""Native libraries that read hostile files, each in a process of its own: the only way to run them here.

Such a library cannot be interrupted, may crash and may take all memory. The parent (`NativeWorker`) starts the process
when it is needed, speaks with it under a time limit and kills it when it hangs. The child (`serve`) limits its memory
and closes its doors before it reads anything: no child process, no sockets, no writing.

Messages in both directions are a length (4 bytes, big-endian) and JSON. The document of a request follows it, `size`
bytes long, unless the process still holds it from the request before.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterator
import json
import os
from pathlib import Path
import queue
import struct
import subprocess
import sys
import threading
import time

LENGTH = struct.Struct(">I")
MAX_REPLY_BYTES = 32 * 1024 * 1024
KEPT_ENVIRONMENT = {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "LD_LIBRARY_PATH"}


class Refused(Exception):
    """The child cannot read this document: (error code, message with its token). It stays in service."""


class Busy(TimeoutError):
    """No process became free in time."""


# ---------------------------------------------------------------- the parent

def command(module: str, switch: str, *arguments: str) -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, switch, *arguments]
    # No user site, environment or working directory: exactly the package that contains this file. `os._exit`, because
    # the receiving thread still waits on standard input and would block the ordinary end.
    return [sys.executable, "-I", "-B", "-X", "utf8", "-c",
            "import sys; sys.path.insert(0, sys.argv.pop(1)); import os; "
            f"from local_crawler.{module} import main; os._exit(main(sys.argv[1:]))",
            str(Path(__file__).resolve().parents[1]), *arguments]


class _Turns:
    """A number of places, given to those who wait in the order in which they came."""

    def __init__(self, places: int):
        self._lock, self._free, self._waiting = threading.Lock(), places, deque()

    def take(self, seconds: float) -> bool:
        with self._lock:
            if self._free:
                self._free -= 1
                return True
            turn = threading.Event()
            self._waiting.append(turn)
        if turn.wait(max(0.0, seconds)):
            return True
        with self._lock:
            if not turn.is_set():
                self._waiting.remove(turn)
            return turn.is_set()

    def give(self) -> None:
        with self._lock:
            if self._waiting:
                self._waiting.popleft().set()
            else:
                self._free += 1


class _Process:
    """One run of the child. Any failure of the talk with it ends it."""

    def __init__(self, arguments: list[str]):
        # Not in the caller's folder: Windows would keep it locked as long as the child lives.
        self.child = subprocess.Popen(
            arguments, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            cwd=Path(sys.executable).parent,
            env={key: value for key, value in os.environ.items() if key.upper() in KEPT_ENVIRONMENT},
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        self.replies: queue.Queue = queue.Queue()
        self.answers = 0
        self.held: bytes | None = None                # the document the child has
        self.idle: threading.Timer | None = None
        threading.Thread(target=self._listen, daemon=True).start()

    def _listen(self) -> None:
        try:
            while head := self.child.stdout.read(LENGTH.size):
                size = LENGTH.unpack(head)[0]
                self.replies.put(json.loads(self.child.stdout.read(size) if size <= MAX_REPLY_BYTES else b""))
        except (OSError, ValueError, struct.error):
            pass
        self.replies.put(None)

    def reply(self, deadline: float) -> dict:
        try:
            message = self.replies.get(timeout=max(0.0, deadline - time.monotonic()))
        except queue.Empty:
            raise TimeoutError from None
        if message is None:
            raise EOFError
        return message

    def ask(self, request: dict, content: bytes) -> None:
        known, self.held = content is self.held, content
        data = json.dumps({**request, "size": None if known else len(content)}).encode()

        def write():
            try:
                self.child.stdin.write(LENGTH.pack(len(data)) + data)
                if not known:
                    self.child.stdin.write(content)
                self.child.stdin.flush()
            except (OSError, ValueError):
                pass                       # the reader of the replies sees the end of the process
        # A child that hangs does not empty the pipe, and the caller's time limit must hold.
        threading.Thread(target=write, daemon=True).start()

    def kill(self) -> None:
        self.child.kill()
        self.child.wait()


class NativeWorker:
    """Runs of one child program. They start when needed, serve one request at a time each and end when idle."""

    def __init__(self, arguments: Callable[[], list[str]], *, processes: int = 1, idle_seconds: float = 120,
                 start_seconds: float = float("inf"), most_answers: int = 300):
        self.arguments, self.idle_seconds, self.most_answers = arguments, idle_seconds, most_answers
        self.start_seconds = start_seconds
        self._turns = _Turns(processes)
        self._lock = threading.Lock()
        self._idle: list[_Process] = []

    def talk(self, request: dict, content: bytes, *, deadline: float, silence: float = float("inf")) -> Iterator[dict]:
        """The answers to one request. Whoever waited longest is served next, so long work should ask in small steps.

        Raises `Refused`, `TimeoutError` (also when the child says nothing for `silence` seconds) or `EOFError` when the
        process ended in the middle.
        """
        if not self._turns.take(deadline - time.monotonic()):
            raise Busy
        process, finished = None, False
        try:
            process = self._take()
            if process is None:
                process = _Process(self.arguments())
                process.reply(min(deadline, time.monotonic() + self.start_seconds))      # "ready"
            process.ask(request, content)
            while "done" not in (message := process.reply(min(deadline, time.monotonic() + silence))):
                if "failed" in message:
                    raise EOFError(message["failed"])
                if "code" in message:
                    finished = True
                    raise Refused(message["code"], message["message"])
                process.answers += 1
                yield message
            finished = True
        except OSError as exc:
            if isinstance(exc, TimeoutError):
                raise
            raise EOFError("the process did not start") from exc
        finally:
            # Also when the caller stops listening: a child with half an answer in its pipe is of no use.
            if process and (not finished or process.answers >= self.most_answers):
                process.kill()
            elif process:
                self._rest(process)
            self._turns.give()

    def _take(self) -> _Process | None:
        while True:
            with self._lock:
                process = self._idle.pop() if self._idle else None
            if process is None:
                return None
            process.idle.cancel()
            if process.child.poll() is None:
                return process

    def _rest(self, process: _Process) -> None:
        def end():
            with self._lock:
                if process not in self._idle:         # busy again
                    return
                self._idle.remove(process)
            process.kill()
        process.idle = threading.Timer(self.idle_seconds, end)
        process.idle.daemon = True
        with self._lock:
            self._idle.append(process)
        process.idle.start()

    def close(self) -> None:
        """End the processes that rest. One at work ends after its request, by itself."""
        while process := self._take():
            process.kill()


# ---------------------------------------------------------------- the child

def limit_process(memory: int, *, address_space: int = 0, cpu_seconds: int = 0) -> None:
    """Bounded memory, no child process and, if given, bounded processor time; for good.

    Linux can only bound the address space, of which libraries and thread stacks reserve much more than they use.
    """
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        from .desktop.owned_process import _EXTENDED_LIMIT, _WindowsAPI

        api = _WindowsAPI()
        job = api.create_job()              # stays open until the process ends
        limits = _EXTENDED_LIMIT()
        basic = limits.BasicLimitInformation
        basic.LimitFlags = 0x100 | 0x08 | (0x02 if cpu_seconds else 0)      # PROCESS_MEMORY, ACTIVE_PROCESS, PROCESS_TIME
        basic.PerProcessUserTimeLimit = cpu_seconds * 10_000_000
        basic.ActiveProcessLimit = 1
        limits.ProcessMemoryLimit = memory
        if not api.kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            api.fail("SetInformationJobObject")
        api.kernel.GetCurrentProcess.restype = wintypes.HANDLE
        api.assign(job, api.kernel.GetCurrentProcess())
        return
    import resource

    def lower(kind, value):
        limit = min(n for n in (*resource.getrlimit(kind), value) if n != resource.RLIM_INFINITY)
        resource.setrlimit(kind, (limit, limit))

    lower(resource.RLIMIT_CORE, 0)
    if cpu_seconds:
        lower(resource.RLIMIT_CPU, cpu_seconds)
    if sys.platform.startswith("linux"):
        lower(resource.RLIMIT_AS, address_space or memory)


def forbid(event: str, arguments: tuple) -> None:
    """Audit hook: what reading a document could never need. The system's own limits stand behind it."""
    if event.startswith(("socket.", "subprocess.", "os.system", "os.exec", "os.spawn", "os.startfile", "winreg.")):
        raise PermissionError(f"{event} is not allowed in this process")
    if event == "open":
        mode, flags = arguments[1], arguments[2]
        if (isinstance(mode, str) and set(mode) & set("wax+")
                or isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT)):
            raise PermissionError("writing is not allowed in this process")


def standard_streams():
    """Binary standard input and output; a windowed build has none in `sys` although the parent gave it pipes."""
    if sys.stdin is not None and sys.stdout is not None:
        return sys.stdin.buffer, sys.stdout.buffer
    import ctypes
    from ctypes import wintypes
    import msvcrt
    handle = ctypes.WinDLL("kernel32").GetStdHandle
    handle.argtypes, handle.restype = [wintypes.DWORD], wintypes.HANDLE
    return (os.fdopen(msvcrt.open_osfhandle(handle(-10), os.O_BINARY | os.O_RDONLY), "rb"),
            os.fdopen(msvcrt.open_osfhandle(handle(-11), os.O_BINARY | os.O_WRONLY), "wb"))


def serve(prepare: Callable[[], Callable[[dict, bytes, Callable[[dict], None]], None]], *, memory: int) -> int:
    """The main loop of a child. `prepare` imports what is needed and returns `answer(request, content, send)`."""
    source, sink = standard_streams()
    sys.stdout = None                       # nobody may print between the messages
    limit_process(memory, address_space=4 * memory)

    def send(message: dict) -> None:
        data = json.dumps(message, ensure_ascii=False).encode("utf-8", "replace")
        sink.write(LENGTH.pack(len(data)) + data)
        sink.flush()

    requests: queue.Queue = queue.Queue(1)

    def receive() -> None:
        # On a thread of its own, so that the end of the parent, however it ends, ends this process in the middle of a
        # page too.
        content = b""
        try:
            while head := source.read(LENGTH.size):
                request = json.loads(source.read(LENGTH.unpack(head)[0]))
                if request["size"] is not None:
                    content = b""                       # never two documents at once
                    content = source.read(request["size"])
                    if len(content) != request["size"]:
                        break
                requests.put((request, content))
        finally:
            os._exit(0)

    answer = prepare()
    sys.addaudithook(forbid)
    threading.Thread(target=receive, daemon=True).start()
    send({"ready": True})
    while True:
        request = content = None
        request, content = requests.get()
        try:
            answer(request, content, send)
            send({"done": True})
        except Refused as exc:
            send({"code": exc.args[0], "message": exc.args[1]})
        except (MemoryError, Exception) as exc:
            # Native libraries report a failed allocation as errors of their own. Start afresh.
            send({"failed": type(exc).__name__})
            return 1
