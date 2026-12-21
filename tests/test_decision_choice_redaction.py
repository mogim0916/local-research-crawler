"""Illegal choices must neither reach ranking nor survive in a replay report."""
import json

import httpx
import pytest
import test_decision_input_fidelity as fidelity
from test_decision_question_binding import _change_builder
from test_eval_intent_scale_audit import _fixture

from local_crawler.service import CrawlerService
from scripts import eval_intent_scale as scale


MARKER = "synthetic_unapproved_choice"
FIELDS = [("doc_choice_0", "choice"), ("doc_stance_0", "claim_stance"), ("req_dir", "request_direction")]


@pytest.mark.parametrize("family", ["ko", "scale"])
@pytest.mark.parametrize("name,field", FIELDS)
async def test_answer_selects_an_option_added_by_a_faulty_builder(monkeypatch, tmp_path, family, name, field):
    _change_builder(monkeypatch, name, lambda q: q["choices"][0].update(value=MARKER))
    original = CrawlerService.research_web
    projected = []

    async def observe(self, *args, **kwargs):
        result = await original(self, *args, **kwargs)
        decision = result["pages"][0]["intent_alignment"].get("decision_alignment", {})
        projected.append(field in decision)
        return result

    monkeypatch.setattr(CrawlerService, "research_web", observe)
    report = await fidelity._run(family, tmp_path, monkeypatch)
    assert projected and not any(projected)
    assert not report["execution"]["complete"]
    assert MARKER not in json.dumps(report)
    if family == "ko":
        state = report["execution"]
        assert state["api_errors"]["wrong_decision_questions"] == state["api_errors"]["invalid_" + field] == 2
        assert not any(k.startswith("missing_") for k in state["api_errors"])
        status = {"choice": "document", "claim_stance": "stance", "request_direction": "direction"}[field]
        assert state[status + "_requests"] == {"invalid": 2}
        if field == "choice":
            assert state["stance_requests"] == state["direction_requests"] == {"valid_without_projection": 2}
        for run in report["runs"]:
            receipt = run["rows"][0]["api"]["receipts"][0]
            assert receipt["questions"][name] == "invalid" and name not in receipt["values"]
            assert receipt["input_tokens"] == 100
    else:
        obs = report["cases"][0]["decision_observations"]
        assert "wrong_decision_questions" in obs["problems"]
        item, = (q for stage in obs["stages"] for q in stage["questions"] if q["name"] == name)
        assert item["state"] == "invalid" and "value" not in item
        assert obs["answer_issues"] == {"stage2_documents": {"invalid": 1}}


@pytest.mark.parametrize("family", ["ko", "scale"])
@pytest.mark.parametrize("name,field", FIELDS)
async def test_bad_projected_choice_is_not_copied_into_audit_or_legacy_rows(
    monkeypatch, tmp_path, family, name, field,
):
    original = CrawlerService.research_web

    async def change(self, *args, **kwargs):
        result = await original(self, *args, **kwargs)
        decision = result["pages"][0]["intent_alignment"]["decision_alignment"]
        decision[field] = [{"value": MARKER}]
        return result

    monkeypatch.setattr(CrawlerService, "research_web", change)
    report = await fidelity._run(family, tmp_path, monkeypatch)
    assert not report["execution"]["complete"]
    assert MARKER not in json.dumps(report)
    if family == "ko":
        assert report["execution"]["api_errors"]["invalid_" + field] == 2
        assert all(r["rows"][0]["api"]["receipts"][0]["questions"][name] == "valid"
                   for r in report["runs"])
    else:
        case, = report["cases"]
        assert case["documents"][0]["decision"].get(field) is None
        assert "invalid_" + field in case["decision_observations"]["problems"]
        assert case["documents"][0]["normalized"]["read"]


