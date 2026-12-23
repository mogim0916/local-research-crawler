"""Rejoin omitted public structure only at exact, unambiguous density output."""

from hashlib import sha256

from lxml import html
import pytest

from local_crawler import extraction
from local_crawler._table_source import source_tables
from local_crawler.query_intent import _PROTECTED_TEX, _literal_parser


def _page(block, *, tag="main", outside="{}", prefix=""):
    prose = "".join(
        f"<p>제{i}반 참가자는 기록하는 순서를 직접 확인하여 월요일에는 수업 신청을 받지 않도록 유의해 주세요.</p>"
        for i in range(1, 12)
    )
    content = (
        f"<{tag}><div><p>천문대 안내입니다.</p>{prose}</div><div>{block}</div>"
        f"<p>※ 안전 점검 시 체험이 취소될 수 있습니다.</p></{tag}>"
    )
    raw = (
        f'<html><head><meta charset="utf-8"><title>실습 안내 시간표</title>{prefix}</head>'
        f'<body>{outside.format(content)}</body></html>'
    ).encode()
    before = sha256(raw).digest()
    page = extraction.extract_html_page(raw, "https://example.test/schedule")
    assert sha256(raw).digest() == before
    assert page["quality"]["html_visibility_revision"] == "static-html-v7"
    return page


GRID = (
    '<table><caption>체험별 시간과 안내</caption><thead><tr>'
    '<th scope="col">시기</th><th scope="col">시간</th><th scope="col">준비</th>'
    '</tr></thead><tbody>'
    + "".join(
        f'<tr><td>{k}월</td><td>{k+10}:34</td><td><ul class="steps"><li>대기실 {k}번으로 오세요.</li>'
        f'<li>더운 날에는 {k}조의 자외선 관찰 실습을 하지 않습니다.'
        f'<ul><li>환불률은 {k}.25%를 넘지 않습니다.</li></ul></li></ul></td></tr>'
        for k in range(3, 6)
    ) + '</tbody></table>'
)
LABEL = '<dl><dt>측정 장비 목록</dt><dd>아래 기기는 기초화학 실험실에 한해서만 사용할 수 있습니다.</dd></dl>'
TABLE = (
    '<table><thead><tr><th scope="col">기기</th><th scope="col">위치</th></tr></thead><tbody>'
    + "".join(
        f'<tr><td>{k}번 측정 장비의 명칭과 실습실 번호</td><td>복합 실험실 {k}호실</td></tr>'
        for k in range(1, 13)
    ) + '</tbody></table>'
)
ITEM = f'<ul><li>{LABEL}<div>{TABLE}</div></li></ul>'
INTRO = '여기에서 앞 단계의 최종 결과를 확인할 수 있습니다. 3월 5일까지 결과를 기록하시기 바랍니다.'
TITLE = '두 번째 실험과 접수 시간'
AFTER = '이 단계에서는 밀도를 kg/m<sup>3</sup> 단위로 기록하되 마감 이후에는 제출을 받지 않습니다.'
SECTION = f'<div><p>{INTRO}</p><h4>{TITLE}</h4><p>{AFTER}</p></div>'


@pytest.mark.parametrize("tag", ["main", "article"])
def test_lists_stay_inside_their_own_column_with_source_coordinates(tag):
    page = _page(GRID, tag=tag)
    assert page["engine"] == "markdownify:generic"
    md = page["markdown"]
    table, = source_tables(md, _literal_parser(), _PROTECTED_TEX)
    assert table.caption.text == "체험별 시간과 안내" and not table.withheld
    assert len(table.rows) == 4
    assert [c.scope for c in table.rows[0].cells] == ["col"] * 3
    for number, row in enumerate(table.rows[1:], 3):
        month, time, notes = row.cells
        assert month.text == f"{number}월" and time.text == f"{number+10}:34"
        raw_cell = md[slice(*notes.span)]
        assert raw_cell.startswith("<td><ul>") and raw_cell.endswith("</ul></td>")
        assert f"더운 날에는 {number}조의 자외선 관찰 실습을 하지 않습니다." in notes.text
        assert f"환불률은 {number}.25%를 넘지 않습니다." in notes.text
        assert md.count(f"대기실 {number}번") == 1
    assert md.index("제11반") < table.span[0] < table.span[1] < md.index("※ 안전 점검")
    assert page["quality"]["preserved_tables"] == 1 and not page["quality"]["complex_tables"]
    assert "LOCALCRAWLERPROTECTED" not in md and page["quality"]["status"] == "needs_review"


