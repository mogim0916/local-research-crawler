"""Synthetic regressions for Korean non-coverage and self-irrelevance denials."""

import pytest

import local_crawler.query_polarity as query_polarity
from local_crawler.query_intent import PreparedText, build_query_plan, evaluate_document_alignment
from local_crawler.query_polarity import denied_spans


def _observed(text: str) -> list[tuple[str, str]]:
    return [(text[s:e], kind) for s, e, kind in denied_spans(text)]


def _align(query: str, title: str, markdown: str, **kwargs):
    plan = build_query_plan(query, **kwargs)
    return evaluate_document_alignment({"title": title, "markdown": markdown}, plan)


@pytest.mark.parametrize(
    ("query", "title", "body", "affirmative_query"),
    [
        (
            "고대 천문학자 단신 속설의 역사적 사실 여부",
            "측정 도구 수선 가이드 (천문학자 속설 미포함)",
            "# 측정 도구 수선 가이드 (천문학자 속설 미포함)\n\n"
            "본 안내 문서는 줄자 눈금 보정법만 설명하며 고대 천문학자 단신 속설이나 사실 여부는 언급하지 않습니다.",
            "줄자 눈금 보정법",
        ),
        (
            "중세 화가 생전 작품 단 한 점만 판매 속설",
            "남부 포도밭 체험 투어 (화가 판매 속설 무관)",
            "# 남부 포도밭 체험 투어 (화가 판매 속설 무관)\n\n"
            "본 여행 기사는 계곡 포도 수확 체험을 소개할 뿐 중세 화가 생전 작품 단 한 점만 판매 속설은 전혀 언급하지 않습니다.",
            "계곡 포도 수확 체험",
        ),
        (
            "영화 결말 팽이 쓰러짐 여부 논란",
            "전통 나무 팽이 깎기 (영화 결말 무관)",
            "# 전통 나무 팽이 깎기 (영화 결말 무관)\n\n"
            "이 공작 안내는 어린이용 팽이 만들기 수업 자료이며 영화 결말의 팽이 쓰러짐 여부 논란과는 전혀 관계가 없습니다.",
            "어린이용 팽이 만들기",
        ),
        (
            "드라마 시즌 3와 외전 연결 오해",
            "조립식 모형 언박싱 (드라마 줄거리 미포함)",
            "# 조립식 모형 언박싱 (드라마 줄거리 미포함)\n\n"
            "이 리뷰는 조립식 장난감의 관절 가동 범위만 다루고 있으며, 드라마 시즌 3와 외전 연결 오해나 줄거리는 언급하지 않습니다.",
            "조립식 장난감 관절 가동 범위",
        ),
    ],
)
def test_self_disclaiming_non_coverage_blocks_false_promotion_and_preserves_affirmative_clause(
    query, title, body, affirmative_query
):
    bad = _align(query, title, body)
    assert bad["eligible"] is False
    assert bad["reason"] == "topical_denial_conflict"

    good = _align(affirmative_query, title, body)
    assert good["eligible"] is True
    assert good["reason"] != "topical_denial_conflict"


@pytest.mark.parametrize(
    ("text", "expected_snippet"),
    [
        ("본 안내 문서는 가상 개념 a는 언급하지 않습니다.", "가상 개념 a는"),
        ("이 글은 가상 개념 b를 전혀 언급하지 않습니다.", "가상 개념 b를"),
        ("본 해설 자료는 가상 개념 c와는 관계가 없습니다.", "가상 개념 c"),
        ("이 페이지는 가상 개념 d와는 전혀 관계없습니다.", "가상 개념 d"),
        ("이 문서는 가상 개념 e와 관련이 없습니다.", "가상 개념 e"),
        ("해당 가이드는 가상 개념 f와 관련없습니다.", "가상 개념 f"),
        ("이 문서는 가상 개념 g와 무관합니다.", "가상 개념 g"),
        ("이 글은 가상 개념 h와 전혀 무관한 안내입니다.", "가상 개념 h"),
        ("가상 개념 i와는 관계없는 문서입니다.", "가상 개념 i"),
        ("가상 개념 j와 관련 없는 글입니다.", "가상 개념 j"),
        ("가상 개념 k와는 무관한 자료입니다.", "가상 개념 k"),
    ],
)
def test_non_coverage_and_self_irrelevance_spans_and_trigger_guard(text, expected_snippet, monkeypatch):
    observed = denied_spans(text)
    assert observed
    assert any(expected_snippet in text[s:e] and kind == "non_coverage" for s, e, kind in observed)

    class AlwaysScan:
        def search(self, _text):
            return True

    monkeypatch.setattr(query_polarity, "_DENIAL_TRIGGER", AlwaysScan())
    assert denied_spans(text) == observed


