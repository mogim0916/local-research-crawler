"""Short measurements keep the exact source labels needed to distinguish them."""

from hashlib import sha256
import json
from unicodedata import normalize

from pydantic_core import to_json
import pytest

from local_crawler.config import Settings
from local_crawler.devdocs import DevDocs
from local_crawler.extraction import extract_html_page
from local_crawler.network import FetchResult
from local_crawler.query_intent import build_query_plan
from local_crawler.service import CrawlerService


URL = "https://fixtures.example.test/festival"
QUERY = "겨울 축제 방문자"
HEADING = "# 겨울 축제"
COLUMNS = "<tr><th>지역</th><th>방문자 (명)</th><th>예약자 (명)</th></tr>"
WEST = "<tr><td>서쪽</td><td>103</td><td>7</td></tr>"
EAST = "<tr><td>동쪽</td><td>259※</td><td>11</td></tr>"
NOTE = "※ 단, 동쪽은 단체 관람객을 포함하지 않습니다."
TABLE = f"<table>{COLUMNS}{WEST}{EAST}</table>"
PIPE = (
    "| 지역 | 방문자 (명) | 예약자 (명) |\n|---|---|---|\n| 서쪽 | 103 | 7 |\n| 동쪽 | 259※ | 11 |"
)


def digest(value):
    return sha256(value.encode()).hexdigest()


def select(source, query=QUERY, maximum=500, **hints):
    page = {
        "url": URL,
        "title": HEADING,
        "markdown": source,
        "devdocs": {"content_sha256": digest(source)},
    }
    return DevDocs(None).select_sections(
        [page],
        query,
        plan=build_query_plan(query, **hints),
        max_chars_per_section=maximum,
    )


def cells(source, result, maximum=500):
    selected = []
    for section in result["sections"]:
        if section["table_structure"] != "source_cell":
            continue
        start, end = section["char_range"]
        value = source[start:end]
        assert section["text"] == value and section["content_sha256"] == digest(source)
        evidence = section["table_evidence"]
        left, right = evidence["row_char_range"]
        assert left <= start < end <= right
        assert evidence["row_text_sha256"] == digest(source[left:right])
        assert evidence["cell_text_sha256"] == digest(value)
        parts = evidence["context"]
        assert len(parts) <= 8
        assert sum(b - a for part in parts for a, b in [part["char_range"]]) <= maximum
        for part in parts:
            a, b = part["char_range"]
            assert 0 <= a < b <= len(source) and (b <= start or end <= a)
            assert source[a:b] == part["text"]
            assert digest(part["text"]) == part["text_sha256"]
        selected.append((value, "\n".join(part["text"] for part in parts)))
    return selected


@pytest.mark.parametrize("maximum", [500, 3500])
@pytest.mark.parametrize("mode", ["html", "extracted", "pipe", "row_header", "generic"])
def test_numeric_values_remain_distinguishable_by_row_and_column(maximum, mode):
    table = TABLE
    if mode == "generic":
        table = table.replace("지역", "나들이길")
    elif mode == "row_header":
        for name in ("서쪽", "동쪽"):
            table = table.replace(f"<td>{name}</td>", f'<th scope="row">{name}</th>')
    elif mode == "pipe":
        table = PIPE
    source = f"{HEADING}\n\n{table}\n\n{NOTE}"
    if mode == "extracted":
        html = f"<html><body><main><h1>겨울 축제</h1>{table}<p>{NOTE}</p></main></body></html>"
        source = extract_html_page(html.encode(), URL)["markdown"]
    result = select(source, maximum=maximum)
    selected = cells(source, result, maximum)
    assert len(selected) == 2
    for value, context in selected:
        assert "방문자 (명)" in context and "예약자" not in context
        if "103" in value:
            assert "서쪽" in context and "동쪽" not in context and NOTE not in context
        else:
            assert "259※" in value and "동쪽" in context and "서쪽" not in context
            assert NOTE in context
    assert result["continue"] is None


@pytest.mark.parametrize("table", [TABLE, PIPE])
def test_one_requested_row_cannot_lend_its_name_to_another(table):
    source = normalize("NFD", f"{HEADING}\r\n\r\n{table}\r\n\r\n{NOTE}")
    [(value, context)] = cells(source, select(source, QUERY + " 동쪽"))
    assert "259※" in value and normalize("NFD", "동쪽") in context
    assert normalize("NFD", "서쪽") not in context


