"""An asserted number belongs to its own year, metric, population and conditions."""

from itertools import permutations

import pytest

from local_crawler._korean_year_table import year_table_conflict
from local_crawler.query_intent import (
    build_query_plan,
    can_excerpt_unverified,
    evaluate_document_alignment,
    section_alignment,
)
from local_crawler.universal_research import _apply_document_decision
from test_quotation_numeric_rows import table
from test_research_intent import exact_sections, make as make, url


RECEIPT = (
    "가람기록관에서 2024년에 항공 사진을 65장 받았다고 쓰려고 해요. "
    "근거가 되는 표의 행을 인용해 줘."
)
TITLE = "# 가람기록관 입수 대장\n\n보존 자료의 형태와 단위를 적었습니다.\n\n"
COLUMNS = ("자료명", "입수 연도", "수량")
ROWS = (("항공 사진", "2023년", "65장"), ("항공 사진", "2024년", "65상자"), ("지도", "2024년", "65장"))
PACKED = TITLE + table(COLUMNS, *ROWS)


def alignment(query, body):
    return evaluate_document_alignment({"markdown": body}, build_query_plan(query))


@pytest.mark.parametrize("html", [False, True])
def test_a_container_count_cannot_supply_an_item_count_in_any_order(html):
    for order in permutations(range(3)):
        body = TITLE + table(COLUMNS, *ROWS, order=order, html=html)
        assert year_table_conflict(RECEIPT, body) == "table_unit_mismatch"
        assert not can_excerpt_unverified(alignment(RECEIPT, body))
        assert year_table_conflict(RECEIPT, body.replace("65상자", "65매")) is None
        assert alignment(RECEIPT, body.replace("65상자", "65 장"))["level"] == "medium"


@pytest.mark.parametrize("query,body", [
    (RECEIPT.replace("항공 사진을", "필름을").replace("65장", "9개"),
     PACKED.replace("항공 사진", "필름").replace("65상자", "9묶음")),
    (RECEIPT.replace("받았다고", "기증받았다는").replace("65장", "65매"),
     PACKED.replace("입수 연도", "기증 연도").replace("수량|", "수량(상자)|").replace("65상자", "65")),
    ("2024년 우표 수량이 65장이라는 표의 행을 그대로 인용해 줘.",
     table(("연도", "항목", "수량", "단위"), ("2024", "우표", "65", "상자"))),
])
def test_packing_and_item_counters_are_not_interchangeable(query, body):
    assert year_table_conflict(query, body) == "table_unit_mismatch"


@pytest.mark.parametrize("body", [
    PACKED.replace("입수 연도", "폐기 연도"),
    PACKED.replace("항공 사진", "항공 사진 사본"),
    PACKED.replace("65상자", "65상자 (실물 65매)"),
    PACKED.replace("65상자", "65"),
    PACKED.replace("수량", "수량(장)"),
    PACKED.replace("65상자", "65상자/일"),
    TITLE + table((*COLUMNS, "낱장 수"), (*ROWS[1], "65장")),
    TITLE + table(COLUMNS, ROWS[1], ("항공 사진 (원본)", "2024년", "65장")),
    PACKED + "\n\n정정 공지에 따르면 2024년 항공 사진은 65매입니다.",
    PACKED + "\n\n" + PACKED.replace("65상자", "65매"),
    PACKED + "\n|항공 사진|2024년|65장|",
    PACKED.replace("가람기록관", "청명기록관"),
    PACKED.replace("입수 대장", "입수 상위 기관만 선정"),
    "> " + PACKED.replace("\n", "\n> "),
    "~~~\n" + PACKED + "\n~~~",
])
def test_competing_figures_and_unclear_receipts_never_force_a_conflict(body):
    assert year_table_conflict(RECEIPT, body) is None