async def test_invalid_probability_option_cannot_affect_the_other_document(monkeypatch, tmp_path):
    _change_builder(monkeypatch, "doc_choice_1", lambda q: q["choices"][-1].update(value=MARKER))

    def reply(request):
        body = fidelity._reply(request).json()
        for answer in body["answers"]:
            if answer["name"] == "doc_choice_1":
                answer["probabilities"] = [{"value": MARKER, "probability": 1}]
        return httpx.Response(200, json=body)

    report = await scale.run_evaluation(spec_path=_fixture(tmp_path, documents=2, long_url=True),
                                        decisions_api=True, decision_transport=reply)
    case, = report["cases"]
    docs = {d["normalized_url"]: d for d in case["documents"]}
    plan = case["decision_observations"]["planned_questions"]["stage2_documents"]
    first = docs[plan["doc_choice_0"]["url"]]
    second = docs[plan["doc_choice_1"]["url"]]
    assert first["decision"]["choice"] == "same_sense_relevant"
    assert second["model_questions"]["doc_choice_1"] == "invalid" and "decision" not in second
    assert case["normalized"]["relevant_read"] == 2
    assert not report["execution"]["complete"] and MARKER not in json.dumps(report)


@pytest.mark.parametrize("family", ["ko", "scale"])
async def test_nested_reply_values_do_not_hide_valid_document_answers(monkeypatch, tmp_path, family):
    original = fidelity._reply

    def reply(request):
        body = original(request).json()
        for answer in body["answers"]:
            if answer["name"] == "req_dir":
                answer["choice"] = {"text": MARKER}
            elif answer["name"] == "doc_stance_0":
                answer["probabilities"] = [{"value": [MARKER], "probability": 1}]
        return httpx.Response(200, json=body)

    monkeypatch.setattr(fidelity, "_reply", reply)
    report = await fidelity._run(family, tmp_path, monkeypatch)
    assert not report["execution"]["complete"] and MARKER not in json.dumps(report)
    if family == "ko":
        state = report["execution"]
        assert state["direction_requests"] == state["stance_requests"] == {"invalid": 2}
        assert state["document_requests"] == {"received": 2}
        assert "wrong_decision_questions" not in state["api_errors"]
    else:
        case, = report["cases"]
        assert case["documents"][0]["decision"]["choice"] == "same_sense_relevant"
        obs = case["decision_observations"]
        assert obs["answer_issues"] == {"stage2_documents": {"invalid": 2}}
        assert all(stage["input_verified"] for stage in obs["stages"])


async def test_redacting_a_previous_decision_keeps_the_revision_diagnostics(monkeypatch, tmp_path):
    original = CrawlerService.research_web

    async def change(self, *args, **kwargs):
        result = await original(self, *args, **kwargs)
        alignment = result["pages"][0]["intent_alignment"]
        alignment["previous_decision_alignment"] = alignment.pop("decision_alignment") | {
            "choice": MARKER, "content_sha256": "a" * 64,
        }
        alignment["decision_unassessed"] = True
        return result

    monkeypatch.setattr(CrawlerService, "research_web", change)
    report = await fidelity._run("scale", tmp_path, monkeypatch)
    assert not report["execution"]["complete"] and MARKER not in json.dumps(report)
    case, = report["cases"]
    previous = case["documents"][0]["previous_decision"]
    assert previous["choice"] is None and previous["content_sha256"] == "a" * 64
    assert {"invalid_choice", "merged_source_unverified", "wrong_decision_version"} <= set(
        case["decision_observations"]["problems"])


@pytest.mark.parametrize("family", ["ko", "scale"])
async def test_explicit_zero_document_score_is_a_valid_observation(monkeypatch, tmp_path, family):
    original = fidelity._reply

    def reply(request):
        body = original(request).json()
        for answer in body["answers"]:
            if answer["name"] == "doc_score_0":
                answer.update(score=0, confidence=0)
        return httpx.Response(200, json=body)

    monkeypatch.setattr(fidelity, "_reply", reply)
    report = await fidelity._run(family, tmp_path, monkeypatch)
    assert report["execution"]["complete"]
    if family == "ko":
        for run in report["runs"]:
            receipt = run["rows"][0]["api"]["receipts"][0]
            assert receipt["questions"]["doc_score_0"] == "valid"
            assert receipt["values"]["doc_score_0"] == receipt["confidences"]["doc_score_0"] == 0
    else:
        decision = report["cases"][0]["documents"][0]["decision"]
        assert decision["score"] == decision["score_confidence"] == 0
