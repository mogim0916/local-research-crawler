"""Public reading must follow visible document structure, not the first article or a form name."""

from hashlib import sha256

import pytest

from local_crawler.extraction import extract_html_page
from local_crawler.network import FetchResult
from test_research_intent import exact_sections, make as make


URL = "https://campus.example.test/notice/7"
TITLE = "솔빛대 생활관 입주 안내"
HEADING = f"<h1>{TITLE}</h1>"
LEAD = (
    "솔빛대 생활관 입주 신청은 1월 2일 9시부터 받습니다. "
    "모든 지원자는 본인이 직접 작성한 신청서를 접수 기간 안에 제출해야 합니다. "
    "신청서에 “특별”로 표기한 항목은 아래의 접수비에 포함하지 않습니다."
)
NOTE = "※ 다만, 단기 입주자는 접수비가 면제되지 않습니다."
TABLE = (
    '<table><caption>기본 접수비 (원)</caption><tr><th>분류</th><th>접수비</th></tr>'
    '<tr><th scope="row" rowspan="2">일반</th><td>1,500</td></tr><tr><td>−150</td></tr></table>'
)
BULLETIN = f"{HEADING}<p>{LEAD}</p>{TABLE}<p>{NOTE}</p>"
FIRST = f"<article><h2>일반 신청</h2><p>{LEAD}</p></article>"
SECOND = (
    '<article><h2>특별 신청</h2><p>장학생은 “수수료”와 접수비를 구분해야 합니다.</p>'
    r'<p>차액은 \(x_2 - 1.25\)로 표시합니다.</p>'
    f'<blockquote><p>“감면하지 않는다.”</p></blockquote>{TABLE}<p>{NOTE}</p></article>'
)
EXTRAS = (
    '<nav><p>NOISE_MENU</p></nav><aside><p>NOISE_OTHER</p></aside>'
    '<article class="related-articles"><h2>보기</h2><p>NOISE_RELATED</p></article>'
    '<article class="user-comment"><h2>답글</h2><p>NOISE_USER</p></article>'
    '<article class="userComment"><h2>따로 보기</h2><p>NOISE_REPLY</p></article>'
    '<article hidden><h2>제목</h2><p>NOISE_HIDDEN</p></article>'
)
CONTROLS = (
    '<input type="hidden" value="NOISE_TOKEN"><label for="q">NOISE_LABEL</label>'
    '<input id="q" type="search" value="NOISE_QUERY"><button>NOISE_SUBMIT</button>'
)


def _document(body, title=TITLE):
    return (f'<html><head><meta charset="utf-8"><title>{title}</title></head>'
            f'<body>{body}</body></html>').encode()


def _extract(body, title=TITLE):
    return extract_html_page(_document(body, title), URL)


@pytest.mark.parametrize("before", [
    "<article>   </article>", '<article hidden><p>NOISE</p></article>',
    '<article aria-hidden="true"><p>NOISE</p></article>',
    '<aside style="display:none"><article><p>NOISE</p></article></aside>',
    '<article class="d-none"><p>NOISE</p></article>',
    '<article><p hidden>NOISE</p></article>',
    '<nav><article><p>NOISE</p></article></nav>',
    '<article itemprop="comment"><h2>답글</h2><p>NOISE</p></article>',
    '<section class="comments"><article><p>NOISE</p></article></section>',
])
def test_an_unavailable_article_cannot_mask_the_public_main(before):
    expected = _extract(f"<main>{BULLETIN}</main>")
    page = _extract(f"{before}<main>{BULLETIN}</main>")
    assert page["markdown"] == expected["markdown"]
    assert LEAD in page["markdown"] and TABLE in page["markdown"] and NOTE in page["markdown"]