@pytest.mark.parametrize("direction", [
    "근거가 되는", "이 주장을 반박하는", "주장을 정정할", "사실인지 확인할", "수량과 달라도",
])
async def test_preserve_the_capture_for_corrections_and_neutral_checks(make, direction):
    service = make([("photos", "가람기록관", PACKED)])
    result = await service.research_web(RECEIPT.replace("근거가 되는", direction), urls=[url("photos")])
    page, = result["pages"]
    assert page["archive_saved"]
    assert service.archive.get(url("photos"), 3600)["markdown"] == PACKED
    assert page["intent_alignment"]["semantic_truth_verified"] is False
    if direction == "근거가 되는":
        assert page["intent_alignment"]["reason"] == "table_unit_mismatch"
        assert not result["sections"] and not result["unverified_excerpts"]
    else:
        assert any("65상자" in row["text"] for row in result["sections"])
        exact_sections(result, service)


VISITORS = "2024년 성인 방문객 수가 65명이라는 근거로 표의 행을 인용해 줘."
HEADER = ("연도", "대상", "방문객 수(명)", "신청자 수(명)")
SAME = ("2024년", "성인", "65", "56")
PREVIOUS = ("2023년", "성인", "65", "65")
CHILD = ("2024년", "어린이", "65", "70")
GOOD = table(HEADER, PREVIOUS, SAME, CHILD)
BAD = table(HEADER, PREVIOUS, ("2024년", "성인", "56", "65"), CHILD)


def assert_unverified(query, body):
    result = alignment(query, body)
    assert result["eligible"] and result["level"] == "weak"
    assert result["support_level"] == "weak_unverified" and not result["semantic_truth_verified"]
    assert result["reason"] == "table_condition_unbound"
    # An exact lexical echo in a section cannot undo this document-level limit.
    assert section_alignment(query, [], build_query_plan(query), result)["level"] == "weak"


@pytest.mark.parametrize("body", [
    BAD, GOOD.replace("성인", "청년"), GOOD.replace("2024", "2022"),
    GOOD.replace("방문객 수(명)", "방문객 수"), GOOD.replace("65|56", "65건|56"),
    GOOD.replace("65|56", "65 (승인 시)|56"), GOOD.replace("65|56", "약 65|56"),
    GOOD.replace("65|56", "55~65|56"), GOOD.replace("65|56", "165|56"),
    GOOD.replace("65|56", "65.01|56"), GOOD.replace("65|56", "±65|56"),
    GOOD.replace("65|56", "65 이하|56"), GOOD.replace("성인", "전체 합계"),
    GOOD.replace("방문객 수", "외국인 방문객 수"),
    "# 최다 방문객 선정 결과\n\n" + GOOD,
    GOOD + "\n\n정정 공지입니다. 성인 방문객 수는 56명입니다.",
    BAD + "\n\n다른 기관의 방문객 수는 65명입니다.",
    table(("대상", "항목", "2023년(명)", "2024년(명)"),
          ("성인", "방문객 수", "65", "56"), ("어린이", "방문객 수", "56", "65")),
])
def test_unbound_scope_or_quantity_is_a_lead_not_support(body):
    assert_unverified(VISITORS, body)


@pytest.mark.parametrize("body", [
    GOOD,
    GOOD.replace("65|56", "65.00|56"),
    table(("대상", "항목", "2023년(명)", "2024년(명)"),
          ("성인", "방문객 수", "56", "65"), ("어린이", "방문객 수", "65", "56")),
    table(("연도", "대상", "방문객 수", "단위"), ("2024", "성인", "65", "명")),
    table(("연도", "대상", "방문객 수"), ("2024", "성인", "65명"), html=True),
    table(("연도", "대상", "방문객 수"), ("2024", "성인", "65명")) +
    "\n\n" + table(("연도", "사업", "금액"), ("2024", "교육", "100만원")),
])
def test_bound_value_keeps_the_existing_lexical_grade(body):
    assert alignment(VISITORS, body)["level"] == "medium"


@pytest.mark.parametrize("asked,observed,bound", [
    ("-2.30%", "−2.3%", True), ("2.3%", "+2.30%", True), ("2.3%", "−2.3%", False),
    ("+2.3%", "−2.3%", False), ("2.3%", "±2.3%", False), ("2.3%", "2.3%p", False),
    ("2.3%", "2.30~3.5%", False), ("2.3%", "1.5~2.30%", False), ("2.3%", "12.3%", False),
    ("2.3%", "2.3% 이하", False), ("2.3%", "2.31%", False),
])
def test_signed_percent_and_range_boundaries(asked, observed, bound):
    query = f"2024년 방문객 증가율이 {asked}라는 근거로 표 행을 인용해 줘."
    body = table(("연도", "방문객 증가율", "신청자 증가율"), ("2024년", observed, "2.3%"))
    assert (alignment(query, body)["reason"] == "table_condition_unbound") is not bound


