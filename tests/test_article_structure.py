"""Generic article structure must come from the visible article, in source order."""

from lxml import html
from markdown_it import MarkdownIt
import pytest

from local_crawler._table_source import source_tables
from local_crawler.extraction import extract_html_page
from local_crawler.query_intent import _PROTECTED_TEX, _literal_parser


URL = "https://museum.example.test/records/"
TITLE = "도예 전시 2028년 관람 안내"
H1 = f"<h1>{TITLE}</h1>"
DATE = '<time datetime="2027-01-18T17:15:00+09:00">1월 18일 오후 5시 15분</time>'
BY = '<a rel="author" href="/staff">지영 기자</a>'
LEAD = "개관 첫 주에는 본관과 별관에서 별도의 기획전을 선보입니다."
TAIL = "재방문 기준은 공지 원문에서 확인할 수 있습니다."
CLAUSE = "“학생은 증빙 서류를 다시 제출하지 않는다.”"
LIST = f'<ol><li><a href="/pass">입장</a> 12명까지 가능하다.</li><li><a href="/terms">조건</a> {CLAUSE}</li></ol>'
BODY = 'class="article-body"'
MARKED = 'itemprop="articleBody"'


def _page(body, title=TITLE):
    raw = ('<!doctype html><html><head><meta charset="utf-8">'
           f'<title>{title}</title></head><body><main>{body}</main></body></html>').encode()
    page = extract_html_page(raw, URL)
    rendered = MarkdownIt("commonmark", {"html": True}).enable("table").render(page["markdown"])
    return page, html.fragment_fromstring(rendered, create_parent="main")


def _body(fragment="", attributes=BODY):
    return f"<div {attributes}><p>{LEAD}</p>{fragment}<p>{TAIL}</p></div>"


@pytest.mark.parametrize("attrs", [BODY, MARKED, 'class="page bodycopy"'])
@pytest.mark.parametrize("credit, labels", [
    (DATE, ["1월 18일 오후 5시 15분"]),
    (BY, ["지영 기자"]),
    (BY + DATE, ["지영 기자", "1월 18일 오후 5시 15분"]),
    (DATE + '<span class="byline">해설 위원</span>', ["1월 18일 오후 5시 15분", "해설 위원"]),
    ('<span itemprop="author">수민 연구원</span>' + DATE, ["수민 연구원", "1월 18일 오후 5시 15분"]),
])
def test_visible_header_keeps_independent_credits_in_source_order(attrs, credit, labels):
    page, tree = _page(f'<article><header>{H1}{credit}<a href="/share">Share</a></header>'
                       f'{_body(attributes=attrs)}</article>')
    assert [node.text_content().strip() for node in tree] == [TITLE, *labels, LEAD, TAIL]
    assert tree.xpath("./h1/text()") == [TITLE]
    if BY in credit:
        assert tree.xpath(".//a/@href") == ["https://museum.example.test/staff"]
    assert page["published_at"] is None
    assert page["date_provenance"] is None


@pytest.mark.parametrize("attrs", [BODY, MARKED])
def test_separate_header_matches_one_article_without_intervening_chrome(attrs):
    page, tree = _page(f'<header>{H1}{DATE}<span itemprop="author">수민 연구원</span>'
                       '<a href="/buy">Buy now</a></header><nav>Other stories</nav>'
                       f'<article>{_body(attributes=attrs)}</article>', TITLE + " | 전시관")
    assert [node.text_content().strip() for node in tree] == [
        TITLE, "1월 18일 오후 5시 15분", "수민 연구원", LEAD, TAIL,
    ]
    assert page["published_at"] is None


