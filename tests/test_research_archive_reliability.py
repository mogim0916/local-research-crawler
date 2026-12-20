"""Exercise concurrent cold clients and archive rechecks without opening sockets."""

import asyncio
import ssl
from threading import Event, get_ident
import time
from types import SimpleNamespace

import httpx
import pytest

from local_crawler import decision_rerank, service as service_module, universal_research as research
from local_crawler.config import Settings
from local_crawler.decision_rerank import DecisionReranker
from local_crawler.devdocs import DevDocs
from test_eval_intent_scale import _load_eval_module, _subset
from test_research_intent import SOCIAL, make as make, url


SPEC = [("one", "사회 운동", SOCIAL), ("two", "사회 운동", SOCIAL + " 여러 사례가 있습니다.")]


async def decide(reranker, trace, deadline=None):
    return await reranker._call_decisions(
        stage="stage1_candidates", data={}, questions=[{"name": "cand_0", "type": "score"}],
        trace=trace, deadline=deadline,
    )


@pytest.mark.parametrize("stop", ["complete", "cancel", "timeout", "cancel_one"])
async def test_cold_client_does_not_block_reopening_a_different_request(make, monkeypatch, stop):
    service = make(SPEC)
    reranker = DecisionReranker(Settings(decisions_api="on", openai_api_key="fixture"))
    main = get_ident()
    entered, release, finished = Event(), Event(), Event()
    loads, dispatched = [], []
    trace = reranker.new_trace()

    def slow_context(*, cafile):
        loads.append((get_ident(), cafile))
        entered.set()
        try:
            if get_ident() == main:
                pytest.fail("loading certificates blocked the event loop")
            assert release.wait(5)
            return ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        finally:
            finished.set()

    async def answer(self, request):
        dispatched.append(request.url.path)
        return httpx.Response(200, json={"answers": [{"name": "cand_0", "type": "score", "score": 2}]})

    monkeypatch.setenv("SSL_CERT_FILE", "unexpected-certificates.pem")
    monkeypatch.setattr(ssl, "create_default_context", slow_context)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", answer)
    deadline = time.monotonic() + .5 if stop == "timeout" else None
    task = asyncio.create_task(decide(reranker, trace, deadline))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        assert not dispatched
        if stop == "complete":
            other = asyncio.create_task(decide(reranker, reranker.new_trace()))
            result = await service.research_web("사회 운동", urls=[url("one")])
            page, = result["pages"]
            assert page["archive_saved"] and "archive_link_unavailable" not in result["warnings"]
            assert service.read_archive(**page["read_archive_hint"])["markdown"] == SOCIAL
            release.set()
            assert await task and await other
            assert len(dispatched) == 2 and trace.calls == 1
        elif stop in {"cancel", "cancel_one"}:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            if stop == "cancel_one":
                next_trace = reranker.new_trace()
                other = asyncio.create_task(decide(reranker, next_trace))
                await asyncio.sleep(0)
                release.set()
                assert await other and next_trace.calls == 1 and len(dispatched) == 1
                assert not trace.used and not trace.calls
        else:
            assert await asyncio.wait_for(task, 2) is None
            assert trace.fallback_reasons == ["deadline_exceeded"]
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        await reranker.aclose()
    assert await asyncio.to_thread(finished.wait, 2)
    assert len(loads) == 1 and loads[0][1] != "unexpected-certificates.pem"
    if stop in {"cancel", "timeout"}:
        assert not dispatched and not trace.used and not trace.calls


@pytest.mark.parametrize("late", [False, True])
async def test_unusable_decisions_keep_known_usage_without_claiming_a_success(monkeypatch, late):
    now = time.monotonic()
    monkeypatch.setattr(decision_rerank, "time", SimpleNamespace(monotonic=lambda: now))
    dispatched = []

    def answer(request):
        nonlocal now
        dispatched.append(request.url.path)
        if late:
            now += 7
        return httpx.Response(200, json={
            "answers": [{"name": "cand_0", "score": 3}] if late else "invalid",
            "usage": {"input_tokens": 1000, "input_tokens_details": {"cached_tokens": 100}},
        })

    reranker = DecisionReranker(Settings(decisions_api="on", openai_api_key="fixture"), transport=answer)
    trace = reranker.new_trace()
    try:
        assert await decide(reranker, trace) is None
        assert not trace.used and not trace.calls and not trace.stages
        assert trace.fallback_reasons == ["timeout" if late else "invalid_response"]
        assert trace.input_tokens == 1000 and trace.cached_tokens == 100
        assert trace.estimated_cost_usd == pytest.approx(.000091)
        assert len(dispatched) == 1
    finally:
        await reranker.aclose()


