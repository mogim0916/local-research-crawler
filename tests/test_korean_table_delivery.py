"""Exact field ownership for Korean matrices, enrolment totals and catalogue rows."""

from hashlib import sha256
from unicodedata import normalize

import pytest

from local_crawler.devdocs import DevDocs
from local_crawler.query_intent import build_query_plan
from test_research_intent import exact_sections, make as make, url


def digest(text):
    return sha256(text.encode()).hexdigest()


def table(title, columns, rows, *, pipe, th=False):
    if pipe:
        def line(row):
            return "| " + " | ".join(row) + " |"

        sep = "|---" * len(columns) + "|"
        return "\n".join([line([title, *([""] * (len(columns) - 1))]), sep,
                          line(columns), sep, *(line(r) for r in rows)])
    head = "".join(f"<th>{x}</th>" for x in columns)
    data = ""
    for row in rows:
        cells = "".join(f"<th>{x}</th>" if th and not i else f"<td>{x}</td>" for i, x in enumerate(row))
        data += f"<tr>{cells}</tr>"
    return f"<table><caption>{title}</caption><thead><tr>{head}</tr></thead><tbody>{data}</tbody></table>"


def read(body, query, cap=500, **kwargs):
    page = {"url": url("report"), "markdown": body, "devdocs": {"content_sha256": digest(body)}}
    result = DevDocs(None).select_sections(
        [page], query, plan=build_query_plan(query, **kwargs), max_chars_per_section=cap)
    assert result["alignments"][0]["semantic_truth_verified"] is False
    for s in result["sections"]:
        a, b = s["char_range"]
        assert body[a:b] == s["text"] and s["content_sha256"] == digest(body) and b-a <= cap
        if ev := s.get("table_evidence"):
            left, right = ev["table_char_range"]
            x, y = ev.get("row_char_range", [a, b])
            assert left <= x <= a < b <= y <= right and digest(body[x:y]) == ev["row_text_sha256"]
            assert digest(body[left:right]) == ev["table_text_sha256"]
            if s["table_structure"] == "source_cell":
                assert digest(body[a:b]) == ev["cell_text_sha256"]
            assert sum(i["char_range"][1]-i["char_range"][0] for i in ev["context"]) <= cap
            assert len(ev["context"]) <= 8
            for item in ev["context"]:
                m, n = item["char_range"]
                assert (n <= a or m >= b) and item["text"] == body[m:n]
                assert digest(body[m:n]) == item["text_sha256"]
    return result


def shown(section):
    return "\n".join([section["text"], *(s.get("text","") for s in section.get("table_evidence", {}).get("context", []))])


def aligned(result):
    return [s for s in result["sections"] if s["intent_alignment"]["level"] in {"strong", "medium"}]


def matrix(pipe, marker="", *, title="다온 인쇄소 인수 수량 (묶음)", th=True):
    return table(title, ["종류", "2015년", "2016년", "2017년"],
                 [["지도", "724", "742" + marker, "729"], ["엽서", "742", "724", "730"]],
                 pipe=pipe, th=th)


MATRIX_QUERY = "다온 인쇄소에서 지도를 2016년에 몇 묶음 인수했어?"


@pytest.mark.parametrize("pipe", [False, True])
@pytest.mark.parametrize("cap", [500, 3500])
@pytest.mark.parametrize("query", [
    MATRIX_QUERY,
    "다온 인쇄소의 지도 2016년 인수 수량이 742묶음이라는 기록을 제시해.",
    "2016년 다온 인쇄소의 지도 인수량은 742묶음이 맞는지 확인해 줘.",
])
def test_one_physical_intersection_survives_the_two_stored_formats(pipe, cap, query):
    body = "# 업무 일지\n\n" + matrix(pipe) + "\n\n결과는 재고와 대조했습니다."
    row, = read(body, query, cap)["sections"]
    assert row["table_structure"] == "source_cell"
    assert row["text"] == ("742" if pipe else "<td>742</td>")
    text = shown(row)
    assert all(term in text for term in ("다온 인쇄소", "인수 수량", "묶음", "지도", "2016년"))
    assert not any(term in text for term in ("2015년", "2017년", "엽서", "724", "729"))


@pytest.mark.parametrize("pipe", [False, True])
@pytest.mark.parametrize("query", [
    "다온 인쇄소의 2016년 지도 인수량 724묶음을 뒷받침할 자료가 필요해.",
    MATRIX_QUERY.replace("인수", "반납"),
    MATRIX_QUERY.replace("2016년", "2014년"),
    MATRIX_QUERY.replace("다온", "푸른"),
    MATRIX_QUERY.replace("묶음", "장"),
    MATRIX_QUERY.replace("지도를", "해도를"),
])
def test_the_right_number_in_the_wrong_row_column_or_role_never_licenses_support(pipe, query):
    result = read(matrix(pipe), query)
    assert not aligned(result)


