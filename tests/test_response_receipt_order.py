"""Concurrent synthetic reads must date the exact response they select."""
import asyncio
from contextlib import aclosing
from datetime import datetime
from hashlib import sha256

import pytest

from local_crawler import devdocs
from local_crawler.archive import NewerCapturePreserved
from local_crawler.network import FetchResult
from local_crawler.service import CrawlerService
from test_research_document_links import QUERY, ROOT, URL, notice
from test_universal_research import Fetcher, make_service as make_service, response


@pytest.mark.parametrize("accepted", [False, True])
async def test_slow_alternate_does_not_redate_the_html_fallback(make_service, monkeypatch, accepted):
    waiting, resume = asyncio.Event(), asyncio.Event()
    early, middle, late = [f"2026-12-15T{hour}:00:00+00:00" for hour in ("09", "10", "11")]
    now = early
    monkeypatch.setattr(devdocs, "_now", lambda: now)
    original = notice("").content
    headers = {"link": '<guide.md>; rel="alternate"; type="text/markdown"'}
    current = response(URL, "# Winter festival\n\nThe winter festival opens on Sunday. All events are free.")
    alternate = response(ROOT + "guide.md", "# Winter festival\n\nMonday is the last day." if accepted else "invalid")

    async def delay():
        waiting.set()
        await resume.wait()
        return alternate

    routes = {URL: FetchResult(URL, original, "text/html", 200, headers), alternate.url: delay}
    async with aclosing(make_service(routes)) as service:
        async with asyncio.TaskGroup() as tasks:
            first = tasks.create_task(service.research_web(QUERY, urls=[URL], ttl_hours=0))
            await asyncio.wait_for(waiting.wait(), 5)
            now = middle
            routes[URL] = current
            second = await service.research_web(QUERY, urls=[URL], ttl_hours=0)
            assert second["pages"][0]["retrieved_at"] == middle
            now = late
            resume.set()
        page, = first.result()["pages"]
        stored = service.archive.get_stored(URL, 10**12)
        expected = alternate if accepted else current
        assert service.originals.read(stored["original"]) == expected.content
        assert stored["fetched_at"] == (late if accepted else middle)
        assert page["retrieved_at"] == (late if accepted else early)
        assert page["raw_sha256"] == sha256(alternate.content if accepted else original).hexdigest()
        assert page["archive_saved"] is accepted
        if not accepted:
            assert page["archive_issue"] == "newer_capture_preserved" and "read_archive_hint" not in page
        latest = page if accepted else second["pages"][0]
        assert service.read_archive(**latest["read_archive_hint"])["markdown"] == expected.content.decode()
        assert bool(service.search_archive("Sunday")) is not accepted
        assert bool(service.search_archive("Monday")) is accepted


async def test_html_waiting_for_a_parser_cannot_replace_a_more_recent_scrape(make_service, monkeypatch):
    waiting = asyncio.Event()
    now = datetime.fromisoformat("2026-12-15T09:00:00+00:00")

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    async def first():
        waiting.set()
        return notice("")

    monkeypatch.setattr("local_crawler.service.datetime", Clock)
    current = response(URL, "# Winter festival\n\nThe winter festival now opens on Sunday.")
    async with aclosing(make_service({URL: first})) as service:
        async with aclosing(CrawlerService(service.settings, fetcher=Fetcher({URL: current}))) as other:
            async with service._text_sem:
                pending = asyncio.create_task(service.scrape_url(URL, ttl_hours=0, mode="static"))
                await asyncio.wait_for(waiting.wait(), 5)
                now = now.replace(hour=10)
                await other.scrape_url(URL, ttl_hours=0, mode="static")
                now = now.replace(hour=11)
            with pytest.raises(NewerCapturePreserved):
                await pending
            assert service.read_archive(URL)["markdown"] == current.content.decode()
            assert service.search_archive("Sunday") and not service.search_archive("Saturday")
