"""Development-only lexical contracts; no held-out inputs or semantic labels."""

import copy
from dataclasses import FrozenInstanceError
import json

import pytest

from local_crawler.query_intent import (build_query_plan, evaluate_document_alignment,
    intent_diagnostics, rank_web_candidates, section_alignment)


def candidate(title, snippet="", **extra):
    return {"url": "https://source.example.test/record", "title": title, "snippet": snippet, **extra}


def page(title, text, *types):
    return {"title": title, "markdown": text, "structured_metadata": {"@type": list(types)}}


def test_query_plan_is_frozen_raw_query_is_preserved_and_context_enriches_explicit_bare():
    query = "곡성"
    plan = build_query_plan(query, context="2016 영화 나홍진", entity_type="film_tv")
    assert plan.raw_query == query and plan.clarity == "explicit"
    assert plan.provider_query == "곡성 2016 영화"
    assert plan.core_terms == ("곡성",) and plan.context_terms == ("2016", "영화", "나홍진")
    with pytest.raises(FrozenInstanceError):
        plan.clarity = "changed"
    value = plan.as_dict()
    value["core_terms"].append("mutation")
    assert plan.core_terms == ("곡성",)


def test_context_does_not_shorten_or_replace_multiterm_provider_query():
    query = "사회 운동의 역사 관련 기록"
    assert build_query_plan(query, context="시민 참여").provider_query == query
    assert build_query_plan("운동", must_include=["사회 운동"]).provider_query.startswith("운동 사회")


@pytest.mark.parametrize("kwargs", [
    {"context": "a" * 201}, {"context": ""}, {"context": "bad\nline"},
    {"context": "bad\u202evalue"}, {"must_include": ["x"] * 7},
    {"exclude_terms": ["x"] * 9}, {"must_include": ["a" * 81]},
    {"exclude_terms": ["\ud800"]}, {"must_include": "word"},
    {"entity_type": "unknown"}, {"scoped": 1}, {"tokens": "word"},
    {"must_include": []}, {"exclude_terms": []}, {"must_include": ("word",)},
])
def test_query_plan_validates_bounded_hints_and_unicode(kwargs):
    with pytest.raises(ValueError):
        build_query_plan("질의", **kwargs)


def test_query_plan_bounds_and_supplied_tokens_do_not_import_a_ranker():
    plan = build_query_plan("단어 " * 100, context=" ".join(f"context{n}" for n in range(20)),
                            tokens=[f"token{n}" for n in range(100)])
    assert len(plan.core_terms) == 32 and len(plan.core_phrases) <= 8 and len(plan.context_terms) == 8
    numeric = build_query_plan("1M", tokens=["1m", "1000000"])
    assert len(numeric.core_terms) == 1
    assert build_query_plan('"사회 운동"').clarity == "explicit"
    assert build_query_plan("운동", scoped=True).clarity == "explicit"


def test_natural_query_newlines_and_tabs_are_preserved_without_allowing_other_controls():
    query = "사회\n운동\t기록"
    plan = build_query_plan(query)
    assert plan.raw_query == query and plan.provider_query == query
    assert plan.core_terms == ("사회", "운동", "기록")
    with pytest.raises(ValueError):
        build_query_plan("사회\x00운동")


def test_two_term_partial_candidates_are_skipped_before_reading_full_candidate():
    plan = build_query_plan("사회 운동")
    rows = [candidate("랫 풀 다운 운동", "운동을 반복하는 신체 활동 안내" * 10),
            candidate("상체 운동", "근육 운동을 하는 방법" * 10),
            candidate("한국 사회 운동의 역사", "시민 참여 기록")]
    original = copy.deepcopy(rows)
    ordered, summary = rank_web_candidates(rows, plan)
    assert ordered[0]["title"] == "한국 사회 운동의 역사"
    assert summary["eligible"] == 1 and summary["skipped_partial_term"] == 2
    assert all(not row["intent_alignment"]["eligible"] for row in ordered[1:])
    assert rows == original


