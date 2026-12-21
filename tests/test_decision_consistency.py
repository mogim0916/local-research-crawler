"""A failed or repeated verdict must not lend evidence to another question."""
import asyncio
from hashlib import sha256
import json
import ssl
from threading import Event
import time
from types import SimpleNamespace

import httpx
from pydantic_core import to_json
import pytest

from local_crawler import decision_rerank as dr
from local_crawler import service as service_module
from local_crawler import universal_research as research
from local_crawler.config import Settings
from local_crawler.query_intent import build_query_plan
from test_decision_rerank import _make_service


URL = "https://museum.example.test/notice"
CLAIM = "2024년 성인 방문객 수가 65명이라는 근거"
MATCH = "# 다온연구소 통계\n\n2024년 성인 방문객 수가 65명입니다."
OTHER = MATCH.replace("65명", "56명")
UNRELATED = ("# 별자리 행사\n\n토요일에는 오전 아홉 시에 천문대가 문을 엽니다. "
             "기상 악화가 예보되면 실내 프로그램으로 전환합니다.")


def _answer(q):
    answer = dict(type=q["type"], name=q["name"], confidence=.95)
    if q["type"] == "score":
        answer["score"] = 3
    elif q["type"] == "predicate":
        answer["probability"] = .9
    else:
        answer["choice"] = q["choices"][0]["value"]
    return answer


class Model:
    """Only exercised by HTTPX MockTransport. No model keys or real requests."""

    def __init__(self, fault="", *, reverse=False):
        self.fault, self.reverse, self.requests = fault, reverse, []

    def __call__(self, request):
        payload = json.loads(request.content)
        questions = payload["questions"]
        self.requests.append([q["name"] for q in questions])
        answers = []
        usage = {"input_tokens": 1000, "input_tokens_details": {"cached_tokens": 100}}
        for q in questions:
            name, fault = q["name"], self.fault
            answer = _answer(q)
            if name == "req_dir" and fault == "neutral":
                answer["choice"] = "neutral_check_or_info"
            if name == "doc_stance_0":
                if fault == "omitted_stance":
                    continue
                if fault == "refused_stance":
                    answer = {"name": name, "type": "refusal"}
                if fault == "timeout_doc":
                    raise httpx.ReadTimeout("fixture")
                if fault == "network":
                    raise httpx.ConnectError("fixture")
                if fault == "invalid_json":
                    return httpx.Response(200, content=b"{")
                if fault == "missing_usage":
                    usage = {}
                if fault == "impossible_cache":
                    usage["input_tokens_details"] = {"cached_tokens": 1001}
            if name == "doc_score_0":
                if fault == "out_of_range":
                    answer["score"] = 999
                if fault == "too_uncertain":
                    answer["confidence"] = 1e-8
            if name in {"cand_0", "doc_choice_0", "sec_0"}:
                if fault == "duplicate":
                    answers.append(dict(answer))
                if fault == "refusal_duplicate":
                    answers.append({"name": name, "type": "refusal"})
                if fault == "invalid_confidence":
                    answer["confidence"] = 3
                if fault == "missing_type":
                    answer.pop("type")
                if fault == "omit":
                    continue
            if name == "sec_0":
                if fault == "zero":
                    answer["probability"] = 0
                if fault == "zero_duplicate":
                    answers.append(dict(answer, probability=0))
                if fault == "missing_section":
                    continue
                if fault == "bad_section":
                    answer.pop("type")
                if fault == "refusal":
                    answer = {"name": name, "type": "refusal"}
                if fault == "timeout_sec":
                    raise httpx.ReadTimeout("fixture")
                if fault == "refused_section_duplicate":
                    answers.append({"name": name, "type": "refusal"})
            answers.append(answer)
        if self.reverse:
            answers.reverse()
        return httpx.Response(200, json={"answers": answers, "usage": usage})