@pytest.mark.parametrize(
    ("query", "title", "body"),
    [
        ("은하철도", "별빛 산책", "# 별빛 산책\n\n본 해설 문서는 은하철도는 언급하지 않습니다."),
        ("달빛열차", "야간 등산", "# 야간 등산\n\n이 안내 문서는 달빛열차와는 전혀 관계가 없습니다."),
    ],
)
def test_single_term_query_is_blocked_by_document_non_coverage(query, title, body):
    res = _align(query, title, body)
    assert res["eligible"] is False
    assert res["reason"] == "topical_denial_conflict"


def test_only_non_coverage_conjunction_does_not_split_not_only_list():
    text = "이 문서는 가상 개념 a뿐 아니라 가상 개념 b도 언급하지 않습니다."
    spans = _observed(text)
    assert spans
    assert any("가상 개념 a" in span and "가상 개념 b" in span and kind == "non_coverage" for span, kind in spans)


def test_refutation_correction_controls_stay_visible():
    refute = _align(
        "『가상 작품』이 장편소설이라는 주장을 반박해줘",
        "가상 작품 서지 안내",
        "# 가상 작품 서지 안내\n\n『가상 작품』은 장편소설이 아니라 중편 두 편입니다.",
    )
    assert refute["eligible"] is True
    assert refute["level"] == "weak"

    fee = _align(
        "일반 관람권 무료 여부",
        "전시 요금 안내",
        "# 전시 요금 안내\n\n일반 관람권은 무료가 아닙니다. 성인 기준 5,000원입니다.",
    )
    assert fee["eligible"] is True


@pytest.mark.parametrize(
    ("text", "query"),
    [
        ("이 문서는 해당 기능을 지원하지 않습니다.", "해당 기능 지원 여부"),
        ("커피 섭취와 불면증은 전혀 관계가 없습니다.", "커피 섭취 불면증 관계"),
        ("이 약물은 해당 부작용과 관련이 없습니다.", "해당 약물 부작용 관련"),
        ("감염병 증상과 계절 변화는 무관합니다.", "감염병 증상 계절 변화"),
        ("2026년 연구원 채용 안내 (전공 무관)", "연구원 채용 전공 무관"),
        ("장학생 모집 공고 (경력 무관)", "장학생 모집 경력 무관"),
        ("행사 요금 안내 (수수료 미포함)", "행사 요금 수수료 미포함"),
        ("이 문서는 커피 섭취와 불면증은 관계가 없다고 설명합니다.", "커피 섭취 불면증 관계"),
        ("이 글은 두 변수가 서로 무관하다는 주장을 반박합니다.", "두 변수 무관 주장"),
    ],
)
def test_ordinary_negation_factual_unrelatedness_and_labels_are_not_non_coverage(text, query):
    assert denied_spans(text) == []
    res = _align(query, text, f"# {text}\n\n{text}")
    assert res["eligible"] is True


@pytest.mark.parametrize(
    "text",
    [
        "이 글은 가상 개념 a를 언급하지 않는다고 볼 수 없다.",
        "이 문서는 가상 개념 b를 언급하지 않는다고 할 수 없습니다.",
        "이 문서는 가상 개념 c를 다루지 않는다는 말은 사실이 아닙니다.",
        "이 문서는 가상 개념 d를 언급하지 않는 것은 아닙니다.",
        "이 문서는 가상 개념 e와 관계가 없지 않습니다.",
        "이 문서는 가상 개념 f와 관계가 없다고 볼 수 없습니다.",
        "이 문서는 가상 개념 g와 전혀 무관하다고 보기 어렵습니다.",
    ],
)
def test_double_negation_and_meta_discussion_are_not_non_coverage(text):
    assert denied_spans(text) == []


def test_quoted_non_coverage_is_not_authored_denial():
    # Inline quotes keep the existing _authored_subset strict `<` boundary contract;
    # a blockquote disclaimer sits strictly inside the quote span.
    text = "> 이 글은 가상 개념 a를 언급하지 않습니다."
    view = PreparedText(text)
    assert view.non_coverage_ranges
    assert view.authored_non_coverage_ranges == []
