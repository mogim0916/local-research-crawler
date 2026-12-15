"""Disclosure for configured reranking and fully filtered pages."""
import json
import time
from types import SimpleNamespace

import httpx
import pytest

from local_crawler import decision_rerank, universal_research
from test_decision_rerank import _make_service


PAGES = {
    "https://docs.example.test/page-a": {
        "title": "파이썬 비동기 코루틴 A",
        "markdown": (
            "# 파이썬 비동기 코루틴 A\n\n"
            "파이썬 비동기 코루틴은 await 표현식으로 실행을 일시 중단하고 재개합니다. " * 4
        ),
    },
    "https://docs.example.test/page-b": {
        "title": "파이썬 비동기 코루틴 B",
        "markdown": (
            "# 파이썬 비동기 코루틴 B\n\n"
            "파이썬 비동기 코루틴 취소와 예외 전파 동작을 자세히 설명합니다. " * 4
        ),
    },
}
LEAD, SECOND = PAGES


@pytest.mark.parametrize("save_to_archive", [False, True])
async def test_late_document_timeout_leaves_captured_page_and_sections(
    tmp_path, monkeypatch, save_to_archive,
):
    started = now = time.monotonic()
    clock = SimpleNamespace(monotonic=lambda: now)
    monkeypatch.setattr(universal_research, "time", clock)
    monkeypatch.setattr(decision_rerank, "time", clock)
    stages = []

    async def decisions(request):
        nonlocal now
        data = json.loads(request.content)["input"][1]["content"][1]["data"]
        if "documents" in data:
            stages.append("documents")
            now += request.extensions["timeout"]["read"]
            raise httpx.ReadTimeout("simulated document deadline")
        stages.append("sections")
        return httpx.Response(400)

    service = _make_service(tmp_path, {LEAD: PAGES[LEAD]}, decision_transport=decisions)
    fetch = service.fetcher.fetch

    async def late_fetch(*args, **kwargs):
        nonlocal now
        result = await fetch(*args, **kwargs)
        now = started + 58
        return result

    monkeypatch.setattr(service.fetcher, "fetch", late_fetch)
    try:
        response = await service.research_web(
            "파이썬 비동기 코루틴", urls=[LEAD], max_pages=1, save_to_archive=save_to_archive,
        )
        capture = service.archive.get(LEAD, 3600)
        if save_to_archive and capture:
            assert capture["markdown"] == PAGES[LEAD]["markdown"]
            assert service.originals.read(capture["original"]) == PAGES[LEAD]["markdown"].encode()
    finally:
        await service.aclose()

    assert response["limits"]["timeout_seconds"] == 60
    assert len(response["pages"]) == 1
    assert response["pages"][0]["archive_saved"] is save_to_archive
    assert (capture is not None) is save_to_archive
    assert response["sections"]
    assert stages == ["documents"]
    assert "timeout" in response["decision_api"]["fallback_reasons"]
    assert response["decision_api"]["used"] is False
    for section in response["sections"]:
        start, end = section["char_range"]
        assert section["text"] == PAGES[LEAD]["markdown"][start:end]
        assert section["content_sha256"] == response["pages"][0]["content_sha256"]
    assert now < started + 60


def test_module_docstring_explains_configured_reranking():
    docs = universal_research.__doc__
    assert "CRAWLER_DECISIONS_API" in docs
    assert "OPENAI_API_KEY" in docs
    assert "decision_api" in docs
    assert "No model is invoked" not in docs


@pytest.mark.parametrize(
    ("mode", "key", "expected_calls"),
    [("auto", "fixture-key", 2), ("on", "fixture-key", 2),
     ("auto", "", 0), ("on", "", 0), ("off", "fixture-key", 0)],
)
async def test_ranking_disclosure_follows_configuration_and_reports_actual_use(
    tmp_path, mode, key, expected_calls
):
    calls = []

    def unavailable(request):
        calls.append(request.url.path)
        return httpx.Response(400, json={})

    service = _make_service(
        tmp_path, PAGES, decisions_api=mode, openai_api_key=key,
        decision_transport=unavailable,
    )
    try:
        response = await service.research_web(
            "파이썬 비동기 코루틴", urls=[LEAD], max_pages=1, save_to_archive=False
        )
    finally:
        await service.aclose()

    assert len(calls) == expected_calls
    assert response["sections"]
    assert response["pages"][0]["intent_alignment"]["semantic_truth_verified"] is False
    ranking = response["routing"]["ranking"]
    assert "opt-in" not in ranking
    if expected_calls:
        assert "auto" in ranking and "on" in ranking
        assert response["decision_api"]["used"] is False
        assert response["decision_api"]["fallback_reasons"]
    else:
        assert "decision_api" not in response
        assert "reranking" not in ranking
    assert "fixture-key" not in json.dumps(response, ensure_ascii=False)