def test_cross_year_cells_keep_the_right_region_measurement_and_note():
    source = (
        f"{HEADING}\n\n<table><caption>방문자 (단위 명)</caption>"
        "<tr><th>지역</th><th>2030학년도</th><th>2031학년도</th></tr>"
        f"{WEST}{EAST}</table>\n\n{NOTE}"
    )
    [(value, context)] = cells(source, select(source, "겨울 축제 2030학년도 동쪽 방문자"))
    assert "259※" in value and "동쪽" in context and "2030학년도" in context
    assert "단위 명" in context and NOTE in context
    assert "서쪽" not in context and "2031학년도" not in context


@pytest.mark.parametrize(
    "east",
    [
        "<td></td>",
        "<td hidden>비공개</td>",
        '<td><span aria-hidden="true">비공개</span>동쪽</td>',
        "<td><code>비공개</code></td>",
        "<td>" + "관람 지역" * 110 + "</td>",
    ],
    ids=["empty", "hidden", "partial", "opaque", "oversized"],
)
def test_unreadable_key_does_not_leave_an_isolated_measurement(east):
    source = f"{HEADING}\n\n{TABLE}\n\n{NOTE}".replace("<td>동쪽</td>", east)
    result = select(source)
    [(value, context)] = cells(source, result)
    assert "103" in value and "서쪽" in context
    assert all("259" not in section["text"] for section in result["sections"])
    assert "비공개" not in str(result["sections"])
    assert result["continue"]["reason"] == "table_row_context_unavailable"
    assert result["continue"]["offset"] == source.index("<table>")


@pytest.mark.parametrize(
    "table,note",
    [
        (TABLE.replace("103", "103※"), NOTE.replace("동쪽은", "평일에는")),
        (TABLE, NOTE.replace("동쪽은", "서쪽은")),
        (TABLE, NOTE.replace("관람객", "관람객" * 340)),
        (TABLE, NOTE.replace("관람객", "관람객" * 155)),
        (TABLE.replace("259※", "259†").replace("<td>11</td>", ""), NOTE),
    ],
    ids=["ambiguous", "wrong-row", "beyond-parser-limit", "over-budget", "wrong-mark"],
)
def test_missing_or_ambiguous_note_never_loses_the_qualification(table, note):
    source = f"{HEADING}\n\n{table}\n\n{note}"
    result = select(source)
    assert all("259" not in section["text"] for section in result["sections"])
    assert result["continue"]["reason"] == "table_row_context_unavailable"
    assert result["continue"]["offset"] == source.index("<table>")


def test_wrong_explicit_row_header_has_no_authority_over_neighbor():
    table = (
        TABLE.replace("<td>서쪽</td>", '<th id="w" scope="row">서쪽</th>')
        .replace("<td>동쪽</td>", '<th id="e" scope="row">동쪽</th>')
        .replace("<th>방문자", '<th id="p">방문자')
        .replace("<td>259", '<td headers="p w">259')
    )
    source = f"{HEADING}\n\n{table}\n\n{NOTE}"
    result = select(source)
    [(value, context)] = cells(source, result)
    assert "103" in value and "서쪽" in context
    assert result["continue"]["reason"] == "table_row_context_unavailable"


def test_unidentified_rows_cannot_use_neighboring_numbers_as_labels():
    source = (
        f"{HEADING}\n\n<table><tr><th>예약자 (명)</th><th>방문자 (명)</th></tr>"
        "<tr><td>17</td><td>103</td></tr><tr><td>52</td><td>259</td></tr></table>"
    )
    result = select(source)
    assert not cells(source, result)
    assert result["continue"]["reason"] == "table_row_context_unavailable"


def test_region_and_unit_are_in_the_same_row_with_exact_independent_ranges():
    source = (
        f"{HEADING}\n\n<table><tr><th>지역</th><th>방문자</th><th>단위</th></tr>"
        "<tr><td>서쪽</td><td>103</td><td>명</td></tr>"
        "<tr><td>동쪽</td><td>259</td><td>천 명</td></tr></table>"
    )
    [(value, context)] = cells(source, select(source, QUERY + " 동쪽"))
    assert "259" in value and "동쪽" in context and "천 명" in context
    assert "서쪽" not in context and "103" not in context


