"""Table captions can survive conversion as a separate padded Markdown row."""

from hashlib import sha256

import pytest

from local_crawler._section_notes import scoped_pipe_table
from local_crawler.query_intent import build_query_plan, evaluate_document_alignment
from test_research_intent import exact_sections, make as make, url


QUERY = "‘2021년 단풍 공방의 성인 포장 처리량은 1,227kg입니다.’라는 설명을 뒷받침할 근거만 인용해 줘."
CAPTION = "단풍 공방 연간 기록"
REPORT = (
    f"| {CAPTION} |  |  |  |  | \n"
    "|---|---|---|---|---|\n"
    "| 연도 | 대상 | 공정 | 처리량(kg) | 건수 | \n"
    "|---|---|---|---|---|\n"
    "| 2021년 | 청소년 | 포장 | 1,227 | 1 | \n"
    "| 2022년 | 성인 | 포장 | 1,227 | 3 | \n"
    "| 2021년 | 성인 | 세척 | 1,227 | 2 | \n"
    + "".join(f"| 19{i:02d}년 | 성인 | 포장 | 1,271 | 4 | \n" for i in range(65))
    + "| 2021년 | 성인 | 포장 | 1,227 | 8 | "
)


@pytest.mark.parametrize("eol", ["\n", "\r\n"])
def test_title_and_header_provenance_are_independent(eol):
    header = "# 처리량\n\n".replace("\n", eol)
    text = header + REPORT.replace("\n", eol)
    plan = build_query_plan(QUERY)
    table = scoped_pipe_table(text, len(header), len(text), {}, set(plan.core_terms), plan)
    assert not table.withheld
    assert text[slice(*table.caption.span)] == CAPTION
    assert text[slice(*table.rows[0].span)].strip().startswith("| 연도 | 대상")
    assert text[slice(*table.rows[-1].span)].strip() == "| 2021년 | 성인 | 포장 | 1,227 | 8 |"
    assert len(table.rows) == 70
    assert table.rows[0].header and not any(row.header for row in table.rows[1:])
    assert all(text[slice(*cell.plain_span)] == cell.text for row in table.rows for cell in row.cells)


@pytest.mark.parametrize("wrong", [
    REPORT.replace("기록 |  |", "기록 | 다른 머리글 |"),
    REPORT.replace("처리량(kg) | 건수", "처리량(kg) | 처리량(kg)"),
    REPORT.replace("공정 |", "  |", 1),
    REPORT.replace(CAPTION, "2023"),
    REPORT.replace("|---|---|---|---|---|", "|---|---|---|---|", 1),
    REPORT.replace("2021년 | 성인 | 포장", "2021년 | 포장"),
    REPORT + "\n|---|---|---|---|---|\n| 2022년 | 성인 | 포장 | 1,227 | 1 |",
])
def test_no_caption_inference_on_a_broken_or_ambiguous_grid(wrong):
    plan = build_query_plan(QUERY)
    result = scoped_pipe_table(wrong, 0, len(wrong), {}, set(plan.core_terms), plan)
    assert result is None or result.withheld
    assert not evaluate_document_alignment({"markdown": wrong}, plan).get("table_row_key")


@pytest.mark.parametrize("name", ["단풍 공방", "단풍 축제"])
@pytest.mark.parametrize("query", [QUERY, "2021년 단풍 공방의 성인 포장 처리량은 몇 kg인가요?"])
async def test_large_padded_table_preserves_one_record_the_header_and_the_caption(make, query, name):
    report = REPORT.replace("단풍 공방", name)
    q = query.replace("단풍 공방", name)
    body = f"# {name} 자료\n\n## 실적\n\n" + report + "\n\n## 이웃 자료\n\n" + report.replace(name, "다른 기관")
    service = make([("grid", "처리량", body)])
    result = await service.research_web(q, urls=[url("grid")], max_chars_per_section=500)
    assert "table_row_context_unavailable" not in result.get("warnings", [])
    assert result["status"] == "ok"
    row, = result["sections"]
    assert row["text"].strip() == "| 2021년 | 성인 | 포장 | 1,227 | 8 |"
    exact_sections(result, service)
    ev = row["table_evidence"]
    start, end = ev["table_char_range"]
    assert end <= body.index("## 이웃 자료")
    assert start < row["char_range"][0] < row["char_range"][1] <= end
    labels = {}
    for part in ev["context"]:
        value = body[slice(*part["char_range"])]
        assert part["text"] == value
        assert part["text_sha256"] == sha256(value.encode()).hexdigest()
        labels[part["kind"]] = value
    assert labels["caption"] == f"{name} 연간 기록"
    assert labels["header_row"].strip() == "| 연도 | 대상 | 공정 | 처리량(kg) | 건수 |"


