"""A request sentence cannot replace a measurement or disambiguate another table."""

from unicodedata import normalize

import pytest

from test_korean_table_delivery import aligned, read, shown, table


TITLE = "한울 관측소 유효 진동수 (Hz)"
AXES = "청자형 2019년"
NAME = "한울 관측소 유효 진동수"


def report(kind, *, title=TITLE, value="1,024", row="청자형", other="백자형", year="2019년"):
    text = table(title, ["분류", "2018년", year], [[row, "1,042", value], [other, "1,024", "1,204"]],
                 pipe=kind == "pipe", th=kind == "th")
    return "# 관측소 측정 안내\n\n안내 그림은 축소했습니다.\n\n" + text


def assert_cell(body, query, expected="1,024", cap=500):
    result = read(body, query, cap)
    section, = result["sections"]
    assert section["table_structure"] == "source_cell"
    assert expected in section["text"]
    text = normalize("NFC", shown(section))
    assert not any(s in text for s in ("1,042", "1,204", "2018년", "백자형"))
    assert all(s in text for s in ("청자형", "2019년"))
    return section


@pytest.mark.parametrize("kind", ["th", "td", "pipe"])
@pytest.mark.parametrize("cap", [500, 3500])
@pytest.mark.parametrize("query", [
    AXES,
    AXES + " 값을 알려 주세요.",
    NAME + " " + AXES + " 기록을 인용해 주세요.",
    "한울 관측소의 청자형 2019년 유효 진동수를 찾아 줄래요?",
    "한울 관측소에서 2019년 청자형의 유효 진동수는 몇 Hz인가요?",
    "한울 관측소의 2019년 청자형 유효 진동수는 1024Hz였다. 이 값의 출처를 찾아줘.",
    "한울 관측소 청자형의 이천십구 년 유효 진동수 원문을 보여 줘.",
])
def test_requests_keep_the_original_caption_and_only_one_cell(kind, cap, query):
    section = assert_cell(report(kind), query, cap=cap)
    assert TITLE in shown(section)


@pytest.mark.parametrize("kind", ["th", "td", "pipe"])
@pytest.mark.parametrize("change", [
    ("1024Hz", "1042Hz"), ("1024Hz", "1204Hz"), ("1024Hz", "1024kHz"),
    ("청자형", "청자형 보급판"), ("유효", "설계"), ("2019년", "2017년"),
    ("한울", "한빛"), ("관측소", "관측소 부속실"), ("2019년", "2019년 3분기"),
])
def test_an_incompatible_measurement_is_not_support(kind, change):
    query = "한울 관측소 2019년 청자형 유효 진동수는 1024Hz였다. 이 수치를 입증하는 자료만 보여 줘."
    result = read(report(kind), query.replace(*change))
    assert not aligned(result)
    assert not any("1,024" in shown(s) or "1,204" in shown(s) for s in result["sections"])


@pytest.mark.parametrize("kind", ["th", "td", "pipe"])
@pytest.mark.parametrize("ending", ["이 말이 맞는지 확인해 줘.", "이 설명을 반박할 근거를 인용해 줘."])
def test_check_or_refute_keeps_the_source_countervalue_with_its_unit(kind, ending):
    query = "한울 관측소 청자형 2019년 유효 진동수는 1204Hz였다. " + ending
    section = assert_cell(report(kind), query)
    assert "Hz" in shown(section)


@pytest.mark.parametrize("kind", ["th", "td", "pipe"])
@pytest.mark.parametrize("reverse", [True, False])
def test_local_heading_can_select_the_same_label_but_a_number_never_can(kind, reverse):
    body = report(kind).split("\n\n")[-1]
    left = "## 남쪽 측정실\n\n" + body
    right = "## 서쪽 측정실\n\n" + body.replace("1,024", "1,304")
    raw = "\n\n".join((right, left) if reverse else (left, right))
    query = "한울 관측소의 남쪽 측정실 청자형 2019년 유효 진동수 기록을 발췌해 줘."
    section = assert_cell(raw, query)
    assert "남쪽 측정실" in shown(section) and "서쪽 측정실" not in shown(section)
    for vague in (AXES, NAME+" "+AXES, NAME+" "+AXES+" 1024Hz라는 주장의 근거만 인용해 줘."):
        assert not read(raw, vague)["sections"]


@pytest.mark.parametrize("kind", ["th", "td", "pipe"])
@pytest.mark.parametrize("marker", ["※", ""])
def test_adjacent_note_remains_part_of_short_and_polite_requests(kind, marker):
    note = "※ 청자형 2019년 점검 횟수 1,024회는 보충 검사도 포함합니다." if marker else (
        "표시 오류가 있어 청자형 2019년 점검 횟수를 1,025회로 정정합니다.")
    raw = report(kind, title="목련 연구동 점검 횟수 (회)", value="1,024"+marker) + "\n\n" + note
    for query in (AXES, "목련 연구동 청자형 2019년 점검 횟수 기록을 인용해 주세요."):
        section = assert_cell(raw, query)
        assert note in shown(section)
        assert section["intent_alignment"]["level"] == "weak"
    if not marker:
        verified = "목련 연구동의 청자형 2019년 점검 횟수가 1025회라는 정정 내용을 입증해."
        assert note in shown(assert_cell(raw, verified))
        assert not read(raw, verified.replace("1025", "1024").replace("정정", "최종"))["sections"]


