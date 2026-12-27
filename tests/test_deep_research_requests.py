"""Research calls through the actual provider, ledger, HTTP client and public capture pipeline."""

import asyncio
import time
from contextlib import aclosing
from importlib import import_module

import httpx
import pytest

from local_crawler.config import Settings
from local_crawler.model_provider import ModelBudget, ModelLedger, ModelProblem, ModelProvider
from test_deep_research import (
    A, B, BENEFIT, NEVER, OTHER, QUESTION, RISK, Script, assert_citations, html, proposals,
    scripted_web as scripted_web,
)
from test_deep_research_questions import SCHEMA

PURPOSES = [f"research_{step}" for step in ("plan", "choose", "note", "judge", "review", "write")]


@pytest.mark.parametrize("stage", PURPOSES + ["extract"])
async def test_failures_are_local_and_settled(scripted, stage):
    w = scripted
    w.batches = [[A]]
    w.scripts[stage] = httpx.Response(400, text=NEVER)
    r = await w.run(schema=SCHEMA if stage == "extract" else None)
    assert stage in [n for n, _ in w.calls] and r["warnings"]
    if stage in ("research_note", "research_judge"):
        assert not r["claims"] and r["status"] == "insufficient"
    else:
        assert r["answer"] == BENEFIT + " [S1]"
        assert_citations(w, r)
    if stage == "research_review":
        assert r["stop_reason"] == "model_failed" and r["status"] == "partial"
    day, = ModelLedger(w.service.settings.model_usage_path).days(1)
    assert day["unfinished"] == 0 and day["usd"] == pytest.approx(r["usage"]["usd"])
    assert r["usage"]["model_requests"] == day["calls"]
    assert r["usage"]["input_tokens"] == day["input_tokens"]


@pytest.mark.parametrize("stage", [*PURPOSES, "extract", "search", "read"])
async def test_cancel_each_step_no_task_or_reservation(scripted, stage):
    w = scripted
    w.batches = [[A]]
    entered, stopped = asyncio.Event(), asyncio.Event()

    async def block(*args, **kwargs):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    if stage == "search":
        w.service.discovery.search = block
    elif stage == "read":
        w.pages[A] = block
    else:
        w.scripts[stage] = block
    before = asyncio.all_tasks()
    task = asyncio.create_task(w.run(schema=SCHEMA if stage == "extract" else None))
    try:
        await asyncio.wait_for(entered.wait(), 12)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 6)
    day, = ModelLedger(w.service.settings.model_usage_path).days(1)
    assert stopped.is_set() and day["unfinished"] == 0
    assert not asyncio.all_tasks() - before


async def test_deadline_during_write_keeps_checked_evidence(scripted):
    w = scripted
    cancelled = asyncio.Event()

    async def stall(_):
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    w.scripts["research_write"] = stall
    started = time.monotonic()
    r = await asyncio.wait_for(w.run(timeout_seconds=10, urls=[A]), 14)
    assert time.monotonic() - started < 13 and cancelled.is_set()
    assert r["stop_reason"] == "timeout" and r["answer"] == BENEFIT + " [S1]"
    assert_citations(w, r)


async def test_slow_page_cannot_hold_up_other_host(scripted, monkeypatch):
    w = scripted
    monkeypatch.setattr(import_module("local_crawler.deep_research"), "_PAGE_SECONDS", 3)
    cancelled = asyncio.Event()

    async def stall():
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    w.pages = {A: stall, OTHER: html(RISK)}
    r = await asyncio.wait_for(w.run(urls=[A, OTHER]), 10)
    assert cancelled.is_set() and r["status"] == "complete" and r["warnings"]
    assert RISK in r["answer"]


@pytest.mark.parametrize("moved", [False, True])
async def test_the_time_of_a_page_begins_when_its_site_is_free(scripted, monkeypatch, moved):
    w = scripted
    monkeypatch.setattr(import_module("local_crawler.deep_research"), "_PAGE_SECONDS", 4)
    at_work, first = [0], asyncio.Event()

    def slow(page):
        async def answer():
            at_work[0] += 1
            assert at_work[0] == 1      # one page of a site at a time
            first.set()
            await asyncio.sleep(2.5)
            at_work[0] -= 1
            return page
        return answer

    async def relay():
        await first.wait()              # the site it leads to is just being read
        return httpx.Response(302, headers={"Location": B})

    second = "https://relay.example/moved" if moved else B
    w.pages = {A: slow(html(BENEFIT)), B: slow(html(RISK)), "https://relay.example/moved": relay}
    r = await asyncio.wait_for(w.run(urls=[A, second], only_urls=True), 30)
    assert BENEFIT in r["answer"] and RISK in r["answer"] and not r["warnings"], r
    assert w.reads == ([A, second, second, B] if moved else [A, B]) and r["usage"]["pages"] == 2
    assert_citations(w, r)


