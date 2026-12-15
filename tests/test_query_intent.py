"""Development-only lexical contracts; no held-out inputs or semantic labels."""

import copy
from dataclasses import FrozenInstanceError, replace
import json

import pytest

from local_crawler.query_intent import (build_query_plan, evaluate_document_alignment,
    intent_diagnostics, rank_web_candidates, section_alignment, matched_query_terms, first_query_match_position)
import unicodedata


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
    plan = build_query_plan(" ".join(f"단어{n}" for n in range(100)), context=" ".join(f"context{n}" for n in range(20)),
                            tokens=[f"token{n}" for n in range(100)])
    assert len(plan.core_terms) == 32 and len(plan.core_phrases) <= 8 and len(plan.context_terms) == 8
    numeric = build_query_plan("1M", tokens=["1m", "1000000"])
    assert len(numeric.core_terms) == 1
    assert build_query_plan('"사회 운동"').clarity == "explicit"
    assert build_query_plan("운동", scoped=True).clarity == "explicit"


def test_natural_query_newlines_and_tabs_are_preserved_without_allowing_other_controls():
    query = "사회\n운동\t기록"
    plan = build_query_plan(query)
    assert plan.raw_query == query and plan.provider_query == "사회 운동 기록"
    assert plan.provider_query_whitespace_folded
    assert plan.core_terms == ("사회", "운동", "기록")
    with pytest.raises(ValueError):
        build_query_plan("사회\x00운동")


def test_two_term_partial_metadata_is_deprioritized_without_rejecting_an_unread_body():
    plan = build_query_plan("사회 운동")
    rows = [candidate("랫 풀 다운 운동", "운동을 반복하는 신체 활동 안내" * 10),
            candidate("상체 운동", "근육 운동을 하는 방법" * 10),
            candidate("한국 사회 운동의 역사", "시민 참여 기록")]
    original = copy.deepcopy(rows)
    ordered, summary = rank_web_candidates(rows, plan)
    assert ordered[0]["title"] == "한국 사회 운동의 역사"
    assert summary["eligible"] == 3 and summary["skipped_partial_term"] == 0
    assert summary["deprioritized_partial_term"] == 2
    assert all(row["intent_alignment"]["eligible"] for row in ordered)
    assert rows == original


def test_sparse_and_rich_partial_metadata_remain_unverified_leads():
    plan = build_query_plan("사회 운동")
    ordered, summary = rank_web_candidates([
        candidate("1987년 운동 기록"), candidate("다른 운동 기록"),
        candidate("운동 자료", "운동 정보가 자세하게 제공된 문서입니다. " * 10)], plan)
    assert summary["eligible"] == 3 and summary["probes"] == 0
    assert all(not row["intent_alignment"]["metadata_is_body_evidence"] for row in ordered)


def test_must_include_sparse_probe_does_not_discard_unseen_body_and_full_must_ranks_first():
    plan = build_query_plan("곡성", must_include=["영화"])
    ordered, summary = rank_web_candidates([candidate("곡성 기록"), candidate("곡성 영화", "출연 정보")], plan)
    assert ordered[0]["title"] == "곡성 영화"
    assert all(row["intent_alignment"]["eligible"] for row in ordered)
    assert summary["eligible"] == 2 and summary["skipped_missing_must"] == 0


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
    assert not ordered[0]["intent_alignment"]["metadata_is_body_evidence"]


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
    assert weak["level"] == "weak" and weak["reason"] == "short_compound_only"
    assert weak["weak_short_terms"] == ["사회"]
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
    plan = replace(build_query_plan("설명"), core_terms=(), core_phrases=())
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
    assert not other["eligible"]  # Both explicit context and conflicting type are missing.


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


def test_title_dispersion_uses_two_distinct_observations_and_is_bounded():
    plan = build_query_plan("밴드")
    titles = ["밴드 음악 공연", "밴드 제품 치수", "밴드 무선 주파수", "밴드 팔찌 디자인"]
    result = intent_diagnostics(plan, [candidate(title) for title in titles], [])
    assert result["clarification_needed"] and len(result["observed_senses"]) <= 4
    assert intent_diagnostics(plan, [candidate(title) for title in titles[:2]], [])["clarification_needed"]
    assert not intent_diagnostics(plan, [candidate(titles[0])], [])["clarification_needed"]