def test_sparse_metadata_allows_one_probe_but_rich_partial_does_not():
    plan = build_query_plan("사회 운동")
    ordered, summary = rank_web_candidates([
        candidate("1987년 운동 기록"), candidate("다른 운동 기록"),
        candidate("운동 자료", "운동 정보가 자세하게 제공된 문서입니다. " * 10)], plan)
    assert summary["eligible"] == summary["probes"] == 1
    assert ordered[0]["intent_alignment"]["reason"] == "sparse_metadata_probe"


def test_must_include_sparse_probe_does_not_discard_unseen_body_and_full_must_ranks_first():
    plan = build_query_plan("곡성", must_include=["영화"])
    ordered, summary = rank_web_candidates([candidate("곡성 기록"), candidate("곡성 영화", "출연 정보")], plan)
    assert ordered[0]["title"] == "곡성 영화"
    assert all(row["intent_alignment"]["eligible"] for row in ordered)
    assert summary["probes"] == 1


def test_long_natural_query_uses_quorum_and_candidate_ties_keep_provider_order():
    plan = build_query_plan("시민 사회 운동 역사 참여 기록 설명")
    rows = [candidate("시민 사회 운동", "기록"), candidate("시민 사회 운동", "기록")]
    rows[0]["provider_marker"], rows[1]["provider_marker"] = "first", "second"
    ordered, _ = rank_web_candidates(rows, plan)
    assert [row["provider_marker"] for row in ordered] == ["first", "second"]
    assert all(row["intent_alignment"]["eligible"] for row in ordered)
    assert evaluate_document_alignment(page("시민 참여", "시민 사회 운동의 기록"), plan)["eligible"]


def test_generated_met_candidate_is_exempt_from_unread_metadata_filter():
    plan = build_query_plan("반 고흐", must_include=["유화"], exclude_terms=["복제"])
    ordered, _ = rank_web_candidates([candidate("Object 123 복제", title_generated=True)], plan)
    assert ordered[0]["intent_alignment"]["eligible"]
    assert ordered[0]["intent_alignment"]["reason"] == "generated_metadata_probe"


@pytest.mark.parametrize("document,reason", [
    (page("랫 풀 다운 운동", "운동으로 등 근육을 훈련한다."), "partial_term_only"),
    (page("사회 운동", "랫 풀 다운은 등 근육을 훈련한다."), "metadata_only_match"),
])
def test_read_document_rejects_partial_terms_and_metadata_only_false_positive(document, reason):
    result = evaluate_document_alignment(document, build_query_plan("사회 운동"))
    assert not result["eligible"] and result["reason"] == reason


def test_body_phrase_and_title_context_preserve_legitimate_recall():
    plan = build_query_plan("사회 운동")
    body = evaluate_document_alignment(page("1987년 기록", "이 시기는 시민 사회 운동의 전환점이었다."), plan)
    title = evaluate_document_alignment(page("한국 사회 운동사", "이 운동은 전국으로 확산되었다."), plan)
    assert body["eligible"] and body["level"] == "strong" and body["reason"] == "phrase_match"
    assert title["eligible"] and title["level"] == "strong" and title["reason"] == "title_context"
    section = section_alignment("이 운동은 전국으로 확산되었다.", ["1987년 전개"], plan, title, token_count=30)
    assert section["eligible"] and section["score_multiplier"] == .7


def test_nonadjacent_cooccurrence_is_weaker_than_a_body_phrase():
    plan = build_query_plan("사회 운동")
    weak = evaluate_document_alignment(page("상호작용 안내", "사회적 교류를 설명한다. " + "기록 " * 80 + "운동으로 몸을 움직인다."), plan)
    strong = evaluate_document_alignment(page("기록", "사회 운동의 전개를 설명한다."), plan)
    assert weak["level"] == "weak" and weak["reason"] == "weak_nonadjacent_context"
    assert strong["score"] > weak["score"]


