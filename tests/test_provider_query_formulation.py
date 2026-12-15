"""Offline provider formulation cases using synthetic topic strings."""

from dataclasses import replace

import pytest

from local_crawler.query_formulation import formulate_provider_queries
from local_crawler.query_intent import build_query_plan


@pytest.mark.parametrize(("raw", "expected"), [
    ("해안 도시의 사회 운동 기록을 찾아주세요.", "해안 도시의 사회 운동 기록을"),
    ("상체 근력 운동 기록을 찾아 주세요!", "상체 근력 운동 기록을"),
    ("운동 알려줘!", "운동"),
    ("자료는 못 찾을 때 알려줘.", "자료는 못 찾을 때"),
    ("공식 기록이 아닌 1988년 시민 서신만 알려줘", "공식 기록이 아닌 1988년 시민 서신만"),
    ("2027학년도 등록 기준 중 장학금 제외 조항을 보여줄래요?", "2027학년도 등록 기준 중 장학금 제외 조항을"),
    ("Could you please find Orion v2.4.1 records without demo data?", "Orion v2.4.1 records without demo data?"),
    ("Please look up FF14 v7.4 공식 변경 기록", "FF14 v7.4 공식 변경 기록"),
    ('Please find "Orion  v2.1" 2028 release notes', '"Orion  v2.1" 2028 release notes'),
    ('"Please Find Orion" 2028 기록을 보여줘', '"Please Find Orion" 2028 기록을'),
    ("《찾아주세요.  바다》와 〈알려줘〉의 차이를 알려줘.", "《찾아주세요.  바다》와 〈알려줘〉의 차이를"),
    ("「기록  1」과 “기록  2” 자료를 찾아줘", "「기록  1」과 “기록  2” 자료를"),
    (r'Please find "Orion \"Beta\"  Notes" logs', r'"Orion \"Beta\"  Notes" logs'),
    ("Please find 'don't  restart' runbooks", "'don't  restart' runbooks"),
])
def test_only_clear_request_wrappers_are_removed(raw, expected):
    plan = build_query_plan(raw)
    original = plan.as_dict()
    assert formulate_provider_queries(plan, raw) == [expected]
    assert plan.as_dict() == original


@pytest.mark.parametrize("raw", [
    "찾아줘",
    "알려줘 v2.1",
    "pkg.찾아줘",
    "운동 알림.알려줘!",
    "Please Find Orion",
    "Please find",
    "explain",
    "please",
    "Find",
    "2028년 변경 전후를 비교해줘.",
    "변경 요건이 없는 이유를 설명해줘.",
    "Why  isn't Orion v2.1 compatible?",
    "NOT Orion v2.1",
    "자료는 안 찾아줘.",
    "Orion v2.1 개발 기록을 찾지 말아 주세요.",
    '“Orion  record 알려줘',
    r'Orion \"preview 찾아주세요.',
])
def test_uncertain_requests_or_identifiers_stay_literal(raw):
    assert formulate_provider_queries(build_query_plan(raw), raw) == [raw]


def test_keyword_whitespace_folds_only_outside_quoted_literals_and_is_idempotent():
    raw = ' \tOrion\n  "2027  draft"   《기록  묶음》  \x60--stage  beta\x60 v2.4.1 \t'
    expected = 'Orion "2027  draft" 《기록  묶음》 \x60--stage  beta\x60 v2.4.1'
    plan = build_query_plan(raw)
    assert formulate_provider_queries(plan, raw) == [expected]
    assert formulate_provider_queries(build_query_plan(expected), expected) == [expected]
    assert plan.raw_query == raw


def test_later_and_longer_literals_are_not_subject_to_index_quote_limits():
    raw = '  '.join([f'"part  {number}"' for number in range(9)] + ['"' + 'x' * 81 + '  tail"'])
    expected = ' '.join([f'"part  {number}"' for number in range(9)] + ['"' + 'x' * 81 + '  tail"'])
    assert formulate_provider_queries(build_query_plan(raw), raw) == [expected]


@pytest.mark.parametrize(("context", "must_include", "expected"), [
    ("시민 참여와 사회 운동", ["시민 참여와 사회 운동", "1991년 회의록"], "운동 시민 참여와 사회 운동 1991년 회의록"),
    ("상체 근력 운동", ["공식 안내"], "운동 상체 근력 운동 공식 안내"),
])
def test_same_bare_word_retains_distinct_full_contexts_and_required_phrases(context, must_include, expected):
    raw = "운동"
    plan = build_query_plan(raw, context=context, must_include=must_include)
    assert formulate_provider_queries(plan, raw, context, "ko") == [expected]


def test_existing_context_and_must_include_are_not_repeated():
    raw = 'Please find Orion v2.4.1 "Stable  Release" 2027 records'
    context = '"Stable  Release"'
    plan = build_query_plan(raw, context=context, must_include=["2027", "Orion v2.4.1"])
    assert formulate_provider_queries(plan, raw, context, "en") == ['Orion v2.4.1 "Stable  Release" 2027 records']


def test_longer_required_phrase_carries_the_complete_context_once():
    raw = "운동"
    context = "시민 참여와 사회 운동"
    plan = build_query_plan(raw, context=context, must_include=[f"{context} 기록"])
    assert formulate_provider_queries(plan, raw, context) == [f"운동 {context} 기록"]


def test_partial_or_different_identifier_is_not_full_hint():
    raw = "Orion v2.4.1 stable"
    plan = build_query_plan(raw, must_include=["v2.4", "Stable"])
    assert formulate_provider_queries(plan, raw) == ["Orion v2.4.1 stable v2.4 Stable"]


def test_required_request_phrase_stays_in_its_original_position():
    raw = "Please find Orion guide"
    plan = build_query_plan(raw, must_include=["Please find"])
    assert formulate_provider_queries(plan, raw) == [raw]


def test_uses_literal_raw_text_even_when_the_legacy_provider_query_differs():
    raw = 'Please find "Orion  2.0" history'
    plan = replace(build_query_plan(raw), provider_query="normalized phrases")
    assert formulate_provider_queries(plan, raw, language="ko") == ['"Orion  2.0" history']


def test_no_word_or_character_truncation_and_no_variant():
    topic = " ".join(f"part-{number:02d}" for number in range(20))
    raw = f"{topic} 찾아주세요"
    assert len(topic) > 120
    assert formulate_provider_queries(build_query_plan(raw), raw) == [topic]


def test_hint_expansion_preserves_full_text_when_caller_refinement_is_needed():
    raw = " ".join(f"designation-{number:02d}" for number in range(32))
    context = "official context records"
    plan = build_query_plan(raw, context=context, must_include=["required source label"])
    assert not plan.provider_query_too_long
    expected = f"{raw} {context} required source label"
    assert len(expected) > 500
    assert formulate_provider_queries(plan, raw, context) == [expected]


def test_already_overlong_plan_still_carries_refinement_flag_and_full_query():
    raw = " ".join(f"designation-{number:02d}" for number in range(38))
    plan = build_query_plan(raw)
    assert plan.provider_query_too_long
    assert formulate_provider_queries(plan, raw) == [raw]
