"""Visible cells and separate source coordinates in the shared section reader."""

from hashlib import sha256
import json

import pytest

from local_crawler._table_source import source_tables
from local_crawler.devdocs import DevDocs
from local_crawler.query_intent import _PROTECTED_TEX, _literal_parser, build_query_plan, evaluate_document_alignment


URL = "https://source.example/guide"
LITERAL = "The End of Evangelion"
RAW_SHA256 = "1" * 64


def digest(value):
    return sha256(value.encode()).hexdigest()


def page(markdown):
    return {"url": URL, "title": "Admission Guide", "markdown": markdown, "engine": "html",
            "devdocs": {"raw_sha256": RAW_SHA256, "content_sha256": digest(markdown)}}


def check_slices(markdown, section, maximum):
    start, end = section["char_range"]
    evidence = section["table_evidence"]
    left, right = evidence["table_char_range"]
    assert left <= start < end <= right
    assert section["section_char_range"] == [left, right]
    assert section["text"] == markdown[start:end]
    assert section["text"].startswith("<tr") and section["text"].endswith("</tr>")
    assert section["table_count"] == 1 and section["table_structure"] == "source_row"
    assert evidence["row_text_sha256"] == digest(section["text"])
    assert section["content_sha256"] == digest(markdown)
    assert section["raw_sha256"] == RAW_SHA256
    assert len(section["text"]) <= maximum
    assert len(evidence["context"]) <= 8
    assert sum(b - a for item in evidence["context"] for a, b in [item["char_range"]]) <= maximum
    for context in evidence["context"]:
        a, b = context["char_range"]
        assert b <= start or a >= end
        assert context["text_sha256"] == digest(markdown[a:b])
        assert 0 <= a < b <= len(markdown)
    assert len(json.dumps(evidence, ensure_ascii=False).encode()) < 2048


@pytest.mark.parametrize(("html", "expected"), [
    ("<table><tr><td>The End of <strong>Evangelion</strong></td></tr></table>", True),
    ("<table><tr><th>The End of Evangelion</th></tr></table>", True),
    ("<table><tr><td>The End of</td><td>Evangelion</td></tr></table>", False),
    ("<table><tr><td>The End of</td></tr><tr><td>Evangelion</td></tr></table>", False),
    ("<table><caption>The End of Evangelion</caption><tr><td>Air</td></tr></table>", False),
    ('<table><tr><td title="The End of Evangelion">Episode</td></tr></table>', False),
    ('<table><tr><td><a href="https://origin.test/The-End-of-Evangelion">Episode</a></td></tr></table>', False),
    ('<table><tr><td hidden>The End of Evangelion</td></tr></table>', False),
    ('<table><tr aria-hidden="true"><td>The End of Evangelion</td></tr></table>', False),
    ('<table><tbody class="requires-auth"><tr><td>The End of Evangelion</td></tr></tbody></table>', False),
    ('<div data-paywall><table><tr><td>The End of Evangelion</td></tr></table></div>', False),
    ('<nav><table><tr><td>The End of Evangelion</td></tr></table></nav>', False),
    ('<table><tr><td><code>The End of Evangelion</code></td></tr></table>', False),
    ('<table><tr><td>$The End of Evangelion$</td></tr></table>', False),
    ('<table><tr><td>This document does not cover The End of Evangelion.</td></tr></table>', False),
    ('<table><tr><td>The End of <span hidden>an entirely different</span>Evangelion</td></tr></table>', False),
    ('~~~~html\n<table><tr><td>The End of Evangelion</td></tr></table>\n~~~~', False),
    ('    <table><tr><td>The End of Evangelion</td></tr></table>', False),
])
def test_only_visible_positive_cells_satisfy_literal(html, expected):
    document = page("Admission Guide, with process and deadlines.\n\n" + html)
    document["title"] = LITERAL
    document["structured_metadata"] = {"description": LITERAL}
    plan = build_query_plan("Admission Guide", context="deadlines", must_include=[LITERAL])
    assert evaluate_document_alignment(document, plan)["missing_must_include"] == ([] if expected else [LITERAL])


