"""Do not present an annual figure or a session count without its own qualifications."""

from unicodedata import normalize

import pytest

from test_korean_table_delivery import aligned, read, shown, table


QUESTION = "2021년 모래빛 공방의 판화 제작량은 몇 장인가요?"
QUANTITY = "‘2021년 모래빛 공방의 판화 제작량은 86장이다’라는 주장을 지지하는 근거를 인용해 줘."
COURSE = "9월 17일 유리 공예 3차 실제 신청 인원은 몇 명인가요?"


def annual(mode, note="", *, long=False, matrix=False):
    if matrix:
        head = ["작품", "2020년", "2021년"]
        records = [["도면", "117", "155"], ["판화", "129", "86"]]
        caption = "모래빛 공방 제작 수량 (장)"
    else:
        head = ["연도", "작품", "제작량(장)"]
        records = [[str(y), label, "86" if y == 2021 and label == "판화" else "132"]
                   for y in range(1998 if long else 2018, 2022)
                   for label in (["엽서", "도면", "광고지", "사진", "배너", "포스터", "전단", "판화"]
                                 if long else ["도면", "판화"])]
        caption = "모래빛 공방 연간 기록"
    block = table(caption, head, records, pipe=mode == "pipe", th=mode == "th")
    return "# 제작 실적\n\n" + block + ("\n\n" + note if note else "")


@pytest.mark.parametrize("mode", ["th", "td", "pipe"])
@pytest.mark.parametrize("cap", [500, 3500])
@pytest.mark.parametrize("note", [
    "※ 2021년 실제 판화 제작량은 68장입니다.",
    "※ 2021년 수치는 8월까지만 집계했습니다.",
    "※ 제작량은 모두 백 장 단위로 작성했습니다.",
])
def test_long_series_preserves_an_adjacent_qualification_in_one_unit(mode, cap, note):
    body = annual(mode, note, long=True)
    assert len(body) > 3500
    result = read(body, QUESTION, cap)
    row, = result["sections"]
    assert "86" in row["text"] and note in shown(row)
    assert row["table_structure"] == "source_row"
    assert not aligned(result)
    context = [x for x in row["table_evidence"]["context"] if x["kind"] == "adjacent_text"]
    assert [x["text"] for x in context] == [note]


@pytest.mark.parametrize("mode", ["th", "td", "pipe"])
@pytest.mark.parametrize("note", [
    "※ 실제 판화 제작량은 68장입니다.",
    "※ 2021년 판화의 실제 제작량은 68장입니다.",
    "※ 2021년 공개된 판화 제작량은 68장입니다.",
    "※ 2021년 확정 판화 제작량은 68장입니다.",
    "※ 2021년 판화 제작량은 실제 68장입니다.",
    "※ 2021년 수량은 천 장 단위입니다.",
    "단위: 천 장",
    "※ 2021년은 1월부터 7월까지의 기록입니다.",
    "※ 2021년 판화는 7월 말까지만 집계했습니다.",
    "※ 하반기만 집계했습니다.",
    "※ 2021년 수량은 2분기까지만 반영했습니다.",
])
def test_countervalues_periods_and_scale_on_short_tables_are_not_detached(mode, note):
    body = annual(mode, note)
    result = read(body, QUESTION)
    section, = result["sections"]
    assert note in shown(section) and "86" in section["text"]
    assert not aligned(result)


@pytest.mark.parametrize("mode", ["th", "pipe"])
@pytest.mark.parametrize("note", [
    "※ 2020년 실제 판화 제작량은 68장입니다.",
    "※ 2021년 실제 도면 제작량은 68장입니다.",
    "※ 2021년 도면은 7월 말까지만 집계했습니다.",
    "※ 2021년 판화 판매량은 68장입니다.",
    "※ 2021년 판매량은 상반기만 집계했습니다.",
    "※ 2021년 제작비는 천 원 단위입니다.",
    "※ 자료실 운영시간은 4월까지만 적용합니다.",
    "※ 자료실은 상반기만 운영합니다.",
    "※ 2021년 출고량의 단위는 천 장입니다.",
])
def test_another_metric_or_period_cannot_supply_the_qualification(mode, note):
    body = annual(mode, note, long=True)
    row, = read(body, QUESTION)["sections"]
    assert "86" in row["text"] and note not in shown(row)