def test_formatting_and_entities_do_not_rewrite_or_disclose_label_metadata():
    table = (
        TABLE.replace("동쪽", "동쪽 <b>지역</b>")
        .replace("서쪽", '<a href="/unrelated">서쪽</a>')
        .replace("방문자 (명)", "방문자&nbsp;(명)")
        .replace("259※", "259")
    )
    source = f"{HEADING}\n\n{table}"
    selected = cells(source, select(source))
    assert len(selected) == 2
    for value, context in selected:
        assert "방문자&nbsp;(명)" in context and "unrelated" not in context
        if "103" in value:
            assert "서쪽" in context and "동쪽" not in context
        else:
            assert "동쪽 <b>지역</b>" in context and "서쪽" not in context


def test_key_column_named_in_the_query_stays_with_the_measurement():
    source = f"{HEADING}\n\n{TABLE}\n\n{NOTE}"
    selected = cells(source, select(source, QUERY + " 지역"))
    assert len(selected) == 2
    assert all("지역" in context and "방문자 (명)" in context for _, context in selected)


@pytest.mark.parametrize("field", ["연도", "Year"])
def test_explicit_year_key_is_not_an_unrelated_measurement(field):
    table = (
        TABLE.replace("지역", field)
        .replace("동쪽", "2028")
        .replace("서쪽", "2027")
        .replace("259※", "259")
    )
    source = f"{HEADING}\n\n{table}"
    selected = cells(source, select(source))
    assert len(selected) == 2
    for value, context in selected:
        year, other = ("2027", "2028") if "103" in value else ("2028", "2027")
        assert field in context and year in context and other not in context


@pytest.mark.parametrize("unit_line", ["", "(단위: 명)\n\n"])
def test_heading_topic_and_year_split_still_include_the_source_row_key(unit_line):
    table = (
        TABLE.replace("방문자 (명)", "2030학년도 (명)")
        .replace("예약자 (명)", "2031학년도 (명)")
        .replace("259※", "259")
    )
    source = f"# 방문자\n\n{unit_line}{table}"
    selected = cells(source, select(source, "2030학년도 방문자"))
    assert len(selected) == 2
    for value, context in selected:
        assert "2030학년도" in context and "2031학년도" not in context
        assert ("서쪽" if "103" in value else "동쪽") in context
        assert unit_line.strip() in context


@pytest.mark.parametrize("query", [QUERY, QUERY + " 단위"])
def test_unit_column_is_context_and_does_not_use_another_result_slot(query):
    source = (
        f"{HEADING}\n\n<table><caption>방문자</caption>"
        "<tr><th>지역</th><th>집계</th><th>단위</th></tr>"
        "<tr><td>서쪽</td><td>103</td><td>명</td></tr>"
        "<tr><td>동쪽</td><td>259</td><td>천 명</td></tr></table>"
    )
    selected = cells(source, select(source, query))
    assert {value for value, _ in selected} == {"<td>103</td>", "<td>259</td>"}
    for value, context in selected:
        assert "단위" in context and ("천 명" in context) == ("259" in value)


def test_a_competing_value_with_dates_is_not_a_categorical_row_key():
    table = (
        TABLE.replace("지역", "일반")
        .replace("동쪽", "2031학년도 2000")
        .replace("서쪽", "2030학년도 1000")
        .replace("259※", "259")
    )
    source = f"{HEADING}\n\n{table}"
    result = select(source)
    assert not cells(source, result)
    assert result["continue"]["reason"] == "table_row_context_unavailable"


def test_a_single_explicit_rowspan_key_belongs_to_each_of_its_values():
    table = (
        f'<table>{COLUMNS}<tr><td rowspan="2">서쪽</td><td>103</td><td>7</td></tr>'
        "<tr><td>104</td><td>11</td></tr></table>"
    )
    source = f"{HEADING}\n\n{table}"
    result = select(source)
    selected = cells(source, result)
    assert len(selected) == 2 and all("서쪽" in context for _, context in selected)
    for section in result["sections"]:
        [label] = [
            item
            for item in section["table_evidence"]["context"]
            if item["kind"] == "row_label_cell"
        ]
        assert label["char_range"][0] == source.index('<td rowspan="2">')