def test_definition_and_qualification_precede_their_table_only_once():
    md = _page(ITEM, tag="div")["markdown"]
    assert md.count("측정 장비 목록") == md.count("한해서만 사용할 수 있습니다.") == 1
    assert "- 측정 장비 목록\n  아래 기기는 기초화학 실험실에 한해서만 사용할 수 있습니다." in md
    assert md.index("제11반") < md.index("측정 장비 목록") < md.index("한해서만")
    assert md.index("한해서만") < md.index("| 기기 | 위치 |") < md.index("※ 안전 점검")


def test_missing_inner_heading_uses_both_adjacent_paragraphs():
    md = _page(SECTION, tag="div")["markdown"]
    assert f"{INTRO}\n\n#### {TITLE}\n\n{AFTER}" in md
    assert md.count(TITLE) == md.count("<sup>3</sup>") == 1


def test_a_publisher_name_between_paragraphs_is_not_promoted_to_a_section():
    site = f'<meta property="og:site_name" content="{TITLE}">'
    assert f"#### {TITLE}" not in _page(SECTION, tag="div", prefix=site)["markdown"]


def test_following_heading_and_a_literal_date_range_keep_separate_scopes():
    later = "세 번째 실험 및 정리"
    closing = "이 실험의 접수는 4월 3일~8일에만 가능합니다. 이전 실험의 접수 기간과는 다릅니다."
    block = SECTION.replace("</div>", f"<h4>{later}</h4><p>{closing}</p></div>")
    md = _page(block, tag="div")["markdown"]
    assert f"#### {TITLE}\n\n{AFTER}\n\n#### {later}\n\n" in md
    assert md.count(r"3일\~8일") == 1
    # An unsupported next section must not silently inherit this heading.
    ambiguous = block.replace(f"<h4>{later}", f"<h4><a href='/other'>{later}</a>")
    assert f"#### {TITLE}" not in _page(ambiguous, tag="div")["markdown"]


def test_rejoining_an_exact_list_grid_never_changes_neighboring_blocks(monkeypatch):
    grid = GRID.replace("<caption>", '<caption class="blind">').replace(
        "<td>", '<td style="background: #ffeecc;">'
    )
    restored = _page(grid)["markdown"]
    monkeypatch.setattr(extraction, "_density_column_table", lambda source, md, render: (md, None))
    original = _page(grid)["markdown"]
    assert original.count("체험별 시간과 안내") == restored.count("체험별 시간과 안내") == 1
    assert "대기실 3번" not in original and "대기실 3번" in restored
    assert "style=" not in restored and "class=" not in restored
    assert restored[:restored.index("<table>")] == original[:original.index("| 체험별")]
    assert restored.partition("</table>")[2] == original.rpartition("|")[2]


def test_duplicate_or_partial_grid_projection_cannot_identify_the_original_table(monkeypatch):
    baseline = _page(GRID.replace("<table>", '<table class="navigation">'))["markdown"]
    assert "| 3월 | 13:34 |  |" in baseline
    for md in (baseline + "\n\n" + baseline, baseline.replace("13:34", "14:30"),
               "~~~\n\n" + baseline + "\n\n~~~", baseline.replace("13:34 |  |", "13:34 | 부분 |")):
        monkeypatch.setattr(extraction.trafilatura, "extract", lambda *a, **kw: md)
        assert _page(GRID)["markdown"] == md