@pytest.mark.parametrize("before, after, title", [
    (f"<header>{H1}{DATE}</header>", "<article>Another story</article>", TITLE),
    (f"<header>{H1}{DATE}</header>", "", "Museum news"),
    (f"<header>{H1}{DATE}</header><h2>Another article</h2>", "", TITLE),
    (f"<header>{H1}{DATE}</header><h1>Other heading</h1>", "", TITLE),
    (f'<header role="banner">{H1}{DATE}</header>', "", TITLE),
    (f'<header class="advertisement">{H1}{DATE}</header>', "", TITLE),
    (f'<header aria-hidden="true">{H1}{DATE}</header>', "", TITLE),
    (f'<header data-private="true">{H1}{DATE}</header>', "", TITLE),
    ("", f"<header>{H1}{DATE}</header>", TITLE),
])
def test_do_not_adopt_uncertain_sibling_headers(before, after, title):
    _, tree = _page(f"{before}<article>{_body(attributes=MARKED)}</article>{after}", title)
    assert [node.text_content().strip() for node in tree] == [LEAD, TAIL]


def test_header_rejects_ambiguous_and_unrelated_credits():
    _, tree = _page(f'<article><header>{H1}{DATE}<time>First preview</time>'
                    f'{BY}<a rel="author" href="/guest">Guest</a>'
                    f'</header>{_body(attributes=MARKED)}</article>')
    assert [node.text_content().strip() for node in tree] == [TITLE, LEAD, TAIL]
    _, tree = _page(f'<article><header>{H1}<div class="subscribe">{BY}</div>'
                    f'<div data-auth-required>{DATE}</div></header>{_body(attributes=MARKED)}</article>')
    assert [node.text_content().strip() for node in tree] == [TITLE, LEAD, TAIL]


@pytest.mark.parametrize("fragment, xpath, expected", [
    (f"<p>{LEAD}<br>입장료 1,500원<br>{CLAUSE}</p>", "./p/br", 2),
    (f"<p><em>관람 시간<br>5시 30분<br>{CLAUSE}</em></p>", "./p/br", 2),
    (f"<blockquote><p>{CLAUSE}</p></blockquote>", "./blockquote/p", 1),
    (LIST, "./ol/li/a", 2),
    (f'<figure><img alt="설명" src="/guide.jpg"><figcaption>{CLAUSE}</figcaption></figure>', ".//img", 1),
])
def test_structured_body_without_subheadings_retains_exact_quotes(fragment, xpath, expected):
    page, tree = _page(f"<article>{H1}{_body(fragment)}</article>")
    assert tree.xpath("./h1/text()") == [TITLE]
    assert len(tree.xpath(xpath)) == expected
    text = tree.text_content()
    assert text.index(LEAD) < text.index(CLAUSE) < text.index(TAIL)
    assert text.count(CLAUSE) == 1
    if "figure" in fragment:
        assert [image["caption"] for image in page["images"]] == [CLAUSE]
    if fragment == LIST:
        assert tree.xpath("./ol/li/a/@href") == [
            "https://museum.example.test/pass", "https://museum.example.test/terms",
        ]


def test_caption_and_scoped_headers_bind_exact_values_before_the_qualification():
    table = ('<table><caption>특별전 관람료 (단위 원)</caption><thead>'
             '<tr><th scope="col">대상</th><th scope="col">요금</th></tr></thead>'
             '<tbody><tr><th scope="row" rowspan="2">성인</th><td>2700</td></tr>'
             '<tr><td>3100</td></tr></tbody></table><p>※ 야간에는 적용하지 않는다.</p>')
    page, tree = _page(f"<article>{H1}{_body(table)}</article>")
    md = page["markdown"]
    assert tree.xpath("./table/caption/text()") == ["특별전 관람료 (단위 원)"]
    assert md.index(LEAD) < md.index("<table") < md.index("3100") < md.index("※ 야간") < md.index(TAIL)
    source, = source_tables(md, _literal_parser(), _PROTECTED_TEX)
    layout = source.layout()
    values = []
    for _, slots, _ in layout.rows:
        for slot in slots:
            if not slot.cell.header:
                values.append(md[slice(*slot.cell.plain_span)])
                assert [head.cell.text for head in layout.applicable(slot)] == ["요금", "성인"]
    assert values == ["2700", "3100"]