async def test_invalid_billed_responses_trip_the_cost_limit_without_earning_credit(tmp_path):
    harness = _load_eval_module()
    spec = _subset(harness, tmp_path / "spec.json", 1, 2)

    def unusable(request):
        return httpx.Response(200, json={"answers": "invalid", "usage": {"input_tokens": 1000}})

    report = await harness.run_evaluation(
        spec_path=spec, decisions_api=True, concurrency=1, decision_transport=unusable,
        max_cost_usd=.0001,
    )
    api, execution = report["decision_api"], report["execution"]
    assert api["failed_dispatches"] == api["transport_attempts"] == 3
    assert api["total_input_tokens"] == 3000 and api["estimated_cost_usd"] == .0003
    assert api["cost_circuit_breaker_tripped"] and not api["total_calls"]
    assert execution["attempted"] == 1 and not execution["complete"]
    assert execution["not_started"] == [["SCALE2-002", "default"]]
    assert report["without_issues"]["relevant_total"] == 0


async def test_delayed_document_decision_reserves_selection_and_archive_time(make, monkeypatch):
    service = make(SPEC)
    started = now = time.monotonic()
    clock = SimpleNamespace(monotonic=lambda: now, time=time.time)
    for module in (service_module, research, decision_rerank):
        monkeypatch.setattr(module, "time", clock)
    fetch, select = service.fetcher.fetch, DevDocs.select_sections
    verify = service.archive.research_link_issues
    remaining = {}

    async def late_fetch(*args, **kwargs):
        nonlocal now
        now = started + 58
        return await fetch(*args, **kwargs)

    def stall(request):
        nonlocal now
        assert "decision" not in remaining
        remaining["decision"] = request.extensions["timeout"]["read"]
        now += remaining["decision"]
        raise httpx.ReadTimeout("simulated")

    def late_selection(*args, **kwargs):
        nonlocal now
        remaining["selection"] = kwargs["deadline"] - now
        output = select(*args, **kwargs)
        now = kwargs["deadline"]
        return output

    def check(targets, deadline):
        remaining["archive"] = deadline - now
        return verify(targets, deadline)

    monkeypatch.setattr(service.fetcher, "fetch", late_fetch)
    monkeypatch.setattr(DevDocs, "select_sections", late_selection)
    monkeypatch.setattr(service.archive, "research_link_issues", check)
    service.decision_reranker = DecisionReranker(
        Settings(decisions_api="on", openai_api_key="fixture"), transport=stall)
    result = await service.research_web("사회 운동", urls=[url("one")])
    assert remaining == pytest.approx({"decision": .5, "selection": 1, "archive": .5})
    assert result["decision_api"]["fallback_reasons"] == ["timeout", "deadline_exceeded"]
    assert result["sections"] and not result["failed_urls"]
    assert service.read_archive(**result["pages"][0]["read_archive_hint"])["markdown"] == SOCIAL


