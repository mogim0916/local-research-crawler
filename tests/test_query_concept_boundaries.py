"""Short Korean concept strength, retaining compounds as discoverable leads."""

import pytest

from local_crawler.query_intent import (build_query_plan, evaluate_document_alignment,
    rank_web_candidates, section_alignment)
from test_research_intent import make as make, archive_count


EXERCISE = [
    ("사회인을 위한 운동 루틴", "바쁜 사회인도 할 수 있는 등 운동으로 랫풀다운을 추천합니다."),
    ("사회적 거리두기 홈트 운동", "사회적 거리두기를 지키며 집에서 운동으로 근육을 훈련합니다."),
    ("사회생활과 운동 습관", "사회생활에 지친 몸을 위해 운동 습관과 휴식을 기록합니다."),
]


@pytest.mark.parametrize("title,body", EXERCISE)
def test_prefix_only_social_concept_cannot_certify_exercise(title, body):
    plan = build_query_plan("사회 운동")
    text = "# " + title + "\n\n" + body
    alignment = evaluate_document_alignment({"title": title, "markdown": text}, plan)
    assert alignment["eligible"] and alignment["support_level"] == "weak_unverified"
    assert alignment["weak_short_terms"] == ["사회"]
    section = section_alignment(text, [], plan, alignment)
    assert section["level"] == "weak" and section["score_bonus"] == 0
    rows, _ = rank_web_candidates([{"url": "https://example.test/workout", "title": title, "snippet": body}], plan)
    assert rows[0]["meta_tier"] != "strong_meta"


@pytest.mark.parametrize("title,body", EXERCISE)
async def test_discovered_prefix_only_exercise_is_not_auto_archived(make, title, body):
    service = make([("workout", title, "# " + title + "\n\n" + body)])
    result = await service.research_web("사회 운동")
    assert result["intent_diagnostics"]["alignment_confidence"] != "high"
    assert not result["pages"][0]["archive_saved"] and archive_count(service) == 0
    assert result["pages"][0]["intent_alignment"]["support_level"] == "weak_unverified"


@pytest.mark.parametrize("query,body", [
    ("사회 운동", "사회 운동은 시민의 집합행동이다."),
    ("사회 운동", "시민사회운동은 권리와 제도 변화를 요구한다."),
    ("사회 운동", "사회 운동이 시작되었다."),
    ("엘든 링", "엘든링은 가상 세계를 다루는 게임이다."),
    ("등 운동", "등운동은 근육을 훈련하는 활동이다."),
    ("상체 근력 운동 루틴", "상체근력운동루틴은 휴식과 훈련을 포함한다."),
    ("사회인 운동", "사회인 운동은 바쁜 직장인의 훈련을 안내한다."),
    ("운동화 추천", "운동화 추천 정보를 용도별로 설명한다."),
    ("운동장 예약", "운동장 예약 절차를 안내한다."),
])
def test_boundaries_particles_and_complete_compact_phrases_keep_strength(query, body):
    plan = build_query_plan(query)
    result = evaluate_document_alignment({"title": "설명", "markdown": body}, plan)
    assert result["eligible"] and result["support_level"] != "weak_unverified"
    assert not result["weak_short_terms"]
    assert section_alignment(body, [], plan, result)["level"] == "strong"


def test_long_concept_infix_remains_available():
    plan = build_query_plan("학생부종합", context="전형")
    body = "학생부종합전형에서는 지원 자격과 제출 서류를 확인합니다."
    result = evaluate_document_alignment({"title": "모집 안내", "markdown": body}, plan)
    assert result["eligible"] and not result["weak_short_terms"]


def test_real_complete_social_phrase_gets_the_only_read_slot_over_prefix_noise():
    plan = build_query_plan("사회 운동")
    rows = [{"url": "https://example.test/noise", "title": EXERCISE[0][0], "snippet": EXERCISE[0][1]},
            {"url": "https://example.test/civic", "title": "사회 운동", "snippet": "사회 운동은 시민의 집합행동이다."}]
    ordered, _ = rank_web_candidates(rows, plan)
    from local_crawler.query_intent import select_candidates_for_read
    selected = select_candidates_for_read(ordered, 1)
    assert selected[0]["url"].endswith("/civic")
    assert next(row for row in ordered if row["url"].endswith("/noise"))["meta_tier"] == "demoted_meta"


@pytest.mark.parametrize("title,body", EXERCISE)
def test_short_context_prefix_cannot_resolve_a_bare_ambiguous_query(title, body):
    plan = build_query_plan("운동", context="사회 운동")
    result = evaluate_document_alignment({"title": title, "markdown": body}, plan)
    assert not result["eligible"] and result["reason"] == "unverified_bare_context"
    assert result["weak_context_terms"] == ["사회"]


def test_complete_compact_context_preserves_a_real_bare_query_definition():
    plan = build_query_plan("운동", context="사회 운동")
    result = evaluate_document_alignment({"title": "집합행동", "markdown": "사회운동은 시민의 집합행동이다."}, plan)
    assert result["eligible"] and not result["weak_context_terms"]


@pytest.mark.parametrize("suffix", ["에는", "에서는", "으로도", "에게는", "들에서", "라는", "란"])
def test_source_particle_chains_do_not_become_false_compound_prefixes(suffix):
    plan = build_query_plan("사회 운동")
    result = evaluate_document_alignment({"title": "기록", "markdown": "사회" + suffix + " 운동의 전개를 설명합니다."}, plan)
    assert result["eligible"] and not result["weak_short_terms"]
    assert result["support_level"] != "weak_unverified"


@pytest.mark.parametrize("query,text", [
    ("Don't Starve", "Don't Starve is a fictional game title in this synthetic example."),
    ("Don't Starve", "Don’t Starve is a fictional game title in this synthetic example."),
    ("Isn't Anything", "Isn’t Anything is an album title in this synthetic example."),
    ("Can't Stop", "Can't Stop is a song title in this synthetic example."),
])
def test_unquoted_negative_contraction_titles_keep_the_actual_source_word(query, text):
    plan = build_query_plan(query)
    result = evaluate_document_alignment({"title": query, "markdown": text}, plan)
    assert result["eligible"] and not result["missing_terms"]


def test_quoted_code_contraction_stays_literal():
    plan = build_query_plan('`don\'t`')
    result = evaluate_document_alignment({"title": "Keyword", "markdown": "The code token is not present."}, plan)
    assert not result["eligible"]