async def _read(folder, query, body, model, *, maximum=500, replacement=None):
    service = _make_service(
        folder, {URL: {"title": "안내", "markdown": body}},
        decisions_api="on" if model else "off", decision_transport=model,
    )
    if replacement:
        save = service._save_capture

        def merge(page, *, fetched_at):
            meta = dict(page["devdocs"], content_sha256=sha256(replacement.encode()).hexdigest())
            return save(dict(page, markdown=replacement, devdocs=meta), fetched_at=fetched_at)

        service._save_capture = merge
    source = replacement or body
    try:
        result = await service.research_web(query, urls=[URL], max_chars_per_section=maximum)
        page, = result["pages"]
        assert page["archive_saved"]
        assert page["content_sha256"] == sha256(source.encode()).hexdigest()
        assert service.read_archive(**page["read_archive_hint"])["markdown"] == source
        for row in result["sections"] + result["unverified_excerpts"]:
            assert row["text"] == source[slice(*row["char_range"])]
            reopened = service.read_archive(**row["read_archive_hint"])
            assert reopened["markdown"].startswith(row["text"])
            assert reopened["content_sha256"] == row["content_sha256"] == page["content_sha256"]
        handoff = result["intent_diagnostics"]["caller_handoff"]
        assert handoff["verification_required"] and handoff["semantic_truth_verified"] is False
        assert page["intent_alignment"]["semantic_truth_verified"] is False
        return result, handoff["evidence_counts"]
    finally:
        await service.aclose()


@pytest.mark.parametrize("maximum", [500, 3500])
@pytest.mark.parametrize("fault", ["off", "", "timeout_doc", "network", "invalid_json",
                                   "omitted_stance", "refused_stance", "neutral"])
async def test_local_disagreement_survives_failed_or_wrong_document_verdict(tmp_path, maximum, fault):
    wrong = OTHER.replace("56명입니다.", "56명으로 집계됐습니다. 다음 행사는 휴관입니다.")
    for text, expected in ((wrong, 0), (wrong.replace("56명", "65명"), 1)):
        result, counts = await _read(tmp_path / str(expected), "다온연구소 " + CLAIM, text,
                                     None if fault == "off" else Model(fault), maximum=maximum)
        assert counts["source_passages"] == expected
        row, = result["sections"]
        assert (row["intent_alignment"]["level"] == "weak") is (expected == 0)
        assert counts["weak_sections"] == 1 - expected
        assert ("decision_api" in result) is (fault != "off")


@pytest.mark.parametrize("maximum", [500, 3500])
@pytest.mark.parametrize("fault", ["off", "", "timeout_doc"])
async def test_recheck_replaced_revision_without_reusing_a_positive_decision(tmp_path, maximum, fault):
    for changed, expected in ((OTHER, 0), (MATCH + " 다음 행사는 휴관입니다.", 1)):
        model = None if fault == "off" else Model(fault)
        result, counts = await _read(tmp_path / str(expected), CLAIM, MATCH, model,
                                     maximum=maximum, replacement=changed)
        page = result["pages"][0]["intent_alignment"]
        assert counts["source_passages"] == expected and counts["weak_sections"] == 1 - expected
        assert "decision_alignment" not in page
        if fault == "":
            assert page["decision_unassessed"]
            assert page["previous_decision_alignment"]["content_sha256"] == sha256(MATCH.encode()).hexdigest()
            assert len(model.requests) == 2