@pytest.mark.parametrize("pipe", [False, True])
@pytest.mark.parametrize("mark", ["", "※"])
def test_the_same_year_and_item_keep_the_adjacent_correction(pipe, mark):
    note = "※ 2016년 지도 인수 수량은 731묶음으로 정정합니다."
    body = matrix(pipe, mark) + "\n\n" + note
    result = read(body, MATRIX_QUERY)
    section, = result["sections"]
    assert "742" in section["text"] and note in shown(section)
    assert not aligned(result)


@pytest.mark.parametrize("pipe", [False, True])
def test_an_unrelated_table_and_its_note_cannot_supply_the_intersection(pipe):
    other = matrix(pipe, title="달빛 공방 출고 수량 (상자)")
    body = other + "\n\n" + matrix(pipe)
    row, = read(body, MATRIX_QUERY)["sections"]
    assert row["table_evidence"]["table_char_range"][0] > len(other)
    assert "달빛" not in shown(row)
    bad = matrix(pipe, "※") + "\n\n※ 2016년 지도 발행 수량은 742묶음으로 정정합니다."
    assert not any("742※" in shown(s) for s in read(bad, MATRIX_QUERY)["sections"])


REGISTRATION = "여름 사진교실 제3기(7월 18일) 예약현황에서 실제 신청 인원은 몇 명인가요?"
GENERAL = "여름 사진교실은 일반 신청 인원 23명이고 전체 정원은 40명입니다."


def roster(pipe, *, order=False, changed=False):
    headings = ["기수명", "운영기간", "신청현황", "상태"]
    def row(k, day, actual):
        labels = "신청/모집" if order else "모집/신청"
        values = f"{actual}명 / 23명" if order else f"23명 / {actual}명"
        return [f"*기수명* ({k}기) 여름 사진교실 (7월 {day}일)", "2025/07/16 ~ 2025/07/19",
                f"*신청현황* {labels} : {values}", "[마감]" if pipe else "마감"]
    rows = [row(1, 16, 23), row(2, 17, 18), row(3, 19 if changed else 18, 17)]
    return "# 여름 사진교실\n\n" + table("회차별 예약현황", headings, rows, pipe=pipe) + "\n\n" + GENERAL


@pytest.mark.parametrize("pipe", [False, True])
@pytest.mark.parametrize("order", [False, True])
@pytest.mark.parametrize("cap", [500, 3500])
async def test_a_session_total_cannot_be_answered_from_the_general_quota(make, cap, pipe, order):
    body = roster(pipe, order=order)
    service = make([("report", "", body)])
    reply = await service.research_web(REGISTRATION, urls=[url("report")], max_chars_per_section=cap)
    assert not reply["failed_urls"]
    exact_sections(reply, service)
    row, = reply["sections"]
    assert "3기" in shown(row) and "7월 18일" in shown(row)
    assert "17명" in row["text"] and "40명" not in shown(row) and "18명" not in shown(row)
    assert ("신청/모집" if order else "모집/신청") in shown(row)
    assert "23명" in shown(row) and row.get("table_evidence")
    position = reply["pages"][0]["intent_alignment"]["table_record"]
    assert body[slice(*position["value_char_range"])] == "17명"
    assert digest("17명") == position["value_text_sha256"]
    assert row["table_evidence"]["value_char_range"] == position["value_char_range"]
    assert row["table_evidence"]["value_text_sha256"] == position["value_text_sha256"]


@pytest.mark.parametrize("pipe", [False, True])
@pytest.mark.parametrize("change", ["day", "session", "unknown", "missing", "ambiguous", "other-activity"])
def test_weak_or_withheld_when_a_session_or_role_cannot_be_resolved(pipe, change):
    body = roster(pipe, changed=change == "day")
    if change == "session":
        body = body.replace("(3기)", "(4기)")
    elif change == "unknown":
        body = body.replace("모집/신청", "로그인/대기")
    elif change == "missing":
        body = body.replace("23명 / 17명", "23명")
    elif change == "ambiguous":
        body = body.replace("(2기)", "(3기)").replace("7월 17일", "7월 18일")
    elif change == "other-activity":
        body = body.replace("여름 사진교실 (7월 18일)", "가을 미술교실 (7월 18일)")
    result = read(body, REGISTRATION)
    assert not aligned(result)
    assert not result["alignments"][0].get("table_record")


