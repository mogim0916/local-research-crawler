"""A Korean record and each qualifying label must point to the same source table."""

from hashlib import sha256

import pytest

from local_crawler.query_intent import build_query_plan, evaluate_document_alignment
from test_research_intent import exact_sections, make as make, url


CAPTION = "푸른밭 농장 연간 기록"
CLAIM = "‘2020년 푸른밭 농장의 성인 오이 수확량은 2,581kg입니다.’라는 설명의 근거만 인용해 줘."
QUESTION = "2020년 푸른밭 농장의 성인 오이 수확량은 몇 kg인가요?"
COLUMNS = ("연도", "대상", "작물", "수확량(kg)", "자료 번호")
ORDER = (0, 1, 2, 3, 4)
CODE = "378 " * 902
NOTE = "※ 단, 2020년 성인 오이 수확량은 공동 재배분을 제외했습니다."


def report(*, order=ORDER, caption=CAPTION, names=COLUMNS, pipe=False, head=True, number="854",
           value="2,581", note="", unit="", limit=32):
    records = [
        *((f"19{y}년", "성인", "오이", "1,951", "174") for y in range(50, 50 + limit)),
        ("2020년", "노인", "오이", "2,581", "431"),
        ("2020년", "성인", "토마토", "2,581", "582"),
        ("2020년", "성인", "오이", value, number),
    ]
    if pipe:
        def line(row):
            return "| " + " | ".join(row[i] for i in order) + " |"

        border = "|---" * len(order) + "|"
        title = "| " + caption + " |" + "  |" * (len(order) - 1)
        text = "\n".join([title, border, line(names), border, *map(line, records)])
    else:
        header = "".join(f'<th scope="col">{names[i]}</th>' for i in order)
        rows = []
        for row in records:
            cells = "".join(f'<th scope="row">{row[i]}</th>' if head and i == order[0] else
                            f"<td>{row[i]}</td>" for i in order)
            rows.append(f"<tr>{cells}</tr>")
        text = (f"<table><caption>{caption}</caption><thead><tr>{header}</tr></thead>"
                f"<tbody>{''.join(rows)}</tbody></table>")
    parts = ["# 푸른밭 농장", "## 수확량 조사", unit, text, note]
    return "\n\n".join(part for part in parts if part)


def digest(text):
    return sha256(text.encode()).hexdigest()


async def read(make, body, *, cap=500, query=CLAIM):
    service = make([("farm", CAPTION, body)])
    reply = await service.research_web(query, urls=[url("farm")], max_chars_per_section=cap)
    exact_sections(reply, service)
    page, = reply["pages"]
    assert page["raw_sha256"] == page["content_sha256"] == digest(body)
    assert page["intent_alignment"]["semantic_truth_verified"] is False
    return reply


def inspect(body, reply, cap=500):
    assert reply["status"] == "ok"
    row, = reply["sections"]
    assert row["raw_sha256"] == digest(body)
    start, end = row["char_range"]
    evidence = row["table_evidence"]
    left, right = evidence["table_char_range"]
    a, b = evidence.get("row_char_range", (start, end))
    assert left <= a <= start < end <= b <= right
    assert digest(body[a:b]) == evidence["row_text_sha256"]
    if "cell_text_sha256" in evidence:
        assert digest(row["text"]) == evidence["cell_text_sha256"]
    assert len(evidence["context"]) <= 8
    pieces = []
    for item in evidence["context"]:
        x, y = item["char_range"]
        assert y <= start or x >= end
        if "row_char_range" in item:
            u, v = item["row_char_range"]
            assert item["kind"] == "header_row" and left <= u <= x < y <= v <= a
            assert item["row_text_sha256"] == digest(body[u:v])
        assert body[x:y] == item["text"] and digest(body[x:y]) == item["text_sha256"]
        pieces.append(item["text"])
    assert sum(map(len, pieces)) <= cap and len(row["text"]) <= cap
    visible = " ".join([row["text"], *pieces])
    for term in (CAPTION, "연도", "대상", "작물", "수확량", "kg", "2020년", "성인", "오이", "2,581"):
        assert term in visible
    assert all(word not in visible for word in ("노인", "토마토", "1950년"))
    return visible


@pytest.mark.parametrize("order", [ORDER, (1, 2, 0, 3, 4), (2, 0, 1, 3, 4)])
@pytest.mark.parametrize("query", [CLAIM, QUESTION])
async def test_the_column_above_an_authored_row_header_is_part_of_the_record(make, order, query):
    body = report(order=order)
    inspect(body, await read(make, body, query=query))


async def test_a_header_attribute_is_never_an_extra_source_label(make):
    body = report().replace('scope="col">연도', 'class="not-in-evidence"><strong>연도</strong>')
    text = inspect(body, await read(make, body))
    assert "not-in-evidence" not in text