def complex_source(*, footnote="", rowspan=False, subcolumns=False, footer="", wide=False):
    if subcolumns:
        head = ('<tr><th rowspan="2">연도</th><th rowspan="2">대상</th><th rowspan="2">공정</th>'
                '<th colspan="2">처리량(kg)</th></tr><tr><th>국내</th><th>해외</th></tr>')
    else:
        head = "<tr><th>연도</th><th>대상</th><th>공정</th><th>처리량(kg)</th><th>자료 번호</th></tr>"
    repeated = ('<tr><th scope="row">2022년</th><td>성인</td><td>포장</td>'
                "<td>1,227</td><td>75</td></tr>")
    older = "".join(repeated.replace("2022년", f"19{i}년") for i in range(40, 75))
    mark = "※" if footnote else ""
    keys = ' rowspan="2"' if rowspan else ""
    reference = "109 " * 190 if wide else "43"
    target = (f'<tr><th scope="row"{keys}>2021년</th><td>성인</td><td>포장</td>'
              f"<td>1,227{mark}</td><td>{reference}</td></tr>")
    if rowspan:
        target += "<tr><td>성인</td><td>운반</td><td>1,270</td><td>91</td></tr>"
    return (f"# 단풍 공방\n\n<table><caption>{CAPTION}</caption><thead>{head}</thead>"
            f"<tbody>{older}{target}</tbody>{footer}</table>\n\n{footnote}")


@pytest.mark.parametrize("note", [
    "※ 단, 2021년 성인 포장 처리량에서 재작업은 제외한 수치입니다.",
    "※ 2021년 성인 포장 처리량은 1,322kg으로 정정합니다.",
])
async def test_the_marked_value_and_its_own_note_are_a_single_lead(make, note):
    body = complex_source(footnote=note)
    service = make([("notes", "단풍 공방", body)])
    result = await service.research_web(QUERY, urls=[url("notes")], max_chars_per_section=500)
    row, = result["sections"]
    assert "1,227※" in row["text"]
    assert row["intent_alignment"]["level"] == "weak"
    assert result["intent_diagnostics"]["caller_handoff"]["evidence_counts"]["source_passages"] == 0
    evidence = row["table_evidence"]["context"]
    part, = [item for item in evidence if item["kind"] == "footnote"]
    assert body[slice(*part["char_range"])] == note == part["text"]
    assert sha256(note.encode()).hexdigest() == part["text_sha256"]
    exact_sections(result, service)


@pytest.mark.parametrize("options,query", [
    ({"rowspan": True}, QUERY),
    ({"subcolumns": True}, QUERY.replace("포장 처리량", "포장 국내 처리량")),
    ({"footer": '<tfoot><tr><td colspan="5">출처: 공방 업무 기록</td></tr></tfoot>'}, QUERY),
])
async def test_merged_header_must_have_a_unique_leaf_and_all_source_labels(make, options, query):
    body = complex_source(**options)
    service = make([("merged", "단풍 공방", body)])
    result = await service.research_web(query, urls=[url("merged")], max_chars_per_section=500)
    row, = result["sections"]
    assert "2021년" in row["text"] and ">1,227<" in row["text"]
    context = row["table_evidence"]["context"]
    assert any("처리량(kg)" in item["text"] for item in context)
    if options.get("subcolumns"):
        assert any("국내" in item["text"] for item in context)
    for ref in context:
        assert ref["text"] == body[slice(*ref["char_range"])]
    exact_sections(result, service)


@pytest.mark.parametrize("body", [
    complex_source(subcolumns=True).replace("해외", "국내"),
    complex_source(rowspan=True).replace("포장</td><td>1,227</td><td>43",
                                         "분류</td><td>1,227</td><td>43").replace("운반", "포장"),
    complex_source(footer='<tfoot><tr><td colspan="5">정정 수량은 1,092kg입니다.</td></tr></tfoot>'),
    complex_source().replace("<td>1,227</td>", '<td headers="missing">1,227</td>'),
])
def test_unclear_header_links_and_inherited_labels_do_not_license_a_quote(body):
    result = evaluate_document_alignment({"markdown": body}, build_query_plan(QUERY))
    assert result["level"] == "weak" and not result.get("table_row_key")


async def test_a_long_reference_number_need_not_hide_the_named_quantity(make):
    body = complex_source(wide=True)
    service = make([("wide", "단풍 공방", body)])
    result = await service.research_web(QUERY, urls=[url("wide")], max_chars_per_section=500)
    row, = result["sections"]
    assert row["text"] == "<td>1,227</td>" and row["table_structure"] == "source_cell"
    ev = row["table_evidence"]
    assert ev["row_text_sha256"] == sha256(body[slice(*ev["row_char_range"])].encode()).hexdigest()
    labels = " ".join(x["text"] for x in ev["context"])
    assert all(label in labels for label in ("단풍 공방", "2021년", "성인", "포장", "처리량(kg)"))
    assert "109" not in labels and "자료 번호" not in labels
    assert result["status"] == "ok"
    exact_sections(result, service)


@pytest.mark.parametrize("mark", ["**", "__"])
async def test_projected_emphasis_preserves_the_written_header_and_numeric_string(make, mark):
    body = "# 단풍 공방\n\n" + REPORT
    for term in (CAPTION, "연도", "처리량(kg)", "포장", "1,227"):
        body = body.replace(term, f"{mark}{term}{mark}")
    service = make([("emphasis", "단풍 공방", body)])
    result = await service.research_web(QUERY, urls=[url("emphasis")], max_chars_per_section=500)
    row, = result["sections"]
    assert f"{mark}1,227{mark}" in row["text"] and "2021년" in row["text"]
    context = " ".join(item["text"] for item in row["table_evidence"]["context"])
    assert f"{mark}{CAPTION}{mark}" in context and f"{mark}처리량(kg){mark}" in context
    exact_sections(result, service)
    wrong = body.replace(f"{mark}1,227{mark} | 8", f"{mark}1,277{mark} | 8")
    assert evaluate_document_alignment({"markdown": wrong}, build_query_plan(QUERY))["level"] == "weak"