@pytest.mark.parametrize("source,relation", [
    ("2025년 4월 3일 성인 관람객 수는 84명으로 집계됐다.", "different"),
    ("2025년 4월 3일 성인 관람객 수는 84명입니다. 다음 날 휴관합니다.", "different"),
    ("2025년 4월 4일 성인 관람객 수는 84명입니다.", "scope"),
    ("2024년 4월 3일 성인 관람객 수는 84명입니다.", "scope"),
    ("2025년 4월 3일 어린이 관람객 수는 84명입니다.", "scope"),
    ("2025년 4월 3일 어린이 관람객 수는 84명입니다. 성인 안내는 별도입니다.", "scope"),
    ("2025년 4월 3일 성인 관람객 수는 승인 시 48명입니다.", "scope"),
    ("2025년 4월 3일 성인 관람객 수는 약 48명입니다.", "scope"),
    ("2025년 4월 3일 성인 관람객 수는 4 8명입니다.", "scope"),
    ("2025년 4월 3일 성인 관람객 수는 총 48명으로 집계됐습니다.", "match"),
    ("2025년 4월 3일 성인 관람객 수: 84명", "different"),
    ("2025년 4월 3일 성인 관람객 수는 48명입니다. 정정: 실제 수치는 84명입니다.", "scope"),
    ("2025년 4월 3일 성인 관람객 수는 48명입니다. 2025년 4월 3일 성인 관람객 수는 84명입니다.", "scope"),
    ("2025년 4월 4일 성인 관람객 수는 84명입니다. 2025년 4월 3일 성인 관람객 수는 48명입니다.", "match"),
])
def test_bind_exact_date_source_and_subject_to_the_same_number(source, relation):
    query = "하늘미술관의 2025년 4월 3일 성인 관람객 수가 48명이라는 근거"
    page = {"markdown": source, "title": "하늘미술관 통계"}
    assert research._quantity_preview_limit(query, page, check_match=False) == relation
    page["title"] = "바다미술관 통계"
    assert research._quantity_preview_limit(query, page, check_match=False) == "scope"


@pytest.mark.parametrize("reverse", [True, False])
async def test_matching_subject_uses_its_own_heading_and_period(tmp_path, reverse):
    for text, expected in ((MATCH, 1), (OTHER, 0)):
        rival = (OTHER if expected else MATCH).replace("다온연구소", "한빛연구소")
        body = "\n\n".join((text, rival) if reverse else (rival, text))
        result, counts = await _read(tmp_path / str(expected), "다온연구소 " + CLAIM, body, Model())
        assert counts["source_passages"] == expected
        selected, = result["sections"]
        assert text in selected["text"] and "한빛연구소" not in selected["text"]


@pytest.mark.parametrize("query,text", [
    ("전시회 소책자 수량이 95장이라는 근거", "전시회 소책자 수량은 95매로 기록됐습니다."),
    ("수강료가 2만 원이라는 근거", "수강료는 20,000원입니다."),
    ("활동 시간이 150분이라는 근거", "활동 시간은 두 시간 반입니다."),
    ("산책로 길이가 2.5km라는 근거", "산책로 길이는 2,500m입니다."),
    ("평균 증가율이 -4.2%라는 근거", "평균 증가율은 −4.20%입니다."),
])
def test_equivalent_units_in_one_of_several_statements(query, text):
    page = {"markdown": "일정은 추후 공지합니다. " + text}
    assert research._quantity_preview_limit(query, page, check_match=False) == "match"


@pytest.mark.parametrize("tail", ["주장을 반박할 자료를 인용해 줘.", "게 사실인지 확인해 줘."])
@pytest.mark.parametrize("fault", ["off", "neutral", "timeout_doc"])
async def test_a_refutation_or_check_can_still_retrieve_the_other_value(tmp_path, tail, fault):
    model = None if fault == "off" else Model(fault)
    result, _ = await _read(tmp_path, CLAIM.removesuffix("근거") + tail, OTHER, model)
    alignment = result["pages"][0]["intent_alignment"]
    assert alignment["eligible"] and not alignment.get("passage_condition_unbound")
    assert any("56명" in row["text"] for row in result["sections"])


