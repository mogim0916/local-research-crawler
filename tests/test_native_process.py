"""Processes for native libraries: the talk with one, played by a small script, and the closed doors of a real one."""

import subprocess
import sys
import threading
import time

import pytest

from local_crawler.native_process import Busy, NativeWorker, Refused, command

# Answers by the first word of the document: how a child can behave, well and badly.
FAKE = r'''
import json, os, struct, sys, time
def send(m):
    d = json.dumps(m).encode(); sys.stdout.buffer.write(struct.pack(">I", len(d)) + d); sys.stdout.buffer.flush()
send({"ready": True}); body = None; sent = 0
while head := sys.stdin.buffer.read(4):
    ask = json.loads(sys.stdin.buffer.read(struct.unpack(">I", head)[0]))
    if ask["size"] is not None: body = sys.stdin.buffer.read(ask["size"]).decode(); sent += 1
    if body == "crash": send({"n": 0}); os._exit(3)
    if body == "hang": send({"n": 0}); time.sleep(600)
    if body == "refuse": send({"code": "encrypted_document", "message": "x"}); continue
    if body == "failed": send({"failed": "MemoryError"}); continue
    if body == "garbage": sys.stdout.buffer.write(b"\x00\x00\x00\x05hello"); sys.stdout.buffer.flush(); continue
    if body == "huge": sys.stdout.buffer.write(b"\xff\xff\xff\xff" + b"x" * 100); sys.stdout.buffer.flush(); continue
    if body == "slow": time.sleep(0.2)
    send({"n": ask.get("n"), "pid": os.getpid(), "sent": sent, "body": body[:5]}); send({"done": True})
'''


@pytest.fixture
def make():
    made = []

    def build(script=FAKE, **options):
        made.append(NativeWorker(lambda: [sys.executable, "-I", "-c", script], **options))
        return made[-1]
    yield build
    for worker in made:
        worker.close()


def ask(worker, body: bytes, seconds: float = 60, **options):
    return list(worker.talk({"n": 1}, body, deadline=time.monotonic() + seconds, **options))


def test_one_process_serves_many_requests_and_gets_a_document_only_once(make):
    worker, body = make(), b"a"
    first, second = ask(worker, body)[0], ask(worker, body)[0]
    assert first == second and first["sent"] == 1
    assert ask(worker, b"other")[0] == {**first, "sent": 2, "body": "other"}


def test_the_folder_of_the_caller_can_be_removed_while_the_process_lives(make, tmp_path, monkeypatch):
    folder = tmp_path / "work"
    folder.mkdir()
    monkeypatch.chdir(folder)
    worker = make()
    before = ask(worker, b"a")[0]["pid"]
    monkeypatch.chdir(tmp_path)
    folder.rmdir()
    assert ask(worker, b"a")[0]["pid"] == before


@pytest.mark.parametrize("body", [b"crash", b"failed", b"garbage", b"huge"])
def test_a_document_that_ends_the_process_costs_only_itself(make, body):
    worker = make()
    before = ask(worker, b"a")[0]["pid"]
    with pytest.raises(EOFError):
        ask(worker, body)
    assert ask(worker, b"a")[0]["pid"] != before


def test_a_refusal_keeps_the_process(make):
    worker = make()
    before = ask(worker, b"a")[0]["pid"]
    with pytest.raises(Refused) as caught:
        ask(worker, b"refuse")
    assert caught.value.args == ("encrypted_document", "x") and ask(worker, b"a")[0]["pid"] == before


@pytest.mark.parametrize("limits", [{"seconds": 1}, {"seconds": 60, "silence": 1}])
def test_a_child_that_hangs_is_ended_at_the_deadline_or_after_its_silence(make, limits):
    worker = make()
    ask(worker, b"a")
    child, start = worker._idle[0].child, time.monotonic()
    with pytest.raises(TimeoutError):
        ask(worker, b"hang", **limits)
    assert time.monotonic() - start < 20 and child.poll() is not None
    assert ask(worker, b"a")


def test_a_child_that_never_reads_cannot_hold_the_caller(make):
    worker, start = make("import time; time.sleep(600)"), time.monotonic()
    with pytest.raises(TimeoutError):
        ask(worker, b"x" * 30_000_000, 1)
    assert time.monotonic() - start < 20