@pytest.mark.parametrize("block", [
    GRID.replace("<li>", "<li hidden>", 1),
    GRID.replace("<li>", '<li class="sr-only">', 1),
    GRID.replace("<li>", '<li class="blind">', 1),
    GRID.replace("<li>", '<li aria-hidden="true">', 1),
    GRID.replace("<li>", '<li data-private="true">', 1),
    GRID.replace("<li>", '<li onclick="go()">', 1),
    GRID.replace("<li>", '<li style="opacity: 0">', 1),
    GRID.replace("<li>", '<li><code>예시</code>', 1),
    GRID.replace("<li>", '<li><a href="/buy">신청</a>', 1),
    GRID.replace("<li>", '<li><template>다른 설명</template>', 1),
    GRID.replace("<li>", '<li>LOCALCRAWLERPROTECTED000001TOKEN', 1),
    GRID.replace("<li>", '<li><input value="비공개">', 1),
    GRID.replace("<td>", '<td style="background:#fff;visibility:hidden">', 1),
    GRID.replace("<td>", '<td style="background:url(https://example.test)">', 1),
    GRID.replace("<li>", '<li class="isHidden">', 1),
    GRID.replace("<li>", '<li><span>서술 분리</span>', 1),
    GRID.replace("<li>", '<li><pre>예제</pre>', 1),
    GRID.replace("<li>", '<li><svg>−</svg>', 1),
    GRID.replace("<li>", r"<li>문자 그대로의 \~", 1),
    GRID.replace("<li>", '<li>공유 계정 @ 별칭', 1),
    GRID.replace("시간</th>", "시기</th>"),
    GRID.replace("<td>3월</td>", "<td></td>"),
    GRID.replace("13:34</td><td>", "13:34</td><td><ul><li>추가 열</li></ul>"),
    GRID.replace('scope="col"', 'scope="row"', 1),
    GRID.replace("<td><ul", "<td>표시한 별도 조건<ul", 1),
    GRID.replace("<td>4월", "<td>3월").replace("14:34", "13:34"),
    GRID.replace("시간</th>", "시간|기간</th>"),
    GRID + GRID,
    f'<div role="menu">{GRID}</div>',
    f'<div class="navigation">{GRID}</div>',
    f'<div class="related">{GRID}</div>',
    f'<form>{GRID}</form>',
    f'<blockquote>{GRID}</blockquote>',
    f'<div class="drawerMenu">{GRID}</div>',
    f'<div class="site-footer">{GRID}</div>',
    f'<div class="mobileGnb">{GRID}</div>',
    f'<div data-toggle-state="off">{GRID}</div>',
    f'<div aria-expanded="false">{GRID}</div>',
])
def test_no_source_table_for_ambiguous_or_restricted_lists(block):
    page = _page(block)
    assert not page["quality"]["preserved_tables"]
    assert "<table" not in page["markdown"]


def test_no_recovery_after_embedded_css_removed_an_item():
    page = _page(GRID.replace("<li>", '<li class="omitted">', 1),
                 prefix="<style>.omitted{display:none}</style>")
    assert "대기실 3번" not in page["markdown"] and not page["quality"]["preserved_tables"]


@pytest.mark.parametrize("outside", [
    '<aside>{}</aside>', '<div role="navigation">{}</div>', '<div class="recommendations">{}</div>',
    '<header>{}</header>', '<form>{}</form>', '<div aria-hidden="true">{}</div>',
])
def test_original_lineage_is_checked_before_rejoining_a_detached_article(outside):
    assert not _page(GRID, tag="article", outside=outside)["quality"]["preserved_tables"]