@pytest.mark.parametrize("attrs", [BODY, MARKED])
def test_explicit_list_numbering_is_preserved_without_recounting_or_active_markup(attrs):
    fragment = f"""<ol reversed start="7" type="A" onclick="ignored()">
    <li value="6">{CLAUSE}<ol start="-2"><li value="9">Known item</li></ol></li>
    <li value="3"><code>f(x)</code> H<sub>2</sub>O
    <a href="/notes">source</a><a href="javascript:ignored()">other</a></li></ol>"""
    page, tree = _page(f"<article>{H1}{_body(fragment, attrs)}</article>")
    assert tree.xpath("./ol[@reversed][@type='A'][@start='7']/li/@value") == ["6", "3"]
    assert tree.xpath("./ol/li/ol[@start='-2']/li[@value='9']/text()") == ["Known item"]
    assert tree.xpath(".//a/@href") == ["https://museum.example.test/notes"]
    assert tree.xpath(".//code/text()") == ["f(x)"]
    assert tree.xpath(".//sub/text()") == ["2"]
    assert tree.text_content().count(CLAUSE) == 1
    for invalid in ("ignored()", "javascript:", "onclick", "LOCALCRAWLERPROTECTED"):
        assert invalid not in page["markdown"]


@pytest.mark.parametrize("attrs", [BODY, MARKED])
def test_paid_blocks_promotions_and_unrelated_articles_never_enter_the_new_scope(attrs):
    fragments = (
        '<div class="newsletter subscribe"><p>Subscription prompt</p></div>'
        '<div class="related"><p>Related story</p></div>'
        '<div class="advertisement"><p>Ad panel</p></div>'
        '<div class="subscription-only"><p>Members clause</p></div>'
        '<div hidden><pre>Hidden code</pre></div>'
        '<nav><ol><li>Navigation</li></ol></nav>'
        '<div class="related-work"><p>Public related-work discussion.</p></div>'
    )
    other = '<article><h1>Secondary title</h1><p>Next story</p></article>'
    page, tree = _page(f"<article>{H1}{_body(fragments + LIST, attrs)}{other}</article>")
    assert tree.xpath("./h1/text()") == [TITLE]
    assert page["full_text"] is False
    assert page["content_scope"] == "suspect_text_extraction"
    text = tree.text_content()
    assert CLAUSE in text and "Public related-work discussion." in text
    assert all(part not in text for part in (
        "Subscription prompt", "Related story", "Ad panel", "Members clause",
        "Hidden code", "Navigation", "Secondary title", "Next story",
    ))


def test_generic_density_fallback_does_not_retain_promotional_or_subscription_text():
    page, _ = _page(f'<article><p>{LEAD}</p><div class="subscribe"><p>Purchase prompt</p></div>'
                    f'<div class="subscription-only"><p>Members schedule</p></div><p>{TAIL}</p></article>')
    assert page["engine"] == "markdownify:generic"
    assert "Purchase prompt" not in page["markdown"] and "Members schedule" not in page["markdown"]
    assert page["full_text"] is False


@pytest.mark.parametrize("article", [
    f'<article>{H1}<div class="article-body"><p><a href="/go">Index</a></p>{LIST}</div></article>',
    f"<article>{H1}" + _body('<ol><li><a href="/index">Contents</a></li></ol>') + "</article>",
    f"<article>{H1}{_body(LIST)}{_body(LIST)}</article>",
    f"<article><h1>No match</h1>{_body(LIST)}</article>",
])
def test_new_scope_requires_unambiguous_identity_and_actual_prose(article):
    page, _ = _page(article)
    assert page["engine"] == "markdownify:generic"


