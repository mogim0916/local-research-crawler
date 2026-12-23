"""The source layout of a small notice must survive before passage selection."""

from hashlib import sha256

import pytest

from local_crawler._table_source import source_tables
from local_crawler.devdocs import DevDocs
from local_crawler.extraction import extract_html_page
from local_crawler.query_intent import _PROTECTED_TEX, _literal_parser, build_query_plan

URL = "https://campus.example.test/notice"
TITLE = "솔빛대 생활관 안내"
HEADING = f"<h1>{TITLE}</h1>"
CAPTION = "입실 보증금 (단위 원)"
NOTE = "※ 단, 단기 입주자는 면제되지 않습니다."
TABLE = (
    f"<table><caption>{CAPTION}</caption><thead><tr>"
    '<th scope="col">일반</th><th scope="col">장학생</th><th scope="col">교환학생</th>'
    "</tr></thead><tbody><tr><td>8100</td><td>면제※</td><td>2400</td></tr></tbody></table>"
)


def _page(content, *, shell="article", heading=HEADING, title="", attrs=""):
    body = heading + content
    if shell:
        body = f"<{shell} {attrs}>{body}</{shell}>"
    raw = f'<html><head><meta charset="utf-8">{title}</head><body>{body}</body></html>'
    return extract_html_page(raw.encode(), URL)


def _verify_source(page):
    markdown = page["markdown"]
    source, = source_tables(markdown, _literal_parser(), _PROTECTED_TEX)
    assert source.caption.text == CAPTION
    layout = source.layout()
    target, = [slot for _, row, _ in layout.rows for slot in row if slot.cell.text == "면제※"]
    assert [header.cell.text for header in layout.applicable(target)] == ["장학생"]
    assert markdown[slice(*target.cell.plain_span)] == "면제※"
    assert markdown.count(TITLE) == 1
    assert markdown.index(TITLE) < markdown.index(CAPTION) < markdown.index("면제※")
    assert "LOCALCRAWLERPROTECTED" not in markdown


@pytest.mark.parametrize("attrs", ['class="article-body"', 'class="entry-content"', 'itemprop="articleBody"'])
@pytest.mark.parametrize("outside", [True, False])
def test_qualification_beside_a_short_body_reaches_the_correct_cell(attrs, outside):
    lead = "<p>보증금은 입주 신청 시 납부합니다.</p>"
    note = f"<p>{NOTE}</p>"
    page = _page(f'<div {attrs}>{lead}{TABLE}{"" if outside else note}</div>{note if outside else ""}')
    _verify_source(page)
    md = page["markdown"]
    assert md.count(NOTE) == 1 and md.index("</table>") < md.index(NOTE)
    query = "솔빛대 생활관 장학생 보증금"
    result = DevDocs(None).select_sections(
        [{"url": URL, "title": TITLE, "markdown": md,
          "devdocs": {"content_sha256": sha256(md.encode()).hexdigest()}}],
        query, plan=build_query_plan(query), max_sections=2, max_chars_per_section=500,
    )
    selected, = [s for s in result["sections"] if s.get("table_evidence")]
    assert selected["text"] == md[slice(*selected["char_range"])] == "<td>면제※</td>"
    context = [md[slice(*part["char_range"])] for part in selected["table_evidence"]["context"]]
    assert NOTE in context
    assert any(CAPTION in part for part in context)
    assert any("장학생" in part for part in context)
    assert not any("8100" in part or "교환학생" in part for part in context)


@pytest.mark.parametrize("shell", ["main", "article", ""])
@pytest.mark.parametrize("content", [TABLE, f'<section class="bodycopy">{TABLE}</section>',
                                     f'<div itemprop="articleBody">{TABLE}</div>'])
def test_shared_title_and_a_public_data_grid_can_be_the_whole_notice(shell, content):
    _verify_source(_page(content, shell=shell))