@pytest.mark.parametrize("line_end", ["\n", "\r\n"])
def test_long_admissions_table_keeps_target_row_and_labeled_context(line_end):
    query = "한빛대학교 2027학년도 수시 지역인재전형 면접"
    header = '<tr><th id="school">대학</th><th id="plan">2027학년도 수시</th><th id="events">면접 일정</th></tr>'
    first = '<tr><td headers="school" rowspan="2"><strong>한빛대학교</strong></td><td colspan="2">지역인재전형 안내</td></tr>'
    target = '<tr><td headers="plan">지역인재전형</td><td headers="events">면접 11월 29일 09:00</td></tr>'
    other = '<tr><td>새길대학교</td><td>지역인재전형</td><td>면접 11월 13일 08:00</td></tr>'
    fillers = ["<tr><td>이전 회차</td><td>지원자 기재 사항 " + "확인 " * 18 + "</td></tr>"] * 44
    markdown = line_end.join(["# 대학 입학 일정", "", "<table>", "<caption>대학별 전형 일정</caption>",
                              "<thead>", header, "</thead>", "<tbody>", *fillers, "", first, target, other,
                              "</tbody>", "</table>"])
    assert markdown.index(target) > 4000
    result = DevDocs(None).select_sections([page(markdown)], query, max_sections=5, max_chars_per_section=500)
    selected = [section for section in result["sections"] if section.get("table_evidence")]
    for section in selected:
        check_slices(markdown, section, 500)
        assert "11월 13일" not in section["text"]
    witness = next(section for section in selected if section["text"] == target)
    expected = {"heading": "# 대학 입학 일정", "caption": "<caption>대학별 전형 일정</caption>",
                "header_row": header, "rowspan_owner": first}
    assert {item["kind"]: markdown[slice(*item["char_range"])]
            for item in witness["table_evidence"]["context"]} == expected
    assert any(item["kind"] == "institution" and item["value"] == "한빛대"
               and markdown[slice(*item["char_range"])] == "한빛대학교" for item in witness["scope_evidence"])
    other_query = "새길대학교 2027학년도 수시 지역인재전형 면접"
    required = build_query_plan(other_query, must_include=["11월 29일 09:00"])
    rejected = DevDocs(None).select_sections([page(markdown)], other_query, plan=required, max_chars_per_section=500)
    assert not any(section.get("table_evidence") for section in rejected["sections"])


@pytest.mark.parametrize("markup", [
    '<tr><td>observatory schedule <table><tr><td>evening hours</td></tr></table></td></tr>',
    '<tr><td>observatory schedule</tr>',
    '<tr><td rowspan="0">observatory schedule</td></tr><tr><td>evening hours</td></tr>',
    '<tr><td headers="absent">observatory schedule</td></tr>',
    '<tr><td>observatory schedule ' + "x " * 600 + '</td></tr>',
    '<tr><td>observatory schedule</td><td data-private>private draft</td></tr>',
])
def test_uncertain_or_oversized_row_has_original_read_hint(markup):
    markdown = (
        "# Observatory schedule\n\n<table>\n"
        + "<tr><td>Unrelated historical note</td></tr>\n" * 30
        + markup + "\n</table>\n"
    )
    result = DevDocs(None, save_page=lambda *_: None).select_sections(
        [page(markdown)], "Observatory schedule", max_chars_per_section=500)
    assert not any(section.get("table_evidence") for section in result["sections"])
    reason = "oversized_protected_block" if len(markup) > 500 else "table_row_context_unavailable"
    assert result["continue"] == {"url": URL, "offset": markdown.index("<table>"),
                                  "reason": reason, "limited": True,
                                  "reader": "read_archive"}
    assert not any(markup in section["text"] for section in result["sections"])


def test_context_ranges_are_bounded_and_not_silently_dropped():
    markdown = (
        "# Observatory schedule\n\n<table><thead>\n"
        + "<tr><th>Published schedule label</th></tr>\n" * 9
        + "</thead><tbody><tr><td>observatory schedule evening</td></tr></tbody></table>\n"
    )
    plan = build_query_plan("Observatory schedule", must_include=["evening"])
    result = DevDocs(None).select_sections([page(markdown)], "Observatory schedule", plan=plan, max_chars_per_section=500)
    assert all("table_evidence" not in section for section in result["sections"])
    assert result["continue"]["reader"] == "source_url"


def test_structural_parser_preserves_fences_and_bounds_work():
    assert not source_tables(
        "~~~~\n<table><tr><td>protected</td></tr></table>\n~~~~",
        _literal_parser(), _PROTECTED_TEX,
    )
    assert not source_tables(
        "<table>The table exceeds the character budget.</table>\n" + " " * (2 * 1024 * 1024),
        _literal_parser(), _PROTECTED_TEX,
    )
    assert not source_tables(
        "<table>" + "<tr><td>same source cell</td></tr>" * 4200 + "</table>",
        _literal_parser(), _PROTECTED_TEX,
    )


def test_urls_only_in_cells_do_not_supply_required_terms():
    required = "private-address.example"
    document = page("# Museum hours\n\n<table><tr><td>https://private-address.example/hours</td></tr></table>")
    plan = build_query_plan("Museum hours", must_include=[required])
    assert evaluate_document_alignment(document, plan)["missing_must_include"] == [required]



