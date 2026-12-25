"""Event-controlled service tests with local synthetic documents and no network."""

import asyncio
from functools import wraps
import random
import threading
import time

import pytest

from local_crawler import devdocs, markdown_source, pdf_reading, service as service_module, universal_research
from local_crawler._parser_workers import ParserSlot, default_permits, only_waiting, run_parser
from test_service import article_html, make_pdf, service as service

ROOT = "https://example.test/"
PDF = ROOT + "note.pdf"
HTML = ROOT + "article"


async def cancel_promptly(task):
    task.cancel()
    done, _ = await asyncio.wait({task}, timeout=2)
    assert done and task.cancelled()


def observe_queue(monkeypatch, slot):
    attempted = asyncio.Event()
    acquire = slot.acquire

    async def tracked(*size):
        attempted.set()
        return await acquire(*size)

    monkeypatch.setattr(slot, "acquire", tracked)
    return attempted


@pytest.mark.parametrize("entry", ["research_web", "query_docs", "scrape_url", "inbox"])
async def test_cancelled_pdf_keeps_slot_across_entry_points(service, monkeypatch, entry):
    crawler, fetcher = service
    crawler._document_sem._permits = 1          # so that a second document has to wait
    raw = make_pdf("Study results")
    fetcher.add(PDF, raw, "application/pdf")
    fetcher.add(HTML, article_html())
    local = crawler.settings.document_root / "local.pdf"
    local.write_bytes(raw)
    started, release = asyncio.Event(), threading.Event()
    calls = []
    loop = asyncio.get_running_loop()
    parse = pdf_reading.parse_document_bytes

    def tracked(*args, **kwargs):
        calls.append(args[1])
        if len(calls) > 1:
            return parse(*args, **kwargs)
        loop.call_soon_threadsafe(started.set)
        assert release.wait(10)
        raise ValueError("late parser failure")

    monkeypatch.setattr(pdf_reading, "parse_document_bytes", tracked)
    if entry == "inbox":
        read = crawler.parse_document(local.name)
    elif entry == "scrape_url":
        read = crawler.scrape_url(PDF)
    else:
        read = getattr(crawler, entry)("Study results", root_url=ROOT, urls=[PDF], ttl_hours=0)
    task = asyncio.create_task(read)
    try:
        await asyncio.wait_for(started.wait(), 3)
        await cancel_promptly(task)
        assert crawler._document_sem.locked()
        attempted = observe_queue(monkeypatch, crawler._document_sem)
        for _ in range(3):
            attempted.clear()
            pending = asyncio.create_task(crawler.parse_document(local.name))
            await asyncio.wait_for(attempted.wait(), 3)
            await cancel_promptly(pending)
        # A second API should still be able to read HTML while the PDF worker runs.
        quick = await asyncio.wait_for(crawler.scrape_url(HTML), 3)
        assert "연구 자료" in quick["title"]
        assert calls == [".pdf"]
        assert crawler.archive.get_stored(PDF, 3600) is None
    finally:
        release.set()
    assert "Study results" in (await asyncio.wait_for(crawler.parse_document(PDF), 30))["markdown"]
    assert calls == [".pdf", ".pdf"]
    assert crawler.archive.get_stored(local.as_uri(), 3600) is None
    await crawler.aclose()


@pytest.mark.parametrize("entry", ["research_web", "query_docs"])
async def test_html_extraction_and_reparsing_leave_loop_free(service, monkeypatch, entry):
    crawler, fetcher = service
    fetcher.add(HTML, article_html())
    main = threading.get_ident()
    threads = {}
    checkpoint = threading.Event()
    loop = asyncio.get_running_loop()

    def record(module, name):
        original = getattr(module, name)

        @wraps(original)
        def check(*args, **kwargs):
            threads[module, name] = threading.get_ident()
            if name.endswith("html") and threading.get_ident() != main:
                loop.call_soon_threadsafe(checkpoint.set)
                assert checkpoint.wait(3)
            return original(*args, **kwargs)

        monkeypatch.setattr(module, name, check)

    if entry == "query_docs":
        record(crawler.devdocs, "extract_html")
        record(crawler.devdocs, "select_sections")
    else:
        record(universal_research, "_extract_research_html")
    record(markdown_source, "navigation_tree")
    record(devdocs, "navigation_tree")
    result = await getattr(crawler, entry)("공부 자료", root_url=ROOT, urls=[HTML], ttl_hours=0)
    assert result["pages"][0]["url"] == HTML
    assert checkpoint.is_set()
    assert (markdown_source, "navigation_tree") in threads and (devdocs, "navigation_tree") in threads
    assert main not in threads.values()
    await crawler.aclose()


