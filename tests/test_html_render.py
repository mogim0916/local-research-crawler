"""One walk writes the tree: code, tables, links and literal text stay where and what the page has them."""

import time

from lxml import etree, html
from markdown_it import MarkdownIt
import pytest

from local_crawler.extraction import extract_html_page
from local_crawler.html_render import RenderOptions, mark_source_tables, render_markdown


def _write(body: str, **options):
    root = html.document_fromstring(f"<html><body><div id='c'>{body}</div></body></html>")
    mark_source_tables(root)
    return render_markdown(root.xpath("//div[@id='c']")[0], RenderOptions(**options))


def _md(body: str, **options) -> str:
    return _write(body, **options).markdown


def test_code_keeps_its_text_language_and_a_longer_fence():
    md = _md('<pre><code class="language-python">x = "```"<br>\n  # keep  *this*\n</code></pre>')
    assert md == '````python\nx = "```"\n\n  # keep  *this*\n````'
    assert _md('<div class="highlight-source-shell"><pre>ls -l</pre></div>') == "```shell\nls -l\n```"


def test_line_numbers_and_copy_buttons_are_not_code():
    inside = ('<pre class="line-numbers"><span class="line-numbers-rows">1\n2\n</span>'
              '<span class="copy-btn">Copy</span><code>a = 1\nb = 2</code></pre>')
    assert _md(inside) == "```\na = 1\nb = 2\n```"
    gutter = ('<table class="highlighttable"><tr><td class="linenos"><pre>1\n2</pre></td>'
              '<td class="code"><pre>first()\n  second()</pre></td></tr></table>')
    rows = ('<table class="highlight"><tr><td class="num" data-line-number="1"></td><td>def f():</td></tr>'
            '<tr><td class="num" data-line-number="2"></td><td>    return 1</td></tr></table>')
    assert _md(gutter) == "```\nfirst()\n  second()\n```"
    assert _md(rows) == "```\ndef f():\n    return 1\n```"
    assert _write(gutter).code_count == 1 and _write(gutter).tables == 0


def test_a_numbered_ranking_is_a_table_not_code():
    md = _md('<table><tr><th>순위</th><th>이름</th></tr><tr><td>1</td><td>가람</td></tr><tr><td>2</td><td>나래</td></tr></table>')
    assert md == "| 순위 | 이름 |\n| --- | --- |\n| 1 | 가람 |\n| 2 | 나래 |"


@pytest.mark.parametrize("body", [
    "<table><tr><td>가</td><td>나<br>다</td></tr></table>",
    "<table><tbody><tr><th>A</th><th>B</th></tr></tbody><tbody><tr><td>1<sup>2</sup></td><td>x | y</td></tr></tbody></table>",
])
def test_a_table_that_a_pipe_table_can_hold_is_not_kept_as_html(body):
    result = _write(body)
    assert "<table" not in result.markdown and result.tables == 0
    rendered = MarkdownIt("commonmark").enable("table").render(result.markdown)
    assert rendered.count("<tr>") == 2


def test_merged_cells_keep_their_columns_when_html_is_not_allowed():
    table = ('<table><tr><th rowspan="2">구분</th><th colspan="2">값</th></tr>'
             '<tr><th>전</th><th>후</th></tr><tr><td>가</td><td>1</td><td>2</td></tr></table>')
    public = _write(table)
    assert public.tables == public.complex_tables == 1 and 'rowspan="2"' in public.markdown
    md = _md(f'<div class="related">{table}</div>')
    assert md.split("\n") == ["| 구분 | 값 |  |", "| --- | --- | --- |", "|  | 전 | 후 |", "| 가 | 1 | 2 |"]


@pytest.mark.parametrize("wrapper", [
    '<div class="sideMenu">{}</div>', '<div role="navigation">{}</div>', '<blockquote>{}</blockquote>',
    '<div onclick="open()">{}</div>',
])
def test_only_ordinary_public_surroundings_keep_source_html(wrapper):
    table = '<table><tr><td colspan="2">합계</td></tr><tr><td>가</td><td>1</td></tr></table>'
    assert "<table" in _md(table)
    result = _write(wrapper.format(table))
    assert "<table" not in result.markdown and "합계" in result.markdown


