"""Which part of an ordinary page is read when templates use <article> for other things too."""

import pytest

from local_crawler import extraction

from local_crawler.html_regions import _generic_region
from local_crawler.html_tree import parse_decoded_html
from local_crawler.service import _html_page

URL = "https://news.example/story/1"
SENTENCES = [f"{n}번째 문단은 도서관이 {n}월에 새로 들인 자료와 이용 시간을 자세히 설명합니다." for n in range(1, 40)]
STORY = "".join(f"<p>{line}</p>" for line in SENTENCES)


def _read(body):
    return _html_page(f"<!doctype html><html><head><meta charset=utf-8><title>소식</title></head><body>{body}</body></html>".encode(), URL)


@pytest.mark.parametrize("before", [
    '<article class="logo"></article>',
    '<article class="comment-body"><p>' + "댓글을 남긴 사람의 짧은 의견입니다. " * 14 + "</p></article>",
    '<article id="loginmodal" class="modal-wrap"><p>' + "로그인 안내 문구입니다. " * 30 + "</p></article>",
    '<noscript><article><p>' + "스크립트를 켜 주세요. " * 40 + "</p></article></noscript>",
])
@pytest.mark.parametrize("box", ["<article>{}</article>", "<main>{}</main>", "<div class=content>{}</div>"])
def test_a_small_first_article_does_not_hide_the_story(before, box):
    markdown = _read(before + box.format(STORY))["markdown"]
    assert all(line in markdown for line in SENTENCES)
    assert "스크립트를 켜" not in markdown
    if not box.startswith("<div"):  # Without a landmark the whole page is read, visible dialogs included.
        assert "로그인 안내" not in markdown


def test_a_story_nested_inside_its_body_box_is_kept():
    markdown = _read(f'<article><h1>제목</h1><div class="article-body"><article class="view">{STORY}</article></div></article>')["markdown"]
    assert SENTENCES[0] in markdown and SENTENCES[-1] in markdown


def test_a_related_card_inside_a_body_box_stays_out():
    markdown = _read(f'<article><div class="article-body">{STORY}<article><p>관련 기사 요약입니다.</p></article></div></article>')["markdown"]
    assert SENTENCES[-1] in markdown and "관련 기사 요약" not in markdown


def test_a_long_first_article_is_still_the_page():
    root = parse_decoded_html(f"<body><article id=a>{STORY}{STORY}</article><article id=b><h2>다른 소식</h2>{STORY * 9}</article></body>")
    assert _generic_region(root).get("id") == "a"


def test_a_list_of_similar_cards_is_read_as_a_whole():
    cards = "".join(f"<article><h2>소식 {n}</h2><p>{SENTENCES[n] * 6}</p></article>" for n in range(8))
    markdown = _read(f"<main>{cards}</main>")["markdown"]
    assert all(f"소식 {n}" in markdown for n in range(8))


def _posts(*headings, times=1):
    parts = [f"<article><h2>{heading}</h2>" + "".join(f"<p>{line * times}</p>" for line in SENTENCES[9 * n:9 * n + 9]) + "</article>"
             for n, heading in enumerate(headings)]
    return "<div class=wrap><div class=list>" + "".join(parts) + "</div></div>"


def test_articles_of_the_same_size_side_by_side_are_read_together():
    markdown = _read(_posts("여름 전시", "가을 강연", "겨울 휴관", "봄 행사"))["markdown"]
    assert all(line in markdown for line in SENTENCES[:36])


def test_stories_loaded_below_the_story_of_the_page_are_left_out():
    page = f"<html><head><title>여름 전시 안내 - 신문</title></head><body>{_posts('여름 전시 안내', '가을 강연', '겨울 휴관', '봄 행사', times=5)}"
    markdown = _html_page(page.replace("<head>", "<head><meta charset=utf-8>").encode(), URL)["markdown"]
    assert all(line in markdown for line in SENTENCES[:9]) and SENTENCES[10] not in markdown


def test_cards_on_a_wider_page_do_not_replace_the_page():
    cards = "<div class=cards>" + "".join(f"<article><h3>카드 {n}</h3><p>{SENTENCES[30 + n] * 3}</p></article>" for n in range(4)) + "</div>"
    markdown = _read(f"<main><div>{cards}</div><section><h2>본문</h2>{''.join(f'<p>{line}</p>' for line in SENTENCES[:30])}</section></main>")
    assert all(line in markdown["markdown"] for line in SENTENCES[:34])


def test_one_form_around_the_whole_page_is_not_a_control():
    markdown = _read(f'<form id="form1" method="post"><input type="text" name="search"><button>검색</button><div>{STORY}</div></form>')["markdown"]
    assert SENTENCES[0] in markdown and SENTENCES[-1] in markdown


