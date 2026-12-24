"""Pictures inside sentences, and front pages whose chosen region said nothing."""

import pytest

from local_crawler.extraction import extract_html_page

PROSE = "<p>" + "공개 안내문의 충분히 긴 본문입니다. " * 12 + "</p>"
ICON = '<svg viewBox="0 0 1 1"><title>private</title><path d="M0 0"/></svg>'


def _page(body, url="https://site.example/guide/one"):
    return extract_html_page(f"<html><head><title>안내</title></head><body>{body}</body></html>".encode(), url)


def test_menu_and_heading_icons_do_not_remove_their_text():
    page = _page(f"<main><h2>{ICON} 이용 방법</h2>{PROSE}<p>자세한 내용은 <a href='/a'>{ICON} 신청 안내 자세히 보기</a> 문서를 읽으세요.</p></main>")
    assert "이용 방법" in page["markdown"] and "신청 안내 자세히 보기" in page["markdown"]
    assert "⟦icon⟧" not in page["markdown"] and "private" not in page["markdown"]
    assert page.get("full_text") is not False


def test_an_unknown_picture_is_marked_instead_of_guessed():
    page = _page(f"<main><h1>요금제</h1>{PROSE}<ul><li>{ICON} 야간 이용 지원</li><li>주말 이용 지원 {ICON}</li></ul></main>")
    assert "⟦icon⟧ 야간 이용 지원" in page["markdown"] and "주말 이용 지원 ⟦icon⟧" in page["markdown"]
    assert any("⟦icon⟧" in warning for warning in page["warnings"])


@pytest.mark.parametrize("line", [
    f"수익률 {ICON}5.2%", f"수익률 <b>{ICON}</b> <i>5.2%</i>", f"기온 3{ICON} 이하", f"가격 {ICON}<span> ₩900</span>"])
def test_an_amount_beside_a_picture_is_still_withheld(line):
    page = _page(f"<main><h1>통계</h1>{PROSE}<ul><li>{line}</li><li>남는 항목</li></ul></main>")
    assert "5.2" not in page["markdown"] and "900" not in page["markdown"] and "기온" not in page["markdown"]
    assert "남는 항목" in page["markdown"] and page["full_text"] is False


def test_an_icon_in_a_code_block_leaves_the_code_alone():
    page = _page(f"<main><h1>설정</h1>{PROSE}<pre><button>{ICON}</button><code>timeout = 30{ICON}\nretries = 5</code></pre></main>")
    assert "timeout = 30\nretries = 5" in page["markdown"] and "⟦icon⟧" not in page["markdown"]
    assert page.get("full_text") is not False


FRONT = ("<main><p>2026년 12월</p></main><section>" + "".join(
    f"<div><a href='/n/{n}'>공개 프로그램 소개와 일정 안내 {n}</a></div>" for n in range(40)) + "</section>")


@pytest.mark.parametrize("path,whole", [("", True), ("/index.do", True), ("/ko/", True), ("/notice/3", False)])
def test_only_a_front_page_is_read_whole(path, whole):
    # The first region is hidden from the listing rule so that only the retry can recover the page.
    body = FRONT.replace("<main>", "<article class='popup-note'>").replace("</main>", "</article>").replace(
        "<section>", "<div hidden></div><section>")
    page = _page(body, "https://site.example" + path)
    if whole:
        assert "일정 안내 39" in page["markdown"]


def test_a_restricted_front_page_is_not_widened():
    page = _page("<article class='paywall'><p>구독자 전용 본문입니다.</p></article>" + "<p class='x'>요약</p>", "https://site.example/")
    assert "구독자 전용" not in page["markdown"]


def test_a_front_page_keeps_its_sections_even_when_one_block_is_fairly_long():
    tiles = "".join(f"<div><h3>프로그램 {n}</h3><span>누구나 참여할 수 있는 활동을 소개합니다 {n}</span></div>" for n in range(30))
    body = f"<main><div>{tiles}</div><blockquote><p>{'이용자가 남긴 후기 문장입니다. ' * 30}</p></blockquote></main>"
    assert "소개합니다 29" in _page(body, "https://site.example/")["markdown"]
