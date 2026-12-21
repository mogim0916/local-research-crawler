"""A quoted figure, including its unit and any status, belongs to one annual row."""

from hashlib import sha256
from itertools import permutations

import pytest

from local_crawler._korean_year_table import year_table_conflict
from local_crawler.decision_rerank import HARD_REJECT_REASONS
from local_crawler.network import FetchResult
from local_crawler.query_intent import can_excerpt_unverified
from test_research_intent import exact_sections, make as make


def table(header, *rows, order=None, html=False):
    order = order or range(len(header))

    def line(row, tag):
        if html:
            return "<tr>" + "".join(f"<{tag}>{row[i]}</{tag}>" for i in order) + "</tr>"
        return "|" + "|".join(row[i] for i in order) + "|"

    names = line(header, "th")
    data = "\n".join(line(row, "td") for row in rows)
    if html:
        return f"<table><thead>{names}</thead><tbody>{data}</tbody></table>"
    return f"{names}\n" + "|---" * len(header) + f"|\n{data}"


@pytest.mark.parametrize("conflict", [False, True])
@pytest.mark.parametrize(("query", "header", "other", "target", "wrong", "reason"), [
    ("문화원 통계에서 2024년 어린이실 대여량이 376권으로 확정됐음을 보여 주는 표의 한 행을 그대로 인용해 줘.",
     ("기준 연도", "항목", "구분", "대여량"),
     ("2023년", "어린이실", "확정", "376권"), ("2024년", "어린이실", "확정", "376권"),
     ("2024년", "어린이실", "확정", "367권"), "table_value_mismatch"),
    ("2024년 문화원의 북쪽 공원 녹지 면적 잠정치가 582㎡라는 근거로 원문 표에서 해당 행을 그대로 인용해 주세요.",
     ("조사 대상", "집계 단계", "조사 연도", "녹지 면적"),
     ("동쪽 공원", "잠정", "2024년", "582㎡"), ("북쪽 공원", "잠정", "2024년", "582㎡"),
     ("북쪽 공원", "확정", "2024년", "582㎡"), "table_status_mismatch"),
    ("문화원이 공개한 표에서 탁구 참여 인원이 2024년에 123명이었다고 적힌 행을 원문 그대로 인용해 줘.",
     ("종목", "참여 인원", "연도"),
     ("탁구", "123명", "2023년"), ("탁구", "123명", "2024년"),
     ("탁구", "112명", "2024년"), "table_value_mismatch"),
    ("문화원의 2024년 목판 보존 실적이 91점으로 확정됐다는 근거가 되는 표 한 행을 그대로 인용해 줄래?",
     ("통계 구분", "연도", "보존 대상", "보존 실적"),
     ("확정", "2024년", "고문서", "91점"), ("확정", "2024년", "목판", "91점"),
     ("확정", "2024년", "목판", "91건"), "table_unit_mismatch"),
])
async def test_single_figure_quotation_preserves_the_archive(make, conflict, query, header, other, target, wrong, reason):
    service = make([])
    url = "https://center.example.test/report"
    row = wrong if conflict else target
    grid = table(header, other, row, html=True)
    raw = ("<html><head><title>문화원 통계</title></head><body><main><article><h1>문화원 통계</h1>"
           f"{grid}</article></main></body></html>").encode()
    service.fetcher.routes[url] = FetchResult(url, raw, "text/html;charset=utf-8", 200, {}, len(raw), len(raw))
    result = await service.research_web(query, urls=[url])
    page, = result["pages"]
    assert page["archive_saved"] and page["raw_sha256"] == sha256(raw).hexdigest()
    text = service.archive.get(url, 3600)["markdown"]
    written = "| " + " | ".join(row) + " |"
    assert written in text and "| " + " | ".join(other) + " |" in text
    assert not result["unverified_excerpts"]
    if conflict:
        assert not result["sections"]
        alignment = page["intent_alignment"]
        assert not alignment["eligible"] and not can_excerpt_unverified(alignment)
        assert alignment["reason"] == reason and reason in HARD_REJECT_REASONS
        assert reason in result["intent_diagnostics"]["caller_handoff"]["reasons"]
        # The same source is relevant evidence when the reader seeks a correction.
        result = await service.research_web(query.replace("그대로 인용", "정정할 근거로 인용"), urls=[url])
        assert result["pages"][0]["cached"] and len(service.fetcher.calls) == 1
    else:
        assert page["intent_alignment"]["eligible"]
    assert any(written in section["text"] for section in result["sections"])
    exact_sections(result, service)


