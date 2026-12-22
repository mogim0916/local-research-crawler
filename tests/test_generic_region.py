"""Which part of an ordinary page is read when templates use <article> for other things too."""

import pytest

from local_crawler.extraction import _generic_region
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
    root = parse_decoded_html(f"<body><article id=a>{STORY}{STORY}</article><article id=b>{STORY * 9}</article></body>")
    assert _generic_region(root).get("id") == "a"


def test_a_list_of_similar_cards_is_read_as_a_whole():
    cards = "".join(f"<article><h2>소식 {n}</h2><p>{SENTENCES[n] * 6}</p></article>" for n in range(8))
    markdown = _read(f"<main>{cards}</main>")["markdown"]
    assert all(f"소식 {n}" in markdown for n in range(8))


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
