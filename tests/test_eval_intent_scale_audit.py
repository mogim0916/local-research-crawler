"""Offline fault injection against the actual fixture service and HTTPX mock transport."""
import asyncio
from hashlib import sha256
import json
import socket

import httpx
import pytest

from local_crawler import decision_rerank as dr
from local_crawler.devdocs import DevDocs
from local_crawler.heritage_api import MetCollection
from local_crawler.primary_archive import InternetArchive
from local_crawler.primary_sources import LibraryOfCongress
from local_crawler.service import CrawlerService
from scripts import eval_intent_scale as scale


def _fixture(tmp_path, *, cases=1, documents=1, html=False, long_url=False):
    url = "https://blue.example.test/" + ("x" * 530 if long_url else "")
    candidates = [
        {"url": url + str(i), "title": "다온연구소 통계", "label": "relevant",
         "markdown": "# 다온연구소 통계\n\n2024년 성인 방문객 수는 65명입니다.",
         **({"structured_metadata": {"@type": "Article"}} if html else {})}
        for i in range(documents)
    ]
    path = tmp_path / "sample.json"
    scale.write_json_atomic(path, {"queries": [
        {"id": str(i), "genre": "synthetic", "stratum": "unit", "default_args": {},
         "query": "다온연구소 통계에서 2024년 성인 방문객 수가 65명이라는 근거를 인용해 줘.",
         "candidates": candidates} for i in range(cases)
    ]})
    return path


def _mock(fault=""):
    def reply(request):
        questions = json.loads(request.content)["questions"]
        section = questions[0]["name"].startswith("sec_")
        if section and fault == "cancel":
            raise asyncio.CancelledError
        if section and fault == "timeout":
            raise httpx.ReadTimeout("mock")
        if section and fault == "billed_failure":
            return httpx.Response(200, json={"usage": {"input_tokens": 1000}, "answers": "bad"})
        usage = {"input_tokens": 1000}
        if section and fault == "bad_cache":
            usage["input_tokens_details"] = {"cached_tokens": 9999}
        answers = []
        for q in questions:
            answer = {"name": q["name"], "type": q["type"], "confidence": .99}
            if q["type"] == "choice":
                answer["choice"] = q["choices"][0]["value"]
            elif q["type"] == "score":
                answer["score"] = 3
            else:
                answer["probability"] = .95
            if section and fault == "duplicate_refusal":
                answers.append({"type": "refusal", "name": q["name"]})
            if section and fault == "missing_type":
                answer.pop("type")
            if section and fault == "zero":
                answer["probability"] = 0
            if fault == "invalid_confidence" and q["name"] == "doc_stance_0":
                answer["confidence"] = 999
            answers.append(answer)
        return httpx.Response(200, json={"answers": answers, "usage": usage})

    return reply


async def test_aggregate_budget_uses_unrounded_request_cost(tmp_path):
    def tiny(request):
        obj = _mock()(request).json()
        obj["usage"]["input_tokens"] = 14
        return httpx.Response(200, json=obj)

    report = await scale.run_evaluation(spec_path=_fixture(tmp_path, cases=3), decisions_api=True,
                                        concurrency=1, decision_transport=tiny, max_cost_usd=.0000029)
    # Two calls cost 0.0000028, displayed as 0.000003. One more case can start.
    assert report["execution"]["attempted"] == 2
    assert report["decision_api"]["known_estimated_cost_usd"] == .0000056
    assert report["decision_api"]["estimated_cost_usd"] == .000006
    assert report["decision_api"]["cost_circuit_breaker_tripped"]


async def _run(path, fault=""):
    return await scale.run_evaluation(spec_path=path, decisions_api=True, concurrency=1,
                                      decision_transport=_mock(fault))


@pytest.mark.parametrize("fault", ["timeout", "bad_cache", "billed_failure"])
async def test_failed_response_cost_and_admission(tmp_path, fault):
    report = await _run(_fixture(tmp_path, cases=2), fault)
    state, api = report["execution"], report["decision_api"]
    assert not state["complete"]
    if fault == "billed_failure":
        assert state["attempted"] == 2 and not state["not_started"]
        assert api["failed_dispatches"] == 2 and api["total_calls"] == 2
        assert api["known_estimated_cost_usd"] == .0004 and not api["estimated_cost_incomplete"]
    else:
        assert state["attempted"] == 1 and state["not_started"] == [["1", "default"]]
        assert api["estimated_cost_incomplete"] and "unknown_cost" in state["errors"]
        assert api["total_cached_tokens"] == 0
        assert api["known_estimated_cost_usd"] == (.0001 if fault == "timeout" else .0002)
        reason = "usage_unavailable" if fault == "timeout" else "invalid_cached_tokens"
        assert api["usage_issue_counts"] == {reason: 1}


