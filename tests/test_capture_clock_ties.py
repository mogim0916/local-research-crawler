"""Equal wall clocks need response order, not request or parser completion order."""

import asyncio
from contextlib import aclosing
from datetime import datetime
import gc
from hashlib import sha256
import sqlite3
from weakref import ref

import pytest

from local_crawler import acquire, devdocs
from local_crawler.archive import NewerCapturePreserved
from local_crawler.config import Settings
from local_crawler.service import CrawlerService
from test_atomic_unchanged_save import current
from test_capture_freshness import A, EARLY, LATE, QUERY
from test_longdoc_windows import window
from test_research_intent import Fetcher, response


STAMP = "2026-12-16T13:54:04.946257+00:00"
SECONDS = datetime.fromisoformat(STAMP).timestamp()


@pytest.fixture
async def service(tmp_path, monkeypatch):
    class FixedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromisoformat(STAMP).astimezone(tz)

    monkeypatch.setattr(devdocs, "_now", lambda: STAMP)
    monkeypatch.setattr("local_crawler.service.datetime", FixedClock)
    settings = Settings(db_path=tmp_path / "archive.db", decisions_api="off", ddgs_search="off")
    async with aclosing(CrawlerService(settings, fetcher=Fetcher({A: response("a", EARLY)}))) as crawler:
        yield crawler


async def test_equal_clock_allows_next_response_and_retains_both_originals(service):
    first = await service.research_web(QUERY, urls=[A], ttl_hours=0)
    service.fetcher.routes[A] = response("a", LATE)
    second = await service.research_web(QUERY, urls=[A], ttl_hours=0)
    for result, text in ((first, EARLY), (second, LATE)):
        page, = result["pages"]
        assert page["archive_saved"] and page["retrieved_at"] == STAMP
        assert page["raw_sha256"] == page["content_sha256"] == sha256(text.encode()).hexdigest()
    stored = service.archive.get_stored(A, 10**12)
    assert stored["fetched_at"] == stored["devdocs"]["retrieved_at"] == STAMP
    assert current(service.archive, A)[0][-1] == SECONDS
    assert service.originals.read(stored["previous_originals"][0]) == EARLY.encode()
    assert service.originals.read(stored["original"]) == LATE.encode()
    assert service.read_archive(**second["pages"][0]["read_archive_hint"])["markdown"] == LATE
    with pytest.raises(ValueError):
        service.read_archive(**first["pages"][0]["read_archive_hint"])
    assert not service.search_archive("9시입니다") and service.search_archive("10시입니다")


async def test_first_request_can_receive_the_last_response(service):
    waiting, resume = asyncio.Event(), asyncio.Event()

    async def fetch(url, **kwargs):
        if not waiting.is_set():
            waiting.set()
            await resume.wait()
            return response("a", LATE)
        return response("a", EARLY)

    service.fetcher.fetch = fetch
    async with asyncio.TaskGroup() as group:
        newest = group.create_task(service.research_web(QUERY, urls=[A], ttl_hours=0))
        await asyncio.wait_for(waiting.wait(), 5)
        await service.research_web(QUERY, urls=[A], ttl_hours=0)
        assert service.read_archive(A)["markdown"] == EARLY
        resume.set()
    assert newest.result()["pages"][0]["archive_saved"]
    assert service.read_archive(A)["markdown"] == LATE