@pytest.mark.parametrize("fault", ["duplicate", "refusal_duplicate", "invalid_confidence", "missing_type", "omit"])
@pytest.mark.parametrize("reverse", [False, True])
async def test_questions_are_independent_across_all_three_stages(fault, reverse):
    model = Model(fault, reverse=reverse)
    session = dr.DecisionReranker(Settings(decisions_api="on", openai_api_key="test"), transport=model)
    trace = session.new_trace()
    plan = build_query_plan(CLAIM)
    urls = [URL, URL + "/2"]
    pages = [dict(url=url, title="통계", markdown=MATCH) for url in urls]
    sections = [dict(url=url, text=MATCH, char_range=[0, len(MATCH)]) for url in urls]
    try:
        assert list(await session.score_candidates(pages, plan, trace=trace)) == urls[1:]
        assert list(await session.evaluate_documents(pages, {}, plan, trace=trace)) == urls[1:]
        assert await session.rerank_sections(sections, plan, trace=trace) == {(urls[1], 0, len(MATCH)): .9}
    finally:
        await session.aclose()
    report = trace.as_dict()
    reason = "duplicate" if "duplicate" in fault else "missing" if fault == "omit" else "invalid"
    assert trace.calls == len(model.requests) == 3
    assert report["answer_issues"] == {stage: {reason: 1} for stage in trace.stages}
    assert report["fallback_reasons"] == (["duplicate_answer"] if reason == "duplicate" else [])
    assert trace.refusals == (3 if fault == "refusal_duplicate" else 0)
    assert (trace.input_tokens, trace.cached_tokens) == (3000, 300)


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("fault", ["zero", "zero_duplicate", "refusal", "refused_section_duplicate",
                                   "missing_section", "bad_section", "timeout_sec", "out_of_range",
                                   "too_uncertain", "neutral", ""])
async def test_model_only_passage_needs_its_own_valid_verdict(tmp_path, fault, reverse):
    model = Model(fault, reverse=reverse)
    result, counts = await _read(tmp_path, "이 공연이 무료라는 근거를 인용해 줘.", UNRELATED, model)
    assert counts["source_passages"] == int(not fault)
    if fault in {"zero", "zero_duplicate"}:
        assert not result["sections"] and not result["unverified_excerpts"]
        assert result["pages"][0]["section_omission_reason"] == "decision_section_filter"
    if fault in {"refusal", "refused_section_duplicate", "missing_section", "bad_section", "timeout_sec"}:
        row, = result["sections"]
        assert not row["matched_terms"] and row["intent_alignment"]["level"] == "weak"
        assert row["intent_alignment"]["decision_section_unassessed"]
        assert "decision_probability" not in row["intent_alignment"]
    if fault in {"refusal", "refused_section_duplicate"}:
        assert result["decision_api"]["refusals"] == 1
    if fault == "too_uncertain":
        assert result["pages"][0]["intent_alignment"]["decision_alignment"]["score_confidence"] == 1e-8


@pytest.mark.parametrize("fault", ["", "missing_usage", "impossible_cache"])
async def test_usage_counts_each_response_once_and_retains_a_bad_stage(tmp_path, fault):
    model = Model(fault)
    source = MATCH + "\n\n# 연도별 안내\n\n2024년 성인 방문객 수는 65명으로 집계됐습니다."
    result, counts = await _read(tmp_path, CLAIM, source, model)
    api = result["decision_api"]
    assert len(model.requests[1]) == counts["source_passages"] == 2
    assert api["calls"] == len(model.requests) == 2
    assert api["input_tokens"] == (1000 if fault == "missing_usage" else 2000)
    assert api["cached_tokens"] == (100 if fault else 200)
    assert api["estimated_cost_usd"] == pytest.approx(
        dr._estimate_cost_usd(api["input_tokens"], api["cached_tokens"]))
    if fault:
        assert api["estimated_cost_incomplete"] and list(api["usage_issues"]) == ["stage2_documents"]
    else:
        assert "usage_issues" not in api


@pytest.mark.parametrize("stop", ["cancel", "close"])
async def test_stop_after_a_billed_document_does_not_earn_another_decision(stop):
    started, release = asyncio.Event(), asyncio.Event()
    model = Model()

    async def delayed(request):
        if model.requests:
            started.set()
            await release.wait()
        return model(request)

    session = dr.DecisionReranker(Settings(decisions_api="on", openai_api_key="test"), transport=delayed)
    trace = session.new_trace()
    plan = build_query_plan(CLAIM)
    section = dict(url=URL, text=MATCH, char_range=[0, len(MATCH)])
    try:
        assert await session.evaluate_documents([dict(url=URL, markdown=MATCH)], {}, plan, trace=trace)
        task = asyncio.create_task(session.rerank_sections([section], plan, trace=trace))
        await asyncio.wait_for(started.wait(), 2)
        if stop == "cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert trace.usage_issues == {"stage3_sections": "usage_unavailable"}
            assert trace.input_tokens == 1000
        else:
            await session.aclose()
            release.set()
            assert await task == {}
            assert trace.input_tokens == 2000 and not trace.usage_issues
            assert trace.fallback_reasons == ["session_closed"]
        assert trace.calls == 1 and trace.stages == ["stage2_documents"]
    finally:
        release.set()
        await session.aclose()