@pytest.mark.parametrize(
    ("probability", "stage2_confidence", "max_sections", "expected_filter"),
    [(0.02, 0.45, 4, True), (0.02, 0.92, 4, False), (0.90, 0.45, 1, False),
     (0.0, 0.92, 4, True), (0.00001, 0.92, 4, False)],
)
async def test_stage3_discloses_only_pages_fully_removed_by_filter(
    tmp_path, probability, stage2_confidence, max_sections, expected_filter
):
    def decisions(request):
        body = json.loads(request.content)
        data = body["input"][1]["content"][1]["data"]
        if "documents" in data:
            answers = [
                {
                    "type": "choice", "name": f"doc_choice_{doc['index']}",
                    "choice": "same_sense_relevant",
                    "confidence": 0.92 if doc["url"] == LEAD else stage2_confidence,
                }
                for doc in data["documents"]
            ] + [
                {"type": "score", "name": f"doc_score_{doc['index']}", "score": 2.5, "confidence": 0.9}
                for doc in data["documents"]
            ]
        else:
            assert {p["url"] for p in data["passages"]} == {LEAD, SECOND}
            answers = [
                {
                    "type": "predicate", "name": f"sec_{p['index']}",
                    "probability": 0.95 if p["url"] == LEAD else probability,
                }
                for p in data["passages"]
            ]
        return httpx.Response(200, json={"answers": answers})

    service = _make_service(tmp_path, PAGES, decision_transport=decisions)
    try:
        response = await service.research_web(
            "파이썬 비동기 코루틴", urls=list(PAGES), max_pages=2,
            max_sections=max_sections, save_to_archive=False,
        )
    finally:
        await service.aclose()

    assert response["decision_api"]["used"] is True
    assert response["decision_api"]["stages"] == ["stage2_documents", "stage3_sections"]
    assert [section["url"] for section in response["sections"]] == (
        [LEAD] if expected_filter or max_sections == 1 else [LEAD, SECOND]
    )
    pages = {page["url"]: page for page in response["pages"]}
    assert set(pages) == set(PAGES)
    assert not any(page["archive_saved"] for page in pages.values())
    assert "section_omission_reason" not in pages[LEAD]
    assert not response["unverified_excerpts"]
    assert (pages[SECOND].get("section_omission_reason") == "decision_section_filter") is expected_filter
    assert response["limits"]["decision_section_filter_omitted_pages_count"] == int(expected_filter)
    if probability == 0.00001:
        assert response["sections"][1]["intent_alignment"]["decision_probability"] == probability


@pytest.mark.parametrize("probability,excerpt_included", [(0.02, True), (0, False)])
async def test_weak_excerpt_reports_the_same_stage3_omission_reason_as_its_page(
    tmp_path, probability, excerpt_included
):
    pages = {
        LEAD: {
            "title": "사회적 운동의 조직화",
            "markdown": "# 사회적 운동의 조직화\n\n사회적 운동의 시민 참여와 조직화 과정을 기록합니다.",
        },
        SECOND: {
            "title": "사회적 운동의 기록",
            "markdown": "# 사회적 운동의 기록\n\n사회적 운동은 집합행동과 제도 변화를 담습니다.",
        },
    }

    def decisions(request):
        payload = json.loads(request.content)
        data = payload["input"][1]["content"][1]["data"]
        if "documents" in data:
            return httpx.Response(200, json={"answers": []})
        passages = data["passages"]
        assert {passage["url"] for passage in passages} == {LEAD, SECOND}
        return httpx.Response(200, json={"answers": [
            {"name": f"sec_{passage['index']}", "type": "predicate",
             "probability": 0.95 if passage["url"] == LEAD else probability}
            for passage in passages
        ]})

    service = _make_service(tmp_path, pages, decision_transport=decisions)
    try:
        response = await service.research_web(
            "사회 운동", urls=list(pages), max_pages=2, save_to_archive=False,
        )
    finally:
        await service.aclose()

    assert [section["url"] for section in response["sections"]] == [LEAD]
    dropped = next(page for page in response["pages"] if page["url"] == SECOND)
    assert dropped["intent_alignment"]["eligible"] is True
    assert dropped["intent_alignment"]["support_level"] == "weak_unverified"
    assert dropped["section_omission_reason"] == "decision_section_filter"
    assert response["limits"]["decision_section_filter_omitted_pages_count"] == 1
    assert dropped["unverified_excerpt_included"] is excerpt_included
    assert response["limits"]["unverified_excerpts_total"] == int(excerpt_included)
    assert response["limits"]["unverified_excerpts_returned"] == int(excerpt_included)
    if not excerpt_included:
        assert not response["unverified_excerpts"]
        return
    excerpt, = response["unverified_excerpts"]
    assert excerpt["url"] == dropped["url"]
    assert excerpt["archive_saved"] is dropped["archive_saved"] is False
    start, end = excerpt["char_range"]
    assert excerpt["text"] == pages[SECOND]["markdown"][start:end]
    assert excerpt["content_sha256"] == dropped["content_sha256"]
    assert excerpt["omission_reason"] == dropped["section_omission_reason"]