@pytest.mark.parametrize("before", [
    '<article data-private><p class="author">Hidden Name</p></article>',
    '<div class="paywall"><article><p class="author">Hidden Name</p></article></div>',
])
def test_switching_to_main_never_borrows_a_private_byline_or_clears_access_warnings(before):
    page = _extract(f"{before}<main>{BULLETIN}</main>")
    assert LEAD in page["markdown"] and "Hidden Name" not in str(page)
    assert page["full_text"] is False and page["content_scope"] == "suspect_text_extraction"
    assert any("접근 제한" in message for message in page["warnings"])


@pytest.mark.parametrize("body", [
    f'<div itemprop="articleBody"><p>{LEAD}</p>{TABLE}<p>{NOTE}</p></div>',
    f'<section><h2>입주 안내</h2><p>{LEAD}</p>{TABLE}<p>{NOTE}</p></section>',
])
def test_heading_and_bounded_main_prose_after_an_empty_placeholder(body):
    page = _extract(f"<article></article><main>{HEADING}{body}</main>")
    assert LEAD in page["markdown"] and TABLE in page["markdown"] and NOTE in page["markdown"]


@pytest.mark.parametrize("attrs", ['class="d-none"', 'aria-hidden="true"', 'class="sr-only"'])
def test_an_invalid_alternative_cannot_turn_the_hidden_first_article_into_a_fallback(attrs):
    page = _extract(f'<article {attrs}>NOISE</article><main><nav>메뉴</nav></main>')
    assert "NOISE" not in page["markdown"]


def test_an_invisible_heading_does_not_become_the_title_of_the_visible_body():
    page = _extract(f"<article hidden><h1>NOISE</h1></article><main><p>{LEAD}</p></main>", "")
    assert LEAD in page["markdown"] and page["title"] == URL


def test_a_visible_summary_does_not_authorize_a_switch_to_unrelated_main_prose():
    page = _extract(f'<article class="summary"><p>보이는 요약</p></article><main>{BULLETIN}</main>')
    assert "보이는 요약" in page["markdown"] and LEAD not in page["markdown"]


@pytest.mark.parametrize("source", [
    f'<article hidden>NOISE</article><main><form name="searchForm">{BULLETIN}</form></main>',
    f'<main><article><p hidden>NOISE</p></article>{FIRST}</main>',
])
def test_an_empty_placeholder_does_not_disqualify_an_independently_bounded_body(source):
    text = _extract(source)["markdown"]
    assert LEAD in text and "NOISE" not in text


@pytest.mark.parametrize("main", ["main", 'div role="main"'])
@pytest.mark.parametrize("heading", ["", HEADING])
def test_only_parallel_authored_articles_survive_in_source_order(main, heading):
    body = f"<{main}>{heading}{FIRST}{EXTRAS}{SECOND}</{main.split()[0]}>"
    page = _extract(body)
    text = page["markdown"]
    assert "NOISE" not in text and "LOCALCRAWLERPROTECTED" not in text
    parts = ["## 일반 신청", LEAD, "## 특별 신청", r"\(x_2 - 1.25\)", "> “감면하지 않는다.”", TABLE, NOTE]
    assert all(text.count(part) == 1 for part in parts)
    assert [text.index(part) for part in parts] == sorted(text.index(part) for part in parts)
    assert text.startswith(f"# {TITLE}\n\n" if heading else "## 일반 신청")
    assert page["quality"]["math_count"] == 1


def test_parallel_marked_bodies_keep_inline_tex_from_the_second_article():
    second = f'<p><script type="math/tex">a_1 - 3</script>{NOTE}</p>'
    series = "".join(f'<article><h2>{heading}</h2><div itemprop="articleBody">{body}</div></article>'
                     for heading, body in [("일반 신청", f"<p>{LEAD}</p>"), ("특별 신청", second)])
    text = _extract(f"<main>{series}</main>")["markdown"]
    assert text.index(LEAD) < text.index("## 특별 신청") < text.index("a_1 - 3") < text.index(NOTE)
    assert "<script" not in text


