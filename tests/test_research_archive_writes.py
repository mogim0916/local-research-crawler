"""Synthetic captures, real SQLite transactions and immutable originals."""

import asyncio
from contextlib import closing
from hashlib import sha256
import sqlite3
from threading import Event, get_ident

import pytest

from local_crawler import _capture_io, originals
from pdf_factory import make_text_pdf
from test_research_intent import make as make, response, url
from test_visual_source import source


QUERY = "해솔과학관의 개장 시간은 언제인가요?"
BODY = ("# 해솔과학관 개장 시간\n\n해솔과학관의 개장 시간은 매일 오전 {}시입니다. "
        "입장 마감 후에는 입장이 불가능합니다. 어린이도 마찬가지입니다.")
SPEC = [(name, QUERY, BODY.format(hour)) for hour, name in enumerate("abc", 8)]
A, B, C = [url(name) for name in "abc"]


@pytest.mark.parametrize("fault", ["original", "transaction", "lock"])
async def test_failed_middle_write_keeps_text_hashes_other_hints_and_old_index(make, monkeypatch, fault):
    service = make(SPEC)
    old = {"url": B, "engine": "text", "title": "History", "markdown": "Preserved evidence"}
    service.archive.save(old, fetched_at=1)
    main = get_ident()
    threads = []
    save_original, save_capture = service.originals.save, service._save_capture
    save_values = service.archive._save_values

    def original(*args, **kwargs):
        threads.append(get_ident())
        if kwargs["url"] == B and fault == "original":
            raise OSError("private original path")
        return save_original(*args, **kwargs)

    def transaction(connection, values, *args, **kwargs):
        result = save_values(connection, values, *args, **kwargs)
        if values[0] == B and fault == "transaction":
            raise sqlite3.OperationalError("private database path")
        return result

    def capture(page, **kwargs):
        threads.append(get_ident())
        if page["url"] == B and fault == "lock":
            # The competing connection must be opened in this worker.
            with closing(sqlite3.connect(service.archive.path)) as writer:
                writer.execute("BEGIN IMMEDIATE")
                return save_capture(page, **kwargs)
        return save_capture(page, **kwargs)

    monkeypatch.setattr(service.originals, "save", original)
    monkeypatch.setattr(service, "_save_capture", capture)
    monkeypatch.setattr(service.archive, "_save_values", transaction)
    result = await asyncio.wait_for(service.research_web(QUERY, urls=[A, B, C], ttl_hours=0), 5)
    assert main not in threads and len(threads) == (5 if fault == "original" else 6)
    assert result["status"] == "partial" and "save_failed" in result["warnings"]
    assert "private" not in str(result) and [p["url"] for p in result["pages"]] == [A, B, C]
    assert [p["archive_saved"] for p in result["pages"]] == [True, False, True]
    assert {s["url"] for s in result["sections"]} == {A, B, C}
    failed = result["pages"][1]
    assert failed["archive_issue"] == "save_failed"
    assert failed["raw_original_stored"] is (fault != "original")
    raw = SPEC[1][2].encode()
    ref = {"stored": True, "sha256": sha256(raw).hexdigest(), "size": len(raw), "ext": "bin"}
    assert failed["raw_sha256"] == ref["sha256"]
    assert service.originals.read(ref) == (None if fault == "original" else raw)
    assert service.read_archive(B)["markdown"] == old["markdown"]
    assert [hit["url"] for hit in service.search_archive("Preserved")] == [B]
    assert not service.search_archive("9시입니다")
    for row in result["pages"] + result["sections"]:
        if row["url"] == B:
            assert row["content_sha256"] == ref["sha256"]
            assert not row["archive_saved"] and "read_archive_hint" not in row
        else:
            reopened = service.read_archive(**row["read_archive_hint"])
            assert reopened["markdown"] == row.get("text", SPEC[0 if row["url"] == A else 2][2])


async def test_outage_persisting_through_recheck_keeps_pages_without_unverified_links(make, monkeypatch):
    service = make(SPEC)
    service.fetcher.routes[A] = response("a", make_text_pdf(1), "application/pdf")
    service.fetcher.routes[B] = response("b", source(), "text/html")
    save, connect = service._save_capture, service.archive._connect
    offline = Event()

    def fail_last(page, **kwargs):
        if page["url"] == C:
            offline.set()
        return save(page, **kwargs)

    def checked_connect():
        if offline.is_set():
            raise sqlite3.OperationalError("private archive path")
        return connect()

    monkeypatch.setattr(service, "_save_capture", fail_last)
    monkeypatch.setattr(service.archive, "_connect", checked_connect)
    result = await service.research_web(QUERY, urls=[A, B, C], ttl_hours=0)
    offline.clear()
    assert result["status"] == "partial" and "private" not in str(result)
    assert {"archive_link_unavailable", "save_failed"} <= set(result["warnings"])
    pdf, html, failed = result["pages"]
    assert pdf["archive_issue"] == html["archive_issue"] == "archive_link_unavailable"
    assert failed["archive_issue"] == "save_failed" and failed["raw_original_stored"]
    assert pdf["read_document_hint"]["url_or_path"] == A and html["embedded_image_count"] == 1
    for key in ("read_archive_hint", "read_source_image_hint", "read_pdf_page_hint"):
        assert key not in str(result)
    assert [bool(service.archive.get_stored(key, 10**12)) for key in (A, B, C)] == [True, True, False]