def test_explicit_body_without_a_visible_heading_never_invents_one():
    page = _page(f'<div itemprop="articleBody">{TABLE}</div>', heading="", title=f"<title>{TITLE}</title>")
    assert TITLE not in page["markdown"]
    assert TABLE in page["markdown"]


@pytest.mark.parametrize("attrs", [
    "hidden", "data-private", 'class="paywall"', 'style="display:none"', 'class="advertisement"',
])
def test_excluded_cells_remain_blank_under_their_own_columns(attrs):
    grid = TABLE.replace("<td>8100", f"<td {attrs}>PRIVATE")
    page = _page(grid + f"<p>{NOTE}</p>")
    _verify_source(page)
    assert "PRIVATE" not in page["markdown"]
    assert "<td></td><td>면제※</td><td>2400</td>" in page["markdown"]
    if "private" in attrs or "paywall" in attrs:
        assert page["full_text"] is False


def test_short_grid_keeps_header_spans_and_negative_literals():
    grid = ('<table><caption>실측 수온 (°C)</caption><tr><th>구분</th><th>수온</th></tr>'
            '<tr><th scope="row" rowspan="2">야간</th><td>−1.25</td></tr>'
            '<tr><td>−2.75</td></tr></table>')
    page = _page(f'<div class="article-body">{grid}</div>', heading="<header><h1>수온 관측</h1></header>")
    table, = source_tables(page["markdown"], _literal_parser(), _PROTECTED_TEX)
    layout = table.layout()
    for value in ("−1.25", "−2.75"):
        pick, = [slot for _, row, _ in layout.rows for slot in row if slot.cell.text == value]
        assert [header.cell.text for header in layout.applicable(pick)] == ["수온", "야간"]


@pytest.mark.parametrize("top", ["", '<tr><th></th><th scope="col">보증금</th></tr>'])
def test_explicit_row_headers_do_not_need_a_label_in_the_empty_corner(top):
    grid = (f"<table><caption>{CAPTION}</caption>{top}"
            '<tr><th scope="row">장학생</th><td>면제※</td></tr>'
            '<tr><th scope="row">일반</th><td>8100</td></tr></table>')
    page = _page(grid + f"<p>{NOTE}</p>")
    source, = source_tables(page["markdown"], _literal_parser(), _PROTECTED_TEX)
    layout = source.layout()
    target, = [s for _, row, _ in layout.rows for s in row if s.cell.text == "면제※"]
    expected = ["보증금", "장학생"] if top else ["장학생"]
    assert [header.cell.text for header in layout.applicable(target)] == expected
    assert page["markdown"].index("</table>") < page["markdown"].index(NOTE)


@pytest.mark.parametrize("attrs", [
    'role="presentation"', 'role="none"', 'class="layout-table"', 'class="pricing-table"',
    'class="advertisement"', 'class="article-summary"', 'class="login"', 'itemprop="offers"',
    "hidden", "data-auth-required", 'class="paywall"',
])
def test_non_content_tables_do_not_establish_an_article(attrs):
    page = _page(TABLE.replace("<table>", f"<table {attrs}>") + f"<p>{NOTE}</p>")
    assert page["engine"] == "markdownify:generic"
    if attrs in {"hidden", "data-auth-required", 'class="paywall"', 'class="advertisement"'}:
        assert "8100" not in page["markdown"]


@pytest.mark.parametrize("content", [
    TABLE.replace("<td>2400", '<td><a href="/buy">구매</a>'),
    TABLE.replace("<td>2400", '<td><input type="password">'),
    TABLE.replace("<td>2400", "<td><button>신청</button>"),
    TABLE.replace("<th scope", "<th hidden scope"),
    TABLE.replace("<caption>", "<caption hidden>"),
    TABLE.replace("<tr><td>8100", "<tr hidden><td>8100"),
    TABLE.replace("<td>면제※</td><td>2400</td>", ""),
    f'<aside>{TABLE}</aside>', f'<nav>{TABLE}</nav>', f'<form>{TABLE}</form>',
    f'<div class="article-body teaser">{TABLE}</div>',
    f"<h1>별도 제목</h1>{TABLE}", TABLE + TABLE,
])
def test_unverified_or_competing_grids_do_not_trigger_the_recovery(content):
    assert _page(content)["engine"] == "markdownify:generic"


