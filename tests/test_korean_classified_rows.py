"""Direct row quotations bind year, item, status and the written value together."""

from hashlib import sha256

import pytest

from local_crawler._korean_year_table import year_table_conflict
from local_crawler.decision_rerank import HARD_REJECT_REASONS
from local_crawler.network import FetchResult
from test_research_intent import exact_sections, make as make


HEADER = ("조사 연도", "강좌명", "집계 상태", "집계 결과")
OTHER = ("2021년", "오전 교실", "확정", "48명")
NEIGHBOR = ("2022년", "오후 교실", "확정", "48명")
TARGET = ("2022년", "오전 교실", "확정", "48명")
ASK = "마을회관 집계표에서 2022년 오전 교실 확정 인원은 몇 명인가요? 해당 행을 그대로 인용해 줘."
IF = "마을회관 표에 2022년 오전 교실 확정 인원이 48명으로 나와 있어? 맞으면 그 행을 단위까지 그대로 인용해 줘."


def table(rows, *, html=True, header=HEADER, order=(0, 1, 2, 3)):
    def line(row, tag):
        if not html:
            return "|" + "|".join(row[i] for i in order) + "|"
        return "<tr>" + "".join(f"<{tag}>{row[i]}</{tag}>" for i in order) + "</tr>"

    names = line(header, "th")
    data = "\n".join(line(row, "td") for row in rows)
    if not html:
        return f"{names}\n|---|---|---|---|\n{data}"
    return (f"<table><caption>수강 현황</caption><thead>{names}</thead>"
            f"<tbody>{data}</tbody></table>")


@pytest.mark.parametrize(("query", "row", "reason"), [
    (ASK, TARGET, None),
    (IF, TARGET, None),
    (ASK, (*TARGET[:2], "잠정", "48명"), "table_status_mismatch"),
    (ASK, OTHER, "table_row_mismatch"),
    (IF, (*TARGET[:3], "84명"), "table_value_mismatch"),
    (IF, (*TARGET[:3], "48회"), "table_unit_mismatch"),
])
async def test_direct_read_keeps_the_complete_original_even_when_quotation_is_held(make, query, row, reason):
    grid = table([NEIGHBOR, row] + ([OTHER] if row != OTHER else []), order=(3, 0, 2, 1))
    url = "https://school.example.test/classes"
    raw = ("<html><head><title>마을회관 수강 현황</title></head><body><main><h1>마을회관 수강 현황</h1>"
           "<p>오전과 오후의 연간 참여 인원을 공개합니다. 등록을 취소한 주민은 포함하지 않습니다.</p>"
           f"{grid}</main></body></html>").encode()
    service = make([])
    service.fetcher.routes[url] = FetchResult(url, raw, "text/html;charset=utf-8", 200, {}, len(raw), len(raw))
    result = await service.research_web(query, urls=[url])
    page, = result["pages"]
    assert page["archive_saved"] and page["raw_sha256"] == sha256(raw).hexdigest()
    stored = service.archive.get(url, 3600)["markdown"]
    assert grid in stored and "포함하지 않습니다." in stored
    if reason:
        assert not result["sections"] and not result["unverified_excerpts"]
        assert page["intent_alignment"]["reason"] == reason and reason in HARD_REJECT_REASONS
        assert reason in result["intent_diagnostics"]["caller_handoff"]["reasons"]
    else:
        assert grid in result["sections"][0]["text"]
        exact_sections(result, service)


@pytest.mark.parametrize("html", [True, False])
@pytest.mark.parametrize("order", [(0, 1, 2, 3), (1, 3, 0, 2)])
def test_a_correction_must_not_borrow_another_rows_number(html, order):
    query = "통계에서 2022년 오전교실 정정 값이 1,248명이라는 행을 찾으면 그대로 인용해 주세요."
    header = ("연도", "항목", "구분", "실적")
    rows = [("2021년", "오전 교실", "정정", "1,248명"), ("2022년", "오후 교실", "정정", "1,248명")]
    for value, reason in [("1248명", None), ("1,284명", "table_value_mismatch"), ("1248개", "table_unit_mismatch")]:
        row = ("2022", "오전 교실", "정정", value)
        body = table([row, *rows], html=html, header=header, order=order)
        assert year_table_conflict(query, body) == reason


