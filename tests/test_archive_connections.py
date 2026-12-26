"""One Archive under many threads, a second process, and a file that changes under it."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import gc
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import textwrap
import threading
import time
from types import SimpleNamespace

import pytest

from local_crawler import archive as module
from local_crawler._capture_io import _CaptureWrite, current_write
from local_crawler.archive import Archive

SOURCE = Path(module.__file__).parents[1]


def page(key, text="처음 본문 Original"):
    return {"url": f"https://example.org/{key}", "title": f"Title {key}", "markdown": text, "engine": "html"}


def stored(path):
    with closing(sqlite3.connect(path)) as connection:
        return (connection.execute("SELECT url, title, markdown FROM archive_pages ORDER BY url").fetchall(),
                connection.execute("SELECT url, title, markdown FROM archive_fts ORDER BY url").fetchall(),
                connection.execute("PRAGMA integrity_check").fetchone()[0])


def open_connections(archive):
    return sum(map(len, archive._idle.values()))


def second_process(path, body):
    code = "import sys\nfrom local_crawler.archive import Archive\narchive = Archive(sys.argv[1])\n" + textwrap.dedent(body)
    return subprocess.Popen([sys.executable, "-c", code, str(path)], text=True, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, env=os.environ | {"PYTHONPATH": str(SOURCE), "PYTHONUTF8": "1"})


def test_eight_threads_read_and_write_the_same_rows(tmp_path):
    archive = Archive(tmp_path / "busy.db")
    for key in range(4):
        archive.save(page(key), fetched_at=1)
    end = time.monotonic() + 5

    def work(number):
        turns = 0
        while time.monotonic() < end:
            key, turns = turns % 4, turns + 1
            text = f"본문 thread{number} turn{turns} " + "말 " * 200
            if number % 2:
                archive.save_capture(page(key, text), fetched_at=time.time())
            else:
                got = archive.get(page(key)["url"], 10**12)
                assert got["title"] == f"Title {key}" and got["markdown"].startswith(("처음", "본문"))
                assert len({row["url"] for row in archive.search("본문", 10)}) <= 4
        return turns

    with ThreadPoolExecutor(8) as pool:
        turns = list(pool.map(work, range(8)))
    assert all(turns)
    assert open_connections(archive) <= 1 + module._IDLE_CONNECTIONS
    pages, index, healthy = stored(archive.path)
    assert len(pages) == 4 and pages == index and healthy == "ok"


def test_calls_reuse_connections_and_never_inherit_settings(tmp_path):
    archive = Archive(tmp_path / "reuse.db")
    archive.get("https://example.org/", 1)  # creating the tables changed the file: that one is not kept
    with archive._connect() as first:
        first.text_factory = bytes
        first.execute("PRAGMA busy_timeout = 1")
    with archive._connect() as second:
        assert second is first and second.text_factory is str
        assert second.execute("PRAGMA busy_timeout").fetchone()[0] == 15_000
        with archive._connect() as nested:
            assert nested is not second
    with archive._write() as writer:
        pass
    with archive._write() as again, archive._connect() as nested:
        assert again is writer and nested is not writer
    # A failed call may leave an unfinished cursor behind: its connection goes.
    with pytest.raises(ZeroDivisionError), archive._connect() as failed:
        1 / 0
    with archive._connect() as fresh:
        assert fresh is not failed


def test_the_row_map_sees_writes_of_every_other_connection(tmp_path):
    archive = Archive(tmp_path / "map.db")
    archive.save(page("a"), fetched_at=1)
    with archive._connect() as connection:  # an ordinary connection of the same archive
        connection.execute("INSERT INTO archive_fts (url, title, markdown) VALUES (?, 'x', 'duplicate')",
                           (page("a")["url"],))
    archive.save(page("a", "Second"), fetched_at=2)
    other = Archive(archive.path)
    other.save(page("a", "Third"), fetched_at=3)
    archive.save_capture(page("a", "Fourth"), fetched_at=4)
    pages, index, _ = stored(archive.path)
    assert pages == index and [row[2] for row in pages] == ["Fourth"]


def test_a_rolled_back_save_leaves_no_trace_in_the_row_map(tmp_path):
    archive = Archive(tmp_path / "rollback.db")
    archive.save(page("a"), fetched_at=1)

    def refuse():
        raise TimeoutError  # the caller gave up after the rows were written, before the commit

    token = current_write.set(SimpleNamespace(remaining=lambda: 1, publish=refuse))
    try:
        for key in ("a", "new"):
            with pytest.raises(TimeoutError):
                archive.save_capture(page(key, "Never"), fetched_at=2)
    finally:
        current_write.reset(token)
    assert archive.search("Never") == []
    for key in ("a", "new"):
        archive.save_capture(page(key, "Later"), fetched_at=3)
    pages, index, _ = stored(archive.path)
    assert pages == index and [row[2] for row in pages] == ["Later", "Later"]


def test_writers_queue_in_the_process_and_an_interactive_one_gives_up_in_time(tmp_path):
    archive = Archive(tmp_path / "queue.db")
    entered, leave = threading.Event(), threading.Event()

    def hold():
        with archive._write():
            entered.set()
            assert leave.wait(10)

    def interactive(seconds):
        current_write.set(_CaptureWrite(time.monotonic() + seconds))
        return archive.save_capture(page("late"), fetched_at=2)["title"]

    with ThreadPoolExecutor(3) as pool:
        holder = pool.submit(hold)
        assert entered.wait(5)
        started = time.monotonic()
        with pytest.raises(sqlite3.OperationalError, match="database is locked") as caught:
            pool.submit(interactive, 0.3).result(5)
        assert time.monotonic() - started < 2 and caught.value.sqlite_errorcode == sqlite3.SQLITE_BUSY
        assert archive.get(page("late")["url"], 10**12) is None  # readers do not wait
        waiting = pool.submit(interactive, 3)
        time.sleep(0.5)  # longer than the wait for another process
        leave.set()
        assert waiting.result(5) == "Title late"
        holder.result(5)


def test_another_process_holding_the_lock_stops_an_interactive_save_quickly(tmp_path):
    archive = Archive(tmp_path / "conflict.db")
    archive.save(page("a"), fetched_at=1)
    with closing(sqlite3.connect(archive.path, isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")
        token = current_write.set(_CaptureWrite(time.monotonic() + 3))
        try:
            started = time.monotonic()
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                archive.save_capture(page("a", "Conflict"), fetched_at=2)
            assert time.monotonic() - started < 2
        finally:
            current_write.reset(token)
        other.execute("ROLLBACK")
    archive.save_capture(page("a", "Afterwards"), fetched_at=2)
    assert stored(archive.path)[0][0][2] == "Afterwards"


def test_close_during_a_call_lets_it_finish_and_then_frees_the_folder(tmp_path):
    folder = tmp_path / "folder"
    archive = Archive(folder / "closing.db")
    archive.save(page("a"), fetched_at=1)
    entered, leave = threading.Event(), threading.Event()

    def write():
        with archive._write() as connection:
            entered.set()
            assert leave.wait(10)
            connection.execute("UPDATE archive_pages SET title='During close'")

    with ThreadPoolExecutor(1) as pool:
        running = pool.submit(write)
        assert entered.wait(5)
        archive.close()
        assert archive.get(page("a")["url"], 10**12)["title"] == "Title a"
        leave.set()
        running.result(5)
    archive.close()
    assert open_connections(archive) == 0
    assert stored(archive.path)[0][0][1] == "During close"
    assert archive.save(page("b"), fetched_at=2)  # still usable, with nothing left open
    shutil.rmtree(folder)
    assert not folder.exists()


def test_a_second_process_shares_the_file_and_its_hard_end_loses_nothing(tmp_path):
    archive = Archive(tmp_path / "shared.db")
    archive.save(page("a"), fetched_at=1)
    child = second_process(archive.path, """
        import os, time
        page = {"title": "Child", "engine": "html"}
        for n in range(40):
            archive.save_capture(page | {"url": f"https://example.org/child{n}", "markdown": f"child {n}"},
                                 fetched_at=time.time())
            archive.save_capture(page | {"url": "https://example.org/a", "markdown": f"both {n}"},
                                 fetched_at=time.time())
        sys.stdin.readline()        # the other process has saved everything: only now keep the file locked
        connection = archive._write()
        connection.__enter__().execute("DELETE FROM archive_pages")
        print("ready", flush=True)
        sys.stdin.read(1)
        os._exit(9)
    """)
    try:
        for n in range(40):
            archive.save_capture(page(f"parent{n}", f"parent {n}"), fetched_at=time.time())
        child.stdin.write("\n")
        child.stdin.flush()
        assert child.stdout.readline().strip() == "ready"
        child.communicate("x", timeout=20)
    finally:
        child.kill()
    assert child.returncode == 9
    assert archive.save_capture(page("a", "after the end"), fetched_at=time.time())["markdown"] == "after the end"
    pages, index, healthy = stored(archive.path)
    assert len(pages) == 81 and pages == index and healthy == "ok"


@pytest.mark.parametrize("change", ["damaged", "exchanged"])
def test_a_file_changed_from_outside_is_noticed(tmp_path, change):
    archive = Archive(tmp_path / "one.db")
    archive.save(page("a"), fetched_at=1)
    assert archive.get(page("a")["url"], 10**12)
    # Empty the log, as it is when nothing has been written for the moment.
    with closing(sqlite3.connect(archive.path)) as connection:
        assert connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0
    archive.get(page("a")["url"], 10**12)
    if change == "damaged":
        archive.path.write_bytes(b"not a database " * 2000)
        with pytest.raises(sqlite3.DatabaseError):
            archive.get(page("a")["url"], 10**12)
        return
    other = Archive(tmp_path / "two.db")
    other.save(page("b", "다른 보관함"), fetched_at=1)
    other.close()
    shutil.copyfile(other.path, archive.path)
    assert archive.get(page("a")["url"], 10**12) is None
    assert archive.get(page("b")["url"], 10**12)["markdown"] == "다른 보관함"


def test_a_file_moved_away_after_close_is_missed_at_the_next_call(tmp_path):
    archive = Archive(tmp_path / "here.db")
    archive.save(page("a"), fetched_at=1)
    archive.close()
    archive.path.rename(tmp_path / "there.db")
    with pytest.raises(sqlite3.OperationalError, match="no such table"):
        archive.get(page("a")["url"], 10**12)


def test_an_archive_that_nobody_uses_any_more_frees_its_file_at_once(tmp_path):
    path = tmp_path / "temporary.db"
    gc.disable()  # a later collection must not be what closes it
    try:
        assert Archive(path).save(page("a"), fetched_at=1)
        path.rename(tmp_path / "moved.db")
    finally:
        gc.enable()


def test_a_fresh_stage_is_never_held_open(tmp_path):
    stage = Archive(tmp_path / "stage.db", fresh_stage=True)
    stage.populate_empty([(page("a"), 1)])
    assert stage.search("Original") and open_connections(stage) == 0
    stage.path.rename(tmp_path / "handed-over.db")