@pytest.mark.parametrize("reader", ["query_docs", "scrape_url", "batch_scrape", "rollback"])
async def test_response_order_precedes_parsing_and_only_commits_count(service, monkeypatch, reader):
    # A tied existing row must not be mistaken for a failed new acquisition.
    service.archive.save({"url": A, "title": "Seed", "markdown": "Seed", "engine": "text"},
                         fetched_at=SECONDS)
    parsing, resume = asyncio.Event(), asyncio.Event()
    run = acquire.run_parser

    async def delayed_parse(slot, function, *args, **kwargs):
        if isinstance(args[0], acquire.Acquired) and args[0].response.content == EARLY.encode():
            parsing.set()
            await resume.wait()
        return await run(slot, function, *args, **kwargs)

    monkeypatch.setattr(acquire, "run_parser", delayed_parse)
    async with asyncio.TaskGroup() as group:
        early = group.create_task(service.research_web(QUERY, urls=[A], ttl_hours=0))
        await asyncio.wait_for(parsing.wait(), 5)
        service.fetcher.routes[A] = response("a", LATE)
        if reader == "query_docs":
            await service.query_docs(QUERY, urls=[A], root_url=A, ttl_hours=0)
        elif reader == "scrape_url":
            await service.scrape_url(A, ttl_hours=0)
        elif reader == "batch_scrape":
            await service.batch_scrape([A])
        else:
            write = service.archive._save_values

            def rollback(*args, **kwargs):
                write(*args, **kwargs)
                raise sqlite3.OperationalError("synthetic rollback before commit")

            with monkeypatch.context() as patch:
                patch.setattr(service.archive, "_save_values", rollback)
                result = await service.research_web(QUERY, urls=[A], ttl_hours=0)
                assert result["pages"][0]["archive_issue"] == "save_failed"
        before = current(service.archive, A)
        assert before[0][-1] == SECONDS
        assert service.read_archive(A)["markdown"] == ("Seed" if reader == "rollback" else LATE)
        resume.set()
    page, = early.result()["pages"]
    if reader == "rollback":
        assert page["archive_saved"] and service.read_archive(A)["markdown"] == EARLY
    else:
        assert page["archive_issue"] == "newer_capture_preserved" and "read_archive_hint" not in page
        assert current(service.archive, A) == before


async def test_tied_pdf_adds_only_missing_units_and_does_not_relabel_the_capture(service):
    old = window(1, 2, total=2)
    new = window(2, 2, total=2)
    new.update(title="Latest", markdown=new["markdown"].replace("Source 2", "Edited 2"))
    target = new["url"]
    changed = service._acquired(target).bind(window(1, 1, total=2, digest="b" * 64))
    delayed = service._acquired(target).bind(old)
    latest = service._acquired(target).bind(new)
    saved = service._save_capture(latest, fetched_at=SECONDS)
    with pytest.raises(NewerCapturePreserved):
        service._save_capture(delayed, fetched_at=SECONDS)
    merged = service.archive.get_stored(target, 10**12)
    assert merged["title"] == "Latest" and merged["capture_id"] == saved["capture_id"]
    assert "Source 1" in merged["markdown"] and "Edited 2" in merged["markdown"]
    assert merged["coverage"]["status"] == "complete" and not merged["page_revisions"]
    snapshot = current(service.archive, target)
    with pytest.raises(NewerCapturePreserved):
        service._save_capture(changed, fetched_at=SECONDS)
    assert current(service.archive, target) == snapshot
    # A deliberate re-extraction still has no new acquisition order.
    revised = service.archive.merge_document_window(old)
    assert "Source 2" in revised["markdown"] and revised["page_revisions"][0]["number"] == 2


async def test_orders_are_shared_by_database_and_released_after_pending_writes(service, tmp_path):
    page = {"url": A, "title": "Old", "markdown": EARLY, "engine": "text"}
    pending = service._acquired(A).bind(page)
    shared = ref(pending.acquisition.live)
    settings = Settings(db_path=tmp_path / "archive.db", decisions_api="off", ddgs_search="off")
    async with aclosing(CrawlerService(settings, fetcher=Fetcher({A: response("a", LATE)}))) as other:
        await other.scrape_url(A, ttl_hours=0)
        assert shared() is not None
        with pytest.raises(NewerCapturePreserved):
            service._save_capture(pending, fetched_at=SECONDS)
        assert service.read_archive(A)["markdown"] == LATE
        del pending
        gc.collect()
        assert shared() is None
