"""A comparison inherits a reporting window until a nearer source states its own."""
from hashlib import sha256

import pytest

from local_crawler.universal_research import _quantity_preview_limit
from test_decision_consistency import CLAIM, Model, _read
from test_korean_quantity_scope import CHECK, CONTACTS, HEADER, REFUTE, SUPPORT, Counter
from test_korean_table_delivery import matrix, read, shown
from test_quotation_numeric_rows import table


SENTENCE = "성인 방문객 수가 65명입니다."
HALF = CLAIM.replace("성인", "상반기 성인")
HEADING = "# 2024년 상반기 통계"


@pytest.mark.parametrize("period", ["상반기", "제3분기"])
@pytest.mark.parametrize("html,multiple", [(False, False), (True, True)])
@pytest.mark.parametrize("verdict", [None, Model, Counter])
async def test_the_same_heading_scopes_both_the_prose_and_the_table(tmp_path, period, html, multiple, verdict):
    query = HALF.replace("상반기", period)
    heading = HEADING.replace("상반기", period)
    rows = table(HEADER, ("2024", "성인", "56"), html=html)
    body = "\n\n".join([heading, SENTENCE, *([CONTACTS, "### 세부 항목"] if multiple else []), rows])
    result, counts = await _read(tmp_path, query, body, verdict() if verdict else None, maximum=3500 if html else 500)
    assert counts["weak_sections"] and not counts["source_passages"]
    assert result["pages"][0]["intent_alignment"]["passage_condition_unbound"]


@pytest.mark.parametrize("period", ["상반기", "제3분기"])
@pytest.mark.parametrize("value,expected", [("65", "match"), ("56", "scope"), ("미집계", "scope")])
def test_a_period_in_the_record_overrides_the_table_default(period, value, expected):
    query = HALF.replace("상반기", period)
    source = "# 2024년 연간 통계\n\n2024년 " + period + " " + SENTENCE + "\n\n"
    for observed in (period.removeprefix("제"), "하반기", "연간"):
        for rows in (
            table(("연도", "기간", "대상", HEADER[-1]), ("2024", observed, "성인", value)),
            table(HEADER, ("2024년 " + observed, "성인", value), html=True),
        ):
            for extra in ("", CONTACTS + "\n\n"):
                page = {"markdown": source + extra + rows}
                wanted = expected if observed == period.removeprefix("제") else "match"
                assert _quantity_preview_limit(query, page, check_match=False) == wanted
    for row in (("2024", "성인", "56"), ("2023", "성인", "56"), ("2024", "어린이", "56")):
        assert _quantity_preview_limit(query, {"markdown": source + table(HEADER, row)}, check_match=True) == "match"


def test_quoted_period_request_and_the_specific_month_guard():
    query = "‘2024년 상반기 방문객 수는 65명이다’ 이 주장을 지지하는 근거를 인용해 줘."
    source = "2024년 상반기 방문객 수는 65명이다.\n\n"
    for period, expected in (("상반기", "scope"), ("하반기", "match"), ("연간", "match")):
        rows = table(("연도", "기간", "방문객 수(명)"), ("2024", period, "56"))
        assert _quantity_preview_limit(query, {"markdown": source + rows}, check_match=True) == expected
    dated = "2024년 3월 4일 " + SENTENCE + "\n\n" + table(HEADER, ("2024", "성인", "56"))
    query = CLAIM.replace("2024년", "2024년 3월 4일")
    assert _quantity_preview_limit(query, {"markdown": dated}, check_match=True) == "match"


@pytest.mark.parametrize("period", ["상반기", "제3분기"])
def test_only_the_requested_period_column_can_conflict(period):
    query = HALF.replace("상반기", period)
    header = ("연도", "대상", period + " 방문객 수(명)", "하반기 방문객 수(명)")
    for value, expected in (("65", "match"), ("56", "scope")):
        for order in ((0, 1, 2, 3), (0, 1, 3, 2)):
            rows = table(header, ("2024", "성인", value, "56"), order=order)
            body = f"# 2024년 자료\n\n2024년 {period} {SENTENCE}\n\n{rows}"
            assert _quantity_preview_limit(query, {"markdown": body}, check_match=True) == expected