@pytest.mark.parametrize("other", [
    '<article><h2><a href="/news">다른 기사</a></h2><p>NOISE</p></article>',
    '<article><h2>메뉴</h2><p><a href="/other">NOISE</a></p></article>',
    '<article><h2>메뉴</h2><p><a href="/other">NOISE</a>...</p></article>',
    '<article itemprop="comment"><h2>후기</h2><p>NOISE</p></article>',
    '<article class="reply"><h2>답글</h2><p>NOISE</p></article>',
    '<article><h2>다른 내용</h2><p contenteditable>NOISE</p></article>',
    '<article><h2>다른 내용</h2><form><p>NOISE</p><input type="password"></form></article>',
    '<section><article><h2>같이 보기</h2><p>NOISE</p></article></section>',
    '<article><h1>개별 기사</h1><p>NOISE</p></article>',
    EXTRAS,
])
def test_cards_controls_or_unrelated_stories_do_not_expand_the_original_scope(other):
    page = _extract(f"<main>{HEADING}{FIRST}{other}</main>")
    assert LEAD in page["markdown"] and "NOISE" not in page["markdown"]
    assert page["engine"] == "markdownify:generic"


@pytest.mark.parametrize("main", [
    f"<main hidden>{BULLETIN}</main>",
    f'<main class="paywall">{BULLETIN}</main>',
    f"<main>{BULLETIN}</main><main>{BULLETIN}</main>",
    f'<form id="loginForm"><main>{BULLETIN}</main></form>',
    f'<main class="comments">{BULLETIN}</main>',
])
def test_no_replacement_without_an_unambiguous_public_main(main):
    assert LEAD not in _extract(f"<article hidden>NOISE</article>{main}")["markdown"]


@pytest.mark.parametrize("attrs,control", [
    ('name="searchForm"', ""), ('id="searchForm" method="post"', CONTROLS), ("", CONTROLS),
])
@pytest.mark.parametrize("caption", [True, False])
def test_read_only_bulletin_keeps_the_grid_and_note_but_not_search_controls(attrs, control, caption):
    body = BULLETIN if caption else BULLETIN.replace("<caption>기본 접수비 (원)</caption>", "")
    page = _extract(f"<main><form {attrs}>{control}{body}</form></main>")
    text = page["markdown"]
    assert "NOISE" not in str(page)
    assert text.startswith(f"# {TITLE}\n\n{LEAD}")
    assert '<th scope="row" rowspan="2">일반</th><td>1,500</td></tr><tr><td>−150</td>' in text
    assert text.index(LEAD) < text.index("<table>") < text.index("</table>") < text.index(NOTE)
    assert page["quality"]["content_forms_unwrapped"] == 1
    assert page["quality"]["noncontent_forms_removed"] == 0


def test_direct_search_controls_do_not_replace_a_row_labelled_public_bulletin():
    table = "<table><tr><th>기본 접수비</th><td>−1,500원</td></tr></table>"
    controls = '<div><label>검색<input name="q" value="NOISE"></label><button>조회</button></div>'
    page = _extract(f'<form name="searchForm">{controls}{BULLETIN.replace(TABLE, table)}</form>')
    assert LEAD in page["markdown"] and table in page["markdown"] and NOTE in page["markdown"]
    assert "NOISE" not in str(page) and "조회" not in page["markdown"]


@pytest.mark.parametrize("attrs,addition", [
    ('role="search"', ""), ('action="/login"', ""), ('id="sign-in"', ""),
    ('class="comment-form"', ""), ("hidden", ""), ('aria-hidden="true"', ""),
    ('class="search-results"', ""), ('data-private', ""), ("", '<input type="password">'),
    ("", '<input type="email" value="NOISE">'), ("", '<input name="username" value="NOISE">'),
    ("", '<textarea>NOISE</textarea>'), ("", '<div role="textbox">NOISE</div>'),
    ("", '<p contenteditable="true">NOISE</p>'), ("", '<input type="file">'),
    ("", '<p class="profile">NOISE</p>'), ("", '<h1>NOISE</h1>'),
    ("", '<p>NOISE 로그인 기록</p>'), ('class="commentForm"', ""),
    ('aria-label="login"', ""), ('action="/search"', ""),
])
def test_an_active_or_uncertain_search_form_is_not_a_bulletin(attrs, addition):
    source = f'<main><form name="searchForm" {attrs}>{BULLETIN}{addition}</form></main>'
    page = _extract(source)
    assert LEAD not in page["markdown"] and "NOISE" not in str(page)
    assert page["quality"]["content_forms_unwrapped"] == 0