@pytest.mark.parametrize("markup", ["", ' scope="col"'])
@pytest.mark.parametrize("year", [2027, 2028])
def test_column_year_overrides_wider_admissions_heading(markup, year):
    date = "<tr><th scope=\"row\">한빛대학교</th><td>지역인재전형</td><td>면접 11월 29일 09:00</td></tr>"
    markdown = (
        "# 한빛대학교 2027학년도 수시 입학 안내\n\n"
        "## 면접 일정\n\n<table>\n"
        f"<tr><th>대학</th><th{markup}>{year}학년도 수시</th><th>면접 일정</th></tr>\n"
        f"{date}\n</table>"
    )
    result = DevDocs(None).select_sections(
        [page(markdown)], "한빛대학교 2027학년도 수시 지역인재전형 면접", max_chars_per_section=500)
    selected = [item for item in result["sections"] if "table_evidence" in item]
    if year == 2028:
        assert not selected
        assert all("11월 29일" not in item["text"] for item in result["sections"])
        return
    [witness] = selected
    check_slices(markdown, witness, 500)
    academic = next(item for item in witness["scope_evidence"] if item["kind"] == "academic_year")
    assert academic["source"] == "table_header_cell"
    assert academic["char_range"][0] == markdown.rindex(str(year))


@pytest.mark.parametrize("explicit", [False, True])
def test_each_institution_and_year_uses_its_own_cell_and_header(explicit):
    h2027 = '<th id="year27" scope="col">2027학년도 수시 면접</th>'
    h2028 = '<th id="year28" scope="col">2028학년도 수시 면접</th>'
    fillers = ["<tr><td>이전 일정 안내</td><td>기타 회차 확인</td><td>지난 자료 확인</td></tr>"] * 65

    def row(school, identifier, first, second):
        one = f' headers="year27 {identifier}"' if explicit else ""
        two = f' headers="year28 {identifier}"' if explicit else ""
        return (f'<tr><th scope="row" id="{identifier}">{school}</th>'
                f'<td{one}>면접 {first}</td><td{two}>면접 {second}</td></tr>')

    first = row("한빛대학교", "school-one", "11월 27일 09:00", "12월 28일 10:00")
    second = row("새길대학교", "school-two", "11월 17일 11:00", "12월 18일 12:00")
    markdown = "\n".join([
        "# 대학 안내", "", "<table>", "<thead>", f"<tr><th>대학교</th>{h2027}{h2028}</tr>",
        "</thead>", "<tbody>", *fillers, first, second, "</tbody>", "</table>",
    ])
    assert markdown.index(first) > 4000
    for year, school, expected, opposite in (
        (2027, "한빛대학교", "11월 27일 09:00", "12월 28일 10:00"),
        (2028, "한빛대학교", "12월 28일 10:00", "11월 27일 09:00"),
        (2028, "새길대학교", "12월 18일 12:00", "11월 17일 11:00"),
    ):
        query = f"{school} {year}학년도 수시 면접"
        result = DevDocs(None).select_sections([page(markdown)], query, max_chars_per_section=500)
        [witness] = [item for item in result["sections"] if "table_evidence" in item]
        assert witness["table_structure"] == "source_cell"
        assert expected in witness["text"] and opposite not in witness["text"]
        assert witness["text"] == markdown[slice(*witness["char_range"])]
        evidence = witness["table_evidence"]
        assert evidence["cell_text_sha256"] == digest(witness["text"])
        assert evidence["row_text_sha256"] == digest(markdown[slice(*evidence["row_char_range"])])
        contexts = [markdown[slice(*ref["char_range"])] for ref in evidence["context"]]
        assert opposite not in "".join(contexts)
        assert (h2027 if year == 2027 else h2028) in contexts
        assert (h2028 if year == 2027 else h2027) not in contexts
        assert {item["kind"]: item["value"] for item in witness["scope_evidence"]} == {
            "institution": school.removesuffix("학교"), "admission_round": "수시", "academic_year": str(year),
        }


