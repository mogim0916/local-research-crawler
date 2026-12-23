"""A sharing toolbar must not obscure a separately titled public article."""

from hashlib import sha256

import pytest

from local_crawler.extraction import extract_html_page
from local_crawler.html_visibility import HTML_VISIBILITY_REVISION
from local_crawler.network import FetchResult
from test_research_intent import exact_sections, make as make


URL = "https://culture.example.test/exhibit/4"
TITLE = "햇살관 빛 체험"
TOOLS = (
    '<article><button type="button"><span>공유하기</span></button>'
    '<ul><li><button type="button" onclick="show()"><img alt="블로그 공유" src="share.png">'
    '</button></li></ul><button type="button" title="인쇄"><img alt="" src="print.png"></button>'
    '<button type="button">URL 복사</button></article>'
)
LEAD = (
    "햇살관 빛 체험에서는 16m 크기의 화면과 과학 해설을 함께 즐길 수 있습니다. "
    "상영 프로그램은 현장 사정에 따라 일부 변경될 수 있습니다."
)
RULE = "상영 5분 전까지 입장해야 하며 시작 후에는 환불되지 않습니다."
TABLE = (
    '<table><caption>회차별 시간</caption><tr><th>회차</th><th>시각</th></tr>'
    '<tr><th scope="row" rowspan="2">오후</th><td>13:30</td></tr><tr><td>15:45</td></tr></table>'
)
BODY = (
    f'<div><div><h5>{TITLE}</h5><p>{LEAD}</p><p><b>운영안내</b></p><ul><li>{RULE}</li></ul></div></div>'
    '<div><h3>상영 프로그램</h3><a href="/reserve">별도 신청</a></div>'
    '<ul><li><h5>물방울의 빛</h5><p>상영시간 <span>25분</span></p></li></ul>'
    f'{TABLE}<p>※ 당일 취소는 불가합니다.</p>'
)


def _document(body=BODY, *, controls=TOOLS, title="행사 | " + TITLE, attrs="", before="", after=""):
    return (
        f'<html><head><meta charset="utf-8"><title>{title}</title></head><body>'
        f'<main><div><div>{controls}<form method="post"><input type="hidden" value="TOKEN"></form></div>'
        f'<h2>{TITLE}</h2><nav><a href="/other">OTHER_MENU</a></nav>{before}'
        f'<article {attrs}>{body}</article>{after}</div></main>'
        '<article><a href="/unrelated">OTHER_ARTICLE</a></article></body></html>'
    ).encode()


@pytest.mark.parametrize("controls", [
    TOOLS,
    TOOLS.replace("<article>", '<article role="toolbar">'),
    '<article><button type="button" aria-label="Share"></button><button type="button">Print</button></article>',
], ids=["labelled", "toolbar", "english"])
def test_only_the_confirmed_article_is_transcribed(controls):
    page = extract_html_page(_document(controls=controls), URL)
    text = page["markdown"]
    assert page["title"] == "행사 | " + TITLE
    assert page["quality"]["html_visibility_revision"] == HTML_VISIBILITY_REVISION
    parts = [TITLE, LEAD, "운영안내", RULE, "### 상영 프로그램", "물방울의 빛", "25분", TABLE, "당일 취소는 불가합니다."]
    assert all(part in text for part in parts)
    assert [text.index(part) for part in parts] == sorted(text.index(part) for part in parts)
    assert not any(word in text for word in ("공유", "인쇄", "복사", "OTHER", "TOKEN", "별도 신청"))
    assert not page["images"]


