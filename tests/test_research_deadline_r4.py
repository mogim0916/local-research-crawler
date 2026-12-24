"""Cooperative CPU deadline contracts on isolated synthetic captures."""

import asyncio
import threading
import time

from local_crawler import universal_research as research
from local_crawler.query_intent import build_query_plan
from test_research_intent import make as make, SOCIAL, archive_count


async def test_cpu_timeout_leaves_event_loop_responsive_and_never_saves_a_late_result(make, monkeypatch):
    service = make([("social", "사회 운동", SOCIAL)])
    original = research.evaluate_document_alignment
    main_thread = threading.get_ident()
    worker_threads, late_completion, ticks = [], [], []

    def slow_analysis(*args):
        worker_threads.append(threading.get_ident())
        time.sleep(.3)
        result = original(*args)
        late_completion.append(True)
        return result

    async def ticker():
        for _ in range(10):
            await asyncio.sleep(.01)
            ticks.append(True)

    monkeypatch.setattr(research, "evaluate_document_alignment", slow_analysis)
    monkeypatch.setattr(research, "TOTAL_SECONDS", .15)
    tick_task = asyncio.create_task(ticker())
    result = await service.research_web("사회 운동")
    await tick_task
    assert ticks and worker_threads and all(value != main_thread for value in worker_threads)
    assert result["status"] == "partial" and not result["sections"]
    assert "total_timeout" in result["limits"]["limits_reached"]
    assert any(row["stage"] == "alignment" for row in result["failed_urls"])
    assert archive_count(service) == 0
    await asyncio.sleep(.35)
    assert late_completion and archive_count(service) == 0


async def test_expired_section_deadline_does_not_begin_document_analysis(make, monkeypatch):
    service = make([])

    def unexpected(*args):
        raise AssertionError("Expired selection must not evaluate a document")

    monkeypatch.setattr("local_crawler.doc_selection.evaluate_document_alignment", unexpected)
    result = service.devdocs.select_sections([{"url": "https://source.example.test/doc"}], "사회 운동",
        plan=build_query_plan("사회 운동"), deadline=time.monotonic() - 1)
    assert not result["sections"] and result["warnings"] == ["total_timeout"]
