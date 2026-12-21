"""Physical membership and outside conditions on otherwise identical Korean records."""

from hashlib import sha256
from unicodedata import normalize

import pytest

from local_crawler._korean_table_grounding import contains_record
from local_crawler.devdocs import DevDocs
from local_crawler.query_intent import build_query_plan, evaluate_document_alignment
from test_research_intent import exact_sections, make as make, url


NAME = "산내 자료실"
TITLE = NAME + " 연간 기록"
QUESTION = "2017년 산내 자료실의 시집 구입량은 몇 권인가요?"
CLAIM = "‘2017년 산내 자료실의 시집 구입량은 269권입니다.’라는 설명을 뒷받침하는 근거만 인용해 줘."
TARGET = "구입량(권)"
RIVAL = "출고량(상자)"


def grid(pipe, title=TITLE, field=TARGET, *, count=24, code="72", value="269", flipped=False):
    labels = ("연도", "구분", field, "자료 번호")
    rows = [(f"19{i:02}", "시집", "361", str(i + 10)) for i in range(count)]
    rows.append(("2017", "시집", value, code))
    if flipped:
        rows.reverse()
    if pipe:
        sep = "|---|---|---|---|"
        return "\n".join([f"| {title} |  |  |  |", sep, "| " + " | ".join(labels) + " |", sep,
                          *("| " + " | ".join(row) + " |" for row in rows)])
    header = "".join(f'<th scope="col">{label}</th>' for label in labels)
    data = "".join("<tr><td>" + "</td><td>".join(row) + "</td></tr>" for row in rows)
    return f"<table><caption>{title}</caption><tr>{header}</tr>{data}</table>"


def visible(section):
    refs = section.get("table_evidence", {}).get("context", ())
    return "\n".join([section["text"], *(s.get("text", "") for s in refs)])


def digest(text):
    return sha256(text.encode()).hexdigest()


def select(body, query=QUESTION, cap=500, limit=6):
    page = {"url": url("tables"), "markdown": body, "devdocs": {"content_sha256": digest(body)}}
    result = DevDocs(None).select_sections(
        [page], query, plan=build_query_plan(query), max_chars_per_section=cap, max_sections=limit)
    for section in result["sections"]:
        a, b = section["char_range"]
        assert section["text"] == body[a:b] and section["content_sha256"] == digest(body)
        if evidence := section.get("table_evidence"):
            x, y = evidence.get("row_char_range", (a, b))
            assert x <= a < b <= y and evidence["row_text_sha256"] == digest(body[x:y])
            for ref in evidence["context"]:
                off, end = ref["char_range"]
                assert body[off:end] == ref["text"] and digest(ref["text"]) == ref["text_sha256"]
    return result


