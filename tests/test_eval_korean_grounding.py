"""Only the supplementary audit binds Korean time and projected table labels."""
from copy import deepcopy

import pytest

from local_crawler.devdocs import DevDocs
from test_eval_korean_audit import case, delivery, g, markdown, scored
from test_korean_table_context import CODE, QUESTION, report
from test_korean_table_delivery import MATRIX_QUERY, matrix, table
from test_korean_table_qualifications import COURSE, roster


@pytest.mark.parametrize(("term", "phrase", "ok"), [
    ("오후 4시", "오후 4시 정각에 마감", True),
    ("오후 4시", "오후 4시 00분에 마감", True),
    ("오후 4시", "오후 4시 0분 03초에 마감", False),
    ("오후 4시", "오후 4시 정각부터 6시까지", False),
    ("오후 4시", "오후 4 시에 마감", True),
    ("오후 4시", "오후 4시30분에 마감", False),
    ("오후 4시", "오후 4시 반에 마감", False),
    ("오후 4시", "오후 4시 삼십 분", False),
    ("오후 4시", "오후 4시간", False),
    ("4시", "14시", False),
    ("4시", "4시 15분", False),
    ("4", "오후 4시 30분", False),
    ("30분", "오후 4시 30분", False),
    ("오후 4시", "오후 4시부터 오후 5시까지", False),
    ("오후 4시", "오후 3시~오후 4시", False),
    ("오후 4시", "오후 4시-5시", False),
    ("오후 4시", "오후 4시가 아니라 5시입니다", False),
    ("오후 네 시", "오후 네 시 반", False),
    ("오후 네 시 반", "오후 네 시 반에 시작", True),
    ("오후 4시 30분", "오후 4시 30분 12초", False),
    ("오전 10시부터 오전 11시까지", "오전 10시부터 오전 11시까지", True),
    ("16:00", "16:00:45", False),
    ("16:00", "16:00~18:00", False),
    ("16:00", "16:00 정각", True),
    ("30명", "30명이 아니다", False),
    ("30명", "약 30명 이상", False),
    ("30명", "30명에서 40명", False),
    ("30명", "30명이 아니라 40명입니다.", False),
    ("30명이 아니라", "30명이 아니라 40명입니다.", True),
    ("30명 이상", "30명 이상입니다.", True),
])
def test_clock_and_quantity_boundaries(term, phrase, ok):
    assert g.contains(term, phrase) is ok


@pytest.mark.parametrize("suffix", [" 30분", "반", "부터 오후 5시까지"])
def test_rehashed_deadline_does_not_inherit_the_literal_hit(suffix):
    c = case("g11")
    c["html"] = c["html"].replace("오후 4시", "오후 4시" + suffix)
    row = scored(c, delivery(c, promote=True))
    assert row["matched"] and row["execution"] == "ok"
    assert row["audit"]["wrong_promotion"] and not row["audit"]["bound_match"]
    assert g.contains("30명", "약 30명 이상", exposure=True)


NOTE = "※ 2016년 지도 인수 수량은 731묶음으로 정정합니다."
GUIDE = "참여 연도에 따른 차이가 있습니다. 해당 연도 세부 지침도 확인하세요."
CONDITION = "실습 포함 총 24시간 이상"
CORRECTION = "18명은 잘못된 수치이며 실제 신청 인원은 21명입니다."
UNIT = "(단위: kg)"
ANNUAL_NOTE = "※ 2020년 수치는 8월까지만 집계했습니다."
SUMMARY = table("프로그램별 이수 기준표", ["구분", "준비시간", "교육시간 (총계)", "과제시간"], [
    ["이수기준", "14시간 이상", "24 시간 이상", "3시간 이상"],
    ["비고", "정리 포함 총 14시간 이상", CONDITION, "평가 포함"]], pipe=False)
KEY = table("지역별 숙성 기간", ["구분", "숙성기간(일)", "기타"],
            [["북부", "7.20", "비고"], ["남부", "3.5", "기타"]], pipe=False)