def test_cancel_after_charged_stage_writes_partial_cli_report(tmp_path, monkeypatch):
    original = scale.run_evaluation

    async def run(**options):
        return await original(**options, decision_transport=_mock("cancel"))

    monkeypatch.setattr(scale, "run_evaluation", run)
    path = _fixture(tmp_path, cases=3)
    out = tmp_path / "partial.json"
    code = scale.main(["--spec", str(path), "--out", str(out), "--decisions-api",
                       "--quiet", "--concurrency", "1"])
    report = scale.read_json(out)
    assert code == 130 and not report["execution"]["complete"]
    assert report["execution"]["outcomes"] == {"interrupted": 1, "not_started": 2}
    api = report["decision_api"]
    assert api["transport_attempts"] == 2 and api["total_calls"] == 1
    assert api["known_estimated_cost_usd"] == .0001 and api["estimated_cost_incomplete"]
    assert api["usage_issue_counts"] == {"usage_unavailable": 1}


async def test_observed_usage_survives_omitted_product_accounting(tmp_path, monkeypatch):
    monkeypatch.setattr(dr.DecisionTrace, "record_usage", lambda *a, **kw: None)
    report = await _run(_fixture(tmp_path))
    api = report["decision_api"]
    assert not report["execution"]["complete"]
    assert api["problems"]["usage_mismatch"] == 1
    assert api["total_input_tokens"] == 2000 and api["known_estimated_cost_usd"] == .0002
    assert report["cases"][0]["decision_api"]["input_tokens"] == 0


async def test_wire_body_precedes_client_answer_mutation(tmp_path, monkeypatch):
    original = dr.DecisionReranker._call_decisions

    async def alter(self, **kwargs):
        answers = await original(self, **kwargs)
        for row in answers:
            if row["name"] == "doc_score_0":
                row["score"] = 1
        return answers

    monkeypatch.setattr(dr.DecisionReranker, "_call_decisions", alter)
    report = await _run(_fixture(tmp_path))
    assert not report["execution"]["complete"]
    assert {"altered_wire_answers", "changed_document_decision"} <= report["decision_api"]["problems"].keys()


async def test_explicit_zero_is_allowed_only_when_passage_is_excluded(tmp_path, monkeypatch):
    path = _fixture(tmp_path)
    good = await _run(path, "zero")
    assert good["execution"]["complete"] and not good["cases"][0]["section_urls"]
    original = dr.DecisionReranker.rerank_sections

    async def override(self, *args, **kwargs):
        result = await original(self, *args, **kwargs)
        return dict.fromkeys(result, 1.)

    monkeypatch.setattr(dr.DecisionReranker, "rerank_sections", override)
    bad = await _run(path, "zero")
    assert not bad["execution"]["complete"]
    assert bad["decision_api"]["problems"]["section_veto_ignored"] == 1


@pytest.mark.parametrize("fault", ["missing_type", "invalid_confidence", "duplicate_refusal"])
async def test_wire_validity_before_projection(tmp_path, fault):
    report = await _run(_fixture(tmp_path), fault)
    api = report["decision_api"]
    assert not report["execution"]["complete"]
    assert "inconsistent_trace" not in api["problems"]
    if fault == "duplicate_refusal":
        assert api["refusals"] == 1 and api["answer_issue_counts"] == {"duplicate": 1}
        assert api["fallback_reason_counts"] == {"duplicate_answer": 1}
    else:
        assert api["answer_issue_counts"] == {"invalid": 1}
        assert api["questions"]["invalid"] == 1


async def test_long_urls_use_full_input_index_even_if_previews_collide(tmp_path):
    report = await _run(_fixture(tmp_path, documents=2, long_url=True))
    assert report["execution"]["complete"], report["execution"]["failures"]
    case = report["cases"][0]
    plan = case["decision_observations"]["planned_questions"]["stage2_documents"]
    first, second = (plan[f"doc_choice_{i}"] for i in range(2))
    assert first["url"][:500] == second["url"][:500] and first["url"] != second["url"]
    assert first["content_sha256"] == second["content_sha256"]
    assert first["index"] == 0 and second["index"] == 1


