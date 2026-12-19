"""Synthetic deadline and cancellation checks for text analysis."""

import asyncio
import threading

import pytest

from local_crawler import devdocs, universal_research
from test_research_intent import SOCIAL, make as make, url


async def test_query_does_not_start_selection_after_timeout(make, monkeypatch):
    reader = make([]).devdocs

    async def timeout(*args):
        raise TimeoutError

    def unexpected(*args, **kwargs):
        pytest.fail("started selection after timeout")

    monkeypatch.setattr(reader, "_mapping", timeout)
    monkeypatch.setattr(reader, "select_sections", unexpected)
    result = await reader.query_docs("social", root_url="https://intent.example.test/")
    assert result["status"] == "error" and result["truncated"]
    assert "total_timeout" in result["warnings"]


async def test_query_selection_wait_is_inside_budget(make, monkeypatch):
    reader = make([("social", "사회 운동", SOCIAL)]).devdocs
    monkeypatch.setattr(devdocs, "QUERY_SECONDS", .25)
    async with reader._section_slot:
        async with asyncio.timeout(2):
            result = await reader.query_docs("사회 운동", root_url="https://intent.example.test/",
                                             urls=[url("social")])
    assert result["status"] == "partial" and result["pages"] and not result["sections"]
    assert "total_timeout" in result["warnings"] and result["truncated"]


async def test_cancelled_alignment_still_occupies_service_slot(make, monkeypatch):
    service = make([("social", "사회 운동", SOCIAL)])
    started, release = threading.Event(), threading.Event()
    calls = []
    original = universal_research.evaluate_document_alignment

    def slow(*args):
        calls.append(True)
        started.set()
        release.wait(5)
        return original(*args)

    monkeypatch.setattr(universal_research, "evaluate_document_alignment", slow)
    try:
        task = asyncio.create_task(service.research_web("사회 운동"))
        assert await asyncio.to_thread(started.wait, 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        monkeypatch.setattr(universal_research, "TOTAL_SECONDS", .25)
        result = await service.research_web("사회 운동")
        assert "total_timeout" in result["limits"]["limits_reached"]
        assert any(row["stage"] == "alignment" for row in result["failed_urls"])
        assert len(calls) == 1
    finally:
        release.set()
    monkeypatch.undo()
    assert (await service.research_web("사회 운동"))["sections"]