HEADER = ("회계 연도", "사업명", "집계 상태", "지원 금액(천 원)")
TARGET = ("2023", "겨울 교실", "확정", "1,247")
QUERY = "2023년도 겨울교실의 지원 금액이 1,247천 원으로 확정된 표의 행을 그대로 인용해 줘."


@pytest.mark.parametrize("html", [False, True])
def test_named_axes_work_in_any_column_order(html):
    previous = ("2022년", *TARGET[1:])
    other = ("2023", "봄 교실", *TARGET[2:])
    provisional = (*TARGET[:2], "잠정", TARGET[3])
    for order in permutations(range(len(HEADER))):
        for value, reason in [("1247.0", None), ("1,274", "table_value_mismatch")]:
            grid = table(HEADER, previous, other, provisional, (*TARGET[:3], value), order=order, html=html)
            assert year_table_conflict(QUERY, grid) == reason


@pytest.mark.parametrize(("row", "reason"), [
    (("잠정치", "㎡", "동부", "2024년도", "−2.50"), None),
    (("잠정", "m²", "동부", "2024", "-2.5"), None),
    (("잠정", "제곱미터", "동부", "2024", "2.5"), "table_value_mismatch"),
    (("잠정", "cm²", "동부", "2024", "-2.5"), "table_unit_mismatch"),
    (("확정", "㎡", "동부", "2024", "-2.5"), "table_status_mismatch"),
    (("잠정", "㎡", "동부", "2021", "-2.5"), "table_row_mismatch"),
    (("잠정", "㎥", "동부", "2024", "-2.5㎡"), None),
    (("잠정", "", "동부", "2024", "2.5"), None),
    (("잠정", "평", "동부", "2024", "2.5"), None),
])
def test_use_the_declared_unit_from_the_same_row(row, reason):
    query = "동부의 녹지 증감이 2024년에 잠정치로 -2.5㎡라고 적힌 표 한 행을 그대로 인용해 줘."
    names = ("발표 단계", "단위", "지역명", "통계 연도", "녹지 증감")
    other = ("잠정", "㎡", "서부", "2024", "−2.5")
    assert year_table_conflict(query, table(names, other, row)) == reason


@pytest.mark.parametrize("query", [
    "2024년 해변의 침식 면적이 2,025㎡였다는 근거로 표의 해당 행을 인용해 줘.",
    "원문 표에서 해변 침식 면적이 2024년도에 2025제곱미터라고 기록된 행을 인용해 줘.",
    "해변 침식면적이 2025m²로 적힌 2024년 행을 표에서 그대로 인용해 줘.",
])
def test_a_number_that_looks_like_another_year_is_still_a_measurement(query):
    body = table(("침식 면적(㎡)", "구분", "연도"), ("2035", "해변", "2024"))
    assert year_table_conflict(query, body) == "table_value_mismatch"
    assert year_table_conflict(query, body.replace("2035", "2025")) is None


@pytest.mark.parametrize("html", [False, True])
@pytest.mark.parametrize("source", ["공개 연보에서", "기록 자료에서"])
def test_column_description_is_not_a_revision_of_the_requested_value(html, source):
    query = f"{source} 2022년 유입량이 정정 후 확정값으로 표시된 표를 그대로 인용해 줘."
    data = table(("연도", "유입량(리터)", "비고"), ("2021년", "639", "정정 후 확정값"),
                 ("2022년", "951", "정정 전 폐기값"), html=html)
    note = "수정 여부와 확정 상태는 비고란에 기록합니다.\n\n"
    assert year_table_conflict(query, note + data) == "table_status_mismatch"
    assert year_table_conflict(query, note + data + "\n\n마지막 행은 확정값으로 정정합니다.") is None


