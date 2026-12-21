"""Mock HTTP, with a faulty question builder upstream of both request observers."""
import json

import httpx
import pytest
import test_decision_input_fidelity as fidelity
from test_eval_intent_scale_audit import _fixture

from local_crawler import decision_rerank as dr
from local_crawler.config import Settings
from local_crawler.query_intent import build_query_plan
from scripts import _intent_scale_decisions as decisions
from scripts import eval_intent_scale as scale


def _change_builder(monkeypatch, name, change):
    method = ("score_candidates" if name.startswith("cand_") else
              "rerank_sections" if name.startswith("sec_") else "evaluate_documents")
    original = getattr(dr.DecisionReranker, method)

    async def build(self, *args, **kwargs):
        send = self._call_decisions

        async def altered(**request):
            question = next(q for q in request["questions"] if q["name"] == name)
            change(question)
            return await send(**request)

        # The observer and the HTTP client both see the same altered declaration.
        with monkeypatch.context() as patch:
            patch.setattr(self, "_call_decisions", altered)
            return await original(self, *args, **kwargs)

    monkeypatch.setattr(dr.DecisionReranker, method, build)


def _mutate(q, fault):
    if fault == "reference":
        q["instructions"] = q["instructions"].replace("_A'", "_B'")
    elif fault == "collection":
        q["instructions"] = q["instructions"].replace("input_json.documents", "input_json.candidates")
    elif fault == "instruction":
        q["instructions"] += " Reverse the answer."
    elif fault == "option":
        q["choices"][-1]["value"] = "unapproved_option"
    elif fault == "range":
        q["levels"].append(dict(label="4_extra", description="Additional score"))
    elif fault == "order":
        q["levels"].reverse()
    elif fault == "meaning":
        a, b = (q.get("choices") or q["levels"])[:2]
        a["description"], b["description"] = b["description"], a["description"]


@pytest.mark.parametrize("family", ["ko", "scale"])
@pytest.mark.parametrize("name,fault", [
    ("doc_choice_0", "reference"), ("doc_score_0", "collection"), ("doc_stance_0", "reference"),
    ("doc_choice_0", "option"), ("doc_choice_0", "meaning"), ("doc_stance_0", "meaning"),
    ("req_dir", "meaning"), ("doc_score_0", "range"), ("doc_score_0", "order"),
    ("doc_score_0", "meaning"), ("sec_0", "reference"), ("sec_0", "instruction"),
])
async def test_question_changed_before_dispatch(monkeypatch, tmp_path, family, name, fault):
    _change_builder(monkeypatch, name, lambda q: _mutate(q, fault))
    report = await fidelity._run(family, tmp_path, monkeypatch)
    state = report["execution"]
    assert not state["complete"]
    stage = "stage3_sections" if name.startswith("sec_") else "stage2_documents"
    if family == "ko":
        assert state["api_execution_verified"] is False
        assert state["api_errors"]["wrong_decision_questions"] == 2
        assert report["decision_stages"][stage]["input_errors"] == 2
        assert report["decision_stages"][stage]["fully_answered"] == 0
        assert report["decision_calls"] == report["decision_transport_attempts"] == 4
        assert all(run["without_api_issues"]["cases"] == 0 for run in report["runs"])
    else:
        obs = report["cases"][0]["decision_observations"]
        assert obs["problems"] == ["wrong_decision_questions"]
        assert obs["stage_status"][stage] == "incomplete"
        assert not obs["answer_issues"]
    logged = json.dumps(report)
    assert "unapproved_option" not in logged and "Reverse the answer." not in logged


@pytest.mark.parametrize("name,fault", [
    ("doc_choice_0", "reference"), ("cand_0", "reference"), ("cand_0", "range"),
    ("cand_0", "meaning"), ("sec_0", "reference"),
])
async def test_existing_second_target_is_not_the_first(monkeypatch, tmp_path, name, fault):
    _change_builder(monkeypatch, name, lambda q: _mutate(q, fault))
    seen = []

    def reply(request):
        payload = json.loads(request.content)
        if any(q["name"] == name for q in payload["questions"]):
            data = payload["input"][1]["content"][1]["data"]
            rows = next(data[k] for k in ("candidates", "documents", "passages") if k in data)
            seen.append([row["ref_id"] for row in rows])
        return fidelity._reply(request)

    report = await scale.run_evaluation(spec_path=_fixture(tmp_path, documents=2, long_url=True),
                                        decisions_api=True, decision_transport=reply)
    prefix = name.split("_", 1)[0]
    assert seen == [[f"{prefix}_A", f"{prefix}_B"]]
    assert not report["execution"]["complete"]
    assert report["decision_api"]["problems"] == {"wrong_decision_questions": 1}
    assert not report["invariants"]["network_attempts"]