@pytest.mark.parametrize("refusal", [False, True])
async def test_failed_rounds_do_not_hide_a_later_host(scripted, monkeypatch, refusal):
    w = scripted
    blocked = [f"https://site{n}.example/report" for n in range(8)]
    sibling = "https://site0.example/sibling"

    async def slow():
        await asyncio.Event().wait()

    monkeypatch.setattr(import_module("local_crawler.deep_research"), "_PAGE_SECONDS", 3)
    w.pages = {url: httpx.Response(403) if refusal else slow for url in blocked}
    w.pages.update({sibling: html(NEVER), OTHER: html(RISK)})
    result = await w.run(urls=[*blocked, *([sibling] if refusal else []), OTHER], only_urls=True)
    assert result["status"] == "complete" and RISK in result["answer"]
    assert OTHER in w.reads and sibling not in w.reads and result["usage"]["pages"] == 9
    assert_citations(w, result)


async def test_progress_uses_current_loop_and_cannot_change_result(scripted):
    loop = asyncio.get_running_loop()
    events = []

    def progress(state):
        events.append((loop is asyncio.get_running_loop(), state.copy()))
        state["reading"].append(NEVER)
        raise RuntimeError(NEVER)

    r = await scripted.run(urls=[A], progress=progress)
    assert events[0][1]["step"] == "plan" and events[-1][1]["step"] == "done"
    assert all(same for same, _ in events) and len(events) <= 2 + r["usage"]["seconds"] * 4
    assert events[-1][1]["claims"] == 1 and r["status"] == "complete"


async def test_queries_run_together_and_merge_by_reciprocal_rank(scripted):
    w = scripted
    w.scripts["research_plan"] = dict(questions=[QUESTION], queries=["one", "two", "three"])
    started = asyncio.Event()

    async def search(q, **opts):
        w.queries.append(q)
        if len(w.queries) == 3:
            started.set()
        await asyncio.wait_for(started.wait(), 3)
        return {"results": [dict(url=f"https://{q}.example/detail", title=q), dict(url=A + "?utm_source=" + q)]}

    w.service.discovery.search = search
    w.scripts["research_choose"] = {"rows": [-1, 300, True, 1]}
    result = await w.run()
    assert w.reads == [A] and result["usage"]["searches"] == len(w.queries) == 3
    assert_citations(w, result)


async def test_four_reads_and_model_calls_at_once(scripted):
    w = scripted
    active, peaks = [0, 0], [0, 0]
    ready = (asyncio.Event(), asyncio.Event())

    async def together(kind):
        active[kind] += 1
        peaks[kind] = max(peaks[kind], active[kind])
        if active[kind] == 4:
            ready[kind].set()
        await asyncio.wait_for(ready[kind].wait(), 5)
        active[kind] -= 1

    def page(i):
        async def fetch():
            await together(0)
            return html(f"Solar cost {i} dollars.")
        return fetch

    async def note(d):
        await together(1)
        return proposals("research_note", d)

    w.pages = {f"https://site{i}.example/article": page(i) for i in range(6)}
    w.scripts["research_note"] = note
    r = await w.run(urls=list(w.pages))
    assert peaks == [4, 4] and len(r["claims"]) == 4 and r["usage"]["pages"] == 4


async def test_budget_is_shared_across_concurrent_notes(scripted):
    w = scripted
    w.pages[OTHER] = html(RISK)
    r = await w.run(urls=[A, OTHER], max_usd=.002060)
    assert r["stop_reason"] == "budget" and r["warnings"]
    assert [n for n, d in w.calls].count("research_note") <= 1
    day, = ModelLedger(w.service.settings.model_usage_path).days(1)
    assert 0 < r["usage"]["usd"] == day["usd"] <= .002060 and day["unfinished"] == 0


async def test_zero_budget_and_daily_limit_are_distinct(tmp_path):
    async with aclosing(Script(tmp_path, llm_daily_usd=.0001).service) as service:
        r = await service.deep_research(QUESTION, urls=[A], use_model=True, max_usd=0)
        assert r["stop_reason"] == "budget" and not r["usage"]["model_requests"]
        with pytest.raises(ModelProblem) as e:
            await service.deep_research(QUESTION, urls=[A], use_model=True)
        assert e.value.error_code == "model_budget"
        assert not ModelLedger(service.settings.model_usage_path).days(1)