async def test_only_the_row_that_physically_contains_a_shared_year_can_use_the_corner_name(make):
    body = report().replace(
        '<th scope="row">2020년</th><td>성인</td><td>오이</td>',
        '<th scope="row" rowspan="2">2020년</th><td>성인</td><td>오이</td>',
    ).replace("</tbody>", "<tr><td>성인</td><td>고추</td><td>2,581</td><td>440</td></tr></tbody>")
    text = inspect(body, await read(make, body))
    assert "고추" not in text
    assert not evaluate_document_alignment(
        {"markdown": body}, build_query_plan(CLAIM.replace("오이", "고추"))).get("table_row_key")


async def test_the_metric_and_its_only_leaf_stay_with_a_physically_named_row(make):
    body = report()
    columns = ('<tr><th rowspan="2">연도</th><th rowspan="2">대상</th><th rowspan="2">작물</th>'
               '<th colspan="2">수확량(kg)</th></tr><tr><th>국내</th><th>해외</th></tr>')
    body = body[:body.index("<tr>")] + columns + body[body.index("</thead>"):]
    query = CLAIM.replace("수확량", "국내 수확량")
    assert "국내" in inspect(body, await read(make, body, query=query))
    assert not evaluate_document_alignment(
        {"markdown": body.replace("해외", "국내")}, build_query_plan(query)).get("table_row_key")


@pytest.mark.parametrize("pipe", [False, True])
@pytest.mark.parametrize("unit", ["(단위: kg)", "단위: kg", "[단위: kg]", "【단위：kg】"])
async def test_standalone_unit_line_drives_the_same_document_and_section_reading(make, pipe, unit):
    body = report(pipe=pipe, names=(*COLUMNS[:3], "수확량", "자료 번호"), unit=unit)
    reply = await read(make, body)
    assert unit in inspect(body, reply)
    assert any(p["kind"] == "unit" and p["text"] == unit
               for p in reply["sections"][0]["table_evidence"]["context"])


@pytest.mark.parametrize("pipe", [False, True])
@pytest.mark.parametrize("order", [ORDER, (4, 1, 2, 0, 3), (1, 4, 2, 0, 3)])
@pytest.mark.parametrize("cap", [500, 3500])
async def test_only_a_numeric_reference_can_be_omitted_from_the_original_row(make, order, pipe, cap):
    body = report(number=CODE, pipe=pipe, order=order)
    reply = await read(make, body, cap=cap)
    visible = inspect(body, reply, cap)
    assert reply["sections"][0]["text"] == ("2,581" if pipe else "<td>2,581</td>")
    assert "자료 번호" not in visible and "378" not in visible


@pytest.mark.parametrize("pipe", [False, True])
@pytest.mark.parametrize("note", [
    NOTE,
    "※ 2020년 성인 오이 수확량은 2,761kg으로 정정했습니다.",
    "※ 2020년 성인 오이 수확량은 대상자별로 수정했습니다.",
    "※ 2020년 성인 오이 수확량은 2,581kg 미만입니다.",
    "※ 2020년 성인 오이 수확량은 실제 판매한 수량이 아닙니다.",
    "※ 2020년 성인 오이 수확량은 10월 기준입니다.",
])
async def test_qualified_measurements_keep_the_exact_note_and_remain_weak(make, pipe, note):
    body = report(value="2,581※", pipe=pipe, note=note)
    reply = await read(make, body)
    assert note in inspect(body, reply)
    assert reply["sections"][0]["intent_alignment"]["level"] == "weak"
    assert reply["intent_diagnostics"]["caller_handoff"]["evidence_counts"]["source_passages"] == 0
    assert [i["text"] for i in reply["sections"][0]["table_evidence"]["context"]
            if i["kind"] == "footnote"] == [note]


@pytest.mark.parametrize("pipe", [False, True])
async def test_a_marked_cell_in_a_wide_record_keeps_its_condition(make, pipe):
    body = report(number=CODE, value="2,581※", pipe=pipe, note=NOTE)
    reply = await read(make, body)
    assert NOTE in inspect(body, reply)
    assert reply["sections"][0]["intent_alignment"]["level"] == "weak"


@pytest.mark.parametrize("pipe", [False, True])
@pytest.mark.parametrize("cap", [500, 3500])
@pytest.mark.parametrize("note", [
    "", NOTE.replace("※", "†"), NOTE.replace("오이", "토마토"), NOTE.replace("성인", "노인"),
    NOTE.replace("2020년", "2018년"), NOTE + "\n\n※ 실제로는 2,760kg으로 정정했습니다.",
    NOTE + "\n※ 실제로는 2,760kg으로 정정했습니다.", NOTE.replace("제외", "매우 " * 400 + "제외"),
], ids=["missing", "mark", "crop", "population", "year", "two-notes", "two-lines", "too-long"])
async def test_a_mismatched_ambiguous_or_over_budget_note_never_leaves_the_marked_row(make, pipe, note, cap):
    body = report(value="2,581※", pipe=pipe, note=note)
    reply = await read(make, body, cap=cap)
    assert not any("2,581※" in row["text"] for row in reply["sections"])
    assert not reply["intent_diagnostics"]["caller_handoff"]["evidence_counts"]["source_passages"]