async def test_cancelled_scrape_shares_html_slot_and_close_drains_worker(service, monkeypatch):
    crawler, fetcher = service
    fetcher.add(HTML, article_html())
    fetcher.add(PDF, make_pdf("Other work"), "application/pdf")
    started, release, draining = asyncio.Event(), threading.Event(), asyncio.Event()
    loop = asyncio.get_running_loop()
    calls = []
    original, drain = service_module._html_page, crawler._text_sem.drain

    def blocked(*args, **kwargs):
        calls.append("scrape")
        loop.call_soon_threadsafe(started.set)
        assert release.wait(10)
        return original(*args, **kwargs)

    def queued(*args, **kwargs):
        calls.append("queued")
        return original(*args, **kwargs)

    async def closing():
        draining.set()
        await drain()

    monkeypatch.setattr(service_module, "_html_page", blocked)
    monkeypatch.setattr(crawler.devdocs, "extract_html", queued)
    monkeypatch.setattr(universal_research, "_extract_research_html", queued)
    monkeypatch.setattr(crawler._text_sem, "drain", closing)
    first = asyncio.create_task(crawler.scrape_url(HTML, mode="static", ttl_hours=0))
    try:
        await asyncio.wait_for(started.wait(), 3)
        await cancel_promptly(first)
        attempted = observe_queue(monkeypatch, crawler._text_sem)
        for read in (crawler.research_web, crawler.query_docs):
            attempted.clear()
            pending = asyncio.create_task(read("연구 자료", root_url=ROOT, urls=[HTML], ttl_hours=0))
            await asyncio.wait_for(attempted.wait(), 3)
            await cancel_promptly(pending)
        assert "Other work" in (await asyncio.wait_for(crawler.parse_document(PDF), 30))["markdown"]
        assert fetcher.downloaded.count(HTML) == 3
        assert calls == ["scrape"]
        close = asyncio.create_task(crawler.aclose())
        await asyncio.wait_for(draining.wait(), 3)
        assert not close.done() and crawler._text_sem.locked()
    finally:
        release.set()
    await asyncio.wait_for(close, 3)
    assert not crawler._text_sem.locked()
    assert crawler.archive.get_stored(HTML, 3600) is None


async def test_cancelled_handoff_advances_fifo_without_dispatch():
    slot, seen = ParserSlot(), []
    await slot.acquire()
    tasks = [asyncio.create_task(run_parser(slot, seen.append, i)) for i in range(4)]
    await asyncio.sleep(0)
    await cancel_promptly(tasks[2])
    slot.release()
    # Cancel after the grant but before its recipient returns from acquire().
    await cancel_promptly(tasks[0])
    await asyncio.wait_for(asyncio.gather(tasks[1], tasks[3]), 3)
    assert seen == [1, 3] and not slot.locked()


async def test_cancelled_dispatch_and_submission_failure_do_not_leak_or_double_release(monkeypatch):
    slot, delayed = ParserSlot(), []
    called = threading.Event()
    original = asyncio.to_thread

    async def defer(function):
        delayed.append(function)
        await asyncio.Event().wait()

    async def reject(function):
        raise RuntimeError("submission failed")

    monkeypatch.setattr(asyncio, "to_thread", defer)
    task = asyncio.create_task(run_parser(slot, called.set))
    await asyncio.sleep(0)
    assert slot.locked() and len(delayed) == 1
    await cancel_promptly(task)
    assert not slot.locked()
    async with slot:
        await original(delayed.pop())
        assert slot.locked() and not called.is_set()
    monkeypatch.setattr(asyncio, "to_thread", reject)
    with pytest.raises(RuntimeError, match="submission failed"):
        await run_parser(slot, called.set)
    assert not slot.locked() and not called.is_set()


def test_worker_returns_its_permit_after_submitting_event_loop_closes():
    slot = ParserSlot()
    release = threading.Event()

    async def first():
        loop = asyncio.get_running_loop()
        started = asyncio.Event()

        def slow():
            loop.call_soon_threadsafe(started.set)
            assert release.wait(10)
            raise ValueError("late exception after loop close")

        task = asyncio.create_task(run_parser(slot, slow))
        await asyncio.wait_for(started.wait(), 3)
        await cancel_promptly(task)

    async def second():
        task = asyncio.create_task(run_parser(slot, str.upper, "ready"))
        await asyncio.sleep(0)
        assert slot.locked() and not task.done()
        release.set()
        assert await asyncio.wait_for(task, 3) == "READY"
        assert not slot.locked()

    try:
        for stage in (first, second):
            loop = asyncio.new_event_loop()
            try:
                loop.run_until_complete(stage())
            finally:
                loop.close()
    finally:
        release.set()