@pytest.mark.parametrize("pipe", [False, True])
def test_capacity_actual_and_waiting_are_separate_columns(pipe):
    body = table("여름 사진교실 예약현황", ["회차", "운영일", "모집 인원", "실제 신청 인원", "대기 인원"],
                 [["1회", "8월 1일", "18명", "14명", "2명"], ["2회", "8월 4일", "18명", "15명", "3명"]], pipe=pipe)
    for field, value in (("모집", "18명"), ("신청", "15명"), ("대기", "3명")):
        question = f"여름 사진교실 2회 8월 4일의 {field} 인원은 몇 명인가요?"
        answer = read(body, question)
        section, = answer["sections"]
        where = answer["alignments"][0]["table_record"]
        assert body[slice(*where["value_char_range"])] == value
        assert value in shown(section) and "8월 1일" not in shown(section)


@pytest.mark.parametrize("pipe", [False, True])
@pytest.mark.parametrize("cap", [500, 3500])
def test_course_identity_includes_the_term_and_visible_label(pipe, cap):
    names = ["학년", "학기", "교과목명", "학수번호", "학점"]
    key = "환경학과/ 생태 실습(심화)"
    link = "[환경학과/ 생태 실습(심화)](https://school.example.test/course?code=OTHER777)" if pipe else key
    body = table("교과목 안내", names, [
        ["2학년", "1학기", key, "EN114", "4"],
        ["2학년", "2학기", link, "EN202", "3"],
        ["3학년", "2학기", key, "EN318", "5"]], pipe=pipe)
    query = "교과목 안내 표에서 2학년 2학기 환경학과 생태 실습(심화)의 학수번호는 무엇인가요?"
    item, = read(body, query, cap)["sections"]
    assert "EN202" in item["text"] and "OTHER777" not in shown(item)
    for text in ("환경학과", "생태 실습(심화)", "학수번호", "2학년", "2학기"):
        assert text in shown(item)
    assert not any(t in shown(item) for t in ("EN114","EN318","https://"))
    assert not aligned(read(body, query.replace("2학년", "1학년"), cap))


@pytest.mark.parametrize("pipe", [False, True])
def test_course_credit_is_bound_to_the_written_subject_and_code(pipe):
    rows = [[f"PX{i:03}", f"과목 {i}", "4"] for i in range(35)]
    rows.append(["MM105", "물질의 성질 (실험)", "1"])
    body = table("교과목 목록", ["과목코드", "과목명", "학점"], rows, pipe=pipe)
    query = "교과목 목록에서 MM105 물질의 성질 (실험)은 몇 학점인가요?"
    row, = read(body, query)["sections"]
    assert row["text"] in ("1", "<td>1</td>")
    assert all(s in shown(row) for s in ("교과목 목록", "학점", "MM105", "물질의 성질"))
    assert "PX034" not in shown(row)
    assert not aligned(read(body, query.replace("MM105", "PX034")))


@pytest.mark.parametrize("ending", ["\n", "\r\n"])
@pytest.mark.parametrize("size", [499, 500, 501])
def test_only_the_terminating_line_break_can_fall_outside_the_excerpt(ending, size):
    query = "2018년 맑은 검수소의 아동 검사 건수는 몇 건인가요?"
    raw = table("맑은 검수소 연간 기록", ["연도", "대상", "검사 건수(건)"],
                [["2018년", "아동", "42"], ["2019년", "성인", "59"]], pipe=False)
    raw = raw.replace("<table>", "<table>" + " " * (size-len(raw)))
    assert len(raw) == size
    body = "# 검수소\n\n" + raw + ending + ending + "정리 방법은 담당자에게 문의해주세요."
    section, = read(body, query)["sections"]
    assert "42" in section["text"]
    if size<=500:
        assert raw in section["text"]
    else:
        assert section["table_structure"] == "source_row"


@pytest.mark.parametrize("tag", ["hidden", "aria-hidden='true'", "style='display:none'"])
def test_new_cell_recovery_cannot_reopen_invisible_values(tag):
    body = matrix(False).replace("<td>742</td>", f"<td {tag}>742</td>")
    assert "742" not in "".join(shown(r) for r in read(body, MATRIX_QUERY)["sections"])
    assert not any(r.get("table_evidence") for r in read("~~~html\n"+body+"\n~~~", MATRIX_QUERY)["sections"])


def test_decomposed_korean_keeps_the_original_label_offsets():
    raw = normalize("NFD", matrix(False))
    item, = read(raw, MATRIX_QUERY)["sections"]
    assert normalize("NFD", "지도") in shown(item)


