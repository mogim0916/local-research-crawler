"""Public HTML structure must not silently change the source's claims."""

import pytest
from lxml import html
from markdown_it import MarkdownIt

from local_crawler._table_source import source_tables
from local_crawler.extraction import extract_html_page
from local_crawler.query_intent import _PROTECTED_TEX, _literal_parser

TITLE = "생활관 환불 안내"
HEADING = f"<h1>{TITLE}</h1>"
WEAK = 'class="article-body"'
MARKED = 'itemprop="articleBody"'
LEAD = "생활관 퇴실 접수 전 기숙사 환불 신청 대상과 안내 사항을 확인해 주세요."
TAIL = "접수 기간이 지나면 신청할 수 없습니다."


def _extract(fragment, *, attrs=MARKED, heading=HEADING, style=""):
    content = f"<p>{LEAD}</p>{fragment}<p>{TAIL}</p>"
    if attrs:
        content = f"<div {attrs}>{content}</div>"
    raw = (f"<html><head><meta charset=utf-8><title>{TITLE}</title>{style}</head>"
           f"<body><main><article>{heading}{content}</article></main></body></html>").encode()
    page = extract_html_page(raw, "https://housing.example.test/notice")
    rendered = MarkdownIt("commonmark", {"html": True}).enable("table").render(page["markdown"])
    text = html.fragment_fromstring(rendered, create_parent="main")
    assert LEAD in text.text_content() and TAIL in text.text_content()
    assert "LOCALCRAWLERPROTECTED" not in page["markdown"]
    return page, text


@pytest.mark.parametrize("attrs", [MARKED, WEAK])
def test_public_header_keeps_whole_qualifications_and_quotes_in_order(attrs):
    heading = (f"<header><time>14시</time>{HEADING}<p>이 규정은 <time>9월</time>에는 적용하지 않는다.</p>"
               '<blockquote><p><q>“숙박비는 환불되지 않습니다.”</q></p></blockquote>'
               '<p class="subscribe">Subscribe here</p><p><a href="/share">Share</a></p>'
               '<p>기한 <time>10월</time> <span data-private>Secret</span></p></header>')
    page, tree = _extract("<ol><li>기한 안내</li></ol>", attrs=attrs, heading=heading)
    blocks = [node.text_content().strip() for node in tree]
    assert blocks[:5] == [
        "14시", TITLE, "이 규정은 9월에는 적용하지 않는다.", "“숙박비는 환불되지 않습니다.”", LEAD,
    ]
    assert tree.xpath("./blockquote//q/text()") == ["“숙박비는 환불되지 않습니다.”"]
    assert all(label not in page["markdown"] for label in ("Share", "Subscribe", "Secret", "10월"))
    assert page["published_at"] is None


@pytest.mark.parametrize("qualifier", [
    "<p><span>이 시각은 </span><time>7월</time><span>에는 적용되지 않습니다.</span></p>",
    "<div><p>이 시각은 <time>7월</time>에는 적용되지 않습니다.</p></div>",
    "이 시각은 <time>7월</time>에는 적용되지 않습니다.",
])
def test_nested_or_unwrapped_qualification_never_becomes_a_second_timestamp(qualifier):
    _, tree = _extract("", heading=f"<header>{HEADING}{qualifier}</header>")
    assert "이 시각은 7월에는 적용되지 않습니다." in tree.text_content()
    assert tree.text_content().count("7월") == 1


@pytest.mark.parametrize("attrs", [MARKED, WEAK, ""])
@pytest.mark.parametrize("detail", [
    "환불 <em><span data-private>불</span></em>가능합니다.",
    "납부 금액 3<b data-requires-auth>,5</b>00원",
    "인상률 <svg><text>−</text></svg>3.7%입니다.",
    '인상률 <svg aria-hidden="true"><path d="M0 1 H4"/></svg>3.7%입니다.',
])
def test_unverified_inline_gaps_never_make_a_new_claim(attrs, detail):
    page, tree = _extract(f'<ol start="6"><li>{detail}</li><li>나머지 안내는 공개합니다.</li></ol>', attrs=attrs)
    assert page["full_text"] is False and page["content_scope"] == "suspect_text_extraction"
    assert "나머지 안내는 공개합니다." in tree.text_content()
    assert not tree.xpath(".//ol")
    assert all(value not in page["markdown"] for value in ("가능합니다", "00원", "3.7%", "<svg"))
    if "svg" in detail:
        assert any("SVG" in warning for warning in page["warnings"])


@pytest.mark.parametrize("wrapper", ["p", "div", "blockquote", "figcaption"])
def test_restricted_inline_control_withholds_only_the_interrupted_block(wrapper):
    part = (f'<{wrapper}>추가 납부액 3<span class="paywall">,9</span>00원</{wrapper}>'
            '<p>별도 보증금은 300원입니다.</p>')
    page, _ = _extract(part)
    assert "추가 납부액" not in page["markdown"] and ",9" not in page["markdown"]
    assert "별도 보증금은 300원입니다." in page["markdown"]