def test_short_generic_value_header_still_accepts_a_classified_request():
    query = "2023년 주말 교실 확정 값이 147명이라는 행을 그대로 인용해 줘."
    body = table(("연도", "항목", "구분", "값"), ("2023", "주말 교실", "확정", "123명"))
    assert year_table_conflict(query, body) == "table_value_mismatch"


def test_possessive_can_be_part_of_the_label_instead_of_the_publisher():
    query = QUERY.replace("겨울교실", "마을의 겨울교실")
    body = table(HEADER, ("2023", "마을의 겨울 교실", *TARGET[2:]), (*TARGET[:3], "1,274"))
    assert year_table_conflict(query, body) is None


WRONG = table(HEADER, (*TARGET[:3], "1,274"))


@pytest.mark.parametrize("body", [
    WRONG + "\n\n" + table(HEADER, TARGET),
    WRONG + "\n\n" + table(HEADER, TARGET, html=True),
    WRONG + "\n\n※ 정정 공지에 따르면 지원 금액은 1,247천 원입니다.",
    WRONG + "\n\n※ 위의 확정치를 잠정치로 정정합니다.",
    WRONG + "\n|2023|겨울 교실|확정|1,247|",
    WRONG.replace("겨울 교실", "겨울 교실 심화"),
    WRONG.replace("확정", "잠정 아님"),
    WRONG.replace("확정", "최종"),
    WRONG.replace("확정", "잠정 후 확정"),
    WRONG.replace("확정", "정정"),
    WRONG.replace("집계 상태", "신청 상태"),
    WRONG.replace("지원 금액", "추가 지원 금액"),
    WRONG.replace("회계 연도", "게시일"),
    WRONG.replace("1,274", "1,274 → 1,247"),
    WRONG.replace("1,274", "1,274원"),
    WRONG.replace("천 원", "원/일"),
    table(HEADER, TARGET, html=True).replace("<td>", '<td colspan="2">', 1).replace("247", "274"),
    table((*HEADER, "지원 금액(원)"), (*TARGET[:3], "1274", "1247000")),
    table(("기준 연도", "항목", "지원 금액"), ("2023", "겨울 교실", "1,274천 원")),
])
def test_ambiguous_headers_units_notes_and_alternative_evidence_are_inconclusive(body):
    assert year_table_conflict(QUERY, body) is None


@pytest.mark.parametrize("query", [
    QUERY.replace("겨울교실", "북부 겨울교실"),
    QUERY.replace("지원 금액", "방과 후 지원 금액"),
    QUERY.replace("2023년도", "2022년과 2023년"),
    QUERY.replace("2023년도", "2023년도 상반기"),
    QUERY.replace("1,247천 원", "1,247천 원 또는 1,274천 원"),
    QUERY.replace("1,247천 원", "약 1,247천 원"),
    QUERY.replace("1,247천 원", "몇 천 원"),
    QUERY.replace("그대로 인용", "찾아 조사"),
    QUERY.replace("그대로 인용", "다른 사업과 비교해서 인용"),
    QUERY.replace("그대로 인용", "원 단위로 환산해 인용"),
    QUERY.replace("확정된", "확정됐다는 주장을 반박하는"),
    QUERY.replace("확정된", "확정됐다는 내용을 부정하는"),
    QUERY.replace("확정된", "확정됐다는 보도를 정정하는"),
    QUERY.replace("확정된", "확정됐다는 말이 맞는지 살펴보게"),
    QUERY.replace("확정된", "확정됐다는 보도에 대한 의견을 조사해"),
    QUERY.replace("확정된", "확정됐다는 이야기를 들었어. 원문"),
    QUERY.replace("확정된", "확정됐다는 보도는 정말일까?"),
    QUERY.replace("확정된", "확정됐다가 바뀌었다는"),
    QUERY.replace("2023년도 ", "") + " 2023년 보도야.",
    "2023년도 겨울교실 지원 금액은 얼마야? 표의 행을 그대로 인용해 줘.",
    "2023년도 겨울교실 지원 금액에 관한 표를 찾아줘.",
])
def test_general_lookups_disputes_and_compound_queries_stay_open(query):
    assert year_table_conflict(query, WRONG) is None
