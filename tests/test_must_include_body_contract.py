"""Synthetic checks for positive, document-wide must_include evidence."""

import copy
import hashlib
import json
import unicodedata

import httpx
import pytest

from local_crawler.query_intent import (
    build_query_plan,
    evaluate_document_alignment,
    rank_web_candidates,
    section_alignment,
    select_candidates_for_read,
)
from test_decision_rerank import _make_service


QUERY = "회피 타이밍"
TERM = "스태미나"
BODY = "# 경비대 전투\n\n회피 타이밍에 따른 이동 거리와 반격 방법을 설명합니다."
URL = "https://combat.example.test/guide.html"
DATA_URL = "https://combat.example.test/metadata.html"


_TITLE_ONLY_HTML = (
    '<!DOCTYPE html><html><head><meta name="citation_title" content="스태미나 전투 안내"></head>'
    "<body><main><h1>경비대 전투</h1><p>회피 타이밍에 따른 이동 거리와 반격 방법을 설명합니다. "
    "회피 타이밍을 확인할 때는 경비대의 공격을 기다렸다가 옆으로 이동합니다. "
    "연습 단계에서는 경비대의 움직임을 관찰하며 각 공격 사이에 반격을 시도할 수 있습니다."
    "</p></main></body></html>"
)


@pytest.mark.parametrize(("must", "mention"), [
    pytest.param(TERM, "스태미나 소비량도 설명합니다.", id="m1-positive-body"),
    pytest.param(TERM, "사용자 안내에 “스태미나”라는 표기가 있습니다.", id="m8-source-quote"),
    pytest.param("1M", "회피 실험 횟수는 1,000,000 회입니다.", id="m9-numeric"),
    pytest.param("stamina", "The STAMINA cost is 12.5%.", id="m10-english-case"),
    pytest.param("スタミナ", "スタミナの消費量を記録しました。", id="m10-japanese"),
    pytest.param(TERM, unicodedata.normalize("NFD", "스태미나 소비량입니다."), id="m10-nfd-korean"),
    pytest.param("사회운동", "사회 운동을 주제로 한 예제입니다.", id="m12-korean-spacing"),
])
def test_positive_required_mentions_preserve_source_and_plan(must, mention):
    page = {"title": "경비대 전투", "markdown": f"{BODY}\n\n{mention}"}
    original = copy.deepcopy(page)
    plan = build_query_plan(QUERY, must_include=[must])
    alignment = evaluate_document_alignment(page, plan)
    assert alignment["eligible"], alignment
    assert alignment["missing_must_include"] == []
    assert plan.must_include == (must,)
    assert page == original


@pytest.mark.parametrize(("must", "mention"), [
    ('"스태미나"', "스태미나 소비량도 설명합니다."),
    ("“사회 운동”", "사회 운동을 주제로 한 예제입니다."),
    ('"1M"', "회피 실험 횟수는 1,000,000 회입니다."),
])
def test_m7_quoted_required_term_matches_without_source_quotes(must, mention):
    plan = build_query_plan(QUERY, must_include=[must])
    alignment = evaluate_document_alignment({"markdown": f"{BODY}\n\n{mention}"}, plan)
    assert alignment["eligible"], alignment
    assert plan.as_dict()["must_include"] == [must]
    absent = evaluate_document_alignment({"markdown": BODY}, plan)
    assert absent["missing_must_include"] == [must]


@pytest.mark.parametrize(("must", "fields", "body"), [
    pytest.param(TERM, {"title": TERM}, BODY, id="m2-title-only"),
    pytest.param(TERM, {"snippet": TERM}, BODY, id="m3-snippet"),
    pytest.param(TERM, {"url": f"https://combat.example.test/{TERM}"}, BODY, id="m3-url"),
    pytest.param(TERM, {"structured_metadata": {"description": TERM}}, BODY, id="m3-structured"),
    pytest.param(TERM, {}, BODY, id="m4-absent"),
    pytest.param("1M", {"title": "1M"}, BODY, id="m9-numeric-title"),
    pytest.param("stamina", {"title": "STAMINA"}, BODY, id="m10-english-title"),
    pytest.param(TERM, {"title": TERM}, f"{BODY}\n\n이 문서는 스태미나를 다루지 않습니다.", id="m11-denial"),
])
def test_required_term_must_appear_positively_in_body(must, fields, body):
    plan = build_query_plan(QUERY, must_include=[must])
    alignment = evaluate_document_alignment({"markdown": body, **fields}, plan)
    assert alignment["eligible"] is False, alignment
    assert alignment["support_level"] == "mismatch"
    assert alignment["reason"] == "missing_must_include"
    assert alignment["missing_must_include"] == [must]