@pytest.mark.parametrize("family", ["ko", "scale"])
@pytest.mark.parametrize("case", ["not_requested", "legal", "missing"])
async def test_optional_questions_and_missing_answers_are_distinct(monkeypatch, tmp_path, family, case):
    original = fidelity._reply
    seen = []

    def reply(request):
        body = original(request).json()
        for answer in body["answers"]:
            seen.append(answer["name"])
            if answer["name"] == "doc_choice_0":
                answer["choice"] = "same_sense_relevant"
            elif answer["name"] == "req_dir":
                answer["choice"] = "neutral_check_or_info"
            elif answer["name"] == "doc_stance_0":
                answer["choice"] = "inconclusive"
            elif answer["name"] == "doc_score_0":
                answer["score"] = 3
        if case == "missing":
            body["answers"] = [a for a in body["answers"] if a["name"] != "doc_stance_0"]
        return httpx.Response(200, json=body)

    # A permutation of intact value/description pairs preserves the meaning.
    _change_builder(monkeypatch, "doc_choice_0", lambda q: q["choices"].reverse())
    monkeypatch.setattr(fidelity, "_reply", reply)
    query = "다온연구소 통계의 성인 방문객 수를 알려 줘." if case == "not_requested" else fidelity.QUERY
    report = await fidelity._run(family, tmp_path, monkeypatch, query)
    state = report["execution"]
    assert state["complete"] is (case != "missing")
    assert "doc_choice_0" in seen and "sec_0" in seen
    assert ("req_dir" in seen) == ("doc_stance_0" in seen) == (case != "not_requested")
    if family == "ko":
        assert "wrong_decision_questions" not in state["api_errors"]
        assert state["stance_requests"] == {"received" if case == "legal" else case: 2}
    else:
        obs = report["cases"][0]["decision_observations"]
        assert all(stage["input_verified"] for stage in obs["stages"])
        assert obs["question_counts"].get("missing", 0) == int(case == "missing")


async def test_clipped_query_and_previews_keep_the_original_question_contract(tmp_path):
    plan = build_query_plan("다온연구소 " * 110 + "근거")
    pages, _, row = fidelity._source("안내 " * 1000 + fidelity.TEXT)
    candidates = [dict(url=f"{fidelity.URL}/{i}/" + "🌊" * 510, title="💡" * 250, snippet="📘" * 400)
                  for i in range(dr.MAX_CANDIDATES)]
    clipped = []

    def reply(request):
        data = json.loads(request.content)["input"][1]["content"][1]["data"]
        clipped.append(len(data["query_intent"]["query"]) == 500)
        if "candidates" in data:
            clipped.append(len(data["candidates"][0]["snippet"]) < 400)
        if "documents" in data:
            clipped.append(data["documents"][0]["preview_truncated"])
        if "passages" in data:
            clipped.append(len(data["passages"][0]["text"]) <= 900)
        return fidelity._reply(request)

    settings = Settings(db_path=tmp_path / "test.db", document_root=tmp_path / "inbox",
                        decisions_api="on", openai_api_key="local-test-only")
    reranker = dr.DecisionReranker(settings, transport=reply)
    observer = decisions.DecisionObserver()
    observer.attach(reranker)
    trace = reranker.new_trace()
    try:
        await reranker.score_candidates(candidates, plan, trace=trace)
        await reranker.evaluate_documents(pages, {fidelity.URL: {}}, plan, trace=trace)
        await reranker.rerank_sections([row], plan, trace=trace)
    finally:
        await reranker.aclose()
    assert clipped == [True] * 6
    obs = observer.assess(dict(query=plan.raw_query, decision_api=trace.as_dict()), reranker.model)
    assert not obs["problems"]
    assert set(obs["stage_status"].values()) == {"received"}