@pytest.mark.parametrize("outcome", [
    "zero", "missing", "bool_false", "invalid", "timeout", "disabled", "low_positive",
])
async def test_stage3_only_valid_zero_overrides_confirmed_document_fallback(tmp_path, outcome):
    stages = []
    source = (
        "# 파이썬 비동기 코루틴 사용법\n\n파이썬 비동기 코루틴을 중단하고 재개하는 절차를 설명합니다.\n\n"
        "# 예제\n\n```\n" + "파이썬 비동기 코루틴\n" * 100 + "```\n"
    )

    def decisions(request):
        data = json.loads(request.content)["input"][1]["content"][1]["data"]
        if "documents" in data:
            stages.append("documents")
            answers = [{"type": "choice", "name": "doc_choice_0", "choice": "same_sense_relevant",
                        "confidence": 0.95},
                       {"type": "score", "name": "doc_score_0", "score": 3, "confidence": 0.95}]
        else:
            stages.append("sections")
            assert data["passages"]
            if outcome == "timeout":
                raise httpx.ReadTimeout("simulated stage 3 timeout")
            probability = {"zero": 0.0, "bool_false": False, "invalid": -0.2, "low_positive": 0.12}
            answers = [
                {"type": "predicate", "name": f"sec_{p['index']}", "probability": probability[outcome]}
                for p in data["passages"] if outcome != "missing"
            ]
        return httpx.Response(200, json={"answers": answers})

    service = _make_service(
        tmp_path, {LEAD: {"title": PAGES[LEAD]["title"], "markdown": source}},
        decisions_api="off" if outcome == "disabled" else "on",
        decision_transport=decisions,
    )
    try:
        result = await service.research_web(
            "파이썬 비동기 코루틴", urls=[LEAD], max_pages=1, max_chars_per_section=500,
        )
        page, = result["pages"]
        assert page["archive_saved"] is True
        assert service.read_archive(LEAD)["markdown"] == source

        if outcome == "zero":
            assert result["status"] == "no_relevant_sections"
            assert not result["sections"] and not result["unverified_excerpts"]
            assert page["section_omission_reason"] == "decision_section_filter"
            assert page["sections_returned"] == 0 and page["unverified_excerpt_included"] is False
            assert result["limits"]["decision_section_filter_omitted_pages_count"] == 1
            assert "continue" not in result
        else:
            assert result["sections"] and result["status"] == "partial"
            assert "oversized_protected_block" in result["warnings"]
            for row in result["sections"]:
                assert row["text"] == source[slice(*row["char_range"])]
                assert row["content_sha256"] == page["content_sha256"]
                assert row["raw_sha256"] == page["raw_sha256"]
                if outcome == "low_positive":
                    assert row["intent_alignment"]["decision_probability"] == 0.12
                else:
                    assert "decision_probability" not in row["intent_alignment"]
            assert "section_omission_reason" not in page
            assert not result["limits"].get("decision_section_filter_omitted_pages_count")
            assert result["continue"] == {
                "url": LEAD, "offset": source.index("```"), "reason": "oversized_protected_block",
                "limited": True, "reader": "read_archive",
            }
            digest = result["intent_diagnostics"]["caller_handoff"]["continue_content_sha256"]
            assert digest == page["content_sha256"]
            replay = service.read_archive(LEAD, offset=result["continue"]["offset"], expected_content_sha256=digest)
            assert replay["markdown"] == source[result["continue"]["offset"]:]

        if outcome == "disabled":
            assert not stages and "decision_api" not in result
        else:
            assert stages == ["documents", "sections"]
            assert result["decision_api"]["used"] is True
            assert result["decision_api"]["fallback_reasons"] == (["timeout"] if outcome == "timeout" else [])
    finally:
        await service.aclose()


async def test_stage3_rejects_a_passage_without_counting_its_returned_page_as_omitted(tmp_path):
    markdown = (
        "# 파이썬 비동기 코루틴: 소개\n\n파이썬 비동기 코루틴의 기본 사용법을 안내합니다.\n\n"
        "# 파이썬 비동기 코루틴: 실제 처리\n\n파이썬 비동기 코루틴의 작업 취소와 예외 전파를 설명합니다."
    )

    def decisions(request):
        data = json.loads(request.content)["input"][1]["content"][1]["data"]
        if "documents" in data:
            return httpx.Response(200, json={"answers": []})
        assert len(data["passages"]) == 2
        return httpx.Response(200, json={"answers": [
            {"type": "predicate", "name": f"sec_{p['index']}",
             "probability": 0.0 if "소개" in p["heading_path"] else 0.95}
            for p in data["passages"]
        ]})

    service = _make_service(tmp_path, {LEAD: {"title": PAGES[LEAD]["title"], "markdown": markdown}},
                            decision_transport=decisions)
    try:
        response = await service.research_web("파이썬 비동기 코루틴", urls=[LEAD], max_pages=1)
        passage, = response["sections"]
        page, = response["pages"]
        assert "실제 처리" in passage["text"] and "소개" not in passage["text"]
        assert passage["text"] == markdown[slice(*passage["char_range"])]
        assert page["sections_returned"] == 1
        assert "section_omission_reason" not in page
        assert response["limits"]["decision_section_filter_omitted_pages_count"] == 0
        assert not response["unverified_excerpts"]
    finally:
        await service.aclose()
