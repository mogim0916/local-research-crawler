"""Corrupt the product's disclosed scores after an independently observed mock response."""
import json

import httpx
import pytest
import test_decision_input_fidelity as fidelity
from test_eval_intent_scale_audit import _fixture

from local_crawler.service import CrawlerService
from scripts import _decision_inputs as inputs
from scripts import eval_intent_scale as scale


MARKER = "synthetic_unapproved_score"
FIELDS = ("score", "choice_confidence", "score_confidence", "request_direction_confidence",
          "claim_stance_confidence")


@pytest.mark.parametrize("previous", [True, False])
@pytest.mark.parametrize("bad", [
    {"text": MARKER}, [MARKER], MARKER, "0.9", True, False, float("nan"), float("inf"),
    float("-inf"), -0.01, 3.01,
])
async def test_invalid_numbers_are_classified_before_publication(monkeypatch, tmp_path, previous, bad):
    original = CrawlerService.research_web
    observed = []

    async def change(self, *args, **kwargs):
        result = await original(self, *args, **kwargs)
        page = result["pages"][0]
        observed.append(page["url"])
        alignment = page["intent_alignment"]
        if previous:
            decision = alignment["previous_decision_alignment"] = alignment.pop("decision_alignment")
            decision["content_sha256"] = "a" * 64
            alignment["decision_unassessed"] = True
        else:
            decision = alignment["decision_alignment"]
        decision.update(dict.fromkeys(FIELDS, bad))
        candidate = next(c for c in result["candidates"] if c["url"] == page["url"])
        candidate["intent_alignment"].update(decision_score=bad, decision_confidence=bad)
        section = next(s for s in result["sections"] if s["url"] == page["url"])
        section["intent_alignment"]["decision_probability"] = bad
        return result

    monkeypatch.setattr(CrawlerService, "research_web", change)
    report = await scale.run_evaluation(spec_path=_fixture(tmp_path, documents=2), decisions_api=True,
                                        decision_transport=fidelity._reply, emit_sections=True)
    assert report["execution"]["outcomes"] == {"invalid": 1}
    assert MARKER not in json.dumps(report, allow_nan=False)
    api = report["decision_api"]
    assert api["total_calls"] == 3 and api["total_input_tokens"] == 300
    assert not api["estimated_cost_incomplete"] and api["known_estimated_cost_usd"] == .00003
    assert not api["answer_issue_counts"]  # The transport delivered valid answers.
    errors = set(api["problems"])
    assert {"invalid_" + field for field in FIELDS} <= errors
    assert {"changed_document_decision", "changed_candidate_score", "changed_section_probability",
            "changed_request_direction", "changed_claim_stance", "invalid_section_probability"} <= errors
    assert ("merged_source_unverified" in errors) is previous
    assert ("wrong_decision_version" in errors) is previous
    case, = report["cases"]
    doc, = [d for d in case["documents"] if d["normalized_url"] in observed]
    verdict = doc["previous_decision" if previous else "decision"]
    assert all(verdict[field] is None for field in FIELDS)
    if previous:
        assert verdict["content_sha256"] == "a" * 64
    assert doc["candidate_score"] is doc["candidate_confidence"] is None
    assert doc["section_decisions"][0]["decision_probability"] is None
    exposed, = [s for s in case["section_observations"] if s["url"] in observed]
    assert exposed["decision_probability"] is None
    other, = [d for d in case["documents"] if d["normalized_url"] not in observed]
    assert other["decision"]["score"] == other["candidate_score"] == 2.9
    assert other["decision"]["score_confidence"] == other["candidate_confidence"] == .9876
    assert other["section_decisions"][0]["decision_probability"] == .9


@pytest.mark.parametrize("value", [0, 0.000001, .5, 1, 1.01, 3, 3.01])
def test_scores_and_confidences_have_different_inclusive_limits(value):
    assert inputs.projected_number(value) == (value if value <= 1 else None)
    assert inputs.projected_number(value, 3) == (value if value <= 3 else None)


@pytest.mark.parametrize("field", FIELDS)
async def test_korean_projection_retains_usage_without_copying_invalid_values(monkeypatch, tmp_path, field):
    original = CrawlerService.research_web

    async def change(self, *args, **kwargs):
        result = await original(self, *args, **kwargs)
        result["pages"][0]["intent_alignment"]["decision_alignment"][field] = {"text": MARKER}
        return result

    monkeypatch.setattr(CrawlerService, "research_web", change)
    report = await fidelity._run("ko", tmp_path, monkeypatch)
    assert MARKER not in json.dumps(report, allow_nan=False)
    assert report["execution"]["api_errors"]["invalid_projection"] == 2
    assert report["decision_calls"] == report["decision_transport_attempts"] == 4
    for run in report["runs"]:
        receipt = run["rows"][0]["api"]["receipts"][0]
        assert receipt["input_tokens"] == 100 and receipt["values"]["doc_score_0"] == 2.9


async def test_boolean_is_not_a_unit_probability(monkeypatch, tmp_path):
    reply, read = fidelity._reply, CrawlerService.research_web

    def certain(request):
        body = reply(request).json()
        for answer in body["answers"]:
            if answer["type"] == "predicate":
                answer["probability"] = 1
        return httpx.Response(200, json=body)

    async def change(self, *args, **kwargs):
        result = await read(self, *args, **kwargs)
        result["sections"][0]["intent_alignment"]["decision_probability"] = True
        return result

    monkeypatch.setattr(fidelity, "_reply", certain)
    monkeypatch.setattr(CrawlerService, "research_web", change)
    report = await fidelity._run("ko", tmp_path, monkeypatch)
    assert report["execution"]["api_errors"]["section_answer_not_applied"] == 2
    assert not report["execution"]["complete"]


async def test_offline_invalid_probability_still_counts_as_unexpected_model_use(monkeypatch, tmp_path):
    read = CrawlerService.research_web

    async def change(self, *args, **kwargs):
        result = await read(self, *args, **kwargs)
        result["sections"][0]["intent_alignment"]["decision_probability"] = {"text": MARKER}
        return result

    monkeypatch.setattr(CrawlerService, "research_web", change)
    report = await scale.run_evaluation(spec_path=_fixture(tmp_path), emit_sections=True)
    assert "unexpected_api_usage" in report["execution"]["failures"][0]["problems"]
    assert MARKER not in json.dumps(report, allow_nan=False)