@pytest.mark.parametrize("pipe", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("count", [0, 25])
@pytest.mark.parametrize("limit,cap", [(1, 500), (6, 3500)])
def test_identical_cells_belong_to_only_their_own_table(pipe, reverse, count, limit, cap):
    good = grid(pipe, count=count)
    other = grid(pipe, "강변 창고", RIVAL, count=count)
    body = "\r\n\r\n".join((good, other) if reverse else (other, good))
    result = select(body, cap=cap, limit=limit)
    section, = result["sections"]
    labels = visible(section)
    assert TARGET in labels and NAME in labels and "269" in labels and RIVAL not in labels
    assert section["table_evidence"]["table_char_range"][0] == body.index(good)
    assert section["intent_alignment"]["level"] in {"medium", "strong"}
    record = result["alignments"][0]["table_record"]
    assert record["table_index"] == int(not reverse)
    for key in ("table", "row", "cell"):
        span = record[f"{key}_char_range"]
        assert digest(body[slice(*span)]) == record[f"{key}_text_sha256"]


@pytest.mark.parametrize("pipe", [False, True])
@pytest.mark.parametrize("query", [CLAIM, QUESTION])
def test_compact_cell_uses_only_the_requested_owners_heading_and_caption(pipe, query):
    code = "183 " * 990
    right = grid(pipe, "연간 기록", code=code, flipped=True)
    wrong = grid(pipe, "연간 기록", code=code)
    body = "## 남쪽 자료실\n\n" + wrong + "\n\n## 산내 자료실\n\n" + right
    row, = select(body, query, limit=1)["sections"]
    evidence = row["table_evidence"]
    assert row["text"] == ("269" if pipe else "<td>269</td>")
    assert evidence["cell_text_sha256"] == digest(row["text"])
    assert evidence["table_char_range"][0] == body.index(right)
    assert all(term in visible(row) for term in (NAME, TARGET, "연간 기록", "시집", "2017"))
    assert "남쪽" not in visible(row) and "183" not in visible(row)


@pytest.mark.parametrize("pipe", [False, True])
def test_same_index_rejects_a_different_occurrence_or_another_cell_in_the_row(pipe):
    code = "183 " * 990
    body = grid(pipe, "다른 자료실", code=code) + "\n\n" + grid(pipe, code=code)
    result = select(body)
    row, = result["sections"]
    alignment, = result["alignments"]
    proof = row["table_evidence"]
    location = alignment["table_record"]
    key = alignment["table_row_key"]
    # Index text is for ranking. Its lexical fingerprint alone is insufficient.
    seq = ("269", "구입량(권)", "2017", "시집")
    index = "\n\x00\n".join(seq)
    assert contains_record(QUESTION, index, key, source=location, span=row["char_range"], evidence=proof)
    assert not contains_record(QUESTION, index, key)
    for field, value in (
        ("table_index", 0), ("table_text_sha256", digest("a different table")),
        ("table_char_range", [0, location["table_char_range"][0] - 2]),
        ("row_char_range", [0, 20]), ("row_text_sha256", digest(index)),
        ("cell_text_sha256", digest("268")),
    ):
        assert not contains_record(QUESTION, index, key, source=location, span=row["char_range"],
                                   evidence={**proof, field: value})
    assert not contains_record(QUESTION, index, key, source=location, span=(0, len(row["text"])), evidence=proof)


@pytest.mark.parametrize("pipe", [False, True])
@pytest.mark.parametrize("unit", ["(단위: 권)", "단위: 권"])
def test_unit_line_is_part_of_the_table_identity(pipe, unit):
    same = grid(pipe, TITLE, "구입량")
    body = unit.replace("권", "상자") + "\n\n" + same + "\n\n" + unit + "\n\n" + same
    row, = select(body, cap=3500)["sections"]
    assert unit in visible(row) and "상자" not in visible(row)
    assert row["table_evidence"]["table_char_range"][0] == body.rindex(same)


def test_a_short_pipe_table_can_take_the_source_and_year_from_its_own_heading():
    table = "|구분|구입량(권)|\n|---|---|\n|시집|269|"
    body = f"## 2017년 마루 자료실\n\n{table}\n\n## 2017년 산내 자료실\n\n{table}"
    row, = select(body, cap=3500)["sections"]
    assert row["table_evidence"]["table_char_range"][0] == body.rindex(table)
    assert "산내 자료실" in visible(row) and "마루 자료실" not in visible(row)


@pytest.mark.parametrize("pipe", [False, True])
def test_literal_table_must_retain_its_header_and_position(pipe):
    body = grid(pipe, count=0)
    doc = evaluate_document_alignment({"markdown": body}, build_query_plan(QUESTION))
    key = doc["table_row_key"]
    source = doc["table_record"]
    assert contains_record(QUESTION, body, key, source=source, span=(0, len(body)))
    assert not contains_record(QUESTION, body, key, source=source, span=(1, len(body) + 1))
    assert not contains_record(QUESTION, body.replace("구입량", "반품량"), key,
                               source=source, span=(0, len(body)))


@pytest.mark.parametrize("pipe", [False, True])
@pytest.mark.parametrize("before", [False, True])
def test_plain_revision_on_either_side_of_the_table_stays_in_the_raw_context(pipe, before):
    note = "2017년 시집 구입량은 216권으로 정정합니다."
    body = "\n\n".join((note, grid(pipe)) if before else (grid(pipe), note))
    row, = select(body)["sections"]
    assert row["intent_alignment"]["level"] == "weak"
    assert "269" in row["text"] and note in visible(row)


@pytest.mark.parametrize("pipe", [False, True])
@pytest.mark.parametrize("raw", [
    "    2017년 시집 구입량은 216권으로 정정합니다.",
    "~~~\n2017년 시집 구입량은 216권으로 정정합니다.\n~~~",
    "<span hidden>2017년 시집 구입량은 216권으로 정정합니다.</span>",
])
def test_opaque_adjacent_content_cannot_become_a_source_reference(pipe, raw):
    result = select(grid(pipe) + "\n\n" + raw)
    for row in result["sections"]:
        assert not any("216권" in ref.get("text", "") for ref in row.get("table_evidence", {}).get("context", []))


@pytest.mark.parametrize("pipe", [False, True])
@pytest.mark.parametrize("query,original,corrected", [
    (CLAIM, "315", "269"),
    (CLAIM.split("라는")[0] + " 이 주장을 반박하는 근거를 찾아줘.", "269", "315"),
    (CLAIM.split("라는")[0] + " 사실인지 확인해 줘.", "315", "269"),
])
@pytest.mark.parametrize("mark", ["", "※"])
def test_a_correction_reversing_a_match_never_certifies_either_number(pipe, query, original, corrected, mark):
    text = f"※ 2017년 시집 구입량은 {corrected}권으로 정정합니다."
    body = grid(pipe, value=original + mark) + "\n\n" + text
    row, = select(body, query, limit=1)["sections"]
    assert row["intent_alignment"]["level"] == "weak"
    assert original + mark in row["text"] and text in visible(row)
    part, = [x for x in row["table_evidence"]["context"] if x["text"] == text]
    assert part["kind"] == ("footnote" if mark else "adjacent_text")


@pytest.mark.parametrize("pipe", [False, True])
@pytest.mark.parametrize("note", [
    "단, 2017년 시집은 학교 주문을 제외합니다.",
    "다만 2017년 시집 구입량은 이번 달 신청분을 포함하지 않습니다.",
    "※ 2017년 시집 구입량은 216권입니다.",
    "※ 2017년 구입량은 평일 기준입니다.\n\n※ 실제 합계는 216권입니다.",
    "2017년 시집 구입량은 216권으로 정정합니다.",
])
@pytest.mark.parametrize("cap", [500, 3500])
async def test_condition_or_competing_number_is_readable_alongside_the_record(make, pipe, note, cap):
    body = "# 자료실 운영 기록\n\n" + grid(pipe) + "\n\n" + note
    service = make([("table", TITLE, body)])
    answer = await service.research_web(QUESTION, urls=[url("table")], max_sections=1, max_chars_per_section=cap)
    assert not answer["failed_urls"]
    exact_sections(answer, service)
    row, = answer["sections"]
    assert "269" in row["text"] and note in visible(row) and TARGET in visible(row)
    assert row["intent_alignment"]["level"] == "weak"
    assert answer["pages"][0]["intent_alignment"]["semantic_truth_verified"] is False
    assert not answer["intent_diagnostics"]["caller_handoff"]["evidence_counts"]["source_passages"]


@pytest.mark.parametrize("pipe", [False, True])
@pytest.mark.parametrize("other", ["출고량", "반품량", "도착 건수", "폐기 수량", "폐기량(권)"])
def test_foreign_quantity_cannot_qualify_even_an_unambiguous_marker(pipe, other):
    note = f"※ 2017년 시집 {other}은 216권으로 정정했습니다."
    body = grid(pipe, value="269※") + "\n\n" + note
    results = select(body)
    assert not results["alignments"][0].get("table_row_key")
    assert not any("269※" in row["text"] for row in results["sections"])


@pytest.mark.parametrize("pipe", [False, True])
@pytest.mark.parametrize("detail", ["수령량: 315권", "구입량은 315상자", "구입량(상자)은 315권"])
def test_heading_units_and_the_replacement_value_must_agree(pipe, detail):
    note = f"※ 2017년 시집 {detail}으로 정정합니다."
    body = grid(pipe, value="269※") + "\n\n" + note
    assert not any("269※" in row["text"] for row in select(body)["sections"])


@pytest.mark.parametrize("pipe", [False, True])
@pytest.mark.parametrize("form", ["NFC", "NFD"])
def test_equivalent_unicode_and_unit_aliases_preserve_the_literal_source(pipe, form):
    query = QUESTION.replace("구입량은", "무게는").replace("권", "kg")
    body = grid(pipe, field="무게(킬로그램)", value="269※")
    note = "※ 2017년 시집 무게는 270kg으로 수정합니다."
    row, = select(normalize(form, body + "\r\n\r\n" + note), query)["sections"]
    assert row["intent_alignment"]["level"] == "weak"
    assert normalize(form, "무게(킬로그램)") in visible(row)
    assert normalize(form, note) in visible(row)


@pytest.mark.parametrize("pipe", [False, True])
@pytest.mark.parametrize("note", [
    "2016년 시집 구입량은 216권입니다.", "2017년 시집 출고량은 216상자입니다.",
    "다음 달부터 신청 창구가 2층으로 이전합니다.", "2017년 수필집 구입량은 216권입니다.",
])
def test_independent_prose_cannot_become_a_footnote(pipe, note):
    source = grid(pipe) + "\n\n" + note
    row, = select(source, limit=1)["sections"]
    assert "269" in row["text"] and note not in visible(row)


@pytest.mark.parametrize("pipe", [False, True])
def test_oversized_qualification_cannot_leave_the_unqualified_value(pipe):
    text = grid(pipe) + "\n\n단, 2017년 시집은 " + "기타 기관의 " * 95 + "주문분을 제외합니다."
    assert not any("269" in s["text"] for s in select(text)["sections"])


@pytest.mark.parametrize("pipe", [False, True])
def test_long_document_with_multiple_tables_retains_the_correct_weak_reading(pipe):
    source = grid(pipe, "강변 창고", RIVAL) + "\n\n" + "안내 내용입니다. " * 6500 + "\n\n" + grid(pipe)
    assert len(source) > 64_000
    result = select(source)
    row, = result["sections"]
    assert TARGET in visible(row) and "269" in row["text"] and RIVAL not in visible(row)
    assert row["intent_alignment"]["level"] == "weak"


def test_an_unrelated_short_prose_answer_does_not_become_a_table_lookup():
    body = "2017년 산내 자료실의 시집 구입량은 269권입니다."
    alignment = evaluate_document_alignment({"markdown": body}, build_query_plan(CLAIM))
    assert not alignment.get("table_row_key") and alignment["level"] in {"strong", "medium"}
    section, = select(body, CLAIM)["sections"]
    assert body == section["text"] and "table_evidence" not in section