@pytest.mark.parametrize("attrs", ['class="story-summary"', 'class="pricing"', 'class="login"',
                                   'itemtype="https://schema.org/Product"'])
def test_summary_and_offer_containers_are_not_table_notices(attrs):
    assert _page(TABLE, attrs=attrs)["engine"] == "markdownify:generic"


def test_a_missing_or_conflicting_title_is_not_filled_from_the_grid():
    assert _page(TABLE, heading="")["engine"] == "markdownify:generic"
    assert _page(TABLE, title="<title>별도 문서</title>")["engine"] == "markdownify:generic"


@pytest.mark.parametrize("wrapper", ["", '<div class="article-body">{}</div>'])
@pytest.mark.parametrize("attrs", ['role="presentation"', 'class="pricing-table"', 'itemprop="offers"'])
def test_matching_titles_and_prose_do_not_promote_a_layout_or_offer(wrapper, attrs):
    content = "<p>자료 화면</p>" + TABLE.replace("<table>", f"<table {attrs}>") + "<p>자료 끝</p>"
    page = _page(wrapper.format(content) if wrapper else content, title=f"<title>{TITLE}</title>")
    assert page["engine"] == "markdownify:generic"


def test_do_not_expand_marked_body_to_an_unrelated_sibling():
    content = f'<div itemprop="articleBody"><p>공개 자료</p>{TABLE}</div><p>Buy a subscription now.</p>'
    page = _page(content)
    _verify_source(page)
    assert "Buy a subscription" not in page["markdown"]


@pytest.mark.parametrize("note", [NOTE, f'<div role="note">{NOTE}</div>', f"<small>{NOTE}</small>"])
def test_adjacent_note_is_preserved_even_without_a_paragraph_tag(note):
    page = _page(TABLE + note)
    _verify_source(page)
    assert page["markdown"].index("</table>") < page["markdown"].index(NOTE)


def test_hidden_link_fragment_does_not_splice_public_header_words():
    grid = TABLE.replace("일반", '<a href="/rates.pdf">Public<span hidden>PRIVATE</span>fee</a>')
    page = _page(grid)
    _verify_source(page)
    assert "Public fee" in page["markdown"] and "PRIVATE" not in page["markdown"]
    assert page["resources"][0]["label"] == "Public fee"


def test_attachment_label_keeps_visible_row_cells_separate():
    row = ('<tr><th scope="row">생활관</th><td hidden>PRIVATE</td><td>납부 규정</td>'
           '<td><a href="/guide.pdf">PDF</a></td></tr>')
    page = _page(f"<table>{row}</table>")
    assert page["resources"][0]["label"] == "생활관 납부 규정 PDF"


def test_css_class_hidden_table_is_not_flattened_as_plain_public_text():
    page = _page(TABLE.replace("<table>", '<table class="d-none">'))
    assert "8100" not in page["markdown"] and "면제※" not in page["markdown"]


def test_a_hidden_column_title_leaves_the_remaining_headers_in_place():
    grid = TABLE.replace('scope="col">장학생', 'scope="col" hidden>PRIVATE')
    content = f'<div class="article-body"><p>납부 시기</p>{grid}<p>신청 기한</p></div>'
    page = _page(content, title=f"<title>{TITLE}</title>")
    assert "PRIVATE" not in page["markdown"]
    source, = source_tables(page["markdown"], _literal_parser(), _PROTECTED_TEX)
    layout = source.layout()
    last, = [s for _, row, _ in layout.rows for s in row if s.cell.text == "2400"]
    assert [header.cell.text for header in layout.applicable(last)] == ["교환학생"]