async def test_missing_key_is_an_initial_problem(tmp_path):
    async with aclosing(Script(tmp_path, llm_base_url="https://api.openai.com/v1", openai_api_key="").service) as s:
        with pytest.raises(ModelProblem, match="OPENAI_API_KEY"):
            await s.deep_research(QUESTION, urls=[A], use_model=True)


@pytest.mark.parametrize("maximum", [0., .00001, -1, True, "1", float("inf"), float("nan")])
async def test_provider_checks_worst_case_including_cache_before_sending(tmp_path, maximum):
    settings = Settings(db_path=tmp_path / "a.db", llm="on", llm_base_url="https://models.example/v1",
                        llm_price=(0., 5e-324 if maximum == 0 else 1., 0.), llm_daily_usd=10.)
    sent = []
    async with aclosing(ModelProvider(settings, transport=httpx.MockTransport(sent.append))) as provider:
        with pytest.raises(ModelProblem) as problem:
            await provider.ask(purpose="test", instructions="", data="text", schema={}, max_output_tokens=1,
                               seconds=5, budget=ModelBudget(maximum))
        assert problem.value.error_code == "budget_exhausted" and not sent and not settings.model_usage_path.exists()


@pytest.mark.parametrize("status", [429, 503, "cut"])
async def test_provider_retry_for_transient_response(scripted, status):
    w = scripted

    def once(d):
        del w.scripts["research_plan"]
        if status == "cut":
            raise httpx.ReadError(NEVER)
        return httpx.Response(status, headers={"Retry-After": "0"})

    w.scripts["research_plan"] = once
    r = await w.run(urls=[A])
    assert [n for n, d in w.calls].count("research_plan") == 2 and r["status"] == "complete"
    day, = ModelLedger(w.service.settings.model_usage_path).days(1)
    assert day["usd"] == pytest.approx(r["usage"]["usd"]) and not day["unfinished"]


async def test_replacement_during_write_withdraws_claim_and_schema(scripted):
    w = scripted

    def changed(d):
        saved = w.service.archive.get_stored(A, 3600)
        w.service.archive.save_capture(saved | {"markdown": NEVER}, fetched_at=time.time() + 1)
        return proposals("research_write", d)

    w.scripts["research_write"] = changed
    r = await w.run(urls=[A], only_urls=True)
    assert not r["answer"] and not r["claims"] and not r["sources"]
    assert r["status"] == "insufficient" and r["warnings"]


async def test_cancel_during_ledger_reservation_settles_before_return(scripted, monkeypatch):
    import threading

    w = scripted
    ledger = w.service.extraction_model._ledger
    reserve = ledger.reserve
    committed, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()

    def delayed(**kwargs):
        row = reserve(**kwargs)
        loop.call_soon_threadsafe(committed.set)
        release.wait(8)
        return row

    monkeypatch.setattr(ledger, "reserve", delayed)
    task = asyncio.create_task(w.run(urls=[A]))
    try:
        await asyncio.wait_for(committed.wait(), 6)
    finally:
        task.cancel()
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 6)
    day, = ledger.days(1)
    assert day["unfinished"] == day["usd"] == 0 and not w.models and not w.reads


async def test_failure_of_one_judge_does_not_drop_the_other_page(scripted):
    w = scripted
    w.pages[OTHER] = html(RISK)

    def judge(d):
        if BENEFIT in d["page"]:
            return httpx.Response(400, text=NEVER)
        return proposals("research_judge", d)

    w.scripts["research_judge"] = judge
    r = await w.run(urls=[A, OTHER], only_urls=True)
    assert RISK in r["answer"] and BENEFIT not in r["answer"] and r["warnings"]
    assert_citations(w, r)


async def test_failed_late_daily_call_preserves_checked_statements(tmp_path):
    w = Script(tmp_path, llm_daily_usd=.00206)
    w.pages[A] = html(BENEFIT)
    try:
        def exhaust(data):
            ledger = w.service.extraction_model._ledger
            entry = ledger.reserve(purpose="parallel", model="other", host="other", usd=.001, daily_limit=1.)
            ledger.settle(entry, usd=.001, usage=None, outcome="ok")
            return proposals("research_review", data)

        w.scripts["research_review"] = exhaust
        r = await w.run(urls=[A])
        assert r["stop_reason"] == "budget" and r["answer"] == BENEFIT + " [S1]" and r["warnings"]
        assert_citations(w, r)
    finally:
        await w.service.aclose()