async def test_discovery_keeps_scoped_links_before_a_malformed_anchor(service, monkeypatch):
    crawler, fetcher = service
    fetcher.add(ROOT, b'<html><body><a href="/article">Title</a>'
                      b'<a href="https://outside.test/">Other</a><a href="https://[bad">Bad</a></body></html>')
    loop_thread = threading.get_ident()
    observed = []
    clean, fetch = devdocs.site_link, fetcher.fetch

    def track(*args):
        observed.append(threading.get_ident())
        return clean(*args)

    async def on_loop(*args, **kwargs):
        assert loop_thread == threading.get_ident() and not crawler._text_sem.locked()
        return await fetch(*args, **kwargs)

    monkeypatch.setattr(devdocs, "site_link", track)
    monkeypatch.setattr(fetcher, "fetch", on_loop)
    result = await crawler.map_docs(root_url=ROOT, ttl_hours=0)
    assert [row["url"] for row in result["entries"]] == [HTML]
    assert any(row["stage"] == "seed" for row in result["discovery"]["errors"])
    assert observed and loop_thread not in observed
    await crawler.aclose()


async def test_injected_asyncio_slot_survives_cancellation_and_propagates_worker_errors():
    slot = asyncio.BoundedSemaphore(1)
    started, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()

    def slow():
        loop.call_soon_threadsafe(started.set)
        assert release.wait(10)

    first = asyncio.create_task(run_parser(slot, slow))
    try:
        await asyncio.wait_for(started.wait(), 3)
        await cancel_promptly(first)
        assert slot.locked()
    finally:
        release.set()
    with pytest.raises(ValueError):
        await asyncio.wait_for(run_parser(slot, int, "invalid"), 3)
    assert not slot.locked()


class Gate:
    """Parsers that report their start and end only when they are told to."""

    def __init__(self, slot):
        self.slot, self.started, self.release = slot, [], {}
        self.loop, self.changed = asyncio.get_running_loop(), asyncio.Event()

    def begin(self, name, size=0):
        gate = self.release[name] = threading.Event()

        def work():
            self.loop.call_soon_threadsafe(self.note, name)
            assert gate.wait(10)
            return name

        return asyncio.create_task(run_parser(self.slot, work, size=size))

    def note(self, name):
        self.started.append(name)
        self.changed.set()

    async def until(self, count):
        while len(self.started) < count:
            self.changed.clear()
            await asyncio.wait_for(self.changed.wait(), 3)
        await asyncio.sleep(0.05)  # Anything admitted too early shows itself now.
        return self.started

    def open(self):
        for gate in self.release.values():
            gate.set()


async def test_permits_and_sizes_admit_in_order_of_arrival():
    slot = ParserSlot(3, max_bytes=100)
    gate = Gate(slot)
    try:
        first = [gate.begin("a", 60), gate.begin("b", 40)]
        assert sorted(await gate.until(2)) == ["a", "b"] and not slot.locked()
        # "c" does not fit yet; the small "d" and "e" behind it must not pass it.
        rest = [gate.begin("c", 50), gate.begin("d", 10), gate.begin("e", 10)]
        assert len(await gate.until(2)) == 2 and slot.locked()
        gate.release["b"].set()
        assert len(await gate.until(2)) == 2  # 60 + 50 is still too much
        gate.release["a"].set()
        assert sorted((await gate.until(5))[2:]) == ["c", "d", "e"]
        assert slot.locked()  # all three permits
    finally:
        gate.open()
    assert await asyncio.wait_for(asyncio.gather(*first, *rest), 3) == list("abcde")
    assert not slot.locked() and (slot._running, slot._bytes) == (0, 0)


async def test_an_oversized_call_runs_alone_and_is_not_starved():
    slot = ParserSlot(4, max_bytes=100)
    gate = Gate(slot)
    try:
        tasks = [gate.begin("small", 10), gate.begin("huge", 10_000), gate.begin("later", 0), gate.begin("last", 5)]
        assert await gate.until(1) == ["small"]
        gate.release["small"].set()
        assert await gate.until(2) == ["small", "huge"]
        gate.release["huge"].set()
        assert sorted((await gate.until(4))[2:]) == ["last", "later"]
    finally:
        gate.open()
    await asyncio.wait_for(asyncio.gather(*tasks), 3)
    assert not slot.locked()