def test_r2_raw_numeric_concepts_cannot_be_inflated_by_ranker_fragments():
    plan = build_query_plan("사이버펑크 2.1", tokens=["사이버펑크", "2.1", "2", "1"])
    assert plan.core_terms == ("사이버펑크", "2.1")
    assert not evaluate_document_alignment(page("Python 2.1", "Python 2.1 version 2.1 release notes"), plan)["eligible"]


def test_partial_three_core_query_cannot_certify_a_meaning_from_two_shared_words():
    plan = build_query_plan("사회 운동 역사")
    result = evaluate_document_alignment(page("근력 운동 역사", "근력 운동의 역사와 신체 활동을 설명한다."), plan)
    assert result["support_level"] == "weak_unverified"
    assert not result["semantic_truth_verified"]


@pytest.mark.parametrize("query,text", [
    ("사회 운동의 정의", "사회 운동은 시민의 집합행동이다."),
    ("엘든 링의 세계관은 어떤 신화에서 영향을 받았을까?", "엘든 링은 여러 신화의 영향을 받아 제작된 게임이다."),
    ("social movements", "A social movement is a form of collective action."),
    ("social movement", "Social movements are forms of collective action."),
    ("city histories", "A city history describes the local past."),
])
def test_r2_limited_particle_and_plural_aliases_preserve_normal_recall(query, text):
    plan = build_query_plan(query)
    assert evaluate_document_alignment(page("기록", text), plan)["eligible"]


@pytest.mark.parametrize("query,text", [
    ("Dark Souls", "Dark Soul is a different title."), ("News", "New edition"),
    ("physics", "A physic guide"), ("analysis", "analysi text"),
    ("FF14", "FF1 information"), ("v1.16", "v1.160 release"),
    ("package.options", "package.option reference"), ("--features", "--feature flag"),
    ("`classes`", "class is the exact programming identifier."),
])
def test_r2_plural_aliases_do_not_edit_names_or_technical_identifiers(query, text):
    assert not evaluate_document_alignment(page("Record", text), build_query_plan(query))["eligible"]


def test_r2_single_incidental_exclusion_does_not_ban_a_strong_document():
    plan = build_query_plan("사회 운동", exclude_terms=["신체 운동"])
    text = "다른 뜻에 대해서는 신체 운동 문서를 참고하십시오.\n" + "사회 운동은 시민의 집합행동이다.\n" * 40
    result = evaluate_document_alignment(page("사회 운동", text), plan)
    assert result["eligible"]
    excerpt = section_alignment("신체 운동의 실천과 훈련 방법을 설명합니다.", ["신체 활동"], plan, result)
    assert excerpt["eligible"] and excerpt["score_multiplier"] < .7


def test_r2_long_comparison_survives_beyond_the_original_forty_character_window():
    text = "사회 운동은 제도 변화를 요구하는 시민의 집합행동이다. 흔히 혼동하는 신체 건강 관리(예: 랫풀다운 등 근력 운동)와는 전혀 다른 개념이다."
    result = evaluate_document_alignment(page("사회 운동 비교", text), build_query_plan("사회 운동", exclude_terms=["랫풀다운"]))
    assert result["eligible"] and result["incidental_exclusion_mentions"] <= 1


def test_r2_spaced_exclusions_and_core_proximity_use_the_same_lexical_spans():
    wrong = page("랫 풀 다운 운동", "사회적 교류와 함께 랫 풀 다운 운동을 합니다.")
    assert not evaluate_document_alignment(wrong, build_query_plan("사회 운동", exclude_terms=["랫풀다운"]))["eligible"]
    normal = evaluate_document_alignment(page("기록", "사회 운동은 시민의 참여를 다룹니다."), build_query_plan("사회운동 시민"))
    assert normal["eligible"] and normal["level"] != "weak"


def test_r2_sparse_probes_are_assigned_after_relevance_ordering():
    rows = [candidate("", url="https://source.example.test/privacy"),
            candidate("", url="https://source.example.test/boss-guide")]
    ordered, _ = rank_web_candidates(rows, build_query_plan("boss weakness"))
    assert ordered[0]["url"].endswith("boss-guide") and ordered[0]["intent_alignment"]["eligible"]
    assert ordered[1]["intent_alignment"]["eligible"]
    assert ordered[0]["intent_alignment"]["score"] > ordered[1]["intent_alignment"]["score"]


