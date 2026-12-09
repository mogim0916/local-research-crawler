"""Independent development outcomes for soft retrieval and honest evidence.

These synthetic inputs are not held-out cases or a semantic accuracy benchmark.
"""

import copy
import unicodedata

import pytest

from local_crawler.query_intent import (build_query_plan, evaluate_document_alignment,
    first_query_match_position, intent_diagnostics, rank_web_candidates, section_alignment)


def document(title, body, **extra):
    return {"title": title, "markdown": body, **extra}


def test_partial_unread_metadata_remains_readable_but_full_topic_ranks_first():
    plan = build_query_plan("악기 조율")
    candidates = [
        {"url": "https://source.example/one", "title": "악기 보관", "snippet": ""},
        {"url": "https://source.example/two", "title": "악기 조율", "snippet": "현과 음정을 맞추는 절차"},
    ]
    original = copy.deepcopy(candidates)
    ordered, _ = rank_web_candidates(candidates, plan)
    assert ordered[0]["url"].endswith("two")
    assert all(row["intent_alignment"]["eligible"] for row in ordered)
    assert candidates == original


def test_missing_must_phrase_in_empty_snippet_is_not_a_body_verdict():
    plan = build_query_plan("악기 조율", must_include=["온도 조건"])
    rows, _ = rank_web_candidates([{"url": "https://source.example/guide", "title": "조율 기록", "snippet": ""}], plan)
    assert rows[0]["intent_alignment"]["eligible"]
    assert rows[0]["intent_alignment"]["missing_must_include"] == ["온도 조건"]
    aligned = evaluate_document_alignment(document("악기 조율", "악기 조율의 온도 조건과 음정을 기록합니다."), plan)
    assert aligned["eligible"]


def test_korean_document_topic_denial_is_not_positive_topic_evidence():
    plan = build_query_plan("도시 생태")
    page = document("도시 생태", "# 도시 생태\n이 안내는 도시 생태를 설명하지 않습니다. 휴대용 조명 설치법을 안내합니다.")
    result = evaluate_document_alignment(page, plan)
    assert not result["eligible"] or result["support_level"] == "weak_unverified"
    assert result["level"] != "strong"


def test_english_topic_noncoverage_does_not_turn_a_matching_heading_into_body_support():
    plan = build_query_plan("rainfall model")
    result = evaluate_document_alignment(document("Rainfall model", "# Rainfall model\nThis page does not cover rainfall model design. It lists packaging labels."), plan)
    assert not result["eligible"] or result["support_level"] == "weak_unverified"
    assert result["level"] != "strong"


def test_ordinary_english_factual_negation_remains_readable_evidence():
    plan = build_query_plan("patch modifiers")
    text = "Patch modifiers do not stack. The optional patch modifier is not enabled by default."
    page = document("Patch modifiers", text)
    result = evaluate_document_alignment(page, plan)
    assert result["eligible"] and not result["denied_only_terms"]
    assert section_alignment(text, ["Patch modifiers"], plan, result)["eligible"]
    assert page["markdown"] == text


def test_ordinary_korean_fact_negation_is_not_a_denial_of_the_requested_topic():
    plan = build_query_plan("칼날 자세")
    text = "칼날 자세는 흐트러지지 않는 균형을 기준으로 합니다. 칼날의 방향은 반대로 돌려 놓지 않습니다."
    result = evaluate_document_alignment(document("칼날 자세", text), plan)
    assert result["eligible"] and not result["denied_only_terms"]
    assert section_alignment(text, ["자세"], plan, result)["eligible"]


def test_affirmative_definition_after_comparison_retains_its_actual_subject():
    plan = build_query_plan("발효 미생물", exclude_terms=["식품 부패"])
    text = "여기서 발효는 식품 부패가 아니라 미생물의 조절된 변화입니다. 미생물이 발효에 관여합니다."
    result = evaluate_document_alignment(document("발효와 미생물", text), plan)
    assert result["eligible"] and result["contrastive_mention"]
    assert section_alignment(text, ["정의"], plan, result)["eligible"]


def test_single_incidental_exclusion_is_consistently_kept_at_document_and_section_levels():
    plan = build_query_plan("악기 조율", exclude_terms=["관광"])
    clean = "악기 조율은 기준 음정에 맞춰 현의 장력을 조절하는 절차입니다."
    text = clean + " 부록에는 관광 안내소의 연락처도 한 번 실려 있습니다."
    result = evaluate_document_alignment(document("악기 조율", text), plan)
    assert result["eligible"]
    section = section_alignment(text, ["조율 절차"], plan, result, token_count=30)
    clean_section = section_alignment(clean, ["조율 절차"], plan, result, token_count=30)
    assert section["eligible"]
    assert section["score_multiplier"] < clean_section["score_multiplier"]


def test_dominant_unprotected_excluded_topic_is_not_rescued_by_one_generic_core_word():
    plan = build_query_plan("악기 조율", exclude_terms=["관광"])
    text = "악기 전시 관광 예약과 관광 요금, 관광 일정만 안내합니다."
    result = evaluate_document_alignment(document("관광 안내", text), plan)
    assert not result["eligible"]
    good = evaluate_document_alignment(document("악기 조율", "악기 조율은 현의 장력을 조절합니다."), plan)
    assert not section_alignment(text, ["일정"], plan, good)["eligible"]