@pytest.mark.parametrize("kwargs", [
    {"title": TITLE + "의 개관 소식"},
    {"before": "<article><h1>다른 기사</h1><p>다른 이야기</p></article>"},
    {"after": "<article><h3>또 다른 기사</h3></article>"},
    {"before": '<form action="/login">', "after": "</form>"},
    {"before": '<form id="login"><input type="password"></form>'},
    {"before": '<form action="/submit"><input type="hidden"></form>'},
    {"before": '<input name="account" type="email">'},
    {"before": '<textarea>이전 입력</textarea>'},
    {"before": '<section aria-hidden="true">', "after": "</section>"},
    {"before": '<div class="userComment">', "after": "</div>"},
    {"before": '<div class="account">', "after": "</div>"},
    {"before": '<div class="loginPanel">', "after": "</div>"},
    {"before": '<div class="customer-info">', "after": "</div>"},
    {"attrs": "data-private"},
    {"attrs": 'class="paywall"'},
    {"attrs": 'role="menu"'},
    {"attrs": 'aria-label="댓글"'},
    {"attrs": 'aria-label="회원 정보"'},
    {"attrs": 'id="memberInfo"'},
    {"attrs": 'style="opacity:0"'},
    {"controls": TOOLS.replace("<article>", "<article>짧은 안내")},
    {"controls": TOOLS.replace("<article>", "<article><p>기존 글</p>")},
    {"controls": TOOLS.replace("URL 복사", "로그인")},
    {"controls": TOOLS.replace('type="button"', 'type="submit"')},
    {"controls": TOOLS.replace("URL 복사", "고객정보 조회")},
    {"controls": TOOLS.replace("<article>", '<article><img src="/cover.png" alt="표지">')},
])
def test_an_uncertain_or_restricted_article_is_not_recovered(kwargs):
    page = extract_html_page(_document(**kwargs), URL)
    assert LEAD not in page["markdown"]


@pytest.mark.parametrize("addition", [
    '<form><input type="password"></form>',
    '<div class="comments"><p>댓글</p></div>',
    '<div class="userProfile"><p>고객 정보</p></div>',
    '<div class="customerInfo"><p>개별 내역</p></div>',
    '<p>고객번호 12345</p>',
    '<div><h3>댓글</h3><p>사용자 기록</p></div>',
    '<div role="switch">선택</div>',
    '<table><tr><th>성명</th><td>테스트</td></tr></table>',
    '<p>로그인 정보입니다.</p>',
    '<aside><p>다른 글</p></aside>',
    '<nav><a href="/next">메뉴</a></nav>',
    '<div><p><a href="/related">비슷한 소식</a></p></div>',
    '<a href="/other">다른 소식</a>',
    '<div><h4><a href="/other">다른 글</a></h4><p>또 다른 소식</p></div>',
    '<div><h3>다른 메뉴</h3><a href="/other">링크</a></div>',
    '<div><h3>관람료</h3><a href="/note">할인 대상이 아닙니다.</a></div>',
    '<button>신청</button>',
    '<p contenteditable>개인정보 편집</p>',
])
def test_an_embedded_panel_cannot_become_authored_text(addition):
    assert LEAD not in extract_html_page(_document(BODY + addition), URL)["markdown"]


@pytest.mark.parametrize("attrs", ["hidden", "data-private", 'class="d-none"', 'aria-hidden="true"'])
def test_a_hidden_fragment_cannot_reverse_the_meaning(attrs):
    raw = _document(BODY.replace("되지 않", f"<span {attrs}>되지 않</span>"))
    assert LEAD not in extract_html_page(raw, URL)["markdown"]


def test_an_independently_titled_simple_article_needs_no_site_specific_wrappers():
    raw = (f'<html><head><meta charset="utf-8"><title>{TITLE}</title></head><body>'
           f'<main>{TOOLS}<article><h1>{TITLE}</h1><p>{LEAD}</p><p>{RULE}</p></article></main>'
           '</body></html>').encode()
    page = extract_html_page(raw, URL)
    assert page["markdown"] == f"# {TITLE}\n\n{LEAD}\n\n{RULE}"


async def test_a_public_program_reaches_archive_with_original_offsets(make):
    service = make([])
    raw = _document()
    service.fetcher.routes[URL] = FetchResult(URL, raw, "text/html; charset=utf-8", 200, {}, len(raw), len(raw))
    result = await service.research_web("햇살관 빛 체험 상영 프로그램", urls=[URL])
    assert [url for url, _ in service.fetcher.calls] == [URL]
    assert any(LEAD in section["text"] for section in result["sections"])
    assert all(section["raw_sha256"] == sha256(raw).hexdigest() for section in result["sections"])
    exact_sections(result, service)
