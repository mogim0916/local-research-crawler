"""Keep a Korean measurement tied to its original axes, scope and any local correction."""

import pytest

from test_korean_table_delivery import aligned, read, shown, table


def ledger(kind, caption, *, transpose=False, periods=("2016년", "2018년"), labels=("모형틀", "견본판")):
    columns = ["품목", *periods]
    rows = [[labels[0], "593", "359"], [labels[1], "359", "935"]]
    if transpose:
        columns = ["기간", *labels]
        rows = [[periods[0], "593", "359"], [periods[1], "359", "935"]]
    return table(caption, columns, rows, pipe=kind == "pipe", th=kind == "th")


def selected(body, query, *required):
    result = read(body, query)
    row, = result["sections"]
    assert row["table_structure"] == "source_cell"
    text = shown(row)
    assert all(part in text for part in ("359", *required))
    assert not any(part in text for part in ("935", "견본판", "593", "2016년"))
    return row


@pytest.mark.parametrize("kind", ["th", "td", "pipe"])
@pytest.mark.parametrize("question", [
    "인용할 수치는 은결 공장, 2018년, 모형틀 무상 배부 359세트.",
    "은결 공장에서 모형틀을 2018년에 무상 배부한 수량은 몇 세트인가요?",
    "은결 공장이 2018년 모형틀 359세트를 무상 배부했다는 대목을 찾아 주세요.",
    "은결 공장 모형틀 2018년 무상 배부 수량은 935세트 맞죠?",
    "은결 공장에서 모형틀을 이천십팔 년에 몇 세트나 무상 배부했대요?",
    "은결 공장의 2018년 모형틀 무상 배부량이 593세트라는 해석을 반박할 수치만 줘.",
])
def test_named_measure_can_be_expressed_as_a_verb_or_noun(kind, question):
    title = "은결 공장 무상 배부 (세트)"
    selected(ledger(kind, title), question, title, "모형틀", "2018년")


@pytest.mark.parametrize("kind", ["th", "pipe"])
@pytest.mark.parametrize("change", [
    ("359", "935"), ("359", "593"), ("세트", "개"), ("은결", "늘온"), ("무상", "유상"),
    ("무상", "일반인 무상"), ("배부", "반납"), ("배부", "배부하지 않았다고"),
    ("모형틀", "모형틀 부속품"), ("2018년", "2018년 상반기"), ("모형틀", "모형틀 및 견본판"),
])
def test_request_grammar_does_not_strip_a_material_condition(kind, change):
    body = ledger(kind, "은결 공장 무상 배부 (세트)")
    query = "인용할 항목은 은결 공장, 모형틀, 2018년 무상 배부 359세트."
    assert not read(body, query.replace(*change))["sections"]


@pytest.mark.parametrize("kind", ["th", "pipe"])
@pytest.mark.parametrize("transpose", [False, True])
def test_one_measurement_and_its_correction_share_both_physical_axes(kind, transpose):
    title = "소담 작업장 표면 처리 면적 (㎡)"
    body = ledger(kind, title, transpose=transpose)
    note = "정오표. 모형틀의 2018년 값을 377㎡로 고칩니다."
    question = "소담 작업장 모형틀 2018년 표면 처리 면적"
    source = body + "\n\n" + note
    for tail in ("은 얼마인가요?", "이 377㎡였다는 기록을 보여 줘.", "이 359㎡라는 주장을 반박해 줘."):
        row = selected(source, question + tail, title, "모형틀", "2018년", note)
        assert row["intent_alignment"]["level"] == "weak"
    assert not read(source, question + "은 359㎡였다. 이 주장을 입증해.")["sections"]
    for other in ("반납 면적", "수리비"):
        assert not aligned(read(source.replace("값", other), question + "은 얼마인가요?"))
    for conflicting in (note.replace("377㎡", "377ha"), note + "\n\n" + note.replace("377", "373"),
                        "견본판 2018년 표면 처리 면적은 373㎡로 정정합니다."):
        assert not read(body + "\n\n" + conflicting, question + "은 얼마인가요?")["sections"]


@pytest.mark.parametrize("kind", ["th", "pipe"])
def test_an_explicit_population_condition_cannot_be_reversed_or_removed(kind):
    title = "겨루터 재방문자 제외 이용 순인원 (명)"
    body = ledger(kind, title, labels=("봄", "겨울"))
    q = "겨루터의 2018년 봄 재방문자를 제외한 이용 순인원이 몇 명인지 알려 줘."
    selected(body, q, title, "봄", "2018년")
    for bad in (q.replace("제외", "포함"), q.replace("재방문자", "직원"), q.replace("순인원", "연인원"),
                q.replace("재방문자를 제외한 ", ""), q.replace("재방문자를 제외한", "제외한 재방문자를")):
        assert not read(body, bad)["sections"]


@pytest.mark.parametrize("kind", ["th", "pipe"])
def test_each_axis_must_be_unique_before_checking_the_requested_number(kind):
    body = ledger(kind, "겨루터 회수 수량 (개)")
    question = "인용할 항목은 겨루터 2018년 모형틀 회수 수량 359개."
    selected(body, question, "모형틀", "2018년")
    for competing in (body.replace("359", "802"), body):
        assert not read(body + "\n\n" + competing, question)["sections"]


