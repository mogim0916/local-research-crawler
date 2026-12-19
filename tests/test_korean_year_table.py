"""A verbatim request for a year's value needs the matching status or written scale."""

from hashlib import sha256

import pytest

from local_crawler._korean_year_table import year_table_conflict
from local_crawler.decision_rerank import HARD_REJECT_REASONS
from local_crawler.network import FetchResult
from local_crawler.query_intent import build_query_plan, can_excerpt_unverified, evaluate_document_alignment
from local_crawler.universal_research import _apply_document_decision
from test_research_intent import archive_count, exact_sections, make as make


URL = "https://enrol.example.test/summer"
FIELD = "야간 강좌 수강 인원"
REVISED = "2021년 야간 강좌 수강 인원의 정정 후 확정 수치를 표에서 그대로 인용해 주세요."
UNIT = "2021년 야간 강좌 수강 인원을 명 단위로 기록한 표를 그대로 인용해 줘."


def document(value, status):
    header = "<th>집계 상태</th>" if status else ""
    previous = "<td>확정</td>" if status else ""
    cell = f"<td>{status}</td>" if status else ""
    return (
        '<!doctype html><html lang="ko"><head><meta charset="utf-8"><title>마을학교 결산</title></head>'
        "<body><main><h1>야간 강좌 수강 인원</h1>"
        "<p>저녁 수업에 신청한 주민 수를 연도별로 집계했습니다. 한 주민이 여러 강좌에 등록하면 한 번만 셉니다.</p>"
        f"<table><tr><th>집계 연도</th><th>{FIELD}</th>{header}</tr>"
        f"<tr><td>2020년</td><td>3,001명</td>{previous}</tr>"
        f"<tr><td>2021년</td><td>{value}</td>{cell}</tr></table>"
        "<p>안내 책자에 인쇄된 강의실 위치는 정정 중입니다.</p>"
        "</main></body></html>"
    ).encode()


@pytest.mark.parametrize(("query", "value", "status", "reason", "reopen"), [
    (REVISED, "8,510명", "무효", "table_status_mismatch", "2021년 야간 강좌 수강 인원 무효 상태"),
    (UNIT, "1.6만 명", "", "table_unit_mismatch", UNIT.replace("명 단위", "만 명 단위")),
])
async def test_conflicting_table_is_not_selected_but_explicit_capture_is_preserved(
    make, query, value, status, reason, reopen
):
    service = make([])
    raw = document(value, status)

    async def search(*args, **kwargs):
        return {"status": "ok", "results": [{"url": URL, "title": FIELD, "snippet": query}]}

    service.discovery.search = search
    service.fetcher.routes[URL] = FetchResult(URL, raw, "text/html;charset=utf-8", 200, {}, len(raw), len(raw))
    for direct in (False, True):
        result = await service.research_web(query, urls=[URL] if direct else None)
        page, = result["pages"]
        alignment = page["intent_alignment"]
        assert not result["sections"] and not result["unverified_excerpts"]
        assert alignment["reason"] == reason and reason in HARD_REJECT_REASONS
        assert not alignment["eligible"] and not can_excerpt_unverified(alignment)
        assert reason in result["intent_diagnostics"]["caller_handoff"]["reasons"]
        assert page["archive_saved"] is direct and archive_count(service) == int(direct)
    forced = {"choice": "same_sense_relevant", "choice_confidence": 0.99, "score": 3, "score_confidence": 0.99}
    assert _apply_document_decision(dict(alignment), forced, page, build_query_plan(query)) == alignment
    result = await service.research_web(reopen, urls=[URL])
    assert result["pages"][0]["cached"] and len(service.fetcher.calls) == 2
    section, = result["sections"]
    assert value in section["text"] and section["raw_sha256"] == sha256(raw).hexdigest()
    exact_sections(result, service)


@pytest.mark.parametrize(("query", "value", "status"), [
    (REVISED, "7,365명", "확정"),
    (UNIT, "18,256명", ""),
])
async def test_unrelated_correction_notice_does_not_hide_a_matching_row(make, query, value, status):
    service = make([])
    raw = document(value, status)
    service.fetcher.routes[URL] = FetchResult(URL, raw, "text/html;charset=utf-8", 200, {}, len(raw), len(raw))
    result = await service.research_web(query, urls=[URL])
    section, = result["sections"]
    assert f"| 2021년 | {value} |" in section["text"]
    exact_sections(result, service)