@pytest.mark.parametrize("subject,asked,observed,note,bound", [
    ("성인", "12명", "12명", "승인 시", False), ("승인 시 성인", "12명", "12명", "승인 시", True),
    ("성인", "12명 이하", "12명 이하", "확정", True), ("성인", "12명 이하", "12명 미만", "확정", False),
    ("성인", "12명", "12명 이상", "확정", False), ("성인", "12명 미만", "12명", "확정", False),
    ("성인", "8~12명", "8명~12명", "확정", True),
    ("성인", "8~12명", "7~12명", "확정", False),
    ("성인", "8~12명", "12명", "확정", False),
    ("성인", "±12명", "12명", "확정", False),
    ("성인", "±12명", "±12명", "확정", True),
    ("20대", "12명", "12명", "확정", False),
])
def test_bound_and_condition_are_part_of_the_figure(subject, asked, observed, note, bound):
    query = f"2024년 {subject} 참여 인원이 {asked}이라는 근거가 되는 표를 인용해 줘."
    body = table(("연도", "대상", "참여 인원", "비고"), ("2023", "성인", "12명", "확정"),
                 ("2024", "성인", observed, note))
    assert alignment(query, body)["level"] == ("medium" if bound else "weak")


@pytest.mark.parametrize("cap", [500, 3500])
async def test_large_table_returns_the_original_row_and_attached_headers(make, cap):
    body = "# 방문객 통계\n\n" + table(HEADER, PREVIOUS, SAME, CHILD,
        *((f"19{i}년", "성인", "65", "56") for i in range(50, 99)))
    service = make([("report", "방문객 통계", body)])
    result = await service.research_web(VISITORS, urls=[url("report")], max_chars_per_section=cap)
    row, = result["sections"]
    assert row["text"] == "|" + "|".join(SAME) + "|"
    assert any("방문객 수(명)" in r.get("text", "") for r in row["table_evidence"]["context"])
    for r in row["table_evidence"]["context"]:
        if "text" in r:
            assert body[slice(*r["char_range"])] == r["text"]
    exact_sections(result, service)


@pytest.mark.parametrize("cap", [500, 3500])
async def test_table_request_does_not_pick_a_remote_echo_of_another_year(make, cap):
    body = ("# 방문객 수 통계\n\n" + GOOD + "\n\n## 2023년\n\n"
            + "성인 방문객 수가 65명이라는 설명을 첨부합니다. " * 45)
    service = make([("year", "방문객 수 통계", body)])
    result = await service.research_web(VISITORS, urls=[url("year")], max_chars_per_section=cap)
    row, = result["sections"]
    assert "2024년|성인|65" in row["text"] and "첨부합니다" not in row["text"]
    exact_sections(result, service)


async def test_item_action_can_name_a_row_in_a_large_quantity_table(make):
    records = tuple(("항공 사진", f"19{n}년", "65장") for n in range(40, 99))
    body = TITLE + table(COLUMNS, *records, ("항공 사진", "2024년", "65매"))
    service = make([("photos", "가람기록관", body)])
    result = await service.research_web(RECEIPT, urls=[url("photos")], max_chars_per_section=500)
    row, = result["sections"]
    assert row["text"] == "|항공 사진|2024년|65매|"
    assert any("입수 연도" in r.get("text", "") for r in row["table_evidence"]["context"])
    exact_sections(result, service)


def test_unrelated_table_or_notice_does_not_downgrade_real_evidence():
    statement = "2024년 성인 방문객 수가 65명이라는 근거를 인용해 줘."
    prose = "2024년 성인 방문객 수가 65명이었습니다.\n\n"
    other = table(("지역", "지점 수"), ("동부", "2개"), ("서부", "4개"))
    assert alignment(statement, prose + other)["level"] in {"medium", "strong"}
    assert alignment(VISITORS, GOOD + "\n\n담당자 이름을 정정했습니다.")["level"] == "medium"


