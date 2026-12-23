"""Event-controlled service tests with local synthetic documents and no network."""

import asyncio
from functools import wraps
import threading

import pytest

from local_crawler import acquire, devdocs, markdown_source, service as service_module, universal_research
from local_crawler._parser_workers import ParserSlot, run_parser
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

    async def tracked():
        attempted.set()
        return await acquire()

    monkeypatch.setattr(slot, "acquire", tracked)
    return attempted


@pytest.mark.parametrize("entry", ["research_web", "query_docs", "scrape_url", "inbox"])
async def test_cancelled_pdf_keeps_slot_across_entry_points(service, monkeypatch, entry):
    crawler, fetcher = service
    raw = make_pdf("Study results")
    fetcher.add(PDF, raw, "application/pdf")
    fetcher.add(HTML, article_html())
    local = crawler.settings.document_root / "local.pdf"
    local.write_bytes(raw)
    started, release = asyncio.Event(), threading.Event()
    calls = []
    loop = asyncio.get_running_loop()
    parse = devdocs.parse_document_bytes

    def tracked(*args, **kwargs):
        calls.append(args[1])
        if len(calls) > 1:
            return parse(*args, **kwargs)
        loop.call_soon_threadsafe(started.set)
        assert release.wait(10)
        raise ValueError("late parser failure")

    monkeypatch.setattr(devdocs, "parse_document_bytes", tracked)
    monkeypatch.setattr(service_module, "parse_document_bytes", tracked)
    monkeypatch.setattr(acquire, "parse_document_bytes", tracked)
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
    assert "Study results" in (await asyncio.wait_for(crawler.parse_document(PDF), 3))["markdown"]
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
        assert "Other work" in (await asyncio.wait_for(crawler.parse_document(PDF), 3))["markdown"]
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
    clean, fetch = devdocs._clean_link, fetcher.fetch

    def track(*args):
        observed.append(threading.get_ident())
        return clean(*args)

    async def on_loop(*args, **kwargs):
        assert loop_thread == threading.get_ident() and not crawler._text_sem.locked()
        return await fetch(*args, **kwargs)

    monkeypatch.setattr(devdocs, "_clean_link", track)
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
