"""Delayed live acquisitions must not replace the current source or its FTS row."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import aclosing, contextmanager
from hashlib import sha256
from threading import Event

import pytest

from local_crawler.archive import Archive, NewerCapturePreserved
from local_crawler.config import Settings
from local_crawler.documents import parse_document_bytes
from local_crawler.service import CrawlerService
from scripts.generate_synthetic_epub import make_epub
from test_atomic_unchanged_save import current
from test_longdoc_windows import window
from test_research_intent import Fetcher, response, url


QUERY = "해솔과학관의 개장 시간은 언제인가요?"
EARLY = "# 해솔과학관 개장 시간\n\n해솔과학관의 개장 시간은 매일 오전 9시입니다. 입장 마감 후에는 입장이 불가능합니다."
LATE = EARLY.replace("9시", "10시")
A, B = url("a"), url("b")


@pytest.mark.parametrize("same_text", [False, True])
@pytest.mark.parametrize("tied", [False, True])
async def test_research_preserves_newer_capture_when_another_url_delays_save(tmp_path, monkeypatch, same_text, tied):
    # The old capture can even have the same extracted text but different raw bytes.
    first = "\ufeff" + LATE if same_text else EARLY
    fetcher = Fetcher({A: response("a", first), B: response("b", EARLY.replace("9시", "8시"))})
    entered, release = asyncio.Event(), asyncio.Event()
    fetch = fetcher.fetch

    async def wait_for_b(target, **kwargs):
        if target == B:
            entered.set()
            await release.wait()
        return await fetch(target, **kwargs)

    fetcher.fetch = wait_for_b
    stamps = iter(f"2026-12-15T{hour}:00:00+00:00" for hour in ("09", "09" if tied else "10", "11"))
    monkeypatch.setattr("local_crawler.devdocs._now", lambda: next(stamps))
    settings = Settings(db_path=tmp_path / "archive.db", decisions_api="off", ddgs_search="off")
    async with aclosing(CrawlerService(settings, fetcher=fetcher)) as service:
        async with asyncio.TaskGroup() as group:
            delayed = group.create_task(service.research_web(QUERY, urls=[A, B], ttl_hours=0))
            await asyncio.wait_for(entered.wait(), 5)
            fetcher.routes[A] = response("a", LATE)
            latest = await service.research_web(QUERY, urls=[A], ttl_hours=0)
            snapshot = current(service.archive, A)
            release.set()
        assert current(service.archive, A) == snapshot
        assert service.read_archive(**latest["pages"][0]["read_archive_hint"])["markdown"] == LATE
        assert service.originals.read(service.archive.get_stored(A, 10**12)["original"]) == LATE.encode()
        assert not service.search_archive("9시입니다")
        assert [hit["url"] for hit in service.search_archive("10시입니다")] == [A]
        result = delayed.result()
        assert result["status"] == "partial" and "newer_capture_preserved" in result["warnings"]
        old, other = result["pages"]
        assert other["archive_saved"] and other["url"] == B
        assert old["archive_issue"] == "newer_capture_preserved"
        if tied:
            assert old["retrieved_at"] == latest["pages"][0]["retrieved_at"] == "2026-12-15T09:00:00+00:00"
        else:
            assert old["retrieved_at"] < latest["pages"][0]["retrieved_at"]
        assert old["raw_original_stored"] and old["raw_sha256"] == sha256(first.encode()).hexdigest()
        ref = {"stored": True, "sha256": old["raw_sha256"], "ext": "bin", "size": len(first.encode())}
        assert service.originals.read(ref) == first.encode()
        sections = [row for row in result["sections"] if row["url"] == A]
        assert sections
        for row in [old, *sections]:
            assert not row["archive_saved"] and "read_archive_hint" not in row
            assert row["content_sha256"] == sha256(first.removeprefix("\ufeff").encode()).hexdigest()


async def test_batch_and_single_readers_do_not_relabel_another_capture(tmp_path):
    settings = Settings(db_path=tmp_path / "archive.db", decisions_api="off", ddgs_search="off")
    fetcher = Fetcher({A: response("a", EARLY), B: response("b", LATE)})
    async with aclosing(CrawlerService(settings, fetcher=fetcher)) as service:
        # The DB acquisition clock is authoritative even for a row without a payload clock.
        latest = {"url": A, "title": "Latest", "markdown": LATE, "engine": "text"}
        service.archive.save_capture(latest, fetched_at=10**10)
        snapshot = current(service.archive, A)
        result = await service.batch_scrape([A, B])
        old, other = result["pages"]
        assert result["status"] == "partial" and other["archive_saved"]
        assert old["status"] == "read" and old["markdown"] == EARLY
        assert old["content_sha256"] == sha256(EARLY.encode()).hexdigest()
        assert old["archive_issue"] == "newer_capture_preserved" and not old["archive_saved"]
        assert "read_archive_hint" not in old and "merged_archive_text" not in old
        with pytest.raises(NewerCapturePreserved):
            await service.scrape_url(A, ttl_hours=0)
        docs = await service.query_docs(QUERY, urls=[A], root_url=A, ttl_hours=0)
        assert not docs["sections"] and docs["pages"][0]["status"] == "newer_capture_preserved"
        only = await service.research_web(QUERY, urls=[A], ttl_hours=0)
        assert not only["pages"][0]["archive_saved"] and "read_archive_hint" not in only["pages"][0]
        assert "read_archive" not in only["intent_diagnostics"]["caller_handoff"]["suggested_next_tools"]
        assert current(service.archive, A) == snapshot


def test_save_capture_compares_the_committed_row_after_obtaining_the_writer_lock(tmp_path, monkeypatch):
    writer = Archive(tmp_path / "synthetic.db")
    delayed = Archive(writer.path)
    latest = writer.save_capture({"url": A, "title": "Current", "markdown": LATE, "engine": "text"},
                                 fetched_at=1)
    attempted = Event()
    connect = delayed._connect

    @contextmanager
    def observe_lock_attempt():
        with connect() as conn:
            conn.set_trace_callback(lambda sql: attempted.set() if sql == "BEGIN IMMEDIATE" else None)
            yield conn

    monkeypatch.setattr(delayed, "_connect", observe_lock_attempt)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with writer._connect() as conn:
            conn.execute("UPDATE archive_pages SET fetched_at=200 WHERE url=?", (A,))
            pending = pool.submit(delayed.save_capture, latest | {"markdown": EARLY}, fetched_at=100)
            assert attempted.wait(5) and not pending.done()
        assert pending.result(timeout=5) == latest
    assert current(writer, A)[0][-1] == 200 and not writer.search("9시입니다")
    # An explicit correction at the exact acquisition time is still permitted.
    assert delayed.save_capture(latest | {"title": "Revised"}, fetched_at=200)["title"] == "Revised"
    assert writer.search("Revised") and not writer.search("Current")


@pytest.mark.parametrize("indexed", [False, True])
def test_delayed_different_original_does_not_touch_newer_payload_or_index(tmp_path, indexed):
    archive = Archive(tmp_path / "synthetic.db")
    newer = window(1, 1, total=2)
    newer.update(title="Latest title", fetched_at="Latest acquisition", bibliographic_source={"id": "current"})
    saved = archive.merge_document_window(newer, fetched_at=200)
    prior = current(archive, newer["url"])
    older = (window(2, 2, total=2, digest="b" * 64) if indexed else
             {"url": newer["url"], "title": "Obsolete", "markdown": EARLY, "engine": "text"})
    save = archive.merge_document_window if indexed else archive.save_capture
    assert save(older, fetched_at=100) == saved
    assert current(archive, newer["url"]) == prior


def test_delayed_same_original_adds_only_missing_pages_and_preserves_newer_metadata(tmp_path):
    archive = Archive(tmp_path / "synthetic.db")
    newer = window(2, 2, total=2)
    newer.update(title="Latest title", fetched_at="Latest acquisition", bibliographic_source={"id": "current"})
    newer["original"]["stored"] = True
    newer["markdown"] = newer["markdown"].replace("Source 2", "Edited 2")
    saved = archive.merge_document_window(newer, fetched_at=200)
    older = window(1, 2, total=2)
    older.update(fetched_at="Old acquisition", bibliographic_source={"id": "obsolete"})
    merged = archive.merge_document_window(older, fetched_at=100)
    for key in ("fetched_at", "title", "original", "bibliographic_source", "capture_id"):
        assert merged[key] == saved[key]
    assert "Source 1" in merged["markdown"] and "Edited 2" in merged["markdown"]
    assert merged["coverage"]["status"] == "complete" and not merged["page_revisions"]
    row, fts = current(archive, newer["url"])
    assert row[-1] == 200 and len(fts) == 1 and fts[0][-1] == merged["markdown"]
    assert archive.merge_document_window(older, fetched_at=100) == merged
    assert current(archive, newer["url"]) == (row, fts)
    # Explicit local re-extraction may still update an existing page and retain its revision.
    revised = archive.merge_document_window(older)
    assert revised["page_revisions"][0]["number"] == 2
    assert "Source 2" in revised["markdown"] and revised["fetched_at"] == newer["fetched_at"]


def test_delayed_epub_commits_new_units_without_claiming_the_latest_acquisition(tmp_path):
    archive = Archive(tmp_path / "synthetic.db")
    raw = make_epub(chapters=2)
    info = {"url": "https://example.test/book.epub", "original": {"sha256": sha256(raw).hexdigest()}}
    latest = parse_document_bytes(raw, ".epub", chapters="2") | info
    older = parse_document_bytes(raw, ".epub", chapters="1-2") | info
    older["chapters"][1]["title"] = "Obsolete title"
    archive.merge_document_window(latest, fetched_at=200)
    with pytest.raises(NewerCapturePreserved):
        archive.merge_document_window(older, fetched_at=100, require_current=True)
    merged = archive.get(info["url"], 10**12)
    assert merged["chapters"] == [older["chapters"][0], latest["chapters"][0]]
    assert merged["coverage"]["status"] == "complete"
    assert current(archive, info["url"])[0][-1] == 200