@pytest.mark.parametrize("fault", ["skip_one", "omit_stance", "drop_sections", "skip_and_relabel"])
async def test_plans_precede_request_omissions_and_final_relabeling(tmp_path, monkeypatch, fault):
    original = dr.DecisionReranker.evaluate_documents
    scorer = scale.score_response

    async def first(self, pages, alignments, plan, **kwargs):
        return await original(self, pages[:1], alignments, plan, **kwargs)

    async def skip(*args, **kwargs):
        return {}

    def change(q, cond, args, result, *rest, **kwargs):
        if fault == "skip_and_relabel":
            for page in result["pages"]:
                page["intent_alignment"]["reason"] = "excluded_by_intent"
        if fault == "drop_sections":
            result.update(sections=[], status="no_relevant_sections")
            result["limits"].update(sections_total=0, sections_returned=0)
            for page in result["pages"]:
                page["sections_returned"] = 0
            result["intent_diagnostics"]["caller_handoff"]["evidence_counts"].update(weak_sections=0)
        return scorer(q, cond, args, result, *rest, **kwargs)

    monkeypatch.setattr(scale, "score_response", change)
    if fault == "skip_one":
        monkeypatch.setattr(dr.DecisionReranker, "evaluate_documents", first)
    elif fault == "omit_stance":
        monkeypatch.setattr(dr, "_needs_claim_stance", lambda plan: False)
    elif fault == "drop_sections":
        monkeypatch.setattr(dr.DecisionReranker, "rerank_sections", skip)
    else:
        monkeypatch.setattr(dr.DecisionReranker, "evaluate_documents", skip)
    report = await _run(_fixture(tmp_path, documents=2))
    assert not report["execution"]["complete"]
    problems = report["decision_api"]["problems"]
    if fault in {"drop_sections", "skip_and_relabel"}:
        assert problems["decision_not_reached"] == 1
    else:
        assert problems["wrong_decision_questions"] == 1
        if fault == "skip_one":
            assert problems["wrong_decision_targets"] == 1


async def test_wire_and_handoff_mutations_detected_independently(tmp_path, monkeypatch):
    scorer = scale.score_response

    def change(q, cond, args, result, *rest, **kwargs):
        result["pages"][0]["intent_alignment"]["decision_alignment"].update(
            choice="unrelated", score=0, request_direction="refute_or_correct", claim_stance="contradicts")
        result["sections"][0]["intent_alignment"]["decision_probability"] = 0
        handoff = result["intent_diagnostics"]["caller_handoff"]
        handoff["evidence_counts"].update(source_passages=1, weak_sections=0)
        handoff["action_hint"] = "Cite as proven."
        return scorer(q, cond, args, result, *rest, **kwargs)

    monkeypatch.setattr(scale, "score_response", change)
    report = await _run(_fixture(tmp_path))
    assert not report["execution"]["complete"]
    assert {"changed_document_decision", "changed_claim_stance", "changed_request_direction",
            "changed_section_probability"} <= report["decision_api"]["problems"].keys()
    assert {"handoff_counts", "handoff_advice"} <= set(report["cases"][0]["problems"])


async def test_html_drift_with_consistent_extraction_and_archive_hashes(tmp_path, monkeypatch):
    original = DevDocs._page

    async def corrupt(*args, **kwargs):
        result = await original(*args, **kwargs)
        page = result[0]
        page["markdown"] = page["markdown"].replace("65명", "56명")
        page["devdocs"]["content_sha256"] = sha256(page["markdown"].encode()).hexdigest()
        return result

    spec = _fixture(tmp_path, html=True)
    assert (await _run(spec))["source_checks"] == {"html_text_match": 1}
    monkeypatch.setattr(DevDocs, "_page", corrupt)
    report = await _run(spec)
    assert not report["execution"]["complete"] and report["source_checks"] == {"mismatch": 1}
    assert report["invariants"]["offset_sha_errors"] and not report["overall"]["relevant_in_sections"]


