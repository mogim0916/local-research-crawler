"""Annual quotations with a single measurement and an explicit item."""

from itertools import permutations

import pytest

from local_crawler._korean_year_table import year_table_conflict
from local_crawler.query_intent import can_excerpt_unverified
from test_quotation_numeric_rows import table
from test_research_intent import exact_sections, make as make, response, url


CASES = [
    ("2021년 숲길 야간 산책이 27회였다는 표의 한 줄을 그대로 인용해 줘.",
     ("사업명", "연도", "산책 횟수"), ("주말 해변 산책", "2021년", "32회"),
     ("숲길 야간 산책", "2021년", "27회"), ("숲길 오전 산책", "2021년", "27회"), "table_row_mismatch"),
    ("푸른 마을에 2020년 장학금으로 1,250천 원을 배분한 행을 원문 그대로 보여 줘.",
     ("배분 연도", "장학금(천 원)", "지원 대상"), ("2020", "360", "은빛 마을"),
     ("2020", "1250", "푸른 마을"), ("2019", "1250", "푸른 마을"), "table_row_mismatch"),
    ("2022년에 소리 자료를 227건 복원했다는 행을 표에서 그대로 옮겨 줘.",
     ("복원 수량", "종류", "기준 연도"), ("227건", "영상 자료", "2022년"),
     ("227건", "소리 자료", "2022년"), ("272건", "소리 자료", "2022년"), "table_value_mismatch"),
    ("2023년 동문 부스의 물품 판매액이 290만 원이라고 적힌 표에서 한 행을 인용해 줘.",
     ("물품 판매액", "위치", "회계 연도"), ("290만 원", "북문 부스", "2023"),
     ("290만 원", "동문 부스", "2023"), ("209만 원", "동문 부스", "2023"), "table_value_mismatch"),
]


@pytest.mark.parametrize("query,header,other,target,wrong,reason", CASES)
async def test_quotes_keep_the_original_and_never_borrow_neighboring_cells(
    make, query, header, other, target, wrong, reason
):
    service = make([])
    for name, row in (("wrong", wrong), ("right", target)):
        address = url(name)
        body = "# 연간 자료\n\n" + table(header, other, row)
        service.fetcher.routes[address] = response(name, body)
        result = await service.research_web(query, urls=[address])
        saved = service.archive.get(address, 3600)
        assert saved["markdown"] == body and service.originals.read(saved["original"]) == body.encode()
        assert not result["unverified_excerpts"]
        alignment = result["pages"][0]["intent_alignment"]
        if row == wrong:
            assert not result["sections"] and not can_excerpt_unverified(alignment)
            assert alignment["reason"] == reason
            assert reason in result["intent_diagnostics"]["caller_handoff"]["reasons"]
        else:
            assert alignment["eligible"]
            assert any("|".join(target) in section["text"] for section in result["sections"])
            exact_sections(result, service)


@pytest.mark.parametrize("query,header,other,target,wrong,reason", CASES)
def test_annual_axes_follow_the_data_in_any_order(query, header, other, target, wrong, reason):
    for html in (True, False):
        for order in permutations(range(3)):
            assert year_table_conflict(query, table(header, other, target, order=order, html=html)) is None
            assert year_table_conflict(query, table(header, other, wrong, order=order, html=html)) == reason


@pytest.mark.parametrize("query,header,other,target,wrong,reason", CASES)
def test_a_different_figure_is_allowed_when_the_reader_says_so(query, header, other, target, wrong, reason):
    quote = "그대로" if "그대로" in query else "인용"
    question = query.replace(quote, "값이 달라도 " + quote)
    assert year_table_conflict(question, table(header, other, wrong)) is None


QUERY = "2023년에 서쪽 둑의 배수량이 2,025m³라고 나온 표의 해당 행을 그대로 인용해 줘."
HEADER = ("수문", "연도", "배수량", "단위")
ROW = ("서쪽 둑", "2023", "2052", "㎥")
GRID = table(HEADER, ROW, ("동쪽 둑", "2023년", "2025", "m³"))


def test_preserve_the_written_scale_and_distinguish_four_digits_from_a_year():
    assert year_table_conflict(QUERY, GRID) == "table_value_mismatch"
    assert year_table_conflict(QUERY.replace("m³", "cm³"), GRID) == "table_unit_mismatch"
    assert year_table_conflict(QUERY, GRID.replace("2052", "2025.00")) is None


@pytest.mark.parametrize("question", [
    QUERY.replace("행을", "행을 검증하려고"), QUERY.replace("행을", "행을 반례로"),
    QUERY.replace("행을", "행의 정정 내용을"), QUERY.replace("행을", "행과 동쪽 둑을 비교해서"),
    QUERY.replace("행을", "행을 리터로 환산해"), QUERY.replace("인용해 줘", "인용한 기사를 찾아 줘"),
    QUERY.replace("2,025m³", "2,025m³ 또는 2,052m³"), QUERY.replace("2,025m³", "약 2,025m³"),
    QUERY.replace("2,025m³라고 나온", "얼마야?"), QUERY.replace("해당", "어떤"),
    QUERY.replace("배수량", "평균 배수량"), QUERY.replace("서쪽 둑", "마을 서쪽 둑"),
])
def test_other_intents_or_different_axes_are_not_a_contradiction(question):
    assert year_table_conflict(question, GRID) is None


@pytest.mark.parametrize("body", [
    GRID + "\n\n" + GRID, GRID + "\n\n서쪽 둑은 2,025㎥로 정정합니다.",
    GRID + "\n\n표의 기준 연도를 2022년으로 정정합니다.",
    GRID + "\n|서쪽둑|2023년|2020|㎥|", GRID.replace("2052", "2052 → 2025"),
    GRID.replace("동쪽 둑", "서쪽 둑의"), GRID.replace("배수량", "평균 배수량"),
    GRID.replace("수문", "배수량"), GRID.replace("수문", "비고"),
    GRID.replace("m³", "L"), GRID.replace("㎥", ""), GRID.replace("2052", "2052L"),
])
def test_unclear_units_corrections_and_nonunique_names_remain_available(body):
    assert year_table_conflict(QUERY, body) is None


@pytest.mark.parametrize("name", ["수문", "단위", "세제곱미터"])
def test_a_unit_or_column_name_does_not_identify_an_inferred_item(name):
    assert year_table_conflict(QUERY.replace("서쪽 둑", name), GRID.replace("서쪽 둑", name)) is None


def test_a_shared_suffix_alone_does_not_establish_an_opposing_label():
    query, header, other, _, wrong, _ = CASES[0]
    for row in [("야간 산책", *wrong[1:]), ("숲길 야간 산책 심화", *wrong[1:]),
                ("마을 산책", "2021년", "27회"), ("숲길 오전 산책", "2020년", "27회")]:
        assert year_table_conflict(query, table(header, row, wrong)) is None
    assert year_table_conflict(query, table(header, other, ("낮길 오전 산책", *wrong[1:]))) is None


@pytest.mark.parametrize("index,source,field", [
    (0, "산책 횟수", "산책 취소 횟수"), (2, "복원 수량", "복원 실패 수량"), (2, "복원 수량", "복원 비용"),
])
def test_an_omitted_field_cannot_hide_a_different_metric(index, source, field):
    query, header, other, _, wrong, _ = CASES[index]
    assert year_table_conflict(query, table(header, other, wrong).replace(source, field)) is None