def test_bare_name_with_film_context_and_unknown_tourism_schema_remains_unverified():
    plan = build_query_plan("곡성", context="영화 연출", entity_type="film_tv")
    result = evaluate_document_alignment(document("곡성군", "곡성군 여행 일정과 숙박 교통을 안내합니다."), plan)
    assert not result["eligible"] or result["support_level"] == "weak_unverified"
    assert result["level"] != "strong"


def test_even_strong_lexical_support_requires_the_caller_to_verify_meaning():
    plan = build_query_plan("악기 조율")
    result = evaluate_document_alignment(document("악기 조율", "악기 조율은 음정을 맞추는 절차입니다."), plan)
    diagnostic = intent_diagnostics(plan, [], [result])
    assert result["eligible"]
    assert result["semantic_truth_verified"] is False
    assert diagnostic["caller_handoff"]["semantic_truth_verified"] is False
    assert diagnostic["caller_handoff"]["verification_required"] is True
    assert diagnostic["caller_handoff"]["action_hint"]


def test_two_of_three_positive_concepts_can_be_returned_with_weak_support():
    plan = build_query_plan("악기 조율 역사")
    result = evaluate_document_alignment(document("작업 기록", "악기 조율은 현의 장력을 조절하는 절차입니다."), plan)
    assert result["eligible"]
    assert result["support_level"] == "weak_unverified"
    assert "역사" in result["missing_terms"]


def test_a_missing_relative_first_modifier_does_not_hard_anchor_a_long_question():
    plan = build_query_plan("최근 악기 조율 방법")
    result = evaluate_document_alignment(document("작업 기록", "악기 조율 방법은 기준음과 현의 장력을 확인하는 것입니다."), plan)
    assert result["eligible"] and "최근" in result["missing_terms"]


@pytest.mark.parametrize("query,text", [
    ("도시 생태 알려주세요", "도시 생태는 생물과 환경의 관계를 다룹니다."),
    ("도시 생태의 정의는 무엇인가", "도시 생태는 생물과 환경의 관계입니다."),
    ("도시 공원이란 뭐야", "도시 공원은 주민의 휴식 공간입니다."),
])
def test_normal_request_words_are_not_required_body_concepts(query, text):
    plan = build_query_plan(query)
    result = evaluate_document_alignment(document("설명", text), plan)
    assert result["eligible"]
    assert not any(term in plan.core_terms for term in ("알려주세요", "무엇인가", "뭐야", "정의는"))


def test_english_possessive_question_does_not_require_a_phantom_s_concept():
    plan = build_query_plan("What's Mozart's symphony?")
    result = evaluate_document_alignment(document("Mozart", "Mozart composed many symphonies."), plan)
    assert result["eligible"]
    assert "s" not in plan.core_terms


def test_latin_name_with_a_korean_particle_can_match_the_original_name():
    plan = build_query_plan("OpenAI의 약관")
    result = evaluate_document_alignment(document("OpenAI 약관", "OpenAI 서비스 약관과 이용 조건을 안내합니다."), plan)
    assert result["eligible"]


def test_academic_year_is_one_concept_and_does_not_require_a_separate_year_suffix():
    query = "2027학년도 입학 조건"
    plan = build_query_plan(query)
    result = evaluate_document_alignment(document("입학 조건", "2027 입학 조건과 제출 서류입니다."), plan)
    assert result["eligible"] and len(plan.core_terms) == 3
    assert "학년도" not in plan.core_terms and plan.raw_query == query


def test_quoted_identifier_survives_a_preceding_possessive_and_grammar_filter():
    plan = build_query_plan("How do I use Python's 'is' operator?")
    result = evaluate_document_alignment(document("Python identity", "The Python is operator tests object identity."), plan)
    assert result["eligible"] and "is" in plan.core_terms and "s" not in plan.core_terms


def test_nfd_indexing_leaves_the_actual_source_and_query_unchanged():
    query = unicodedata.normalize("NFD", "도시 생태의 정의는 무엇인가")
    text = unicodedata.normalize("NFD", "머리말입니다. 도시 생태는 생물과 환경의 관계입니다.")
    page = document("설명", text)
    before = copy.deepcopy(page)
    plan = build_query_plan(query)
    result = evaluate_document_alignment(page, plan)
    assert result["eligible"] and page == before and plan.raw_query == query
    assert first_query_match_position(text, plan) == text.index(unicodedata.normalize("NFD", "도시"))
@pytest.mark.parametrize("query,text", [
    ("千と千尋の神隠し 原作 監督 宮﨑", "千と千尋の神隠し 原作・脚本・監督 宮﨑 駿"),
    ("الثقافة تاريخ الفن", "الثقافة تاريخ الفن"),
    ("Искусство история культура", "Искусство история культура"),
    ("藝術 歷史 文化", "藝術 歷史 文化"),
])
def test_non_latin_non_hangul_concepts_are_not_mistaken_for_numbers(query, text):
    result = evaluate_document_alignment({"title": query, "markdown": text}, build_query_plan(query))
    assert result["eligible"] and not result["missing_terms"]