@pytest.mark.parametrize("fault", ["timeout", "corrupt", "replaced", "missing"])
async def test_one_bad_archive_row_does_not_invalidate_an_independent_hint(make, monkeypatch, fault):
    service = make(SPEC)
    one, two = url("one"), url("two")
    bounded = research._bounded
    stale = service.archive.stale_html_contract

    def change(result):
        result = bounded(result)
        if fault == "timeout":
            def inspect(page):
                if page["url"] == one:
                    raise TimeoutError("private path")
                return stale(page)
            monkeypatch.setattr(service.archive, "stale_html_contract", inspect)
        elif fault == "corrupt":
            with service.archive._connect() as conn:
                conn.execute("UPDATE archive_pages SET payload='invalid' WHERE url=?", (one,))
        elif fault == "missing":
            with service.archive._connect() as conn:
                conn.execute("DELETE FROM archive_pages WHERE url=?", (one,))
        else:
            stored = service.archive.get_stored(one, 10**12)
            service.archive.save(dict(stored, markdown="Different text"))
        return result

    monkeypatch.setattr(research, "_bounded", change)
    result = await service.research_web("사회 운동", urls=[one, two], ttl_hours=0)
    first, second = result["pages"]
    assert result["status"] == "partial" and "private path" not in str(result)
    assert "archive_link_unavailable" in result["warnings"]
    assert first["archive_issue"] == "archive_link_unavailable"
    assert first["archive_link_reason"] == fault
    assert first["archive_write_acknowledged"] is True
    assert "archive_issue" not in second and "archive_write_acknowledged" not in second
    for row in result["pages"] + result["sections"]:
        if row["url"] == one:
            assert row["archive_saved"] is False and "read_archive_hint" not in row and not row.get("continue")
        else:
            assert row["archive_saved"] and row["url"] == two
            reopened = service.read_archive(**row["read_archive_hint"])
            assert reopened["content_sha256"] == row["content_sha256"]
    assert "read_archive" in result["intent_diagnostics"]["caller_handoff"]["suggested_next_tools"]


async def test_no_new_archive_check_can_start_after_total_deadline(make, monkeypatch):
    service = make(SPEC)
    bounded = research._bounded
    now = time.monotonic()
    clock = SimpleNamespace(monotonic=lambda: now, time=time.time)
    monkeypatch.setattr(service_module, "time", clock)
    monkeypatch.setattr(research, "time", clock)

    def expire(result):
        nonlocal now
        output = bounded(result)
        assert output["pages"][0]["archive_saved"]
        now += research.TOTAL_SECONDS
        monkeypatch.setattr(service.archive, "stale_html_contract", lambda page: pytest.fail("late check"))
        return output

    monkeypatch.setattr(research, "_bounded", expire)
    result = await service.research_web("사회 운동", urls=[url("one")])
    page, = result["pages"]
    assert page["archive_link_reason"] == "timeout"
    assert page["archive_write_acknowledged"] and not page["archive_saved"]
    assert result["status"] == "partial" and result["sections"]
    assert "read_archive" not in str(result["intent_diagnostics"]["caller_handoff"])
    assert "read_archive_hint" not in str(result)
    assert service.archive.get_stored(url("one"), 10**12)["markdown"] == SOCIAL


@pytest.mark.parametrize("cancel", [False, True])
async def test_late_recheck_never_claims_a_new_write_for_a_cached_page(make, monkeypatch, cancel):
    service = make(SPEC)
    original = await service.research_web("사회 운동", urls=[url("one")])
    page, = original["pages"]
    assert page["archive_saved"] and not page["cached"]
    entered, release, finished = Event(), Event(), Event()
    now = time.monotonic()
    clock = SimpleNamespace(monotonic=lambda: now, time=time.time)
    monkeypatch.setattr(service_module, "time", clock)
    monkeypatch.setattr(research, "time", clock)

    def slow_check(targets, deadline):
        assert targets == {url("one"): page["content_sha256"]}
        assert 0 < deadline - now <= 3
        entered.set()
        try:
            assert release.wait(5)
            return {}
        finally:
            finished.set()

    monkeypatch.setattr(service.archive, "research_link_issues", slow_check)
    task = asyncio.create_task(service.research_web("사회 운동", urls=[url("one")]))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        if cancel:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 2)
        else:
            now += 4
            release.set()
            result = await task
            cached, = result["pages"]
            assert result["status"] == "partial" and result["sections"]
            assert cached["cached"] and not cached["archive_saved"]
            assert cached["archive_link_reason"] == "timeout"
            assert "archive_write_acknowledged" not in cached
            assert "read_archive_hint" not in str(result)
    finally:
        release.set()
        assert await asyncio.to_thread(finished.wait, 2)
    assert service.read_archive(**page["read_archive_hint"])["markdown"] == SOCIAL