def test_confirmed_or_provisional_status_belongs_to_the_same_record():
    body = table(("연도", "대상", "집계 단계", "방문객 수(명)"),
                 ("2024", "성인", "잠정", "65"), ("2024", "성인", "확정", "56"))
    provisional = VISITORS.replace("수가", "수 잠정치가")
    assert alignment(provisional, body)["level"] == "medium"
    assert alignment(VISITORS, body.replace("확정", "무효"))["level"] != "medium"


def test_multiple_years_and_general_questions_are_outside_this_support_check():
    for query in (
        VISITORS.replace("2024년", "2023년과 2024년"),
        VISITORS.replace("65명이라는 근거로", "몇 명인지"),
        VISITORS.replace("65명이라는 근거로", "65명인지 확인하려고"),
        VISITORS.replace("65명이라는 근거로", "65명이라는 주장을 반박할"),
        VISITORS.replace("65명이라는 근거로", "65명이라는 보도를 정정할"),
    ):
        assert "table_condition_unbound" not in alignment(query, BAD)


@pytest.mark.parametrize("caption,amount,expected", [
    ("2024년 집계 (단위: 명)", "65", "medium"),
    ("2023년 집계 (단위: 명)", "65", "weak"),
    ("2024년 집계 (단위: 건)", "65명", "weak"),
    ("2024년 최다 방문 기관", "65명", "weak"),
])
def test_caption_can_name_one_year_and_one_unit_only_on_its_table(caption, amount, expected):
    body = table(("대상", "방문객 수"), ("성인", amount), ("어린이", "70"), html=True)
    body = body.replace("<table>", f"<table><caption>{caption}</caption>")
    assert alignment(VISITORS, body)["level"] == expected


def test_alternate_unit_and_approval_footnotes_require_review():
    base = table(("연도", "대상", "방문객 수"), ("2024년", "성인", "65명"))
    assert_unverified(VISITORS, "단위: 건\n\n" + base)
    assert_unverified(VISITORS, base + "\n\n※ 위 표의 수치는 승인 시에만 적용됩니다.")
    assert alignment(VISITORS, "단위: 명\n\n" + base.replace("65명", "65"))["level"] == "medium"


@pytest.mark.parametrize("extra", [
    "|항공 사진|2024년 (확정)|65장|",
    "|항공 사진|2024년 상반기|65장|",
])
def test_another_record_with_an_unresolved_period_keeps_the_document_open(extra):
    assert year_table_conflict(RECEIPT, PACKED + "\n" + extra) is None


def test_a_named_table_cannot_be_replaced_by_prose_or_a_fenced_example():
    for body in ("2024년 성인 방문객 수가 65명입니다.", "~~~\n" + GOOD + "\n~~~"):
        assert_unverified(VISITORS, body)


def test_a_sibling_summary_or_provisional_result_is_not_a_literal_contradiction():
    body = table(("연도", "대상", "방문객 수"), ("2024년", "성인", "56명"))
    for prefix in ("# 연도별 합계\n\n", "※ 승인 시에만 적용\n\n", "# 연도별 최다 이용 기관\n\n"):
        assert_unverified(VISITORS, prefix + body)
    tentative = table(("연도", "대상", "상태", "방문객 수"), ("2024년", "성인", "잠정", "56명"))
    assert_unverified(VISITORS, tentative)


def test_document_reranking_cannot_turn_the_wrong_row_into_a_strong_section():
    decision = dict(choice="same_sense_relevant", choice_confidence=.99, score=3, score_confidence=.99,
                    request_direction="support_claim", request_direction_confidence=.99,
                    claim_stance="supports", claim_stance_confidence=.99, preview_complete=True)
    for query, text in ((RECEIPT, PACKED), (VISITORS, BAD)):
        plan = build_query_plan(query)
        page = {"markdown": text}
        original = evaluate_document_alignment(page, plan)
        result = _apply_document_decision(dict(original), decision, page, plan)
        if text == PACKED:
            assert result == original and not result["eligible"]
        else:
            assert result["eligible"] and result["table_condition_unbound"] == "value"
            assert result["level"] == "weak" and result["support_level"] == "weak_unverified"
            assert result["reason"] == "table_condition_unbound"
            assert section_alignment(query, [], plan, result)["level"] == "weak"
