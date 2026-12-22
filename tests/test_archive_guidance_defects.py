"""Defects found while reviewing the archive-guidance change: denial, merge and masking."""

import pytest

from local_crawler import query_polarity
from local_crawler.query_intent import _hidden_html_ranges, build_query_plan
from local_crawler.query_polarity import denied_spans
from local_crawler.universal_research import _apply_document_decision, evaluate_document_alignment


def denied(text):
    return [text[start:end] for start, end, _ in denied_spans(text)]


@pytest.mark.parametrize("text,expected", [
    ("이 문서는 이름을 변경할 수 있는 조건을 다루지 않습니다.", "이름을 변경할 수 있는 조건을"),
    ("이 페이지는 환율이 결정되는 과정을 다루지 않습니다.", "환율이 결정되는 과정을"),
    ("가격을 낮추는 방법은 설명하지 않습니다.", "가격을 낮추는 방법은"),
    ("많은 사람이 찾는 관광지는 포함하지 않습니다.", "많은 사람이 찾는 관광지는"),
    # A real topic still separates the document or subject from what it leaves out.
    ("가격 정책은 환불 절차를 다루지 않습니다.", "환불 절차를"),
    ("국가는 지원 조건을 설명하지 않습니다.", "지원 조건을"),
    ("제주는 여름 일정을 포함하지 않습니다.", "여름 일정을"),
    ("환불 규정을 다루는 이 안내는 교환을 설명하지 않습니다.", "교환을"),
])
def test_a_relative_clause_is_not_read_as_the_topic(text, expected):
    assert denied(text) == [expected]


PAGE = {"title": "이름 변경 안내", "url": "https://example.org/a", "final_url": "https://example.org/a",
        "markdown": "# 이름 변경 안내\n\n이름을 변경할 수 있습니다. 이름 변경 신청은 민원실에서 받습니다.\n"}


@pytest.mark.parametrize("whole,eligible", [(True, False), (False, True)])
@pytest.mark.parametrize("choice", ["unrelated", "off_sense_homonym"])
def test_a_rejection_of_the_whole_text_survives_a_merge(choice, whole, eligible):
    plan = build_query_plan("이름 변경")
    alignment = evaluate_document_alignment(PAGE, plan)
    assert alignment["eligible"]
    decision = {"choice": choice, "choice_confidence": 0.99, "score": 0.1, "score_confidence": 0.99,
                "preview_complete": False, "judged_whole_earlier_text": whole}
    result = _apply_document_decision(dict(alignment), decision, PAGE, plan)
    assert result["eligible"] is eligible
    assert result["level"] == ("weak" if eligible else "mismatch")


@pytest.mark.parametrize("markdown,hidden", [
    (r"설명 \<template> 태그" + "\n\n본문", []),
    (r"설명 \<noscript> 태그" + "\n\n본문", []),
    (r"경로 \\<template>숨김</template> 본문", ["<template>숨김</template>"]),
    ("<p hidden>숨김\n\n본문 문단", ["<p hidden>숨김"]),
    ("<p hidden>숨김<p>본문</p>", ["<p hidden>숨김"]),
    ("<p hidden>숨김 <b>강조</b></p>본문", ["<p hidden>숨김 <b>강조</b></p>"]),
    # An unclosed container really does hide everything after it.
    ("<div hidden>숨김\n\n계속 숨김", ["<div hidden>숨김\n\n계속 숨김"]),
])
def test_masking_ends_where_the_hidden_element_ends(markdown, hidden):
    assert [markdown[start:end] for start, end in _hidden_html_ranges(markdown)] == hidden


@pytest.mark.parametrize("topic", ["전작은", "이 사업의 목적은", "올해 실적은", "전남은", "사막은", "주연 배우는", "지하는", "여주는"])
def test_a_noun_that_ends_like_an_adjective_or_verb_is_still_a_topic(topic):
    phrase, end = query_polarity._ko_topic(f"{topic} 장편")
    assert phrase.split()[-1] == topic.split()[-1] and end == len(topic) + 1


@pytest.mark.parametrize("words", ["작은 도서관", "남은 자료", "정지하는 장치", "변경할 수 있는 조건", "외국어를 배우는 학생"])
def test_a_modifier_is_not_a_topic(words):
    assert query_polarity._ko_topic(f"{words} 안내") is None