def test_colgroup_and_rowgroup_headers_do_not_spill_across_groups():
    markdown = (
        "# 대학 입학 일정\n\n"
        "<table><colgroup span=\"1\"></colgroup><colgroup span=\"2\"></colgroup>"
        "<colgroup><col span=\"2\"></colgroup>"
        "<thead><tr><th>대학</th><th scope=\"colgroup\">2027학년도 수시</th><th>공고</th>"
        "<th scope=\"colgroup\">2028학년도 수시</th><th>공고</th></tr></thead>"
        "<tbody><tr><th scope=\"rowgroup\">한빛대학교</th><td colspan=\"2\">앞 회차 공지</td>"
        "<td colspan=\"2\">다음 회차 공지</td></tr>"
        "<tr><td>진행</td><td>기타 일정</td><td>면접 11월 27일</td>"
        "<td>기타 일정</td><td>면접 12월 28일</td></tr></tbody>"
        "<tbody><tr><th scope=\"rowgroup\">새길대학교</th><td colspan=\"2\">앞 회차 공지</td>"
        "<td colspan=\"2\">다음 회차 공지</td></tr>"
        "<tr><td>진행</td><td>기타 일정</td><td>면접 11월 13일</td>"
        "<td>기타 일정</td><td>면접 12월 14일</td></tr></tbody></table>"
    )
    for school, year, date in (("한빛대학교", 2027, "11월 27일"), ("새길대학교", 2028, "12월 14일")):
        plan = build_query_plan(f"{school} {year}학년도 수시 면접")
        result = DevDocs(None).select_sections([page(markdown)], plan.raw_query, plan=plan, max_chars_per_section=500)
        [witness] = [item for item in result["sections"] if "table_evidence" in item]
        assert witness["text"] == f"<td>면접 {date}</td>"
        scope = {item["kind"]: item for item in witness["scope_evidence"]}
        assert markdown[slice(*scope["academic_year"]["char_range"])] == str(year)
        assert markdown[slice(*scope["institution"]["char_range"])] == school


@pytest.mark.parametrize(("caption", "expected"), [("2028학년도 수시", False), ("2027학년도 수시", True)])
def test_caption_scope_has_its_own_source_range(caption, expected):
    markdown = (
        "# 2027학년도 수시 입학 일정\n\n## 한빛대학교 면접\n\n"
        f"<table><caption><strong>{caption}</strong></caption><tr><th>전형</th><th>일정</th></tr>"
        "<tr><td>지역인재전형</td><td>면접 11월 29일</td></tr></table>"
    )
    result = DevDocs(None).select_sections(
        [page(markdown)], "한빛대학교 2027학년도 수시 지역인재전형 면접", max_chars_per_section=500)
    witnesses = [item for item in result["sections"] if "table_evidence" in item]
    assert bool(witnesses) == expected
    if expected:
        [section] = witnesses
        academic = next(item for item in section["scope_evidence"] if item["kind"] == "academic_year")
        assert academic["source"] == "table_caption"
        assert academic["char_range"][0] == markdown.index(caption, markdown.index("<caption>"))
        check_slices(markdown, section, 500)


@pytest.mark.parametrize("bad_headers", ['headers="unknown"', 'headers="repeat"', 'headers="cycle"'])
def test_broken_explicit_header_relationship_requires_original_read(bad_headers):
    markdown = (
        "# 한빛대학교 입학 일정\n\n"
        '<table><tr><th id="repeat">대학</th><th id="repeat">2027학년도 수시</th>'
        '<th id="cycle" headers="cycle">2027학년도 면접</th></tr>'
        f'<tr><td>한빛대학교</td><td>지역인재전형</td><td {bad_headers}>면접 11월 29일</td></tr></table>'
    )
    result = DevDocs(None).select_sections(
        [page(markdown)], "한빛대학교 2027학년도 수시 지역인재전형 면접", max_chars_per_section=500)
    assert not any("11월 29일" in item["text"] for item in result["sections"])
    assert result["continue"]["reason"] == "table_row_context_unavailable"


def test_spanning_two_conflicting_year_columns_does_not_confirm_one():
    markdown = (
        "# 한빛대학교 면접 일정\n\n"
        "<table><thead><tr><th>대학</th><th>2027학년도 수시</th><th>2028학년도 수시</th></tr></thead>"
        '<tbody><tr><th scope="row">한빛대학교</th><td colspan="2">면접 11월 29일</td></tr></tbody></table>'
    )
    result = DevDocs(None).select_sections(
        [page(markdown)], "한빛대학교 2027학년도 수시 면접", max_chars_per_section=500)
    assert not any("11월 29일" in item["text"] for item in result["sections"])
    assert result["continue"]["reason"] == "table_row_context_unavailable"


def test_unrelated_page_title_does_not_confirm_unknown_table_version():
    markdown = (
        "# Build instructions\n\n"
        "<table><tr><th>Task</th><th>Command</th></tr>"
        "<tr><td>Compile release artifact</td><td>build release</td></tr></table>"
    )
    document = page(markdown)
    document["title"] = "Compiler version 3.2"
    result = DevDocs(None).select_sections(
        [document], "version 3.2 compile release artifact", max_chars_per_section=500)
    [section] = [item for item in result["sections"] if "table_evidence" in item]
    assert section["unconfirmed_scope"] == ["version"]
    assert not section["scope_evidence"]