def test_one_complete_measurement_keeps_its_unmarked_exception():
    note = "단, 평일에는 단체 관람객을 포함하지 않습니다."
    source = (
        f"{HEADING}\n\n<table><tr><th>지역</th><th>방문자 (명)</th></tr>"
        f"<tr><td>서쪽</td><td>103</td></tr></table>\n\n{note}"
    )
    [(value, context)] = cells(source, select(source))
    assert "103" in value and note in context


@pytest.mark.parametrize("gap", ["", "다른 표입니다.\n\n"])
def test_only_a_directly_attached_unit_line_can_qualify_a_measurement(gap):
    table = TABLE.replace(" (명)", "")
    unit = "(단위: 천 명)"
    source = f"{HEADING}\n\n{unit}\n\n{gap}{table}\n\n{NOTE}"
    selected = cells(source, select(source))
    assert len(selected) == 2
    for _, context in selected:
        assert (unit in context) == (not gap)


def test_literal_row_heading_and_header_row_are_readable():
    source = (
        f"{HEADING}\n\n<table><caption>집계 (단위 명)</caption>{COLUMNS}"
        "<tr><td>서쪽</td><td>방문자 103</td><td>예약자 7</td></tr></table>"
    )
    result = select(source, "방문자", must_include=["103"])
    [section] = [s for s in result["sections"] if s["table_structure"] == "source_row"]
    parts = section["table_evidence"]["context"]
    texts = {part["kind"]: part["text"] for part in parts}
    assert texts["heading"] == HEADING
    assert texts["header_row"] == COLUMNS and "단위 명" in texts["caption"]
    for part in parts:
        assert part["text"] == source[slice(*part["char_range"])]
        assert digest(part["text"]) == part["text_sha256"]


@pytest.mark.parametrize("save", [True, False])
async def test_large_table_is_trimmed_only_between_complete_measurements(tmp_path, save):
    names = [f"지역 {i} " + "눈길 산책로 🌷 " * 155 for i in range(10)]
    rows = "".join(
        f"<tr><td>{name}</td><td>{2100 + i}</td><td>{500 + i}</td></tr>\n"
        for i, name in enumerate(names)
    )
    source = f"{HEADING}\n\n<table>{COLUMNS}\n{rows}</table>\n"
    raw = source.encode()

    class Offline:
        async def fetch(self, url, **kwargs):
            assert url == URL
            return FetchResult(URL, raw, "text/markdown; charset=utf-8", 200)

        async def aclose(self):
            pass

    service = CrawlerService(
        Settings(
            db_path=tmp_path / "fixtures.db",
            document_root=tmp_path / "empty",
            app_mcp="off",
            openai_web_search="off",
            decisions_api="off",
        ),
        fetcher=Offline(),
    )
    try:
        result = await service.research_web(
            QUERY,
            urls=[URL],
            max_sections=10,
            max_chars_per_section=3500,
            save_to_archive=save,
        )
        compact = json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode()
        assert max(len(compact), len(to_json(result))) <= 48 * 1024
        assert "response_byte_limit" in result["warnings"]
        selected = cells(source, result, maximum=3500)
        assert 0 < len(selected) < result["limits"]["sections_total"] == 10
        for value, context in selected:
            index = int(value.removeprefix("<td>").removesuffix("</td>")) - 2100
            assert names[index] in context and "방문자 (명)" in context
            assert "예약자" not in context
        cursor = result["continue"]
        assert cursor["reader"] == ("read_archive" if save else "source_url")
        assert source.startswith("<td>21", cursor["offset"])
        if save:
            pin = result["intent_diagnostics"]["caller_handoff"]["continue_content_sha256"]
            assert pin == digest(source)
            archived = service.read_archive(
                URL,
                expected_content_sha256=pin,
                offset=cursor["offset"],
                max_chars=500,
            )
            assert archived["markdown"] == source[cursor["offset"] : cursor["offset"] + 500]
    finally:
        await service.aclose()
