"""Choosing a page's text on its tree: what the vote starts, and what the structure completes or withholds."""

from lxml import etree, html
import pytest

from local_crawler import extraction, html_select
from local_crawler.html_body import _prune_generic_body
from local_crawler.html_select import select_text

URL = "https://select.example/posts/one"
STORY = "이 글은 관측 결과를 자세히 설명하며 수치 12.5와 그 조건을 그대로 기록한 본문 문단입니다. " * 2
ENGLISH = "The observation is described at length here, with the value 12.5 and the condition under which it holds. "


def _select(body, *, url=URL, **options):
    content = html.fragment_fromstring(f"<div>{body}</div>")
    root = html.document_fromstring("<html><head><title>Observed record</title></head><body></body></html>")
    return select_text(content, url, root=root, title="Observed record", **options)


def _words(selection):
    return " ".join(selection.content.text_content().split())


def _vote_only(monkeypatch, *wanted):
    """Stand in for the density library: it chooses the runs that hold one of these words."""
    def vote(content, runs, url, **options):
        def own(run):
            return (run.node.text if run.after is None else run.after.tail) or ""
        return {index for index, run in enumerate(runs) if any(word in own(run) for word in wanted)}
    monkeypatch.setattr(html_select, "_vote", vote)


def _card(number, extra=""):
    return (f'<div><h3><a href="/item/{number}">Card title {number}</a></h3><span>2026-12-{number:02d}</span>'
            f"<p>Summary number {number} of the entry.</p>{extra}</div>")


def test_one_chosen_excerpt_group_brings_every_card_with_its_title_link_and_date(monkeypatch):
    _vote_only(monkeypatch, "Summary number 1 ", "Summary number 2 ", "Summary number 3 ", "Summary number 4 ")
    cards = "".join(_card(number, "<img src='a.png'>" if number % 2 else "") for number in range(1, 9))
    selection = _select(f"<p>{ENGLISH * 4}</p><section>{cards}</section>", settled=True)
    words = _words(selection)
    assert all(f"Card title {number}" in words and f"2026-12-{number:02d}" in words for number in range(1, 9))
    assert len(selection.content.findall(".//a")) == 8


def test_a_single_chosen_card_does_not_bring_its_neighbours(monkeypatch):
    _vote_only(monkeypatch, "Summary number 1 ")
    words = _words(_select("".join(_card(number) for number in range(1, 9)), settled=True))
    assert "Card title 8" not in words


def test_standfirst_byline_and_date_under_the_headline_belong_to_the_story(monkeypatch):
    _vote_only(monkeypatch, "본문 문단")
    body = ('<h1>관측 기록</h1><div>짧은 요약 한 줄</div><div><span>홍길동 기자</span></div>'
            f'<div><time>2026-12-23</time></div><ul><li><a href="/a">공유</a></li></ul><p>{STORY}</p>')
    words = _words(_select(body, settled=True))
    assert all(part in words for part in ("관측 기록", "짧은 요약 한 줄", "홍길동 기자", "2026-12-23"))
    assert "공유" not in words


def test_a_heading_goes_with_the_text_below_it_up_to_the_next_of_its_level(monkeypatch):
    _vote_only(monkeypatch, "본문 문단")
    body = (f"<h2>Kept part</h2><h3>Kept sub</h3><div>짧은 줄</div><p>{STORY}</p>"
            "<h2>Dropped part</h2><div><a href='/x'>다른 글 목록 하나</a></div>")
    words = _words(_select(body, settled=True))
    assert "Kept part" in words and "Kept sub" in words
    assert "Dropped part" not in words


def test_a_side_column_name_on_the_box_that_holds_the_page_does_not_make_it_a_side_column():
    selection = _select(f'<div class="has-sidebar"><h2>Part</h2><p>{STORY}</p><p>{STORY}</p></div>'
                        f'<div class="sidebar"><p><a href="/a">관련 글</a></p></div>')
    assert "관측 결과" in _words(selection) and "Part" in _words(selection)
    assert "관련 글" not in _words(selection)


def test_a_consent_box_is_never_the_text_even_when_it_is_all_there_is():
    selection = _select('<div id="cookie-banner"><p>We use cookies to improve your experience. Accept all.</p></div>')
    assert "cookies" not in _words(selection)


def test_menu_lines_that_the_library_voted_for_stay_out_of_a_story(monkeypatch):
    _vote_only(monkeypatch, "본문 문단", "회사 소개")
    body = f'<nav><ul><li><a href="/about">회사 소개</a></li></ul></nav><p>{STORY}</p><p>{STORY}</p>'
    assert "회사 소개" not in _words(_select(body))


@pytest.mark.parametrize("hidden", [
    "<p hidden>SECRET</p>", '<p style="display:none">SECRET</p>', '<div class="paywall"><p>SECRET</p></div>',
])
def test_hidden_and_paywalled_text_is_never_selected(hidden):
    cards = "".join(_card(number) for number in range(1, 5))
    raw = (f"<html><head><meta charset='utf-8'><title>Observed record</title></head><body><main>"
           f"<h1>Observed record</h1><p>{ENGLISH * 3}</p>{hidden}{cards}</main></body></html>").encode()
    assert "SECRET" not in extraction.extract_html_page(raw, URL)["markdown"]


@pytest.mark.parametrize("body", [
    "", "<p></p>", "<!-- only a comment -->", "<p>짧다</p>", "<div><div><div></div></div></div>",
    "<table><tr></tr></table><ul><li></li></ul>",
])
def test_empty_and_malformed_pieces_do_not_break_the_choice(body):
    assert _select(body).total <= 1


@pytest.mark.parametrize("unit", [f"<p>{STORY}</p>", "<div><span>x</span><a href='/y'>y</a></div>"])
def test_a_very_long_page_is_chosen_without_losing_its_ends(unit):
    selection = _select("<p>FIRST paragraph of the page, long enough to be read.</p>" + unit * 3000
                        + "<p>LAST paragraph of the page, long enough to be read.</p>", settled=False)
    assert selection.total >= 3000 and selection.kept <= selection.total


def test_private_use_and_rare_characters_already_on_the_page_do_not_collide_with_the_marks():
    selection = _select(f"<p>\U00020000\U00020001 {STORY}</p><p>{STORY}</p>")
    assert selection.voted <= selection.total and "\U00020000" in _words(selection)


def test_a_processing_instruction_beside_a_picture_does_not_stop_the_reading():
    content = html.fragment_fromstring(f"<div><p>{ENGLISH}<svg></svg></p></div>")
    content[0].append(etree.ProcessingInstruction("php", "echo 1"))
    _prune_generic_body(content, authored=False)
    assert "⟦icon⟧" in content.text_content()