def _example(name):
    raw, query, terms = matrix(False), MATRIX_QUERY, ["지도", "2016년", "742", "다온 인쇄소"]
    if name == "footnote":
        raw = matrix(False, "※") + f"<p>{NOTE}</p>"
        terms.append(NOTE)
    if name == "summary":
        raw = f"<h2>프로그램별 이수 기준표</h2><p>{GUIDE}</p>" + SUMMARY
        query = "프로그램별 이수 기준표에서 실습을 포함한 교육시간 총계는 몇 시간 이상인가요?"
        terms = ["이수기준", "24시간 이상", CONDITION, GUIDE]
    if name == "roster":
        raw = roster("th", CORRECTION, paired=True).split("\n\n")[1]
        query, terms = COURSE, ["3차", "9월 17일", "18명", CORRECTION]
    if name == "key":
        raw, query, terms = KEY, "북부의 숙성 기간은 몇 일인가요?", ["구분", "북부", "숙성기간(일)", "7.20"]
    if name == "second":
        raw = matrix(False, title="달빛 공방 출고 수량 (상자)") + "<p>다음 기록</p>" + raw
    if name in {"unit", "adjacent"}:
        raw = report(number=CODE).split("\n\n")[-1]
        raw = "<h2>수확량 조사</h2>" + (f"<p>{UNIT}</p>{raw}" if name == "unit" else f"{raw}<p>{ANNUAL_NOTE}</p>")
        query = QUESTION
        terms = ["2020년", "성인", "오이", "2,581", UNIT if name == "unit" else ANNUAL_NOTE]
    if name == "unit_cell":
        raw = report(number=CODE).split("\n\n")[-1].replace("수확량(kg)", "수확량")
        raw = raw.replace("자료 번호</th>", "자료 번호</th><th>단위</th>")
        raw = raw.replace("</td></tr>", "</td><td>kg</td></tr>")
        query, terms = QUESTION, ["2020년", "성인", "오이", "2,581", "kg"]
    source = f"<html><body><article><h1>자료</h1>{raw}</article></body></html>"
    return case("h2-22") | dict(html=source, query=query, must_include=terms)


def _served(name, cap=500):
    """Use real extractor/selector coordinates, with independently authored targets."""
    c = _example(name)
    body = markdown(c)
    page = dict(url=c["url"], markdown=body, devdocs={"content_sha256": g.digest(body)})
    read = DevDocs(None).select_sections([page], c["query"], max_chars_per_section=cap)
    section, = [s for s in read["sections"] if s.get("table_evidence")]
    result = delivery(c, section["text"])
    result["sections"][0].update({k: deepcopy(section[k]) for k in (
        "char_range", "table_structure", "table_evidence", "heading_path")})
    return c, body, result


@pytest.mark.parametrize("name", ["matrix", "footnote", "summary", "roster", "key", "second",
                                  "unit", "unit_cell", "adjacent"])
@pytest.mark.parametrize("cap", [500, 3500])
def test_verified_original_coordinates(name, cap):
    c, _, result = _served(name, cap)
    proof = result["sections"][0]["table_evidence"]
    if name == "key":
        assert [i["text"] for i in proof["context"] if i["kind"] == "header_cell"] == [
            "<th>구분</th>", "<th>숙성기간(일)</th>"]
    if name == "second":
        assert proof["table_index"] == 1
    if name == "unit_cell":
        assert any(i["kind"] == "unit_cell" for i in proof["context"])
    a = scored(c, result, cap)["audit"]
    assert not a["problems"] and a["bound_match"] and a["delivery_ok"]
    assert not a["supported_match"]  # A changed fixture has no independent stance label.


def _retarget(body, entry, value, *, field=""):
    i = body.index(value)
    entry[field + "char_range"] = [i, i + len(value)]
    entry[field + "text_sha256"] = g.digest(value)
    if not field:
        entry["text"] = value


@pytest.mark.parametrize(("name", "kind", "value"), [
    ("matrix", "header_row", "2015년"),
    ("matrix", "header_row", "2016"),
    ("matrix", "row_label_cell", "엽서"),
    ("matrix", "caption", "인쇄소"),
    ("second", "caption", "달빛 공방 출고 수량 (상자)"),
    ("second", "header_row", "2016년"),
    ("key", "header_cell", "기타"),
    ("summary", "heading", "# 자료"),
    ("summary", "adjacent_text", "참여 연도에 따른 차이가 있습니다."),
    ("summary", "column_note", "정리 포함 총 14시간 이상"),
    ("summary", "column_note_label", "이수기준"),
    ("roster", "column_note", "12명은 14명으로 정정"),
    ("roster", "column_note_label", "전체 정원"),
    ("footnote", "footnote", "※ 2016년 지도 인수 수량은 731묶음"),
    ("unit", "unit", "kg"),
    ("unit_cell", "unit_cell", "kg"),
    ("adjacent", "adjacent_text", "※ 2020년 수치는 8월까지만"),
])
def test_rehashed_foreign_label_cannot_travel(name, kind, value):
    c, body, result = _served(name)
    labels = result["sections"][0]["table_evidence"]["context"]
    label = next(i for i in reversed(labels) if i["kind"] == kind)
    _retarget(body, label, value)
    audit = scored(c, result)["audit"]
    assert audit["problems"] and not audit["delivery_ok"]


