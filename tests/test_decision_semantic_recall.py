"""Ordinary topic search: a useful paraphrase and an unrelated lead can get the same scores."""
import json

import httpx
import pytest

from test_decision_rerank import _make_service


PRIMARY = "https://guide.example.test/overview"
OTHER = "https://journal.example.test/entry"

TOPICS = [
    pytest.param(
        "산림 복원 방법",
        "산림 복원 방법을 설명합니다. 자생 묘목을 심고 낙엽을 덮어 토양 침식을 막습니다.",
        "산림 복원을 위해 자생 묘목을 심고 낙엽을 깔아 흙이 빗물에 쓸려 내려가지 않도록 합니다.",
        "산림 복원 동호회의 회식 장소는 자생 묘목과 토양 침식 사진을 걸어 놓은 식당입니다. 참여비는 문자로 안내합니다.",
        id="paraphrase-and-incidental-mention",
    ),
    pytest.param(
        "도시 열섬 완화 방안",
        "도시 열섬 완화 방안에는 가로수 그늘과 반사 포장재가 있습니다. 영어 자료에서는 shade trees, reflective surfaces를 참고하세요.",
        "Green corridors use shade trees and reflective surfaces to reduce heat retained in urban neighbourhoods.",
        "Children will draw shade trees and reflective surfaces for the summer art contest. Winners receive gift cards.",
        id="cross-language-and-shared-words",
    ),
    pytest.param(
        "python event loop",
        "A Python event loop schedules tasks for cooperative execution and handles asynchronous callbacks.",
        "The Python dispatcher runs asynchronous callbacks one at a time until stopped by the application.",
        "The zoo will host a python event for families. Guests can see snakes and learn about reptiles.",
        id="paraphrase-and-homonym",
    ),
]


async def _search(tmp_path, query, primary, alternative, confidence):
    # Both search titles are on topic. The second source must stand on its own.
    pages = {
        PRIMARY: {"title": query, "markdown": f"# {query}\n\n{primary}"},
        OTHER: {"title": query, "markdown": f"# Record\n\n{alternative}"},
    }
    seen = []

    def respond(request):
        payload = json.loads(request.content)
        data = payload["input"][1]["content"][1]["data"]
        key = next(k for k in ("candidates", "documents", "passages") if k in data)
        seen.append(key)
        answers = []
        for q in payload["questions"]:
            name = q["name"]
            assert name != "req_dir" and not name.startswith("doc_stance_")
            item = data[key][int(name.rsplit("_", 1)[1])]
            answer = dict(name=name, type=q["type"])
            if q["type"] == "score":
                # Keep the independently matched primary source uncertain too.
                depth = confidence if item["url"] == OTHER else .42
                answer.update(score=2.4, confidence=depth if key == "documents" else .91)
            elif q["type"] == "choice":
                answer.update(choice="same_sense_relevant", confidence=.96)
            else:
                answer.update(probability=.96)
            answers.append(answer)
        return httpx.Response(200, json={"answers": answers, "usage": {"input_tokens": 1000}})

    service = _make_service(tmp_path, pages, decision_transport=respond)
    try:
        result = await service.research_web(query, max_pages=2, ttl_hours=0)
        assert seen == ["candidates", "documents", "passages"]
        assert result["decision_api"]["input_tokens"] == 3000
        handoff = result["intent_diagnostics"]["caller_handoff"]
        assert handoff["semantic_truth_verified"] is False and handoff["verification_required"]
        assert any(row["url"] == PRIMARY for row in result["sections"])
        original = next(p for p in result["pages"] if p["url"] == PRIMARY)
        assert original["intent_alignment"]["decision_alignment"]["score_confidence"] == .42
        assert original["archive_saved"]
        for row in result["sections"] + result["unverified_excerpts"]:
            assert row["text"] == pages[row["url"]]["markdown"][slice(*row["char_range"])]
            if row["archive_saved"]:
                assert service.read_archive(**row["read_archive_hint"])["markdown"].startswith(row["text"])
        page = next(p for p in result["pages"] if p["url"] == OTHER)
        assert page["intent_alignment"]["decision_alignment"]["score_confidence"] == confidence
        return page, [row for row in result["sections"] if row["url"] == OTHER], handoff
    finally:
        await service.aclose()


@pytest.mark.parametrize("query,primary,paraphrase,collision", TOPICS)
async def test_uncertain_document_never_supplies_new_support_or_an_automatic_write(
    tmp_path, query, primary, paraphrase, collision,
):
    for name, body in (("related", paraphrase), ("unrelated", collision)):
        page, sections, handoff = await _search(tmp_path / name, query, primary, body, .42)
        assert not page["archive_saved"]
        assert handoff["evidence_counts"]["source_passages"] == 1
        assert all(row["intent_alignment"]["level"] == "weak" for row in sections)
        if name == "unrelated":
            assert not sections


@pytest.mark.parametrize("query,primary,paraphrase,collision", TOPICS)
async def test_clear_topic_paraphrase_can_be_recovered_with_consistent_verdicts(
    tmp_path, query, primary, paraphrase, collision,
):
    _, sections, _ = await _search(tmp_path, query, primary, paraphrase, .91)
    assert any(paraphrase in row["text"] for row in sections)