@pytest.mark.parametrize("local", ["2024년 연간 ", "2024년 연도별 ", "## 2024년 연간 요약\n\n### 세부 항목\n\n"])
@pytest.mark.parametrize("value", ["65", "130"])
async def test_a_local_annual_statement_is_not_a_half_year_measurement(tmp_path, local, value):
    text = local + SENTENCE.replace("65", value)
    body = HEADING + "\n\n" + text
    for source in (body, text):
        page = {"title": HEADING[2:], "markdown": source}
        assert _quantity_preview_limit(HALF, page, check_match=True) == "scope"
        assert _quantity_preview_limit(CLAIM, page, check_match=True) == ("match" if value == "65" else "different")
    result, counts = await _read(tmp_path, HALF, body, Counter() if value != "65" else Model())
    assert result["pages"][0]["intent_alignment"]["passage_condition_unbound"]
    assert not counts["source_passages"] and counts["weak_sections"]


@pytest.mark.parametrize("suffix", [
    "오류가 아니라 확정치입니다.", "오기가 아니며 확정치입니다.", "잠정치가 아니라 확정치입니다.",
    "오류가 아닙니다(최종 확정).", "무효가 아니라 최종 확정된 값입니다.",
])
def test_denied_withdrawal_retains_its_own_qualification(suffix):
    note = "※ 2016년 지도 인수 수량 742묶음은 " + suffix
    for pipe in (False, True):
        body = matrix(pipe, "※") + "\n\n" + note
        assert not read(body, REFUTE)["sections"]
        for query in (SUPPORT, CHECK):
            row, = read(body, query)["sections"]
            assert "742※" in row["text"] and note in shown(row)
            assert row["intent_alignment"]["level"] == "weak"


def test_a_denial_does_not_hide_a_following_withdrawal_or_correction():
    start = matrix(True, "※") + "\n\n※ 2016년 지도 인수 수량 742묶음은 오류가 아니라 "
    correction = "731묶음으로 정정합니다."
    for tail in ("중복 집계로 무효입니다.", correction):
        assert not read(start + tail, SUPPORT)["sections"]
        row, = read(start + tail, REFUTE)["sections"]
        assert tail in shown(row)
    row, = read(start + correction, SUPPORT.replace("742", "731"))["sections"]
    assert correction in shown(row)


def test_the_day_of_publication_is_not_a_duration_in_a_marked_record():
    note = "※ 이 수치는 2025년 1월 3일에 공표된 잠정치입니다."
    body = matrix(True, "※") + "\n\n" + note
    assert not read(body, SUPPORT)["sections"]
    for query in (REFUTE, CHECK):
        row, = read(body, query)["sections"]
        assert "742※" in row["text"] and note in shown(row)
        assert row["intent_alignment"]["level"] == "weak"


@pytest.mark.parametrize("unit,alias", [("매", "장"), ("시간", "h"), ("분", "min"), ("㎡", "m²"), ("킬로그램", "kg")])
def test_the_note_value_and_the_cell_use_the_same_unit_identity(unit, alias):
    grid = table(("연도", "품목", f"발행량({unit})"), ("2017", "포스터", "269※"))
    assertion = f"‘2017년 포스터 발행량은 269{unit}입니다.’ 이 주장을 "
    refute = assertion + "반박하는 근거를 찾아줘."
    support = assertion + "지지하는 근거를 찾아줘."
    reported = f"2017년 포스터 발행량이 269{unit}라는 주장을 반박하는 근거를 인용해 줘."
    for symbol in (unit, alias):
        prefix = grid + "\n\n"
        note = f"※ 2017년 포스터 발행량 269{symbol}는 오류로 무효입니다."
        assert not read(prefix + note.replace("269", "1269"), refute)["sections"]
        assert not read(prefix + note.replace("269", "1269"), reported)["sections"]
        correction = f"※ 정정: 2017년 포스터 발행량은 250{symbol}입니다."
        for text, query in ((note, refute), (note, reported), (correction, support.replace("269", "250"))):
            row, = read(prefix + text, query)["sections"]
            assert "269※" in row["text"] and text in shown(row)
            assert row["intent_alignment"]["level"] == "weak"
            ref, = [c for c in row["table_evidence"]["context"] if c["kind"] == "footnote"]
            assert ref["text_sha256"] == sha256(text.encode()).hexdigest()