def test_confirmation_and_correction_for_the_same_year_and_item_stay_separate():
    query = "2022년 오전 교실 정정 실적이 48회로 적혀 있으면 표의 한 줄을 단위까지 그대로 인용해 주세요."
    confirmed = (*TARGET[:2], "확정", "48회")
    corrected = (*TARGET[:2], "정정", "48명")
    assert year_table_conflict(query, table([confirmed, corrected])) == "table_unit_mismatch"
    assert year_table_conflict(query.replace("48회", "48명"), table([corrected, confirmed])) is None
    assert year_table_conflict(query, table([confirmed])) == "table_status_mismatch"


@pytest.mark.parametrize("question", [
    ASK.replace("확정", "잠정"),
    ASK.replace("확정", "정정 전"),
    ASK.replace("해당 행", "확정과 잠정을 비교한 행"),
    ASK.replace("해당 행", "천 명 단위로 환산한 행"),
    ASK.replace("2022년", "2021년과 2022년"),
    IF.replace("맞으면", "틀리면"),
    IF.replace("맞으면", "아니라면"),
    IF.replace("맞으면", "맞는지 확인하도록"),
    IF.replace("확정 인원이 48명으로 나와 있어? 맞으면", "확정 인원이 48명이 아닌"),
])
def test_do_not_withhold_comparisons_conversions_and_counterexamples(question):
    assert year_table_conflict(question, table([(*TARGET[:2], "잠정", "84회")])) is None


@pytest.mark.parametrize(("header", "value", "reason"), [
    (("기준 연도", "사업명", "자료 구분", "수량(명)"), "48", None),
    (("기준 연도", "사업명", "자료 구분", "수량(명)"), "84", "table_value_mismatch"),
    (("집계연도", "구분", "처리 상태", "실적 (회)"), "48", "table_unit_mismatch"),
    (("집계연도", "구분", "처리 상태", "실적 (회)"), "48명", None),
    (("년도", "항목명", "상태", "수치"), "−48명", "table_value_mismatch"),
    (("년도", "항목명", "상태", "수치"), "48.00명", None),
])
def test_only_an_unambiguous_header_or_cell_unit_can_support_a_comparison(header, value, reason):
    body = table([(*TARGET[:3], value)], header=header)
    assert year_table_conflict(IF, body) == reason


def test_html_year_table_also_uses_existing_note_checks():
    query = "2022년 수강 인원의 정정 후 확정 수치를 표에서 그대로 인용해 줘."
    body = ("<table><caption>모집 현황</caption><thead><tr><th>연도</th><th>수강 인원</th>"
            "<th>비고</th></tr></thead><tbody><tr><th>2022년</th><td>48명</td><td>무효</td></tr></tbody></table>")
    assert year_table_conflict(query, body) == "table_status_mismatch"
    assert year_table_conflict(query, body.replace("무효", "무효 아님")) is None


WRONG = table([(*TARGET[:3], "47명")])


@pytest.mark.parametrize("body", [
    WRONG + "\n\n" + table([TARGET]),
    WRONG + "\n\n" + table([TARGET], html=False),
    WRONG + "\n\n※ 정정 후 최종 인원은 48명입니다.",
    WRONG.replace("47명", "47명 → 48명"),
    WRONG.replace("확정", "잠정 아님. 정정 후 확정"),
    WRONG.replace("<td>", '<td rowspan="2">', 1),
    WRONG.replace("<td>", '<td headers="missing">', 1),
    WRONG.replace("<tbody>", "<tbody hidden>"),
    WRONG.replace("조사 연도", "발표일"),
    WRONG.replace("집계 상태", "접수 상태"),
    WRONG.replace("집계 결과", "대기 인원"),
    WRONG.replace("오전 교실", "오전 교실 심화"),
    table([(*OTHER[:2], "2022년 통계로 정정", "48명")]),
    table([(*TARGET[:2], "잠정", "47명. 48명으로 확정")]),
    table([(*TARGET[:2], "최종", "48명")]),
    table([(*TARGET[:3], "47명"), TARGET]),
    "> " + WRONG,
    "```html\n" + WRONG + "\n```",
])
def test_ambiguous_structures_and_alternate_evidence_are_unchanged(body):
    assert year_table_conflict(IF, body) is None