@pytest.mark.parametrize("pipe", [False, True])
async def test_repeated_mark_on_another_value_does_not_license_an_isolated_number(make, pipe):
    body = report(value="2,581※", pipe=pipe, note=NOTE).replace("1,951", "1,951※", 1)
    reply = await read(make, body)
    assert not any("2,581※" in row["text"] for row in reply["sections"])


@pytest.mark.parametrize("detail", [
    "성인 제외", "2,581kg이 아닙니다", "2,581kg 이상인 농장에 한함", "2,481kg으로 정정",
    "성인 오이 수확량은 2,481kg", "2018~2020년", "단위: g", "상반기",
])
@pytest.mark.parametrize("query", [CLAIM, QUESTION])
def test_a_caption_qualifier_is_not_an_unconditional_observation(detail, query):
    body = report(caption=CAPTION + " · " + detail)
    result = evaluate_document_alignment({"markdown": body}, build_query_plan(query))
    assert result["level"] in {"weak", "mismatch"}
    assert not result.get("table_row_key")


@pytest.mark.parametrize("body", [
    report().replace("수확량 조사", "수확량 조사 (2,581kg 아님)"),
    report() + "\n\n" + report(value="2,481"),
    report().replace("연도</th>", "연도<sup>1</sup></th>"),
    report().replace('scope="col">연도', 'scope="col" hidden>연도'),
    report(value="2,581<sup>1</sup>"),
    report(note=NOTE),
    report(note="※ 수치는 2020년 10월 기준입니다."),
    report(unit="[단위: g]"),
], ids=["heading", "duplicate", "header-sup", "hidden", "value-sup", "unmarked", "partial-year", "unit"])
def test_ambiguous_unmarked_and_hidden_context_cannot_license_a_record(body):
    result = evaluate_document_alignment({"markdown": body}, build_query_plan(QUESTION))
    assert result["level"] in {"weak", "mismatch"}
    assert not result.get("table_row_key")


@pytest.mark.parametrize("unit", [
    "[단위: g)", "단위: g\n(단위: kg)", "단위: g\n", "단위: kg~g", "단위: g · 별첨", "측정 단위: g",
])
def test_an_invalid_or_competing_unit_declaration_cannot_disappear(unit):
    result = evaluate_document_alignment({"markdown": report(unit=unit)}, build_query_plan(QUESTION))
    assert result["level"] == "weak" and not result.get("table_row_key")


@pytest.mark.parametrize("suffix", [" 12g", " 폐기", " 단, 2020년은 제외"])
def test_a_long_identifier_cannot_hide_text_in_the_same_cell(suffix):
    body = report(number=CODE[:580] + suffix)
    result = evaluate_document_alignment({"markdown": body}, build_query_plan(QUESTION))
    assert result["level"] == "weak" and not result.get("table_row_key")


@pytest.mark.parametrize("note", [
    NOTE.replace("성인", "학생"), NOTE.replace("오이", "고추"), NOTE.replace("수확량", "판매량"),
])
async def test_an_explicitly_different_subject_or_metric_invalidates_the_marker(make, note):
    body = report(names=(*COLUMNS[:4], "판매량(kg)"), value="2,581※", note=note)
    reply = await read(make, body, cap=3500)
    assert not any("2,581※" in s["text"] for s in reply["sections"])
    assert not reply["pages"][0]["intent_alignment"].get("table_row_key")


@pytest.mark.parametrize("detail", ["다른 조사", CAPTION])
def test_multiple_html_captions_do_not_authorize_the_same_record(detail):
    body = report(caption=CAPTION + "</caption><caption>" + detail)
    result = evaluate_document_alignment(
        {"markdown": body}, build_query_plan(QUESTION.replace("푸른밭 농장의 ", "")))
    assert result["level"] == "weak" and not result.get("table_row_key")


async def test_a_dedicated_unit_in_a_wide_record_is_not_a_competing_value(make):
    body = report(number=CODE, names=(*COLUMNS[:3], "수확량", COLUMNS[-1]))
    body = body.replace("자료 번호</th>", "자료 번호</th><th>단위</th>")
    body = body.replace("</td></tr>", "</td><td>kg</td></tr>")
    reply = await read(make, body)
    assert "단위" in inspect(body, reply)
    assert [i["text"] for i in reply["sections"][0]["table_evidence"]["context"]
            if i["kind"] == "unit_cell"] == ["<td>kg</td>"]