@pytest.mark.parametrize("periods", [("1분기", "3분기"), ("4월", "12월"), ("발표 전", "발표 후"),
                                     ("월요일", "목요일"), ("작년 말", "올해 말")])
@pytest.mark.parametrize("transpose", [False, True])
def test_literal_time_label_and_a_local_qualification(periods, transpose):
    title = "선화 공방 출고 수량 (개)"
    body = ledger("th", title, transpose=transpose, periods=periods)
    note = f"덧붙임. 모형틀의 {periods[1]} 값을 368개로 수정합니다."
    query = f"선화 공방 {periods[1]} 모형틀 출고 수량이 359개라는데 확인 부탁해."
    if periods[0] == "발표 전":
        assert not aligned(read(body, query))
        return
    section = selected(body + "\n\n" + note, query, title, periods[1], note)
    assert section["intent_alignment"]["level"] == "weak"
    assert not read(body, f"선화 공방 모형틀 {periods[1]}에 935개 출고했다. 표에서 근거를 인용해.")["sections"]


@pytest.mark.parametrize("unit,claim", [("천 원", "35.9만 원"), ("㎡", "0.0359ha"), ("kg", "0.359톤")])
def test_exact_decimal_equivalence_never_rewrites_the_source_or_rounds(unit, claim):
    title = f"주안 연구소 모형 제작 실적 ({unit})"
    body = ledger("th", title)
    query = f"주안 연구소의 모형틀 2018년 모형 제작 실적이 {claim}이라는 근거를 인용해."
    section = selected(body, query, title, "2018년", "모형틀")
    assert section["intent_alignment"]["level"] == "weak" and claim not in shown(section)
    for wrong in (claim.replace("9", "91"), claim.replace("9", "8"), "-" + claim, "359회"):
        assert not read(body, query.replace(claim, wrong))["sections"]


@pytest.mark.parametrize("title,claim,other", [
    ("신규 포장 면적 (㎡)", "이음시 모형틀 구간에 2018년 359㎡를 새로 포장했다", "기존 포장 면적 (㎡)"),
    ("도색 완료 (건)", "이음시에서 모형틀 도색을 2018년 359건 끝냈다", "도색 신청 (건)"),
    ("일반부 수상작 (편)", "이음시 2018년 모형틀 일반부에서 359편이 수상했다", "학생부 수상작 (편)"),
])
def test_verbal_measurements_preserve_the_qualifier(title, claim, other):
    question = claim + "는 근거를 인용해 주세요."
    selected(ledger("th", "이음시 " + title), question, title, "모형틀", "2018년")
    assert not read(ledger("th", "이음시 " + other), question)["sections"]


@pytest.mark.parametrize("other", ["정회원 포함", "정회원 제외", "청소년부"])
@pytest.mark.parametrize("transpose", [True, False])
def test_count_conditions_apply_to_both_directions_of_time(other, transpose):
    source = ledger("pipe", f"매듭관 {other} 신규 등록 순인원 (명)", transpose=transpose, periods=("1분기", "2분기"))
    query = "매듭관 2분기 모형틀 성인부 신규 등록 순인원 359명이라는 표를 인용해."
    assert not read(source, query)["sections"]


@pytest.mark.parametrize("kind", ["th", "pipe"])
def test_same_axes_under_two_different_conditions_keep_only_the_requested_table(kind):
    title = "열린터 대면 상담 실적 (회)"
    body = ledger(kind, title, transpose=True, periods=("1분기", "2분기"))
    other = body.replace("대면", "비대면").replace("359", "803")
    question = "열린터는 2분기에 모형틀에서 실제로 연 대면 상담이 몇 번인가요?"
    row = selected(other + "\n\n" + body, question, title, "2분기", "모형틀")
    assert "803" not in shown(row)
    assert not read(other, question)["sections"]


def test_the_category_must_be_in_the_local_heading_if_missing_from_the_axis():
    title = "신우센터 실습 시간 (분)"
    body = ledger("th", title, transpose=True, periods=("3월", "5월"))
    question = "5월 신우센터 모형틀 과정의 실습 시간이 359분이었나요?"
    heading = "## 직무 과정"
    row = selected(heading + "\n\n" + body, question, heading, title, "모형틀", "5월")
    assert not aligned(read("## 다른 주제\n\n" + body, question))
    assert row["table_evidence"]["context"][0]["kind"] == "heading"


@pytest.mark.parametrize("kind", ["td", "pipe"])
@pytest.mark.parametrize("replacement", ["은결 공장 배부 횟수 (회)", "은결 공장 포장 횟수 (건)", "다른 공장 포장 횟수 (회)"])
def test_an_assertion_cannot_fall_back_to_an_unbound_grid(kind, replacement):
    body = ledger(kind, replacement, transpose=True, periods=("화요일", "목요일"))
    query = "은결 공장 목요일 모형틀 포장 횟수가 359회라는 표를 인용해."
    assert not read(body, query)["sections"]


def test_adjacent_external_captions_and_repeated_dates_do_not_establish_a_claim():
    plain = "| 연도 | 공동 | 단독 |\n|---|---|---|\n| 2017년 | 982 | 289 |"
    body = "동녘 작업소 분류 실적 (건)\n" + plain + "\n\n동녘 작업소 검수 실적 (건)\n" + plain.replace("982", "198")
    assert not aligned(read(body, "동녘 작업소 2017년 공동 검수 실적은 982건이다. 이 주장의 근거만 인용해."))
