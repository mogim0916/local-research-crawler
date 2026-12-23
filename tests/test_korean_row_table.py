"""Keep explicit row labels and paragraph boundaries in density-selected articles."""

from hashlib import sha256

import pytest

from local_crawler import extraction
from local_crawler._table_source import source_tables
from local_crawler.devdocs import DevDocs
from local_crawler.query_intent import _PROTECTED_TEX, _literal_parser, build_query_plan
from local_crawler.universal_research import _extract_research_html

URL = "https://example.test/education"
OBSERVATION = (
    "<td><div><p>시료를 −2.50 °C로 유지한다.</p>"
    "<p>증류수와 섞지 않는다.</p><p>15분 뒤 기록한다.</p></div></td>"
)
GRID = (
    "<table><caption>체험 &gt; 실험실 | 관찰 방법</caption>"
    '<colgroup><col width="20%"><col width="*"></colgroup>'
    '<tbody><tr><th scope="row">채취 장소</th><td>서쪽 연못</td></tr>'
    f'<tr><th scope="row">관찰 절차</th>{OBSERVATION}</tr>'
    '<tr><th scope="row">관찰 담당</th><td>환경 연구반</td></tr></tbody></table>'
)


def _page(grid=GRID, *, shell="article", outer="{}"):
    # Supply enough article prose for the density renderer to emit a pipe block.
    prose = "".join(f"<p>{group}조 참가자는 안내실에서 조별 일정을 확인한 뒤 담당자와 함께 이동하세요.</p>"
                    for group in range(1, 7))
    body = (
        f"<{shell}><div><h2>생태 수업</h2><p>참가자는 먼저 준비물을 확인합니다.</p>{prose}</div>"
        f"<div><div>{grid}</div></div><p>※ 비가 오면 채집하지 않습니다.</p>"
        f'<p><a href="/guide.pdf">안내서</a></p></{shell}>'
    )
    raw = ('<html><head><meta charset="utf-8"><title>새솔 체험 교실</title></head>'
           f'<body>{outer.format(body)}</body></html>').encode()
    return _extract_research_html(raw, URL)


@pytest.mark.parametrize("shell", ["article", "main"])
def test_public_row_table_keeps_caption_labels_and_exact_source_ranges(shell):
    page = _page(shell=shell)
    md = page["markdown"]
    assert page["engine"] == "markdownify:generic"
    table, = source_tables(md, _literal_parser(), _PROTECTED_TEX)
    assert table.caption.text == "체험 > 실험실 | 관찰 방법"
    assert not table.withheld and len(table.rows) == 3
    label, value = table.rows[1].cells
    assert label.scope == "row" and label.text == "관찰 절차"
    assert md[slice(*value.span)] == OBSERVATION
    assert value.text == "시료를 −2.50 °C로 유지한다.\n\n증류수와 섞지 않는다.\n\n15분 뒤 기록한다."
    assert md.index("생태 수업") < md.index("준비물") < table.span[0] < table.span[1] < md.index("※ 비가")
    assert md.count("관찰 절차") == md.count("증류수") == page["quality"]["preserved_tables"] == 1
    assert not page["quality"]["complex_tables"] and "LOCALCRAWLERPROTECTED" not in md
    assert page["resources"][0]["url"] == "https://example.test/guide.pdf"


def test_section_reader_can_bind_the_original_cell_and_label():
    page = _page()
    md = page["markdown"]
    query = "관찰 절차"
    result = DevDocs(None).select_sections(
        [{**page, "url": URL, "devdocs": {"content_sha256": sha256(md.encode()).hexdigest()}}],
        query, plan=build_query_plan(query), max_chars_per_section=500, max_sections=2,
    )
    selected, = [s for s in result["sections"] if s.get("table_evidence")]
    assert selected["text"] == md[slice(*selected["char_range"])] == OBSERVATION
    context = selected["table_evidence"]["context"]
    assert any(md[slice(*part["char_range"])] == '<th scope="row">관찰 절차</th>' for part in context)


@pytest.mark.parametrize("grid", [
    GRID.replace('scope="row"', 'scope="col"', 1),
    GRID.replace('scope="row">관찰 담당', '>관찰 담당'),
    GRID.replace("<caption>", "<caption hidden>"),
    GRID.replace("증류수", '<span aria-hidden="true">비공개</span>증류수'),
    GRID.replace("시료", '<input value="비공개">시료'),
    GRID.replace("시료", '<script>비공개</script>시료'),
    GRID.replace("시료", '<a href="/guide.pdf">시료</a>'),
    GRID.replace("<table>", '<table class="menu">'),
    GRID.replace("<div>", '<div class="navigation">'),
    f'<div role="menu">{GRID}</div>',
    f'<div class="menu">{GRID}</div>',
    f"<form>{GRID}</form>",
    GRID + GRID,
])
def test_unconfirmed_or_interactive_tables_do_not_gain_source_coordinates(grid):
    page = _page(grid)
    assert page["quality"]["preserved_tables"] == 0
    assert "<table" not in page["markdown"]


def test_ancestors_above_selected_article_are_checked_before_protection():
    assert _page(outer='<aside role="navigation">{}</aside>')["quality"]["preserved_tables"] == 0


def test_hidden_and_active_neighbors_are_never_recovered_with_a_public_table():
    other = GRID.replace("서쪽 연못", "비공개")
    page = _page(f'<nav>{other}</nav><div hidden>{other}</div>{GRID}'
                 '<script>비공개</script><input value="비공개">')
    assert page["quality"]["preserved_tables"] == 1
    assert "비공개" not in page["markdown"]


def test_replacing_a_projected_table_does_not_change_neighboring_prose(monkeypatch):
    grid = f'<div class="menu"><p>바로가기</p></div>{GRID}'
    after = _page(grid)["markdown"]
    monkeypatch.setattr(extraction, "_density_row_table", lambda _, md, render: (md, False))
    before = _page(grid)["markdown"]
    assert before.count("|---|---|") == 2
    assert before[:before.index("| 체험")] == after[:after.index("<table>")]
    assert before.partition("연구반 |")[2] == after.partition("</table>")[2]