def test_exclusions_are_local_comparison_heuristics_not_global_word_bans():
    plan = build_query_plan("사회 운동", exclude_terms=["헬스", "랫 풀 다운"])
    text = "신체 운동(헬스, 랫 풀 다운)이 아닌 사회 운동의 정의를 설명한다."
    result = evaluate_document_alignment(page("개념 비교", text), plan)
    assert result["eligible"] and result["contrastive_mention"] and result["level"] == "strong"
    rejected = evaluate_document_alignment(page("헬스 운동", "사회적 교류도 언급하지만 헬스 운동 방법을 설명한다."), plan)
    assert not rejected["eligible"] and rejected["reason"] == "excluded_by_intent"
    assert text == "신체 운동(헬스, 랫 풀 다운)이 아닌 사회 운동의 정의를 설명한다."


@pytest.mark.parametrize("query", ["사회운동", "사회 운동"])
def test_negative_definition_preserves_the_original_diagnostic_comparison(query):
    text = "이 글의 운동은 랫풀다운 같은 신체 운동을 뜻하지 않습니다. 시민 사회 운동의 참여와 연대를 설명합니다."
    plan = build_query_plan(query, exclude_terms=["랫풀다운"])
    result = evaluate_document_alignment(page("운동의 정의 비교", text), plan)
    assert result["eligible"] and result["contrastive_mention"]
    assert text.endswith("시민 사회 운동의 참여와 연대를 설명합니다.")


def test_must_phrases_are_and_conditions_on_actual_title_and_body():
    plan = build_query_plan("곡성", must_include=["곡성", "영화"])
    assert evaluate_document_alignment(page("곡성", "이 영화의 연출을 설명한다."), plan)["eligible"]
    result = evaluate_document_alignment(page("곡성", "지역 여행 정보입니다."), plan)
    assert not result["eligible"] and result["missing_must_include"] == ["영화"]


@pytest.mark.parametrize("query,text", [
    ("랫 풀 다운 등 운동", "랫 풀 다운은 등 운동의 한 방법이다."),
    ("상체 근력 운동 루틴", "상체 근력 운동 루틴과 휴식 조건을 설명한다."),
])
def test_normal_physical_exercise_is_not_a_blacklisted_sense(query, text):
    plan = build_query_plan(query)
    result = evaluate_document_alignment(page(query, text), plan)
    assert result["eligible"] and result["level"] == "strong"
    assert not intent_diagnostics(plan, [candidate(query)], [result])["clarification_needed"]


@pytest.mark.parametrize("query,context,preferred,other", [
    ("곡성", "2016 영화", page("곡성", "2016 영화의 제작 기록", "Movie"), page("곡성군", "전남 여행 기록", "Place")),
    ("다크", "독일 드라마", page("다크", "독일 드라마 제작 기록", "TVSeries"), page("다크 모드", "UI 설정 안내", "SoftwareApplication")),
    ("듄", "원작 소설", page("듄", "원작 소설의 구성", "Book"), page("듄", "게임 플레이 기록", "VideoGame")),
    ("체리필터", "밴드 음악", page("체리필터", "밴드 음악 제작 기록", "MusicGroup"), page("체리필터", "필터 제품 정보", "Product")),
])
def test_context_soft_scores_cultural_senses_without_declaring_semantic_truth(query, context, preferred, other):
    plan = build_query_plan(query, context=context)
    first, second = evaluate_document_alignment(preferred, plan), evaluate_document_alignment(other, plan)
    assert first["eligible"] and first["score"] > second["score"]


def test_entity_types_are_soft_even_for_mixed_film_and_place():
    plan = build_query_plan("곡성", entity_type="film_tv")
    mixed = evaluate_document_alignment(page("곡성", "곡성의 영화와 지역을 비교한다.", "Movie", "Place"), plan)
    place = evaluate_document_alignment(page("곡성", "곡성의 여행 정보를 설명한다.", "Place"), plan)
    assert mixed["eligible"] and place["eligible"]
    assert mixed["entity_signal"]["match"] == "mixed" and place["entity_signal"]["match"] == "conflict"
    assert mixed["score"] > place["score"]