def test_r2_actual_open_graph_and_additional_collected_schema_types_are_observed():
    plan = build_query_plan("곡성", entity_type="film_tv")
    movie = page("곡성", "곡성의 제작 기록입니다.")
    movie["structured_metadata"] = {"open_graph": {"og:type": ["video.movie"]}}
    assert evaluate_document_alignment(movie, plan)["entity_signal"]["match"] == "match"
    for schema, kind in (("Museum", "art_heritage"), ("ExhibitionEvent", "art_heritage"), ("Game", "game")):
        result = evaluate_document_alignment(page("기록", "기록의 설명", schema), build_query_plan("기록", entity_type=kind))
        assert result["entity_signal"]["match"] == "match"


def test_r2_explicit_context_and_conflicting_type_cannot_certify_the_wrong_bare_sense():
    plan = build_query_plan("곡성", context="2016 영화", entity_type="film_tv")
    wrong = evaluate_document_alignment(page("곡성군", "2016년 곡성군 관광 여행 안내", "Place"), plan)
    assert not wrong["eligible"] and wrong["reason"] == "unverified_bare_context"
    normal = evaluate_document_alignment(page("시민 사회 운동", "사회학의 시민 운동과 사회 운동을 설명한다."),
        build_query_plan("운동", context="사회학 시민운동", must_include=["사회운동"]))
    assert normal["eligible"]


@pytest.mark.parametrize("query", ["1M", "1000000", "1,000,000", "1 million"])
def test_r2_numeric_equivalences_remain_one_concept(query):
    plan = build_query_plan(query)
    assert len(plan.core_terms) == 1
    assert evaluate_document_alignment(page("Window", "The window supports 1 million tokens."), plan)["eligible"]


@pytest.mark.parametrize("form", ["NFC", "NFD"])
def test_r2_match_helpers_return_original_concepts_and_original_source_position(form):
    text = unicodedata.normalize(form, "앞부분입니다. 엘든 링은 여러 신화의 영향을 받았습니다.")
    plan = build_query_plan("엘든 링의 신화에서 영향을")
    assert matched_query_terms(text, plan) == list(plan.core_terms)
    assert first_query_match_position(text, plan) == text.index(unicodedata.normalize(form, "엘든"))
    assert first_query_match_position(text, plan, terms=["링의"]) == text.index(unicodedata.normalize(form, "링은"))


def test_r2_profile_aliases_are_literal_one_concept_and_do_not_change_the_query():
    plan = build_query_plan("모집요강", must_include=["모집요강"], aliases={"모집요강": ("모집안내", "모집 안내")})
    assert plan.core_terms == ("모집요강",)
    assert plan.raw_query == plan.provider_query == "모집요강"
    assert plan.as_dict()["profile_aliases"] == {"모집요강": ["모집안내", "모집 안내"]}
    assert matched_query_terms("# 모집 안내\n지원 자격", plan) == ["모집요강"]
    assert evaluate_document_alignment(page("모집안내", "모집 안내와 지원 자격입니다."), plan)["eligible"]
    assert not evaluate_document_alignment(page("학사 안내", "일반 학사 안내입니다."), plan)["eligible"]


def test_sparse_metadata_does_not_invent_a_hard_probe_quota():
    rows = [candidate("", url=f"https://source.example.test/boss-{n}") for n in range(10)]
    ordered, summary = rank_web_candidates(rows, build_query_plan("boss weakness"))
    assert summary["probes"] == summary["deferred_probes"] == 0
    assert summary["eligible"] == 10
    assert all(row["intent_alignment"]["missing_terms"] == ["weakness"] for row in ordered)


def test_r2_film_location_incidental_exclusion_preserves_title_context():
    plan = build_query_plan("곡성 영화", exclude_terms=["관광"])
    text = "곡성 영화의 촬영과 제작 기록입니다.\n" + "촬영 구도를 설명합니다. " * 30 + "곡성군 관광 안내소의 위치도 덧붙입니다."
    result = evaluate_document_alignment(page("영화 곡성 촬영지", text, "Movie"), plan)
    assert result["eligible"]
    assert result["incidental_exclusion_mentions"] == 1