def test_m5_body_heading_counts_for_required_term():
    page = {"title": "전투 안내", "markdown": f"# {TERM}\n\n회피 타이밍에 따라 옆으로 이동합니다."}
    alignment = evaluate_document_alignment(page, build_query_plan(QUERY, must_include=[TERM]))
    assert alignment["eligible"], alignment
    assert alignment["missing_must_include"] == []


def test_m6_selected_passage_does_not_need_to_repeat_document_requirement():
    selected = "회피 타이밍에 맞춰 옆으로 이동하면 반격할 수 있습니다."
    plan = build_query_plan(QUERY, must_include=[TERM])
    alignment = evaluate_document_alignment(
        {"markdown": f"스태미나를 먼저 확인합니다.\n\n경비대의 움직임을 관찰합니다.\n\n{selected}"}, plan,
    )
    assert alignment["eligible"], alignment
    assert section_alignment(selected, [], plan, alignment)["eligible"]
    assert TERM not in selected


def test_m11_required_body_term_does_not_override_entity_conflict():
    plan = build_query_plan(QUERY, must_include=[TERM], entity_type="game")
    page = {"markdown": f"{BODY}\n\n스태미나 소모를 설명합니다.", "structured_metadata": {"@type": ["Movie"]}}
    alignment = evaluate_document_alignment(page, plan)
    assert alignment["missing_must_include"] == []
    assert alignment["entity_signal"]["match"] == "conflict"
    assert alignment["support_level"] == "weak_unverified"


@pytest.mark.parametrize(("must", "snippet"), [
    pytest.param(TERM, TERM, id="bare"),
    pytest.param(f'"{TERM}"', TERM, id="double-quoted"),
    pytest.param(f"'{TERM}'", TERM, id="single-quoted"),
    pytest.param(f"“{TERM}”", TERM, id="curly-quoted"),
    pytest.param(f"‘{TERM}’", f"“{TERM}” 소비량 안내", id="quoted-source"),
])
def test_m15_unread_candidates_keep_soft_must_rank(must, snippet):
    entries = [
        {"url": "https://combat.example.test/first", "title": QUERY},
        {"url": "https://combat.example.test/second", "title": QUERY, "snippet": snippet},
    ]
    plan = build_query_plan(QUERY, must_include=[must])
    ranked, _ = rank_web_candidates(entries, plan)
    assert [row["url"] for row in ranked] == [entries[1]["url"], entries[0]["url"]]
    assert [row["intent_alignment"]["missing_must_include"] for row in ranked] == [[], [must]]
    assert all(row["intent_alignment"]["metadata_is_body_evidence"] is False for row in ranked)
    assert plan.as_dict()["must_include"] == [must]

    alignment = evaluate_document_alignment({**entries[1], "markdown": BODY}, plan)
    assert alignment["reason"] == "missing_must_include"
    assert alignment["missing_must_include"] == [must]


@pytest.mark.parametrize("must", [TERM, f'"{TERM}"'])
def test_m15_present_required_term_preserves_partial_read_slot(must):
    entries = [
        {"url": "https://combat.example.test/partial", "title": "회피",
         "snippet": "경비대 관찰 기록과 보조 기술 설명입니다. " * 5 + TERM},
        {"url": "https://combat.example.test/strong", "title": QUERY},
        {"url": "https://combat.example.test/other", "title": "경비대 기록"},
    ]
    ranked, _ = rank_web_candidates(entries, build_query_plan(QUERY, must_include=[must]))
    partial = next(row for row in ranked if row["url"] == entries[0]["url"])
    assert partial["intent_alignment"]["matched_terms"] == ["회피"]
    assert partial["meta_tier"] == "neutral_meta"
    selected = select_candidates_for_read(ranked, max_pages=2)
    assert [row["url"] for row in selected] == [entries[1]["url"], entries[0]["url"]]