@pytest.mark.parametrize("pipe", [False, True])
@pytest.mark.parametrize("marked", [False, True])
def test_a_summary_measure_keeps_the_same_columns_note_and_local_policy(pipe, marked):
    query = "프로그램별 이수 기준표에서 실습을 포함한 교육시간 총계는 몇 시간 이상인가요?"
    guide = "참여 연도에 따른 차이가 있습니다. 해당 연도 세부 지침도 확인하세요."
    note = "실습 포함 총 24시간 이상"
    text = "## 프로그램별 이수 기준표\n\n" + guide + "\n\n" + table(
        "프로그램별 이수 기준표",
        ["구분", "준비시간", "교육시간 (총계)", "과제시간"],
        [["이수기준", "14시간 이상", "24 시간 이상", "3시간 이상"],
         ["비고", "정리 포함 총 14시간 이상", note if not marked else "실습 제외 총 18시간 이상", "평가 포함"]],
        pipe=pipe)
    result = read(text, query)
    if marked:
        assert not aligned(result)
        return
    section, = result["sections"]
    evidence = shown(section)
    assert all(x in evidence for x in ("이수기준", "24 시간 이상", "교육시간", "비고", note, guide))
    assert "정리 포함" not in evidence and "3시간" not in evidence


@pytest.mark.parametrize("pipe", [False, True])
def test_application_dates_cannot_replace_the_requested_operating_year(pipe):
    text = roster(pipe).replace("2025/07/16", "2024/07/16").replace("2025/07/19", "2024/07/19")
    result = read(text + "\n\n2025년에도 신청을 받습니다.", "2025년 " + REGISTRATION)
    assert not aligned(result) and not result["alignments"][0].get("table_record")


@pytest.mark.parametrize("pipe", [False, True])
def test_no_credit_from_another_departments_equally_named_course(pipe):
    text = table("실습 교육과정", ["개설학과", "과목코드", "과목명", "학점"],
                 [["수학과", "MA314", "통계 실습", "3"], ["화학과", "CH401", "분석 실습", "4"]],
                 pipe=pipe)
    assert not aligned(read(text, "실습 교육과정에서 화학과의 통계 실습은 몇 학점인가요?"))
    row, = read(text, "실습 교육과정에서 수학과의 통계 실습은 몇 학점인가요?")["sections"]
    assert all(x in shown(row) for x in ("수학과", "MA314", "통계 실습", "학점", "3"))


def test_a_link_destination_is_not_a_course_name_or_a_code():
    text = table("과목 현황", ["과목명", "과목코드", "학점"],
                 [["[유기합성](https://example.test/FAKE998)", "OR123", "3"],
                  ["융합실습", "XX321", "4"]], pipe=True)
    assert not aligned(read(text, "과목 현황에서 FAKE998 유기합성은 몇 학점인가요?"))
    assert not aligned(read(text.replace("https://example.test/FAKE998", "javascript:noop"),
                            "과목 현황에서 OR123 유기합성은 몇 학점인가요?"))


@pytest.mark.parametrize("pipe", [False, True])
@pytest.mark.parametrize("role,expected,other", [("입수", "47", "74"), ("등록", "53", "35")])
@pytest.mark.parametrize("reverse", [True, False])
def test_the_action_must_agree_across_the_year_and_quantity_columns(pipe, role, expected, other, reverse):
    head = ["자료명", "입수 연도", "등록 연도", "입수 수량(장)", "등록 수량(장)"]
    rows = [["답사 사진", "2015년", "2016년", "74", "53"], ["답사 사진", "2016년", "2017년", "47", "35"],
            ["현장 지도", "2016년", "2016년", "74", "35"]]
    if reverse:
        head = [head[0], *reversed(head[1:])]
        rows = [[r[0], *reversed(r[1:])] for r in rows]
    body = table("달샘 기록관 연간 기록", head, rows, pipe=pipe, th=True)
    query = f"달샘 기록관에서 답사 사진을 2016년에 몇 장 {role}했나요?"
    row, = read(body, query)["sections"]
    assert row["text"] in (expected, f"<td>{expected}</td>")
    labels = shown(row)
    assert all(w in labels for w in ("답사 사진", "2016년", role + " 연도", role + " 수량(장)"))
    assert not any(w in labels for w in (other, "현장 지도", "2015년", "2017년"))
    assert not aligned(read(body, query.replace(role, "폐기")))