def test_a_program_that_does_not_start_is_an_end_and_not_a_crash_of_the_caller():
    with pytest.raises(EOFError):
        ask(NativeWorker(lambda: ["no-such-program-here"]), b"a")


def test_a_caller_that_stops_listening_ends_the_process(make):
    worker = make()
    talk = worker.talk({"n": 1}, b"hang", deadline=time.monotonic() + 60)
    next(talk)
    talk.close()
    assert worker._idle == [] and ask(worker, b"a")


def test_waiting_for_a_turn_counts_against_the_time_limit(make):
    worker = make()
    talk = worker.talk({"n": 1}, b"hang", deadline=time.monotonic() + 60)
    next(talk)
    with pytest.raises(Busy):
        ask(worker, b"a", 0.3)
    talk.close()
    assert ask(worker, b"a")


def test_those_who_ask_page_by_page_take_turns(make):
    worker, order, bodies = make(), [], (b"slow", b"slow")
    ask(worker, b"a")
    start = threading.Barrier(2)

    def read(name):
        start.wait()
        for number in range(6):
            list(worker.talk({"n": number}, bodies[name], deadline=time.monotonic() + 60))
            order.append(name)
    threads = [threading.Thread(target=read, args=(name,)) for name in (0, 1)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert len(order) == 12 and all({a, b} == {0, 1} for a, b in zip(order[1:-1:2], order[2:-1:2])), order


def test_two_places_are_two_processes(make):
    worker = make(processes=2)
    first = worker.talk({"n": 1}, b"hang", deadline=time.monotonic() + 60)
    next(first)
    assert ask(worker, b"a", 30)
    first.close()


def test_an_idle_process_ends_and_so_does_one_after_many_answers(make):
    worker = make(idle_seconds=0.3)
    ask(worker, b"a")
    worker._idle[0].child.wait(30)
    assert ask(worker, b"a")
    worker = make(most_answers=2)
    pids = [ask(worker, b"a")[0]["pid"] for _ in range(3)]
    assert pids[0] == pids[1] != pids[2]


def test_the_children_can_neither_connect_nor_write_nor_start_programs(tmp_path):
    limit = 512 * 1024 * 1024
    code = f"""
import sys; sys.path.insert(0, sys.argv[1])
from local_crawler.native_process import forbid, limit_process
limit_process({limit}); import socket, subprocess, os; sys.addaudithook(forbid)
tries = [lambda: socket.create_connection(("127.0.0.1", 9)), lambda: socket.getaddrinfo("localhost", 1),
         lambda: open({str(tmp_path / 'x')!r}, "w"), lambda: os.open({str(tmp_path / 'y')!r}, os.O_CREAT | os.O_WRONLY),
         lambda: subprocess.Popen([sys.executable]), lambda: os.system("echo hi")]
for one in tries:
    try: one(); print("done")
    except PermissionError: print("refused")
try: hog = bytearray({limit + (1 << 20)}); print("done")
except MemoryError: print("refused")
"""
    source = command("ocr_worker", "--ocr-worker")[-1]
    done = subprocess.run([sys.executable, "-I", "-c", code, source], capture_output=True, text=True, timeout=120)
    assert done.stdout.split() == ["refused"] * 7, done.stderr
    assert list(tmp_path.iterdir()) == []


def test_the_frozen_app_starts_itself_with_the_switch_of_the_worker(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert command("ocr_worker", "--ocr-worker", "folder", "4") == [sys.executable, "--ocr-worker", "folder", "4"]


def test_a_real_child_ends_with_its_parent():
    code = ("import json, subprocess, sys; sys.path.insert(0, sys.argv[1]); "
            "from local_crawler import pdf_layout_worker as w; import time; "
            "from local_crawler.native_process import _Process; p = _Process(w._command()); p.reply(time.monotonic() + 60); "
            "print(p.child.pid, flush=True); import os; os._exit(1)")
    source = command("ocr_worker", "--ocr-worker")[-1]
    done = subprocess.run([sys.executable, "-I", "-c", code, source], capture_output=True, text=True, timeout=120)
    pid = int(done.stdout)
    for _ in range(100):
        if not _alive(pid):
            return
        time.sleep(0.1)
    pytest.fail("the child outlived its parent")


def _alive(pid: int) -> bool:
    if sys.platform == "win32":
        listed = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True)
        return str(pid).encode() in listed.stdout
    import os
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True