def test_stray_nul_characters_do_not_reject_a_page_but_binary_does():
    assert SENTENCES[-1] in _read(f"<main>{STORY}\x00</main>")["markdown"]
    assert parse_decoded_html("<html>\x00</html>") is None
    assert parse_decoded_html("PK\x00\x01" + "a" * 5000) is None


def test_hidden_text_is_not_brought_back_by_the_wider_reading():
    secret = "숨겨 둔 문장입니다. " * 200
    markdown = _read(f"<main><p>{SENTENCES[0]}</p><div hidden>{secret}</div><div style='display:none'>{secret}</div></main>")["markdown"]
    assert "숨겨 둔" not in markdown


LINKS = "".join(f'<li><a href="/story/{n}">지역 소식 {n}번: 새 도서관이 다음 달에 문을 엽니다</a></li>' for n in range(40))


def test_front_page_keeps_headlines_that_live_inside_links():
    body = f'<article class="promo-box"></article><div class="list"><ul>{LINKS}</ul></div>'
    page = extraction.extract_html_page(
        f"<!doctype html><html><head><title>첫 화면</title></head><body>{body}</body></html>".encode(), "https://news.example.org/")
    assert "지역 소식 0번" in page["markdown"] and "지역 소식 39번" in page["markdown"]


def test_short_article_is_not_replaced_by_the_links_beside_it():
    story = "<p>" + "시는 오늘 새 도서관의 개관 날짜를 발표하고 이용 시간을 안내했다. " * 5 + "</p>"
    body = f"<article><h1>도서관 개관</h1>{story * 2}</article><div><ul>{LINKS}</ul></div>"
    page = extraction.extract_html_page(
        f"<!doctype html><html><head><title>도서관 개관</title></head><body>{body}</body></html>".encode(), "https://news.example.org/a")
    assert "이용 시간을 안내했다" in page["markdown"] and "지역 소식" not in page["markdown"]


def test_announcement_bar_is_not_the_article():
    text = "<p>" + "The agency announced a new action against the group on Tuesday. " * 6 + "</p>"
    body = f'<article class="announcement-bar">Try our new product today.</article><main><h1>News</h1>{text}</main>'
    page = extraction.extract_html_page(
        f"<!doctype html><html><head><title>News</title></head><body>{body}</body></html>".encode(), "https://news.example.org/b")
    assert "announced a new action" in page["markdown"]


def test_record_page_with_an_account_password_box_is_not_a_login_page():
    text = "<p>" + "우리 학회 회원의 새 책을 아래와 같이 소개하니 많은 관심을 부탁드립니다. " * 4 + "</p>"
    form = '<form action="/login"><input name="id"><input type="password" name="pw"></form>'
    source = "<!doctype html><html><head><title>회원 로그인 | 학회 소식</title></head><body>{}</body></html>"
    page = extraction.extract_html_page(source.format(form + text * 4).encode(), "https://society.example.org/view")
    assert "새 책을" in page["markdown"]
    with pytest.raises(extraction.ExtractionError):
        extraction.extract_html_page(source.format(form + "<p>로그인해 주세요.</p>").encode(), "https://society.example.org/login")


def test_an_impossible_date_in_the_metadata_does_not_lose_the_page(monkeypatch):
    def broken(*_args, **_options):
        raise ValueError("offset must be a timedelta strictly between -24 and 24 hours")

    monkeypatch.setattr(extraction.trafilatura, "extract_metadata", broken)
    assert "39번째 문단" in _read(f"<article><h1>도서관 소식</h1>{STORY}</article>")["markdown"]


def test_unclosed_style_comment_and_a_large_stylesheet_still_hide_only_what_they_name():
    rules = "".join(f".unused-{n}{{display:none}}" for n in range(3000))
    page = _read(f"<style>{rules}.gone{{display:none}}#off .x{{display:none}}/* never closed .story{{display:none}}</style>"
                 f'<article><h1>도서관 소식</h1><div class="story">{STORY}</div>'
                 '<div class="gone"><p>숨긴 문장은 읽지 않습니다.</p></div>'
                 '<div id="off"><p class="x">이 문장도 숨겨져 있습니다.</p></div></article>')
    assert "39번째 문단" in page["markdown"] and "숨" not in page["markdown"]


def test_deep_page_text_is_gathered_in_document_order_without_controls():
    node = extraction.lxml_html.fragment_fromstring(
        "<div>a<p>b<script>x</script>c<b>d</b>e</p><nav>menu</nav>f<!-- note -->g<select><option>o</option></select>h</div>")
    assert extraction._form_visible_text(node) == "a b c d e f g h"
    assert extraction._form_visible_text(node.find("nav")) == ""