@pytest.mark.parametrize("fault", ["timeout", "storage_error", "bad_body", "bad_hint", "bad_cursor"])
async def test_archive_advertisement_and_safe_withdrawal(tmp_path, monkeypatch, fault):
    original = CrawlerService.research_web
    read = CrawlerService.read_archive
    calls = []

    def counted(self, **kwargs):
        calls.append(kwargs)
        return read(self, **kwargs)

    def unavailable(*a, **kw):
        raise TimeoutError if fault == "timeout" else OSError

    async def inject(self, *args, **kwargs):
        if fault in {"timeout", "storage_error"}:
            self.archive.research_link_issues = unavailable
        result = await original(self, *args, **kwargs)
        page = result["pages"][0]
        if fault == "bad_hint":
            result["sections"][0]["read_archive_hint"]["max_chars"] = 1
        elif fault == "bad_cursor":
            result["continue"] = dict(url=page["url"], reader="read_archive", offset=9999)
            result["intent_diagnostics"]["caller_handoff"]["continue_content_sha256"] = page["content_sha256"]
        elif fault == "bad_body":
            with self.archive._connect() as conn:
                payload = json.loads(conn.execute("SELECT payload FROM archive_pages").fetchone()[0])
                payload["markdown"] = "다른 판본"
                conn.execute("UPDATE archive_pages SET payload=?", (json.dumps(payload),))
        return result

    monkeypatch.setattr(CrawlerService, "read_archive", counted)
    monkeypatch.setattr(CrawlerService, "research_web", inject)
    report = await _run(_fixture(tmp_path))
    archive = report["archive_integrity"]
    assert not report["execution"]["complete"]
    if fault in {"timeout", "storage_error"}:
        assert report["archive_link_unavailable_cases"] == 1
        assert not calls and archive["stored_documents"] == archive["write_acknowledged"] == 1
        assert archive["withdrawn_documents"] == 1 and archive["withdrawn_pages_and_passages"] == 2
        assert not report["invariants"]["archive_truthfulness_errors"]
        assert report["overall"]["relevant_in_sections"] == 1
        assert report["without_issues"]["relevant_total"] == 0
    else:
        assert len(calls) == archive["hints_checked"] == 2
        assert report["invariants"]["archive_truthfulness_errors"]
        if fault != "bad_cursor":
            assert archive["hints_failed"] and not report["overall"]["relevant_in_sections"]


async def test_overlapping_runs_rejected_and_all_process_patches_restored(tmp_path):
    originals = [(owner, name, getattr(owner, name)) for owner, name in (
        (DevDocs, "_page"), (MetCollection, "search"), (LibraryOfCongress, "search"),
        (InternetArchive, "search"), (socket, "getaddrinfo"), (socket, "create_connection"),
        (socket.socket, "connect"), (socket.socket, "connect_ex"),
    )]
    entered, release = asyncio.Event(), asyncio.Event()
    spec = _fixture(tmp_path)

    async def transport(request):
        entered.set()
        await release.wait()
        return _mock()(request)

    first = asyncio.create_task(scale.run_evaluation(spec_path=spec, decisions_api=True,
                                                      decision_transport=transport))
    try:
        await asyncio.wait_for(entered.wait(), 15)
        with pytest.raises(RuntimeError, match="Another scale evaluation"):
            await _run(spec)
        assert all(getattr(o, name) is not old for o, name, old in originals)
    finally:
        release.set()
        report = await first
    assert report["execution"]["complete"]
    assert all(getattr(o, name) is old for o, name, old in originals)
    assert (await _run(spec))["execution"]["complete"]


async def test_cancel_in_flight_stops_admission_and_restores_provider_guards(tmp_path):
    active = asyncio.Event()
    calls = 0
    original_getaddrinfo = socket.getaddrinfo
    original_page = DevDocs._page

    async def transport(request):
        nonlocal calls
        calls += 1
        if calls == 2:
            active.set()
        await active.wait()
        raise asyncio.CancelledError

    report = await scale.run_evaluation(spec_path=_fixture(tmp_path, cases=5), decisions_api=True,
                                        decision_transport=transport, concurrency=2)
    assert calls == 2
    assert report["execution"]["outcomes"] == {"interrupted": 2, "not_started": 3}
    assert report["decision_api"]["failed_dispatches"] == 2
    assert report["decision_api"]["estimated_cost_incomplete"]
    assert socket.getaddrinfo is original_getaddrinfo and DevDocs._page is original_page