@pytest.mark.parametrize("mode", ["th", "pipe"])
def test_an_unmarked_explanation_of_the_method_does_not_become_a_competing_footnote(mode):
    after = "공방별 기록을 합쳐 연간 제작량을 구했습니다. 작업 과정의 사진도 부록에 포함됩니다."
    body = annual(mode, after, long=True)
    row, = aligned(read(body, QUESTION))
    assert "86" in row["text"] and after not in shown(row)


@pytest.mark.parametrize("mode", ["th", "td", "pipe"])
def test_a_different_fields_note_is_not_a_prose_answer_to_a_bound_table_request(mode):
    other = "※ 2021년 판화 판매량은 68장입니다."
    row, = aligned(read(annual(mode, other), QUESTION))
    assert "86" in row["text"] and other not in shown(row)
    relevant = other.replace("판매량", "제작량")
    result = read(annual(mode, relevant), QUESTION)
    assert not aligned(result)
    assert relevant in shown(result["sections"][0])


@pytest.mark.parametrize("mode", ["th", "pipe"])
@pytest.mark.parametrize("query", [QUESTION, QUANTITY, QUANTITY.replace("지지", "반박")])
def test_stated_support_and_counterevidence_must_not_drop_the_reporting_window(mode, query):
    note = "※ 2021년은 8월까지만 집계했습니다."
    result = read(annual(mode, note), query)
    assert not aligned(result)
    assert all(note in shown(s) for s in result["sections"] if "86" in s["text"])


@pytest.mark.parametrize("mode", ["th", "td", "pipe"])
@pytest.mark.parametrize("note", [
    "※ 상반기만 집계했습니다.",
    "※ 단위는 백 장입니다.",
    "※ 2021년 수치는 잠정치입니다. 실제로는 68장입니다.",
    "※ 2021년 판화 실제 제작 수량은 68장입니다.",
    "※ 2021년 판화 제작량은 천 장 단위입니다.",
])
def test_matrix_axis_only_requests_do_not_detach_a_table_wide_condition(mode, note):
    body = annual(mode, note, matrix=True)
    result = read(body, "판화 2021년")
    row, = result["sections"]
    assert "86" in row["text"] and note in shown(row)
    assert not aligned(result)


@pytest.mark.parametrize("mode", ["th", "pipe"])
def test_competing_figure_without_a_year_cannot_amend_one_selected_year(mode):
    note = "※ 실제 판화 제작 수량은 68장입니다."
    body = annual(mode, note, matrix=True)
    result = read(body, "판화 2021년")
    assert not aligned(result)
    assert all(note in shown(s) for s in result["sections"] if "86" in s["text"])