@pytest.mark.parametrize("attrs", [BODY, MARKED])
def test_recovery_excludes_nested_article_and_inactive_controls_but_keeps_source_literals(attrs):
    fragment = (LIST + '<div class="d-none">Hidden draft</div><div class="private">Paid entry</div>'
                '<div data-state="closed">Closed panel</div><article><p>Another story</p></article>'
                '<p class="advertisement">Paid promotion</p><p>원문 표기 <q>“무료가 아니다.”</q></p>'
                '<p>조건 <script type="math/tex">x^2</script> 확인</p>')
    page, tree = _page(f"<article>{H1}{_body(fragment, attrs)}</article>")
    assert tree.xpath("./ol/li/a/text()") == ["입장", "조건"]
    assert tree.xpath(".//q/text()") == ["“무료가 아니다.”"]
    assert r"\(x^2\)" in page["markdown"]
    assert all(part not in tree.text_content() for part in (
        "Hidden draft", "Paid entry", "Closed panel", "Another story", "Paid promotion",
    ))


def test_weak_article_scope_does_not_discard_sibling_prose():
    page, _ = _page(f"<article>{H1}<p>Separate visible qualification</p>{_body(LIST)}</article>")
    assert page["engine"] == "markdownify:generic"
    assert "Separate visible qualification" in page["markdown"]


def test_restricted_cell_cannot_shift_next_value_under_the_wrong_header():
    table = ('<table><caption>입장료</caption><tr><th>정가</th><th>감면</th><th>특별</th></tr>'
             '<tr><td>3200</td><td data-private>Unknown fee</td><td>700</td></tr></table>')
    page, tree = _page(f"<article>{H1}{_body(table)}</article>")
    assert page["full_text"] is False and "Unknown fee" not in page["markdown"]
    assert [cell.text_content() for cell in tree.xpath(".//table//td")] == ["3200", "", "700"]
    source, = source_tables(page["markdown"], _literal_parser(), _PROTECTED_TEX)
    layout = source.layout()
    slot = layout.rows[1][1][2]
    assert slot.cell.text == "700"
    assert [header.cell.text for header in layout.applicable(slot)] == ["특별"]


def test_numbered_public_disclosures_keep_summary_and_public_content_distinct():
    listing = ('<ol start="3"><li><details><summary>단체 안내</summary><p>신분증은 필요하지 않다.</p>'
               '<p hidden>Draft qualification</p></details></li></ol>')
    page, tree = _page(f"<article>{H1}{_body(listing)}</article>")
    assert tree.xpath("./ol[@start='3']/li/details[not(@open)]/summary/text()") == ["단체 안내"]
    assert tree.xpath("./ol/li/details/p/text()") == ["신분증은 필요하지 않다."]
    assert "Draft qualification" not in page["markdown"]


@pytest.mark.parametrize("tag, cls", [("section", "article-body"), ("div", "entry-content")])
def test_generic_article_wrapper_retains_credits_before_title_and_linked_clauses(tag, cls):
    body = f'<{tag} class="{cls}"><p>{LEAD}</p>{LIST}<p>{TAIL}</p></{tag}>'
    _, tree = _page(f"<article><header>{DATE}{H1}{BY}</header>{body}</article>")
    assert [node.text_content().strip() for node in tree[:3]] == [
        "1월 18일 오후 5시 15분", TITLE, "지영 기자",
    ]
    assert tree.xpath("./ol/li/a/text()") == ["입장", "조건"]


def test_nested_story_declaring_its_own_body_does_not_borrow_the_outer_title():
    story = f'<article><h1>Other record</h1>{_body("<p>Unrelated text</p>", MARKED)}</article>'
    _, tree = _page(f"<article>{H1}{_body(LIST)}{story}</article>")
    assert tree.xpath("./h1/text()") == [TITLE]
    assert tree.xpath("./ol/li/a/text()") == ["입장", "조건"]
    assert "Unrelated text" not in tree.text_content()