@pytest.mark.parametrize("pipe", [False, True])
def test_repeated_years_in_different_columns_do_not_identify_a_generic_total(pipe):
    head = ["항목", "입수 연도", "등록 연도", "수량(장)"]
    rows = [["답사 사진", "2015년", "2016년", "51"], ["답사 사진", "2016년", "2017년", "15"]]
    body = table("달샘 기록관 연간 기록", head, rows, pipe=pipe)
    query = "달샘 기록관에서 답사 사진을 2016년에 몇 장 등록했나요?"
    assert not aligned(read(body, query))


@pytest.mark.parametrize("pipe", [False, True])
def test_bare_year_headers_need_a_clear_annual_axis(pipe):
    raw = matrix(pipe, title="다온 인쇄소 연도별 인수량 (묶음)")
    for year in ("2015", "2016", "2017"):
        raw = raw.replace(year+"년", year)
    section, = read(raw, MATRIX_QUERY)["sections"]
    assert "742" in section["text"] and "724" not in shown(section)
    assert "2016" in shown(section) and "2015" not in shown(section)


@pytest.mark.parametrize("pipe", [False, True])
def test_the_same_course_can_qualify_its_credit_in_a_note_column(pipe):
    body = table("교과목 안내", ["학수번호", "과목명", "학점", "비고"],
                 [["EE103", "생태 해설", "1", "정정 중"], ["EE203", "생태 실습", "3", "확정"]],
                 pipe=pipe)
    query = "교과목 안내에서 EE103 생태 해설은 몇 학점인가요?"
    result = read(body, query)
    section, = result["sections"]
    assert "정정 중" in shown(section) and "확정" not in shown(section)
    assert not aligned(result)


@pytest.mark.parametrize("pipe", [False, True])
def test_revision_next_to_a_course_or_session_has_to_qualify_the_exact_result(pipe):
    course = table("교과목 안내", ["학수번호", "과목명", "학점"],
                   [["EE103", "생태 해설", "1"], ["EE203", "생태 실습", "3"]], pipe=pipe)
    q = "교과목 안내에서 EE103 생태 해설은 몇 학점인가요?"
    for text, query, note in [
        (course, q, "생태 해설의 학점은 2학점으로 정정합니다."),
        (roster(pipe).split("\n\n" + GENERAL)[0], REGISTRATION, "제3기 신청 인원은 16명으로 바로잡습니다."),
    ]:
        result = read(text + "\n\n" + note, query)
        section, = result["sections"]
        assert note in shown(section) and not aligned(result)


@pytest.mark.parametrize("pipe", [False, True])
def test_a_competing_term_or_another_session_does_not_supply_the_revision(pipe):
    note = "제1기 신청 인원은 16명으로 바로잡습니다."
    text = roster(pipe).split("\n\n" + GENERAL)[0] + "\n\n" + note
    result = read(text, REGISTRATION)
    assert not aligned(result)
    assert all(note not in shown(s) for s in result["sections"] if "17명" in s["text"])


@pytest.mark.parametrize("pipe", [False, True])
@pytest.mark.parametrize("unit", ["개", "묶음", "자루"])
def test_a_local_counter_does_not_license_a_replacement_in_another_unit(pipe, unit):
    body = matrix(pipe, "※").replace("묶음", "자루") + f"\n\n※ 2016년 지도 인수 수량은 732{unit}로 정정합니다."
    result = read(body, MATRIX_QUERY.replace("묶음", "자루"))
    assert not aligned(result)
    if unit == "자루":
        row, = result["sections"]
        assert "732자루" in shown(row) and "742※" in row["text"]
    else:
        assert not any("742※" in shown(s) for s in result["sections"])


@pytest.mark.parametrize("pipe", [False, True])
@pytest.mark.parametrize("label", ["학점 미확정", "학점이 확정되지 않았습니다", "변경 전 기록", "잠정치"])
def test_a_qualified_course_title_is_visible_but_never_promoted(pipe, label):
    query = "실습 교육과정에서 EE103 생태 해설은 몇 학점인가요?"
    body = table("실습 교육과정 · " + label, ["학수번호", "과목명", "학점"],
                 [["EE103", "생태 해설", "1"], ["EE203", "생태 실습", "3"]], pipe=pipe)
    result = read(body, query)
    row, = result["sections"]
    assert label in shown(row) and not aligned(result)


def test_a_missing_or_duplicate_caption_is_not_rebuilt_from_the_page_title():
    body = table("실습 교육과정</caption><caption>변경 전 기록", ["학수번호", "과목명", "학점"],
                 [["EE103", "생태 해설", "1"], ["EE203", "생태 실습", "3"]], pipe=False)
    result = read(body, "EE103 생태 해설은 몇 학점인가요?")
    assert not result["alignments"][0].get("table_record") and not aligned(result)