FINAL = "2018년도 도서 대출 건수의 정정된 확정값을 표에서 인용해 줘."
SCALE = "2018년 도서 대출 건수를 천 건 단위로 적은 표 구간을 그대로 보여 줘."
PENDING = (
    "|연도|도서대출건수|처리 상태|\n|---|---|---|\n"
    "|2017|3,150건|확정|\n|2018|2,732건|미확정|"
)
COUNTS = "|연도|도서대출건수|\n|---|---|\n|2017|3.1천 건|\n|2018|2,732건|"


@pytest.mark.parametrize("status", ["미확정", "무효 처리", "잠정", "집계 중", "정정 중"])
def test_exact_status_of_named_row_overrides_a_previous_year(status):
    body = PENDING.replace("미확정", status) + "\n\n2018년 집계를 정정 중입니다."
    assert year_table_conflict(FINAL, body) == "table_status_mismatch"


@pytest.mark.parametrize("body", [
    COUNTS,
    COUNTS.replace("건수|", "건수 (건)|").replace("2,732건", "2732"),
    "|연도|도서 대출 건수|단위|\n|---|---|---|\n|2018년|2,732|건|",
    COUNTS.replace("2,732건", "0.27만 건"),
])
def test_written_scale_can_come_from_the_cell_header_or_unit_column(body):
    assert year_table_conflict(SCALE, body) == "table_unit_mismatch"


@pytest.mark.parametrize("body", [
    PENDING.replace("미확정", "무효가 아님"),
    PENDING.replace("미확정", "무효 후 정정 확정"),
    PENDING.replace("미확정", "무효 (정정값 2,610건)"),
    PENDING.replace("처리 상태", "신청 상태"),
    PENDING.replace("도서대출건수", "전자도서대출건수"),
    PENDING.replace("도서대출건수", "확정값"),
    PENDING.replace("도서대출건수", "도서대출건수 (천 건)"),
    PENDING.replace("2,732건", "2,732건 → 2,610건"),
    PENDING.replace("2018", "2019"),
    PENDING + "\n|2018|2,610건|확정|",
    PENDING + "\n|2018년 (정정)|2,610건|확정|",
    PENDING + "\n\n" + COUNTS,
    PENDING + "\n\n※ 2018년 최종 정정 수치는 2,610건입니다.",
    PENDING.replace("\n", "\r"),
    "    " + PENDING.replace("\n", "\n    "),
    "~~~\n" + PENDING + "\n~~~",
])
def test_ambiguous_status_or_alternate_evidence_is_left_to_the_reader(body):
    assert year_table_conflict(FINAL, body) is None


@pytest.mark.parametrize("body", [
    COUNTS.replace("2,732건", "2.7천 건"),
    COUNTS.replace("2,732건", "2,732건 (약 2.7천 건)"),
    COUNTS.replace("2,732건", "2,732"),
    COUNTS.replace("2,732건", "2,732권"),
    COUNTS.replace("건수|", "건수 (천 건)|"),
    "단위: 천 건\n\n" + COUNTS,
    PENDING.replace("미확정", "무효, 2.7천 건으로 확정"),
    COUNTS + "\n|2018|2.7천 건|",
    COUNTS + "\n\n" + COUNTS.replace("2,732건", "2.7천 건"),
])
def test_ambiguous_or_matching_scale_does_not_establish_a_conflict(body):
    assert year_table_conflict(SCALE, body) is None


@pytest.mark.parametrize("query", [
    FINAL.replace("정정된", "정정 전"),
    FINAL.replace("확정값", "미확정값"),
    FINAL.replace("정정된", "정정 중인"),
    FINAL.replace("확정값을", "확정값이 왜 무효인지"),
    FINAL.replace("확정값을", "확정값의 상태를"),
    FINAL.replace("2018년도", "2017년 및 2018년"),
    FINAL.replace("2018년도", "2018년 1분기"),
    FINAL.replace("도서 대출 건수", "도서 대출 건수와 반납 건수"),
    SCALE.replace("천 건 단위로 적은", "천 건 단위로 환산한"),
    SCALE.replace("천 건", "건 또는 천 건"),
    SCALE.replace("도서 대출 건수", "도서 대출 건수와 반납 건수를 비교한 결과"),
    SCALE.replace("그대로 ", ""),
    "2018년 도서 대출 건수 표를 그대로 인용해 줘.",
])
def test_general_status_comparison_and_conversion_questions_are_unchanged(query):
    assert year_table_conflict(query, PENDING) is None
    assert year_table_conflict(query, COUNTS) is None


@pytest.mark.parametrize("kind", ["plain_text", "collection_record", "metadata_observation"])
def test_only_rendered_markdown_is_considered_a_table(kind):
    page = {"content_kind": kind, "title": "도서 대출 건수", "markdown": PENDING}
    alignment = evaluate_document_alignment(page, build_query_plan(FINAL))
    assert alignment["reason"] != "table_status_mismatch"