@pytest.mark.parametrize("cancel", [False, True])
async def test_close_during_tls_cannot_publish_or_start_another_request(monkeypatch, cancel):
    entered, release = Event(), Event()
    loads, sent = [], []

    def load(**kwargs):
        loads.append(True)
        entered.set()
        assert release.wait(5)
        return ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)

    async def transport(self, request):
        sent.append(request.url.path)
        return httpx.Response(200, json={"answers": []})

    monkeypatch.setattr(httpx, "create_ssl_context", load)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", transport)
    session = dr.DecisionReranker(Settings(decisions_api="on", openai_api_key="test"))
    trace = session.new_trace()

    async def ask():
        return await session._call_decisions(
            stage="stage1_candidates", data={}, questions=[{"name": "cand_0", "type": "score"}],
            trace=trace, deadline=None,
        )

    first = asyncio.create_task(ask())
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        second = asyncio.create_task(ask())
        await asyncio.sleep(0)
        if cancel:
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
        await asyncio.wait_for(session.aclose(), 1)
        assert await ask() is None
        release.set()
        if not cancel:
            assert await first is None
        assert await second is None
        await session._tls_slot.drain()
        assert not sent and len(loads) == 1 and not trace.used
        assert trace.as_dict()["fallback_reasons"] == ["session_closed"]
        assert session._client is session._ssl_context is None
        with pytest.raises(RuntimeError):
            session._get_client()
    finally:
        release.set()
        await session.aclose()


async def test_final_elapsed_includes_the_archive_check(tmp_path, monkeypatch):
    now = time.monotonic()
    clock = SimpleNamespace(monotonic=lambda: now, time=time.time)
    service = _make_service(tmp_path, {URL: {"title": "안내", "markdown": MATCH}}, decisions_api="off")

    def late(targets, deadline):
        nonlocal now
        now = deadline + 1
        return {}

    monkeypatch.setattr(service.archive, "research_link_issues", late)
    monkeypatch.setattr(service_module, "time", clock)
    monkeypatch.setattr(research, "time", clock)
    try:
        result = await service.research_web(CLAIM, urls=[URL])
        assert result["limits"]["elapsed_seconds"] == 4
        assert result["pages"][0]["archive_link_reason"] == "timeout"
        assert "read_archive_hint" not in result["sections"][0]
        assert max(research._size(result), len(to_json(result))) <= research.RESPONSE_BYTES
    finally:
        await service.aclose()


async def test_larger_elapsed_value_still_fits_the_final_serialization(tmp_path, monkeypatch):
    now = time.monotonic()
    clock = SimpleNamespace(monotonic=lambda: now)
    service = _make_service(tmp_path, {URL: {"title": "안내", "markdown": MATCH}}, decisions_api="off")
    revalidate = service._revalidate_research_archive

    async def limit_before_time_update(result, *, deadline):
        nonlocal now
        result = await revalidate(result, deadline=deadline)
        monkeypatch.setattr(research, "RESPONSE_BYTES", research._size(result))
        now += 4.125
        return result

    monkeypatch.setattr(service, "_revalidate_research_archive", limit_before_time_update)
    monkeypatch.setattr(research, "time", clock)
    try:
        result = await service.research_web(CLAIM, urls=[URL])
        assert result["limits"]["elapsed_seconds"] == 4.125
        assert max(research._size(result), len(to_json(result))) <= research.RESPONSE_BYTES
        row, = result["sections"]
        assert service.read_archive(**row["read_archive_hint"])["markdown"] == row["text"]
    finally:
        await service.aclose()