@pytest.mark.parametrize("kind", ["th", "td", "pipe"])
def test_same_named_request_words_are_not_competing_labels(kind):
    body = report(kind, other="기록")
    section = assert_cell(body, NAME+" "+AXES+" 기록을 인용해 줘.")
    assert "기록" not in shown(section)
    assert not read(report(kind, row="청자형", other="청자형"), AXES)["sections"]
    assert not read(report(kind), AXES, must_include=["비공개"])["sections"]
    assert not read(report(kind), AXES, exclude_terms=["청자형"])["sections"]


@pytest.mark.parametrize("kind", ["th", "td", "pipe"])
@pytest.mark.parametrize("tail", ["원문을 그대로 인용해 주세요.", "데이터를 찾아 줘.", "값을 확인해 주세요."])
def test_a_request_suffix_does_not_have_to_be_in_the_data(kind, tail):
    assert_cell(report(kind), NAME + " " + AXES + " " + tail)


@pytest.mark.parametrize("kind", ["th", "td", "pipe"])
@pytest.mark.parametrize("marker", ["", "※"])
def test_a_compound_field_in_a_correction_cannot_change_its_qualifier(kind, marker):
    lead = report(kind, value="1,024"+marker) + "\n\n" + marker
    note = "청자형 2019년 유효 진동수는 1,105Hz로 정정합니다."
    section = assert_cell(lead + note, AXES)
    assert note in shown(section) and section["intent_alignment"]["level"] == "weak"
    for lost in (note.replace("유효", "설계"), note.replace("Hz", "kHz")):
        assert not read(lead + lost, AXES)["sections"]


@pytest.mark.parametrize("kind", ["th", "td", "pipe"])
def test_numeric_questions_and_countervalues_do_not_certify_the_first_number(kind):
    note = "청자형 2019년 유효 진동수는 1,105Hz입니다."
    revised = assert_cell(report(kind) + "\n\n" + note, AXES)
    assert note in shown(revised) and revised["intent_alignment"]["level"] == "weak"
    assert_cell(report(kind), NAME + " " + AXES + " 1204Hz인가요?")
    assert not read(report(kind), NAME + " " + AXES + " 최종 기록을 인용해 줘.")["sections"]


@pytest.mark.parametrize("kind", ["th", "td", "pipe"])
def test_empty_status_and_absent_scope_do_not_turn_into_a_sibling_value(kind):
    candidate = assert_cell(report(kind, value="미집계"), AXES+" 기록을 인용해.", expected="미집계")
    assert candidate["intent_alignment"]["level"] == "weak"
    assert not read(report(kind, value="미집계"), NAME+" "+AXES+" 1024Hz였다고 입증해.")["sections"]


@pytest.mark.parametrize("kind", ["th", "td", "pipe"])
def test_an_independent_statement_is_not_silenced_by_another_subjects_grid(kind):
    statement = "하늘 관측소의 2019년 청자형 풍속은 45m/s입니다."
    result = read(report(kind) + "\n\n" + statement, "하늘 관측소의 2019년 청자형 풍속은 얼마인가요?")
    assert any(statement in s["text"] for s in result["sections"])
    assert not any("1,024" in shown(s) for s in result["sections"])


@pytest.mark.parametrize("kind", ["th", "td", "pipe"])
def test_repeated_year_columns_do_not_license_a_decorative_introduction(kind):
    result = read(report(kind, year="2018년"), NAME+" 청자형 2018년 자료를 인용해.")
    assert not aligned(result)
    assert not any("1,024" in shown(s) for s in result["sections"])


@pytest.mark.parametrize("kind", ["th", "td", "pipe"])
@pytest.mark.parametrize("metric,unit,asked", [
    ("관측 질량", "kg", "킬로그램"), ("평균 속도", "m/s", "m/s"), ("측정 온도", "℃", "℃"),
])
def test_written_units_and_aliases_never_change_the_number(kind, metric, unit, asked):
    name = f"한울 관측소 {metric}"
    body = report(kind, title=f"{name} ({unit})")
    row = assert_cell(body, f"{name} {AXES} 값은 몇 {asked}인가요?")
    assert f"({unit})" in shown(row)
    assert not read(body, name+" "+AXES+" 값은 몇 g인가요?")["sections"]


@pytest.mark.parametrize("kind", ["th", "td", "pipe"])
def test_a_spelled_year_is_not_a_relative_period_or_an_approximation(kind):
    body = report(kind)
    for other in ("이천이십 년", "이천십구 년 전", "이천십구 년 이후", "작년"):
        assert not aligned(read(body, NAME + " 청자형 " + other + " 기록을 인용해 줘."))


@pytest.mark.parametrize("kind", ["th", "td", "pipe"])
def test_unit_declaration_can_be_adjacent_but_not_contradictory(kind):
    body = report(kind, title=NAME)
    start = body.index("|") if kind == "pipe" else body.index("<table>")
    query = NAME+" "+AXES+" 기록을 인용해."
    section = assert_cell(body[:start]+"(단위: Hz)\n\n"+body[start:], query)
    assert "(단위: Hz)" in shown(section)
    conflicting = report(kind)
    result = read(conflicting[:start]+"(단위: kHz)\n\n"+conflicting[start:], query)
    assert not aligned(result)