def test_r2_dominant_excluded_sense_is_not_excused_by_a_single_cover_phrase():
    plan = build_query_plan("사회 운동", exclude_terms=["헬스"])
    text = "사회 운동이라는 표제를 달았습니다. " + "헬스 운동 훈련으로 몸을 움직입니다. " * 10
    result = evaluate_document_alignment(page("사회 운동과 헬스 훈련", text), plan)
    assert not result["eligible"] and result["reason"] == "excluded_by_intent"


def test_r2_context_and_conflicting_type_remain_uncertain_even_with_an_incidental_context_word():
    plan = build_query_plan("곡성", context="2016 영화", entity_type="film_tv")
    result = evaluate_document_alignment(page("곡성군", "곡성군 관광 정보와 영화 촬영지를 함께 소개합니다.", "Place"), plan)
    assert result["eligible"] and result["support_level"] == "weak_unverified"
    assert result["entity_signal"]["match"] == "conflict"


@pytest.mark.parametrize("aliases", [[], {"개념": ()}, {"개념": ("x",) * 5}, {"개념": ("bad\nline",)}])
def test_r2_internal_profile_aliases_are_bounded_literals(aliases):
    with pytest.raises(ValueError):
        build_query_plan("개념", aliases=aliases)


@pytest.mark.parametrize(("query", "text"), [
    ("부산 촬영", "이 영화는 부산 항구에서 촬영했습니다."),            # film: light verb 했
    ("의료비 포함", "의료비는 공제 대상에 포함되지 않는다."),          # tax: light verb 되
    ("성벽 축조", "성벽은 조선 초기에 축조된 것으로 본다."),           # heritage: 된
    ("단신 배우", "그 배우는 단신이었나? 기록을 보면 아니다."),        # people: copula
    ("객체 비교", "두 객체나 문자열을 비교할 때 equals를 씁니다."),    # code: particle 나, 할
    ("통계 출처", "인구 통계나 경제 지표의 출처를 밝힌다."),          # statistics: particle 나
])
def test_inflected_short_terms_stay_the_same_word_in_any_field(query, text):
    result = evaluate_document_alignment(page("안내", text), build_query_plan(query))
    assert result["weak_short_terms"] == [] and result["level"] != "weak"


@pytest.mark.parametrize(("query", "match", "other"), [
    ("2026학년도 정시 입시결과",
     ("2026학년도 정시모집 입시결과 안내", "2026학년도 정시모집 입시결과를 첨부와 같이 안내합니다."),
     ("2026학년도 정시 출발 통학버스 운행 안내", "통학버스가 정시에 출발하도록 승차 시간을 지켜 주세요.")),
    ("결승 진출 국가 명단",
     ("결승전 진출 국가 명단", "결승전 진출 국가 명단을 발표했습니다."),
     ("결승 테이프 사진", "결승 테이프를 끊는 순간을 담은 사진입니다.")),
    ("임상 시험 결과 공개",
     ("임상시험계획 결과 공개", "임상시험계획 승인 건의 시험 결과를 공개합니다."),
     ("임상 병리 안내", "임상 병리 검사 안내입니다.")),
])
def test_a_prefix_match_counts_when_every_other_term_stands_alone(query, match, other):
    plan = build_query_plan(query)
    found = evaluate_document_alignment(page(*match), plan)
    unrelated = evaluate_document_alignment(page(*other), plan)
    assert found["weak_short_terms"] == [] and found["level"] == "strong"
    assert found["score"] > unrelated["score"] and unrelated["level"] != "strong"


@pytest.mark.parametrize(("query", "text", "weak"), [
    ("사회 운동", "사회인 교류를 설명한다. " + "기록 " * 80 + "운동장으로 간다.", ["사회", "운동"]),
    ("산출 근거", "산출세액은 과세표준에 세율을 곱한다. 근거 조항을 본다.", ["산출"]),
    ("곡성 영화", "곡성군 관광 안내. 영화 촬영지는 없다.", ["곡성"]),
])
def test_derivational_endings_and_noun_compounds_keep_a_short_term_weak(query, text, weak):
    result = evaluate_document_alignment(page("안내", text), build_query_plan(query))
    assert result["weak_short_terms"] == weak and result["level"] == "weak"
