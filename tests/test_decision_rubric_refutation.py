"""Offline checks for the Decisions document rubric and refutation handling."""
from __future__ import annotations

import hashlib
import json

import httpx
import pytest
from test_decision_rerank import _make_service

from local_crawler.config import Settings
from local_crawler.decision_rerank import VALID_DOC_CHOICES, DecisionReranker
from local_crawler.query_intent import build_query_plan


async def test_stage2_rollback_restores_original_wire_rubric(tmp_path):
    requests = []

    def record_prompt(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content)["questions"])
        return httpx.Response(200, json={"answers": []})

    settings = Settings(
        db_path=tmp_path / "test.db",
        document_root=tmp_path / "inbox",
        openai_api_key="mock-key",
    )
    reranker = DecisionReranker(settings, transport=record_prompt)
    page = {"url": "https://ex.test/example", "markdown": "Thermal expansion calibration"}
    try:
        await reranker.evaluate_documents(
            [page], {}, build_query_plan("thermal expansion calibration"), trace=reranker.new_trace()
        )
    finally:
        await reranker.aclose()

    ((choice_question, score_question),) = requests
    # The revised wording was withdrawn after the R4 control leakage regression.
    # Freeze the original wire rubric from 36d86a3, including its known ambiguity.
    choices = [(entry["value"], entry["description"]) for entry in choice_question["choices"]]
    assert {value for value, _ in choices} == VALID_DOC_CHOICES
    assert choices == [
        (
            "same_sense_relevant",
            "Discusses the exact intended topic/entity in the right sense, including via synonyms, paraphrases, "
            "or another language.",
        ),
        (
            "off_sense_homonym",
            "Uses overlapping words in a different domain, entity, or homonym sense (including partial concept "
            "overlap from the wrong topic).",
        ),
        (
            "topical_denial_or_non_coverage",
            "Explicitly states the page does not cover the topic, only contrasts/dismisses it, or denies the "
            "target claim/coverage.",
        ),
        ("unrelated", "Unrelated to the user's query."),
        (
            "ambiguous_insufficient_context",
            "Too brief, vague, or the query itself lacks sufficient context to confirm the intended sense.",
        ),
    ]
    scores = [(entry["label"], entry["description"]) for entry in score_question["levels"]]
    assert scores == [
        ("0_off_sense_or_unrelated", "Off-sense homonym, non-coverage denial, or unrelated."),
        ("1_tangential_or_weak", "Brief peripheral mention or ambiguous without solid fit."),
        (
            "2_relevant_moderate",
            "Substantively addresses the intended topic/sense (even if brief, paraphrased, or in another language).",
        ),
        (
            "3_directly_relevant_strong",
            "Directly and clearly answers the intended query in the right sense.",
        ),
    ]


@pytest.mark.parametrize(
    ("paragraph", "choice", "score", "rejection"),
    [
        pytest.param(
            'Calibration measurements did not support “the rod expands by 2.00 mm.” '
            "It expanded by 0.20 mm instead.",
            "same_sense_relevant",
            2.7,
            None,
            id="refutation",
        ),
        pytest.param(
            "Index entry: thermal expansion calibration. This entry redirects readers to the lab handbook. "
            "The rest of this log lists equipment bookings and staff shifts.",
            "topical_denial_or_non_coverage",
            0.3,
            "decision_topical_denial",
            id="mention-only",
        ),
        pytest.param(
            "Thermal Expansion Calibration is the name of a fictional mission. "
            "Players collect five tokens to unlock a decorative costume.",
            "off_sense_homonym",
            0.4,
            "decision_off_sense",
            id="off-sense",
        ),
    ],
)
async def test_stage2_mock_choices_preserve_refutation_and_block_controls(
    tmp_path, paragraph, choice, score, rejection
):
    title = "Thermal expansion calibration"
    markdown = f"# {title}\n\n{paragraph}"
    page_url = "https://ex.test/lab-note"
    pages = {page_url: {"title": title, "snippet": title, "markdown": markdown}}
    document_previews = []

    def fixed_mock_decisions(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        data = payload["input"][1]["content"][1]["data"]
        if "documents" in data:
            (document,) = data["documents"]
            document_previews.append(document["preview"])
            answers = [
                {"name": "doc_choice_0", "type": "choice", "choice": choice, "confidence": 0.95},
                {"name": "doc_score_0", "type": "score", "score": score, "confidence": 0.95},
            ]
        elif "passages" in data:
            answers = [
                {"name": question["name"], "type": "predicate", "probability": 0.95}
                for question in payload["questions"]
            ]
        else:
            answers = [{"name": "cand_0", "type": "score", "score": 2.5, "confidence": 0.95}]
        return httpx.Response(200, json={"answers": answers})

    service = _make_service(tmp_path, pages, decision_transport=fixed_mock_decisions)
    try:
        result = await service.research_web(title, max_pages=1, save_to_archive=False)
    finally:
        await service.aclose()

    assert document_previews == [markdown]
    (page,) = result["pages"]
    assert page["intent_alignment"]["decision_alignment"]["choice"] == choice
    assert page["archive_saved"] is False
    if rejection is not None:
        assert result["sections"] == []
        assert result["rejected_pages"][0]["reason"] == rejection
        return

    assert result["rejected_pages"] == []
    (section,) = result["sections"]
    start, end = section["char_range"]
    assert section["text"] == markdown[start:end]
    assert paragraph in section["text"]
    assert page["content_sha256"] == section["content_sha256"] == hashlib.sha256(markdown.encode()).hexdigest()
    assert page["intent_alignment"]["semantic_truth_verified"] is False