async def test_cancelling_a_large_waiting_call_lets_the_smaller_ones_in():
    slot = ParserSlot(2, max_bytes=100)
    gate = Gate(slot)
    try:
        running = gate.begin("running", 50)
        await gate.until(1)
        large, small = gate.begin("large", 80), gate.begin("small", 50)
        assert await gate.until(1) == ["running"]
        await cancel_promptly(large)
        assert await gate.until(2) == ["running", "small"]
        # A running call that is cancelled keeps its permit and its bytes.
        await cancel_promptly(running)
        next_one = gate.begin("next", 50)
        assert await gate.until(2) == ["running", "small"]
        gate.release["running"].set()
        assert await gate.until(3) == ["running", "small", "next"]
    finally:
        gate.open()
    await asyncio.wait_for(asyncio.gather(small, next_one), 3)
    assert (slot._running, slot._bytes) == (0, 0)


async def test_drain_waits_for_every_running_call_and_blocks_nobody_afterwards():
    slot = ParserSlot(3, max_bytes=100)
    gate = Gate(slot)
    try:
        tasks = [gate.begin("a", 10), gate.begin("b")]
        await gate.until(2)
        drained = asyncio.create_task(slot.drain())
        gate.release["a"].set()
        await asyncio.wait({drained}, timeout=0.1)
        assert not drained.done()
        gate.release["b"].set()
        await asyncio.wait_for(drained, 3)
    finally:
        gate.open()
    await asyncio.gather(*tasks)
    assert not slot.locked()


async def test_random_cancellation_never_leaks_a_permit_or_exceeds_the_bound():
    slot, lock = ParserSlot(4, max_bytes=100), threading.Lock()
    active, seen, order = [], [], random.Random(7)

    def work(size):
        with lock:
            active.append(size)
            seen.append((len(active), sum(active)))
        time.sleep(0.001)
        with lock:
            active.remove(size)

    tasks = []
    for _ in range(400):
        size = order.choice([0, 5, 30, 60, 100, 500])
        tasks.append(asyncio.create_task(run_parser(slot, work, size, size=size)))
        if order.random() < 0.4:
            order.choice(tasks).cancel()
        if order.random() < 0.3:
            await asyncio.sleep(0.001)
    results = await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 20)
    assert all(r is None or isinstance(r, asyncio.CancelledError) for r in results)
    await asyncio.wait_for(slot.drain(), 3)
    assert (slot._running, slot._bytes, len(slot._waiters)) == (0, 0, 0)
    assert all(count <= 4 and (total <= 100 or count == 1) for count, total in seen)
    assert max(count for count, _ in seen) > 1


async def test_a_size_is_ignored_by_an_injected_semaphore():
    slot = asyncio.BoundedSemaphore(1)
    assert await run_parser(slot, str.upper, "ready", size=10**12) == "READY"
    await asyncio.sleep(0)
    assert not slot.locked()


@pytest.mark.parametrize("cores,text", [(None, 1), (1, 1), (4, 2), (8, 4), (64, 4)])
def test_default_permits_follow_the_processor(monkeypatch, cores, text):
    monkeypatch.setattr("os.cpu_count", lambda: cores)
    assert default_permits() == text and default_permits(documents=True) == 2


@pytest.mark.parametrize("make", [lambda: ParserSlot(max_bytes=100), lambda: asyncio.Semaphore(1)], ids=["slot", "semaphore"])
@pytest.mark.asyncio
async def test_a_parser_that_only_waits_lets_the_next_one_begin(make):
    slot, answered = make(), threading.Event()

    def recognise():
        only_waiting()
        only_waiting()                      # said twice, given back once
        assert answered.wait(5)
        return "scan"

    scan = asyncio.create_task(run_parser(slot, recognise, size=90))
    assert await asyncio.wait_for(run_parser(slot, lambda: "text", size=90), 5) == "text"
    answered.set()
    assert await scan == "scan"
    # One place again, and not two.
    gate, running = threading.Event(), []
    calls = [asyncio.create_task(run_parser(slot, lambda: (running.append(1), gate.wait(5)))) for _ in range(2)]
    await asyncio.sleep(0.1)
    assert len(running) == 1
    gate.set()
    await asyncio.gather(*calls)
    only_waiting()                          # outside a parser: nothing to give back
    assert not slot.locked()