async def test_m3b_metadata_observation_cannot_satisfy_required_body_term(tmp_path):
    html = """<html><head>
        <meta property="og:title" content="회피 타이밍">
        <meta property="og:description" content="스태미나 소비량 안내">
        </head><body></body></html>"""
    pages = {DATA_URL: {"title": QUERY, "markdown": html, "mime": "text/html"}}
    service = _make_service(tmp_path, pages, decisions_api=False, openai_api_key="")
    try:
        result = await service.research_web(QUERY, must_include=[TERM])
        (page,) = result["pages"]
        assert page["evidence_kind"] == "metadata_observation"
        assert page["quality"]["body_usable"] is False
        assert TERM not in page["title"]
        assert page["intent_alignment"]["missing_must_include"] == [TERM], page
        assert page["intent_alignment"]["eligible"] is False
        assert page["archive_saved"] is False
        assert service.archive.get(DATA_URL, 3600) is None
        assert result["sections"] == result["unverified_excerpts"] == []
    finally:
        await service.aclose()


def _positive_transport(submissions):
    def handler(request):
        body = json.loads(request.content)
        data = body["input"][1]["content"][1]["data"]
        submissions.append(data)
        answers = []
        ratings = {
            "score": {"score": 3.0, "confidence": 1.0},
            "choice": {"choice": "same_sense_relevant", "confidence": 1.0},
            "predicate": {"probability": 1.0},
        }
        for question in body["questions"]:
            kind = question["type"]
            answers.append({"type": kind, "name": question["name"], **ratings[kind]})
        return httpx.Response(200, json={"answers": answers})

    return handler


@pytest.mark.parametrize("mode", ["web_discovery", "direct_urls", "query_docs"])
async def test_m2_m13_m14_title_only_hard_gate_through_normal_entry_points(tmp_path, mode):
    positive_url = URL.replace("guide.html", "positive.html")
    pages = {
        URL: {"title": "스태미나 전투 안내", "markdown": _TITLE_ONLY_HTML, "mime": "text/html"},
        positive_url: {"title": QUERY, "markdown": f"{BODY}\n\n스태미나 소비량도 설명합니다."},
    }
    submissions = []
    service = _make_service(tmp_path, pages, decision_transport=_positive_transport(submissions))
    try:
        if mode == "query_docs":
            result = await service.query_docs(
                QUERY, root_url="https://combat.example.test/", urls=[URL], must_include=[TERM],
            )
            assert result["sections"] == []
            assert submissions == []
        else:
            scope = {"urls": [URL]} if mode == "direct_urls" else {}
            result = await service.research_web(QUERY, must_include=[TERM], **scope)
            page = next(row for row in result["pages"] if row["url"] == URL)
            assert TERM in page["title"]
            assert all(section["url"] != URL for section in result["sections"])
            assert all(excerpt["url"] != URL for excerpt in result["unverified_excerpts"])
            assert page["intent_alignment"]["support_level"] == "mismatch"
            assert page["archive_saved"] is (mode == "direct_urls")
            submitted_documents = [item["url"] for data in submissions for item in data.get("documents", [])]
            if mode == "web_discovery":
                assert submitted_documents == [positive_url]
                assert {section["url"] for section in result["sections"]} == {positive_url}
            else:
                assert submitted_documents == []
            archived = service.archive.get(URL, 3600)
            if mode == "direct_urls":
                assert TERM not in archived["markdown"]
                assert service.originals.read(archived["original"]) == _TITLE_ONLY_HTML.encode("utf-8")
                assert page["raw_sha256"] == hashlib.sha256(_TITLE_ONLY_HTML.encode("utf-8")).hexdigest()
            else:
                assert archived is None
        rejected = [row["reason"] for row in result["rejected_pages"] if row["url"] == URL]
        assert rejected == ["missing_must_include"]
    finally:
        await service.aclose()