def test_private_inline_gap_survives_the_earlier_stylesheet_pruning_pass():
    page, _ = _extract('<p>추가 납부액 1<span class="preview" data-private>,7</span>00원</p>',
                       style="<style>.preview {display:none}</style>")
    assert "추가 납부액" not in page["markdown"] and "00원" not in page["markdown"]
    assert page["full_text"] is False


def test_withheld_paragraph_inside_numbered_item_does_not_leave_an_empty_counter():
    page, tree = _extract('<ol start="2"><li><p>납부액 1<span data-private>,7</span>00원</p></li>'
                          '<li>신청 일정</li></ol>')
    assert "신청 일정" in tree.text_content() and "납부액" not in page["markdown"]
    assert not tree.xpath(".//ol")


def test_unresolved_svg_path_cannot_supply_a_sign_in_mixed_text():
    page, _ = _extract('<div>예상 변동률 <svg><path d="M0 1 H4"/></svg>4.1%입니다.</div>')
    assert page["full_text"] is False and "4.1%" not in page["markdown"]


@pytest.mark.parametrize("attr", ["hidden", 'class="advertisement"', 'class="d-none"', "data-auth-required",
                                  'class="offline-hide"'])
def test_omitted_list_items_never_renumber_the_survivors(attr):
    fragment = (f'<ol start="4" reversed><li {attr} value="20">Omitted</li>'
                '<li>공개된 <span class="advertisement">Ad copy</span>환불 기한</li></ol>')
    page, tree = _extract(fragment, style="<style>.offline-hide {display:none}</style>")
    assert "Omitted" not in page["markdown"] and "Ad copy" not in page["markdown"]
    assert "공개된 환불 기한" in tree.text_content()
    assert not tree.xpath(".//ol")
    assert any("번호" in warning for warning in page["warnings"])


@pytest.mark.parametrize("attrs", ["", WEAK])
def test_density_fallback_keeps_source_ordinals_and_qualification(attrs):
    fragment = ('<ol type="A" start="4" reversed><li>이용 대상</li>'
                '<li value="8">조기 퇴실은 제외합니다.</li></ol>')
    heading = f"{HEADING}<p>별도로 공지한 경우는 제외합니다.</p>"
    _, tree = _extract(fragment, attrs=attrs, heading=heading)
    assert "별도로 공지한 경우는 제외합니다." in tree.text_content()
    assert tree.xpath('.//ol[@start="4"][@type="A"][@reversed]/li[@value="8"]/text()') == [
        "조기 퇴실은 제외합니다.",
    ]


def test_fallback_list_with_inert_math_retains_original_numbers():
    fragment = '<ol start="4"><li>기호 <script type="math/tex">x-1</script></li><li>정산</li></ol>'
    page, tree = _extract(fragment, attrs="")
    assert tree.xpath('.//ol[@start="4"]/li[2]/text()') == ["정산"]
    assert "x-1" in page["markdown"] and "<script" not in page["markdown"]


@pytest.mark.parametrize("attrs", [MARKED, ""])
@pytest.mark.parametrize("restricted", [
    '<tr data-private><td>Private</td></tr>',
    '<tr hidden><td>Private</td></tr>',
    '<tr class="paywall"><td>Private</td></tr>',
    '<tr><td>보증금 1<span data-auth-required>Private</span>00원</td></tr>',
])
def test_omitted_table_row_preserves_the_end_of_a_rowspan(restricted, attrs):
    fragment = ('<table><caption>생활관 보증금 (원)</caption>'
                '<tr><th scope="col">대상</th><th scope="col">보증금</th></tr>'
                '<tr><th scope="row" rowspan="2">일반</th><td>2700</td></tr>'
                f'{restricted}<tr><th scope="row">단기</th><td>900</td></tr></table>')
    page, tree = _extract(fragment, attrs=attrs)
    assert "Private" not in page["markdown"] and "100원" not in page["markdown"]
    assert [cell.text_content() for cell in tree.xpath(".//td")] == ["2700", "", "900"]
    source, = source_tables(page["markdown"], _literal_parser(), _PROTECTED_TEX)
    layout = source.layout()
    slot, = [slot for _, slots, _ in layout.rows for slot in slots if slot.cell.text == "900"]
    assert [header.cell.text for header in layout.applicable(slot)] == ["보증금", "단기"]


@pytest.mark.parametrize("group", ["thead", "tbody", "tfoot"])
def test_restricted_row_group_retains_only_blank_span_geometry(group):
    fragment = (f'<table><caption>항목</caption><{group} data-auth-required id="Private">'
                '<tr><th rowspan="2" abbr="Private"><a href="/Private">Private</a></th><td>Private</td></tr>'
                f'<tr><td>Private</td></tr></{group}><tbody><tr><td colspan="2">공개</td></tr></tbody></table>')
    page, tree = _extract(fragment)
    assert "Private" not in page["markdown"]
    assert tree.xpath(f'.//{group}/tr/th[@rowspan="2"]')
    assert len(tree.xpath(".//table//tr")) == 3


def test_public_literal_sign_is_kept_even_if_accessibility_metadata_is_present():
    page, tree = _extract('<ol start="3"><li>변동률 <span aria-hidden="true">−</span>3.7%</li></ol>')
    assert "변동률 −3.7%" in tree.text_content()
    assert page.get("full_text") is not False