def test_short_section_noise_is_dampened_and_protected_tables_are_exempt():
    plan = build_query_plan("지역균형 지원 자격")
    document = evaluate_document_alignment(page("지역균형 지원 자격", "지역균형 지원 자격과 조건을 설명한다."), plan)
    normal = section_alignment("지원 자격", ["연락처"], plan, document, token_count=2)
    protected = section_alignment("지원 자격", ["표"], plan, document, token_count=2, protected=True)
    assert normal["eligible"] and protected["eligible"]
    assert normal["score_multiplier"] < protected["score_multiplier"]
    assert not section_alignment("다른 내용", [], plan, document)["eligible"]


def test_no_core_terms_is_indeterminate_and_does_not_crash():
    plan = build_query_plan("설명", tokens=[])
    document = evaluate_document_alignment(page("제목", "내용"), plan)
    assert document["eligible"] and document["level"] == "weak"
    assert section_alignment("내용", [], plan, document)["eligible"]


def test_all_grammar_tokens_preserve_standalone_technical_identifiers():
    assert build_query_plan("is", tokens=["is"]).core_terms == ("is",)
    assert build_query_plan("and or", tokens=["and", "or"]).core_terms == ("and", "or")


def test_later_bounded_cooccurrence_is_not_hidden_by_first_distant_mentions():
    plan = build_query_plan("사회 운동")
    text = "사회" + "기록 " * 100 + "운동" + "설명 " * 100 + "사회와 운동을 함께 논의한다."
    result = evaluate_document_alignment(page("자료", text), plan)
    assert result["eligible"] and result["level"] == "medium"
    assert result["reason"] != "weak_nonadjacent_context"


def test_section_context_and_soft_entity_bonus_outweigh_repeated_bare_name():
    plan = build_query_plan("곡성", context="2016 영화", entity_type="film_tv")
    film_text = "곡성 2016 영화 제작 기록과 주요 조건을 설명합니다."
    place_text = "곡성 " * 30 + "지역 여행 안내입니다."
    film = evaluate_document_alignment(page("곡성", film_text, "Movie"), plan)
    place = evaluate_document_alignment(page("곡성군", place_text, "Place"), plan)
    aligned = section_alignment(film_text, ["제작 기록"], plan, film, token_count=30)
    other = section_alignment(place_text, ["지역 여행"], plan, place, token_count=30)
    # Simulated saturated lexical baselines favour repetition before intent.
    film_score = 1.0 * aligned["score_multiplier"] + aligned["score_bonus"]
    place_score = 2.0 * other["score_multiplier"] + other["score_bonus"]
    assert film_score > place_score
    assert other["eligible"]  # Entity type remains a soft signal.


def test_bare_context_is_unspecified_and_dispersion_is_observed_not_invented():
    plan = build_query_plan("곡성")
    alignments = [evaluate_document_alignment(page("곡성", "곡성의 영화 기록", "Movie"), plan),
                  evaluate_document_alignment(page("곡성", "곡성의 지역 기록", "Place"), plan)]
    diagnostic = intent_diagnostics(plan, [candidate("곡성 영화"), candidate("곡성 여행")], alignments)
    assert diagnostic["context_needed"] and diagnostic["clarification_needed"]
    assert diagnostic["alignment_confidence"] == "low" and len(diagnostic["observed_senses"]) == 2
    uniform = intent_diagnostics(plan, [candidate("곡성 영화")], [alignments[0]])
    assert uniform["context_needed"] and not uniform["clarification_needed"]
    assert "not semantic truth" in diagnostic["note"]
    assert len(json.dumps(diagnostic, ensure_ascii=False).encode()) < 48 * 1024


def test_title_dispersion_requires_four_observations_and_is_bounded():
    plan = build_query_plan("밴드")
    titles = ["밴드 음악 공연", "밴드 제품 치수", "밴드 무선 주파수", "밴드 팔찌 디자인"]
    result = intent_diagnostics(plan, [candidate(title) for title in titles], [])
    assert result["clarification_needed"] and len(result["observed_senses"]) <= 4
    assert not intent_diagnostics(plan, [candidate(title) for title in titles[:3]], [])["clarification_needed"]