@pytest.mark.parametrize("mode", ["th", "pipe"])
@pytest.mark.parametrize("matrix", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
def test_mixed_footers_cannot_hide_a_rival_value_under_an_unrelated_field(mode, matrix, reverse):
    pair = ["※ 2021년 실제 판화 제작량은 68장입니다.", "※ 2021년 도면 판매량은 118장입니다."]
    body = annual(mode, "\n\n".join(reversed(pair) if reverse else pair), long=True, matrix=matrix)
    result = read(body, "판화 2021년" if matrix else QUESTION)
    assert not aligned(result)
    assert all("86" not in s["text"] or pair[0] in shown(s) and pair[1] not in shown(s)
               for s in result["sections"])


@pytest.mark.parametrize("mode", ["th", "pipe"])
@pytest.mark.parametrize("matrix", [False, True])
def test_oversize_adjacent_note_with_a_delayed_condition_cannot_leave_one_figure(mode, matrix):
    note = "※ 2021년 판화 제작량은 " + "합산일을 확인한 후 " * 125 + "8월까지만 집계합니다."
    body = annual(mode, note, long=True, matrix=matrix)
    result = read(body, "판화 2021년" if matrix else QUESTION)
    assert all("86" not in s["text"] for s in result["sections"])


@pytest.mark.parametrize("mode", ["th", "pipe"])
@pytest.mark.parametrize("note", ["※ 2021년 실제 판화 제작량은 68장입니다.", "※ 단위는 백 장입니다."])
def test_a_marked_cell_preserves_its_own_countervalue_or_scale(mode, note):
    body = annual(mode, note, long=True).replace("86", "86※")
    row, = read(body, QUESTION)["sections"]
    assert "86※" in row["text"] and note in shown(row)
    assert row["intent_alignment"]["level"] == "weak"


def roster(mode, note, *, heading="비고", paired=False, change=False):
    names = ["강좌명", "회차", "운영일", "신청현황" if paired else "신청 인원", "전체 정원", heading]
    rows = [
        ["유리 공예", "1차", "9월 10일", "12명", "22명", "12명은 14명으로 정정"],
        ["유리 공예", "3차", "9월 17일", "모집/신청 : 22명 / 18명" if paired else "18명", "22명", note],
    ]
    if change:
        rows.reverse()
    return "# 공방 프로그램\n\n" + table("공예 수업", names, rows, pipe=mode == "pipe", th=mode == "th")


@pytest.mark.parametrize("mode", ["td", "th", "pipe"])
@pytest.mark.parametrize("cap", [500, 3500])
@pytest.mark.parametrize("heading,paired", [("비고", False), ("유의사항", True), ("조건", False)])
def test_a_session_correction_in_the_same_row_is_preserved(mode, cap, heading, paired):
    note = "18명은 잘못된 수치이며 실제 신청 인원은 21명입니다."
    body = roster(mode, note, heading=heading, paired=paired, change=cap == 500)
    result = read(body, COURSE, cap)
    section, = result["sections"]
    proof = section["table_evidence"]
    a, b = proof["value_char_range"]
    assert body[a:b] == "18명" and heading in shown(section)
    assert not aligned(result) and note in shown(section) and "14명" not in shown(section)
    x, y = proof["row_char_range"]
    part, = [c for c in proof["context"] if note in c.get("text", "")]
    assert x <= part["char_range"][0] < part["char_range"][1] <= y


@pytest.mark.parametrize("mode", ["th", "pipe"])
@pytest.mark.parametrize("note", [
    "1차 신청 인원은 실제 14명으로 정정합니다.",
    "9월 10일 신청 인원은 14명입니다.",
    "전체 정원은 실제 14명으로 정정합니다.",
    "대기 인원은 14명으로 정정합니다.",
    "강의실이 14호로 변경되었습니다.",
    "정원 18명은 오류이며 21명입니다.",
    "모집: 18명 → 21명",
    "18명에게는 수료증을 지급합니다.",
])
def test_a_foreign_session_or_another_fields_revision_is_not_attached(mode, note):
    section, = read(roster(mode, note), COURSE)["sections"]
    assert "18명" in section["text"] and note not in shown(section)


@pytest.mark.parametrize("note", [
    "18 명은 오기입니다. 21명으로 바로잡습니다.",
    "18명이 아닌 21명입니다.",
    "3차 신청한 인원은 실제 21명입니다.",
    "기존 회원만 집계, 신규는 제외",
    "신청 인원은 9월 12일까지만 집계했습니다.",
    "9월 12일까지 신청한 인원만 포함합니다.",
    "신청 인원은 1차를 제외한 집계입니다.",
])
def test_count_qualifications_can_refer_to_the_field_or_original_number(note):
    section, = read(roster("pipe", note, heading="설명"), COURSE)["sections"]
    assert "18명" in section["text"] and note in shown(section)
    assert section["intent_alignment"]["level"] == "weak"


@pytest.mark.parametrize("mode", ["th", "pipe"])
def test_a_non_note_column_must_explicitly_correct_the_original_count(mode):
    note = "신청 인원 18명은 기입 오류로 21명입니다."
    for revised in (note, note.replace("신청", "대기"), note.replace("18명", "15명")):
        section, = read(roster(mode, revised, heading="확인란"), COURSE)["sections"]
        assert (revised in shown(section)) == (revised == note)


@pytest.mark.parametrize("mode", ["th", "pipe"])
def test_an_oversized_critical_note_cannot_leave_the_old_count(mode):
    note = "신청 인원은 " + "재확인 결과 " * 100 + "18명이 아닌 21명입니다."
    body = roster(mode, note)
    assert all("18명" not in s["text"] for s in read(body, COURSE)["sections"])
    row, = read(body, COURSE, 3500)["sections"]
    assert note in shown(row)


def test_note_matching_keeps_normalization_and_crlf_out_of_the_source():
    note = "※ 2021년 판화의 실제 제작량은 68장입니다."
    source = normalize("NFD", annual("pipe", note).replace("\n", "\r\n"))
    section, = read(source, QUESTION)["sections"]
    assert normalize("NFD", note) in shown(section)