@pytest.mark.parametrize("block", [
    ITEM.replace("<dd>", "<dd hidden>"),
    ITEM.replace("<dt>", '<dt data-private="true">'),
    ITEM.replace("<dt>", '<dt class="blind">'),
    ITEM.replace("<dl>", '<dl role="navigation">'),
    ITEM.replace("<dl>", '<dl onclick="submit()">'),
    ITEM.replace("<li>", '<li class="menu">'),
    ITEM.replace("</dl>", "</dl><p>별개의 표를 소개합니다.</p>"),
    ITEM.replace("</dl>", "</dl>다른 조건"),
    ITEM.replace("</dl>", "</dl></li><li>"),
    ITEM.replace("장비 목록", "장비 목록 [이동](https://example.test)"),
    ITEM.replace("장비 목록", "장비 목록 <sup>2</sup>"),
    ITEM.replace("장비 목록", "장비 목록 *조건*"),
    ITEM.replace("장비 목록", "장비 목록 이메일"),
    ITEM.replace("위치</th>", "위치|상태</th>"),
    ITEM.replace("기기</th>", r"기기\~</th>"),
    ITEM + ITEM,
])
def test_no_inferred_label_across_a_boundary_or_missing_controls(block):
    page = _page(block, tag="div")
    assert "- 측정 장비 목록\n  아래 기기는" not in page["markdown"]
    assert not any("목록 항목에 있는 원문 용어" in w for w in page["warnings"])


@pytest.mark.parametrize("block", [
    SECTION.replace("<h4>", '<h4 class="hidden">'),
    SECTION.replace("<h4>", '<h4 class="is-collapsed">'),
    SECTION.replace("<h4>", '<h4 data-paywall="true">'),
    SECTION.replace("<h4>", '<h4 aria-hidden="true">'),
    SECTION.replace("<h4>", '<h4 class="blind">'),
    SECTION.replace("<h4>", '<h4><span hidden>다른 제목</span>'),
    SECTION.replace("<h4>", '<h4 onclick="submit()">'),
    SECTION.replace("<h4>", '<hr><h4>'),
    SECTION.replace("<h4>", '구분선<h4>'),
    SECTION.replace("<h4>", '</div><div><h4>'),
    SECTION.replace(TITLE, f"{TITLE} [이동](https://example.test)"),
    SECTION.replace(TITLE, f"{TITLE} &lt;strong&gt;"),
    SECTION.replace("<div>", '<div role="navigation">'),
    SECTION.replace("<div>", '<div class="related-posts">'),
    SECTION.replace("<div>", '<div class="sidebar">'),
    SECTION + SECTION,
    f'<p>{INTRO}</p>{SECTION}',
    f'<p>{TITLE}</p>{SECTION}',
])
def test_no_new_heading_when_the_source_is_not_plain_unique_prose(block):
    assert f"#### {TITLE}" not in _page(block, tag="div")["markdown"]


def test_nonmatching_markdown_and_fenced_decoys_are_left_alone(monkeypatch):
    # The stand-in texts share nothing with the page, so the completeness check has to stay out of the way.
    monkeypatch.setattr(extraction, "_recover_dropped_prose", lambda content, markdown, *a: (markdown, False))
    after = AFTER.replace("<sup>3</sup>", "³")
    section = SECTION.replace(AFTER, after)
    for block, rendered in [
        (section, f"{after}\n\n{INTRO}"),
        (section, f"{INTRO}\n\n별도 문단\n\n{after}"),
        (section, f"```text\n\n{INTRO}\n\n{after}\n\n```"),
        (GRID, "| 다른 표 | 시간 | 준비 |\n|---|---|---|\n| 3월 | 13:34 |  |"),
    ]:
        monkeypatch.setattr(extraction.trafilatura, "extract", lambda *a, **kw: rendered)
        assert _page(block, tag="div")["markdown"] == rendered


def test_a_recovered_list_retains_inert_source_literals():
    md = _page(GRID.replace("대기실", "A &amp; B &lt;script&gt; 대기실"))["markdown"]
    table = html.fragment_fromstring(md[md.index("<table>"):md.index("</table>") + 8])
    assert not table.xpath(".//script|.//*[@onclick or @style or @class]")
    assert table.xpath("string(.//li[1])").startswith("A & B <script> 대기실")