@pytest.mark.parametrize("container", ["main", "article"])
@pytest.mark.parametrize("attrs", ['id="loginForm"', 'role="search"'])
def test_selecting_a_landmark_cannot_bypass_its_surrounding_controls(container, attrs):
    page = _extract(f'<form {attrs}><{container}>{BULLETIN}</{container}></form>')
    assert not page["markdown"]


def test_a_search_heading_is_not_independent_evidence_for_a_bulletin():
    body = BULLETIN.replace(TITLE, "검색 결과")
    assert not _extract(f'<main><form name="searchForm">{body}</form></main>', "검색 결과")["markdown"]


@pytest.mark.parametrize("body", [
    BULLETIN.replace(HEADING, ""), BULLETIN.replace(LEAD, "검색 도움말"), BULLETIN.replace(TABLE, ""),
    BULLETIN.replace("1,500", '<input type="search">1,500'),
    BULLETIN.replace("1,500", '<a href="/item">1,500</a>'),
    BULLETIN.replace("1,500", "<button>조회</button>1,500"),
    BULLETIN.replace("포함하지", '<span hidden>포함하지</span>'), BULLETIN + TABLE,
    BULLETIN.replace("<table>", '<table role="presentation">'),
    BULLETIN.replace(HEADING, HEADING + "<p>사용자 이름</p>"),
    BULLETIN.replace("분류", "이름").replace("<th>접수비", "<th>전화번호"),
    BULLETIN.replace("분류", "Account number"),
    BULLETIN.replace(TABLE, "<table><tr><th>학번</th><td>12345</td></tr></table>"),
])
def test_a_search_widget_cannot_qualify_itself_from_weak_or_interrupted_text(body):
    page = _extract(f'<main><form name="searchForm">{body}</form></main>')
    assert not page["markdown"]


@pytest.mark.parametrize("source,query,answer", [
    (f"<article hidden>NOISE</article><main>{BULLETIN}</main>", "솔빛대 생활관 입주 신청", LEAD),
    (f"<main>{HEADING}{FIRST}{EXTRAS}{SECOND}</main>", "특별 신청 장학생 수수료", "“수수료”"),
    (f'<main><form name="searchForm">{CONTROLS}{BULLETIN}</form></main>',
     "솔빛대 생활관 입주 신청", LEAD),
])
async def test_source_passages_reach_the_service_without_control_submission(make, source, query, answer):
    service = make([])
    raw = _document(source)
    service.fetcher.routes[URL] = FetchResult(URL, raw, "text/html; charset=utf-8", 200, {}, len(raw), len(raw))
    result = await service.research_web(query, urls=[URL])
    assert [url for url, _ in service.fetcher.calls] == [URL]
    assert any(answer in section["text"] for section in result["sections"])
    assert "NOISE" not in str(result)
    assert all(section["raw_sha256"] == sha256(raw).hexdigest() for section in result["sections"])
    exact_sections(result, service)


async def test_a_login_panel_cannot_supply_a_service_passage_or_archive_record(make):
    service = make([])
    raw = _document(f'<main><form name="searchForm">{BULLETIN}<input type="password"></form></main>')
    service.fetcher.routes[URL] = FetchResult(URL, raw, "text/html; charset=utf-8", 200, {}, len(raw), len(raw))
    result = await service.research_web("솔빛대 생활관 입주 신청", urls=[URL])
    assert [url for url, _ in service.fetcher.calls] == [URL]
    assert not result["sections"] and not result.get("unverified_excerpts")
    assert service.archive.get_stored(URL, 10**12) is None