def test_a_form_around_the_page_keeps_structure_but_never_cell_citations():
    plain = '<form action="/board"><table><tr><td colspan="2">합계</td></tr><tr><td>가</td><td>1</td></tr></table></form>'
    assert "<table" in _md(plain)
    labelled = plain.replace('<td colspan="2">', '<th scope="col" colspan="2">').replace("합계</td>", "합계</th>")
    assert "<table" not in _md(labelled)


def test_a_page_cannot_mark_its_own_table_as_citable():
    table = '<table data-local-crawler-citable="1:1"><tr><td colspan="2">a</td></tr></table>'
    result = _write(f'<div class="menu">{table}</div>')
    assert "<table" not in result.markdown and "citable" not in result.markdown


def test_a_part_cut_away_after_the_check_stops_the_html_copy():
    root = html.document_fromstring(
        '<div id="c"><table><tr><td colspan="2">공개</td></tr><tr><td>가</td><td><b>나</b></td></tr></table></div>')
    mark_source_tables(root)
    etree.strip_elements(root, "b")
    result = render_markdown(root.xpath("//div[@id='c']")[0], RenderOptions())
    assert "<table" not in result.markdown and "공개" in result.markdown


def test_inline_text_stays_joined_and_separate_boxes_stay_apart():
    assert _md("<p><span>3</span><span>월</span></p>") == "3월"
    assert _md('<p><span class="badge">신규</span>제목</p>') == "신규 제목"
    apart = _md('<p><span style="display:block">위</span><span style="display: block">아래</span></p>')
    assert apart.split() == ["위", "아래"]
    card = _md('<a href="/story"><div>기사 제목</div>\n<p>짧은 요약</p></a>')
    assert card == "[기사 제목 짧은 요약](/story)"


def test_a_card_link_keeps_its_headings_and_stays_usable():
    md = _md('<a href="/card"><div><h3>첫 제목</h3><h3>둘째 제목</h3><p>설명</p></div></a>')
    assert md == "### [첫 제목](/card)\n\n### 둘째 제목\n\n설명"


@pytest.mark.parametrize("text", ["1. 첫째", "# 제목 아님", "* 별표", "- 빼기", "> 인용 아님", "a | b", "[x](y)", "<b>태그</b>"])
def test_plain_text_is_never_read_as_markdown_structure(text):
    escaped = text.replace("&", "&amp;").replace("<", "&lt;")
    rendered = html.fragment_fromstring(
        MarkdownIt("commonmark").enable("table").render(_md(f"<p>{escaped}</p>")), create_parent="div")
    assert [node.tag for node in rendered] == ["p"] and rendered.text_content().strip() == text


def test_no_empty_headings_bullets_links_or_images():
    md = _md('<h2> </h2><h3><img src="/a.png"></h3><ul><li></li><li>값</li></ul>'
             '<a href="/x"> </a><p><a href="/y"><img src="/b.png"></a></p><pre>\n</pre>')
    assert md == "- 값"


@pytest.mark.parametrize("tag", ["div", "blockquote", "ul", "span"])
def test_very_deep_trees_are_written_without_recursion(tag):
    root = node = etree.Element("div")
    for _ in range(5000):
        node = etree.SubElement(node, tag)
        if tag == "ul":
            node = etree.SubElement(node, "li")
    node.text = "끝"
    assert render_markdown(root, RenderOptions()).markdown.endswith("끝")


def test_long_lists_and_tables_take_linear_time():
    body = ("<ol>" + "<li>항목</li>" * 8_000 + "</ol><table>"
            + "<tr><td>a</td><td>b</td></tr>" * 8_000 + "</table>")
    start = time.perf_counter()
    md = _md(body)
    assert time.perf_counter() - start < 30
    assert "8000. 항목" in md and md.count("| a | b |") == 8_000


def test_public_tables_of_a_page_keep_source_cells_and_hidden_rows_never_appear():
    story = "".join(f"<p>공개 기사 {n}번째 문단으로 충분한 길이의 설명을 담고 있습니다.</p>" for n in range(8))
    table = ('<table><tr><td colspan="2">합계 구분</td></tr><tr hidden><td>비밀</td><td>9</td></tr>'
             '<tr><td>가</td><td>1,234</td></tr></table>')
    raw = f"<html><head><title>통계</title></head><body><article>{story}{table}</article></body></html>".encode()
    md = extract_html_page(raw, "https://news.example/view")["markdown"]
    assert "1,234" in md and "비밀" not in md and "<table" not in md    # a cut table is not offered as source