@pytest.mark.parametrize("change", ["index", "header_parent", "other_role", "substring", "note_only", "unknown"])
def test_table_parent_and_individual_values_are_independently_bound(change):
    c, body, result = _served("roster")
    proof = result["sections"][0]["table_evidence"]
    if change == "index":
        proof["table_index"] = 1
    if change == "header_parent":
        header = next(i for i in proof["context"] if i["kind"] == "header_row")
        _retarget(body, header, header["text"], field="row_")
    if change in {"other_role", "substring"}:
        full = result["sections"][0]["text"]
        text = "22명" if change == "other_role" else "8명"
        start = body.index(full) + full.index(text)
        proof.update(value_char_range=[start, start + len(text)], value_text_sha256=g.digest(text))
    if change == "note_only":
        proof["context"] = [i for i in proof["context"] if i["kind"] != "column_note_label"]
    if change == "unknown":
        proof["context"][0]["kind"] = "future_table_context"
    a = scored(c, result)["audit"]
    assert a["problems"] and not a["delivery_ok"]
    assert ("unsupported_table_context" in a["problems"]) is (change == "unknown")


def test_a_correction_or_the_other_count_cannot_replace_the_selected_value():
    c, _, result = _served("roster")
    for value in ("22명", "21명", "8명"):
        c["must_include"] = ["3차", "9월 17일", value]
        a = scored(c, result)["audit"]
        assert not a["problems"] and not a["bound_match"]


def test_identical_values_on_the_other_named_table_do_not_earn_credit():
    c, _, result = _served("second")
    c["query"] = "달빛 공방에서 지도를 2016년에 얼마나 출고했어?"
    c["must_include"] = ["지도", "2016년", "742"]
    result["query"] = result["intent_diagnostics"]["query_plan"]["raw_query"] = c["query"]
    a = scored(c, result)["audit"]
    assert not a["problems"] and not a["bound_match"]


@pytest.mark.parametrize(("name", "kind"), [("unit", "unit"), ("adjacent", "adjacent_text"),
                                            ("footnote", "footnote"), ("matrix", "caption")])
def test_critical_context_must_actually_be_visible(name, kind):
    c, _, result = _served(name)
    c["must_include"] = ["2,581"] if name in {"unit", "adjacent"} else ["742"]
    proof = result["sections"][0]["table_evidence"]
    next(i for i in proof["context"] if i["kind"] == kind).pop("text")
    a = scored(c, result)["audit"]
    assert not a["bound_match"] and not a["delivery_ok"]


@pytest.mark.parametrize(("name", "old", "new"), [
    ("unit", "(단위: kg)", "(단위: mg)"),
    ("unit", "수확량(kg)", "수확량(mg)"),
    ("adjacent", "※ 2020년", "※ 2019년"),
    ("footnote", "※ 2016년 지도", "※ 2016년 엽서"),
    ("footnote", "※ 2016년 지도", "† 2016년 지도"),
    ("matrix", "인수 수량 (묶음)", "인수 수량 (상자)"),
])
def test_rehashed_label_cannot_reverse_the_requested_unit_or_move_the_note(name, old, new):
    c, original, result = _served(name)
    c["html"] = c["html"].replace(old, new)
    c["must_include"] = [t for t in c["must_include"] if old not in t]
    body = markdown(c)
    assert body == original.replace(old, new) and len(old) == len(new)
    s, = result["sections"]
    for source in (s, result["pages"][0]):
        source.update(content_sha256=g.digest(body), raw_sha256=g.digest(c["html"]))
    proof = s["table_evidence"]
    for part in [proof, *proof["context"]]:
        for prefix in ("", "table_", "row_"):
            if prefix + "char_range" in part:
                text = body[slice(*part[prefix + "char_range"])]
                if not prefix:
                    part["text"] = text
                part[prefix + "text_sha256"] = g.digest(text)
    a = scored(c, result)["audit"]
    assert not a["bound_match"] and not a["delivery_ok"]


@pytest.mark.parametrize("attribute", ["hidden", "aria-hidden='TRUE'", "style='display: none !important'",
                                       "style='visibility: hidden'", "inert"])
def test_hidden_source_cannot_validate_the_same_extracted_offsets(attribute):
    c, body, result = _served("matrix")
    c["html"] = c["html"].replace("<td>742</td>", f"<td {attribute}>742</td>", 1)
    parsed = g.tables(g.source_dom(c), body)
    row, = result["sections"]
    with pytest.raises(ValueError, match="unsupported_table_layout"):
        g.context(row, body, tuple(row["char_range"]), parsed, 500)