async def test_transient_lock_can_be_released_by_the_event_loop(make, monkeypatch):
    service = make(SPEC)
    entered = Event()
    save = service._save_capture

    def start(*args, **kwargs):
        entered.set()
        return save(*args, **kwargs)

    monkeypatch.setattr(service, "_save_capture", start)
    with closing(sqlite3.connect(service.archive.path)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        request = asyncio.create_task(service.research_web(QUERY, urls=[B]))
        assert await asyncio.to_thread(entered.wait, 3)
        await asyncio.sleep(.02)
        assert not request.done()
        writer.rollback()
    page, = (await request)["pages"]
    assert page["archive_saved"] and "archive_issue" not in page
    assert service.read_archive(**page["read_archive_hint"])["markdown"] == SPEC[1][2]


@pytest.mark.parametrize("cancel", [False, True])
@pytest.mark.parametrize("stage", ["original", "transaction"])
async def test_stopped_worker_cannot_publish_when_resumed(make, monkeypatch, stage, cancel):
    service = make(SPEC)
    entered, release, finished = Event(), Event(), Event()
    owner, method = ((service.originals, "save") if stage == "original" else (service, "_save_capture"))
    save = getattr(owner, method)

    def pause():
        entered.set()
        assert release.wait(5)

    def observed(*args, **kwargs):
        try:
            return save(*args, **kwargs)
        finally:
            finished.set()

    def pending_original(descriptor):
        fsync(descriptor)
        pause()  # The temporary file exists but has not been published.

    def pending_transaction(*args, **kwargs):
        result = save_values(*args, **kwargs)
        pause()  # Both the page and FTS writes are staged, not yet committed.
        return result

    save_values, fsync = service.archive._save_values, originals.os.fsync
    if stage == "transaction":
        monkeypatch.setattr(service.archive, "_save_values", pending_transaction)
    else:
        monkeypatch.setattr(originals.os, "fsync", pending_original)
    monkeypatch.setattr(owner, method, observed)
    if not cancel:
        monkeypatch.setattr(_capture_io, "_WRITE_SECONDS", .3)
    request = asyncio.create_task(service.research_web(QUERY, urls=[B]))
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        if cancel:
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(request, 2)
        else:
            result = await asyncio.wait_for(request, 2)
            page, = result["pages"]
            assert page["archive_issue"] == "save_failed" and not page["archive_saved"]
            assert page["raw_original_stored"] is (stage == "transaction")
            assert "read_archive_hint" not in str(result)
            assert "read_archive" not in result["intent_diagnostics"]["caller_handoff"]["suggested_next_tools"]
    finally:
        release.set()
        assert await asyncio.to_thread(finished.wait, 3)
    assert not service.archive.get_stored(B, 10**12) and not service.search_archive("해솔과학관")
    assert service.originals.stats()["count"] == (1 if stage == "transaction" else 0)
    assert not list(service.originals.root.glob("*/.original-*"))


@pytest.mark.parametrize("cancel", [False, True])
async def test_committed_worker_is_joined_on_timeout_or_repeated_cancellation(make, monkeypatch, cancel):
    service = make(SPEC)
    save = service._save_capture
    committed, release = Event(), Event()

    def delayed_receipt(*args, **kwargs):
        result = save(*args, **kwargs)
        committed.set()
        assert release.wait(5)
        return result

    if not cancel:
        monkeypatch.setattr(_capture_io, "_WRITE_SECONDS", .3)
    monkeypatch.setattr(service, "_save_capture", delayed_receipt)
    request = asyncio.create_task(service.research_web(QUERY, urls=[B]))
    try:
        assert await asyncio.to_thread(committed.wait, 3)
        if cancel:
            for _ in range(2):
                request.cancel()
                await asyncio.sleep(0)
        else:
            await asyncio.sleep(.4)
        assert not request.done()
    finally:
        release.set()
    if cancel:
        with pytest.raises(asyncio.CancelledError):
            await request
        assert service.read_archive(B)["markdown"] == SPEC[1][2]
        return
    result = await request
    page, = result["pages"]
    assert page["archive_saved"] and "save_failed" not in result["warnings"]
    assert service.read_archive(**page["read_archive_hint"])["markdown"] == SPEC[1][2]
