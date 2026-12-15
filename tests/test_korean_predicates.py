"""Korean light-verb and auxiliary forms in a question still match the source's noun."""

import pytest

from local_crawler.query_intent import (
    build_query_plan, evaluate_document_alignment, matched_query_terms, section_alignment,
)
from local_crawler.query_language import literal_variants


QUERY = "가상 한빛대 2027학년도 수시에서 제출하지 않아도 되는 서류"
GUIDE = ("# 가상 한빛대 2027학년도 수시 모집요강\n\n먼저 지원 자격과 전형 일정을 확인하세요.\n\n"
         "## 가상 한빛대 2027학년도 수시 지원자의 제출 서류 및 면제 기준\n\n"
         "| 지원 대상 | 제출 면제 서류 |\n|---|---|\n| 국내 고교 졸업예정자 | 학교생활기록부※ |\n\n"
         "※ 단, 온라인 제공에 동의하지 않은 지원자는 학교생활기록부를 제출해야 합니다.")


def test_auxiliary_predicates_are_not_required_concepts():
    plan = build_query_plan(QUERY, scoped=True)
    assert "않아도" not in plan.core_terms and "되는" not in plan.core_terms
    assert {"제출하지", "서류", "한빛대"} <= set(plan.core_terms)


@pytest.mark.parametrize(("term", "stem"), [
    ("제출하지", "제출"), ("제출해야", "제출"), ("참여한", "참여"), ("신청할", "신청"),
    ("전시된", "전시"), ("출토되는", "출토"), ("면제됩니다", "면제"),
])
def test_light_verb_forms_add_their_noun(term, stem):
    assert literal_variants(term)[0] == term and stem in literal_variants(term)


@pytest.mark.parametrize("term", ["역할", "제한", "기한", "하지", "한국", "서울", "data"])
def test_short_or_unrelated_words_keep_their_forms(term):
    assert literal_variants(term) == literal_variants(term, protected=True) or term == "data"
    assert all(len(form) >= 2 for form in literal_variants(term))


def test_the_answer_section_is_no_longer_weak():
    plan = build_query_plan(QUERY, scoped=True)
    assert "제출하지" in matched_query_terms("제출 면제 서류", plan, set(plan.core_terms))
    page = {"url": "https://school.example.test/guide", "title": "가상 한빛대 2027학년도 수시 모집요강",
            "markdown": GUIDE}
    document = evaluate_document_alignment(page, plan)
    start = GUIDE.index("## 가상 한빛대 2027학년도 수시 지원자")
    section = section_alignment(GUIDE[start:], ("가상 한빛대 2027학년도 수시 모집요강",
                                                "가상 한빛대 2027학년도 수시 지원자의 제출 서류 및 면제 기준"),
                                plan, document, token_count=24, protected=True)
    assert section["eligible"] and section["level"] != "weak"


def test_english_questions_are_unchanged():
    plan = build_query_plan("Do transfer applicants have to pay the fee", scoped=True)
    assert plan.core_terms == ("transfer", "applicants", "pay", "fee")
