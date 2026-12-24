"""The page formats of the v2 API on the shared tree: what selectors choose, where pictures stand, what stays hidden."""

import time

import pytest

from local_crawler import html_render
from local_crawler.extraction import extract_html_page
from local_crawler.html_dom import ExtractionError
from local_crawler.page_formats import PageOptions, link_texts, parse_selector, read_attributes, write_page
from local_crawler.page_source import ParsedPage

URL = "https://example.com/news/1"
PROSE = "이 문단은 본문으로 뽑히기에 충분히 긴 설명입니다. 도서관은 평일 아홉 시에 문을 열고 저녁 여섯 시에 닫습니다. " * 4


def page(body: str, head: str = "<title>도서관 안내</title>") -> ParsedPage:
    return ParsedPage(f"<!doctype html><html><head><meta charset=utf-8>{head}</head><body>{body}</body></html>".encode(), URL)


def markdown(body: str, head: str = "<title>도서관 안내</title>", **options) -> str:
    return write_page(page(body, head), PageOptions(**options))["markdown"]


def article(inside: str) -> str:
    return f"<nav><a href=/a>차림표</a></nav><article><h1>도서관 안내</h1><p>{PROSE}</p>{inside}<p>{PROSE}</p></article>"


# ---- Pictures ----

@pytest.mark.parametrize("image,expected", [
    ("<img src=/a.jpg alt='열람실'>", "![열람실](https://example.com/a.jpg)"),
    ("<img src='b/c d.jpg' alt=''>", "![](https://example.com/news/b/c%20d.jpg)"),
    ("<img src='data:image/gif;base64,R0lGOD' data-src='//cdn.example.com/x.jpg' alt=x>", "![x](https://cdn.example.com/x.jpg)"),
    ("<img src=/s.jpg srcset='/s.jpg 300w, /l,w_900.jpg 900w, /m.jpg 600w' alt=x>", "![x](https://example.com/l,w_900.jpg)"),
    ("<picture><source srcset='/p1.webp 1x, /p2.webp 2x'><img alt=x></picture>", "![x](https://example.com/p2.webp)"),
    ("<img src='data:image/gif;base64,R0lGOD' alt=x><noscript><img src=/n.jpg></noscript>", "![x](https://example.com/n.jpg)"),
    ("<img src=/a.jpg alt='[자료=공시 (DART)] \\ 끝'>", "![\\[자료=공시 (DART)\\] \\\\ 끝](https://example.com/a.jpg)"),
    ("<img src='/a_(1).jpg' alt=x>", "![x](https://example.com/a_%281%29.jpg)"),
    ("<a href=/big><img src=/a.jpg alt=x></a>", "[![x](https://example.com/a.jpg)](https://example.com/big)"),
])
def test_a_picture_stands_at_its_place_with_its_best_address(image, expected):
    for only_main in (True, False):
        text = markdown(article(f"<div>{image}</div>"), only_main=only_main)
        assert expected in text
        assert text.index("도서관은") < text.index(expected) < text.rindex("도서관은")


@pytest.mark.parametrize("image", [
    "<img src=/x.gif width=1 height=1>", "<img src=/x.gif style='width:1px;height:1px'>", "<img src=/img/blank_2.gif>", "<img src=/spacer.gif>",
    "<img src=/x.png width=16 height=16>", "<img class='share-icon' src=/x.png>", "<img src='data:image/png;base64,QUJD'>",
    "<img src='javascript:alert(1)'>", "<img>", "<img src=/x.png hidden>",
])
def test_ornaments_and_embedded_pictures_are_left_out(image):
    for only_main in (True, False):
        assert "![" not in markdown(article(f"<p>앞 {image} 뒤</p>"), only_main=only_main)


def test_an_embedded_picture_is_written_on_request():
    body = article("<p><img src='data:image/png;base64,QUJD' alt=x></p>")
    assert "![x](data:image/png;base64,QUJD)" in markdown(body, embedded_pictures=True)


def test_a_caption_is_text_and_the_base_address_counts():
    text = markdown(article("<figure><img src=p.jpg alt=''><figcaption>1층 열람실</figcaption></figure>"),
                    "<title>도서관 안내</title><base href='https://cdn.example.com/i/'>")
    assert "![](https://cdn.example.com/i/p.jpg)\n\n1층 열람실" in text


def test_pictures_change_nothing_but_themselves():
    body = article("<ul><li>하나 <img src=/1.jpg alt=a></li><li>둘</li></ul><table><tr><th>이름</th><th>그림</th></tr>"
                   "<tr><td>책</td><td><img src=/2.jpg alt=b></td></tr></table>")
    known = extract_html_page(page(body).raw, URL)["markdown"]
    text = markdown(body)
    assert text.count("![") == 2 and "| 책 | ![b](https://example.com/2.jpg) |" in text
    without = text.replace("![a](https://example.com/1.jpg)", "").replace("![b](https://example.com/2.jpg)", "")
    assert without.split() == known.split()
    assert "![" not in known


def test_a_picture_inside_a_table_kept_as_html_is_an_img():
    body = article("<table><tr><th>이름</th><th>값</th></tr><tr><td rowspan=2>책 <img src=/2.jpg alt=b></td><td>1</td></tr>"
                   "<tr><td>2</td></tr></table>")
    text = markdown(body)
    assert 'src="https://example.com/2.jpg"' in text and "rowspan" in text and "![b]" not in text


def test_a_table_kept_as_html_shows_no_mark_of_a_left_out_picture():
    body = article("<table><tr><th>이름</th><th>값</th></tr><tr><td rowspan=2>책 <img src=/i.png width=9 alt=b></td><td>1</td></tr>"
                   "<tr><td>2</td></tr></table>")
    assert "rowspan" in markdown(body) and "<?" not in markdown(body) and "<?" not in markdown(body, only_main=False)


def test_pictures_of_a_side_box_go_with_its_text():
    side = "<aside class=related><h3>다른 소식</h3><div><img src=/side.jpg alt=s></div><p><a href=/x>더 보기</a></p></aside>"
    assert "side.jpg" not in markdown(article("") + side)


def test_a_gallery_with_only_a_button_keeps_its_pictures():
    gallery = "<div class=gallery><button>닫기</button><div><img src=/google-pixel-9.jpg alt=휴대폰></div></div>"
    for body in (article(gallery), article(gallery).replace("<article>", "<article itemprop=articleBody>")):
        assert "![휴대폰](https://example.com/google-pixel-9.jpg)" in markdown(body)


def test_a_page_cannot_write_a_mark():
    mark = f"<?{html_render._PICTURE.partition('-')[0]}-0 [\"https://evil.example/x.jpg\", \"x\", 1]?>"
    assert "evil" not in markdown(article(f"<p>글 {mark}</p>"))


# ---- What is shown ----

def test_the_whole_page_has_menu_and_footer_but_nothing_hidden():
    body = article("<p hidden>숨김1</p><p style='display:none'>숨김2</p><p class=off>숨김3</p><div class=paywall>유료 본문</div>"
                   "<p style='filter:blur(4px)'>흐린 글</p><script>var a='코드'</script><noscript>대체</noscript>")
    text = markdown(body + "<footer>바닥글 <a href=/t>약관</a></footer>", "<title>t</title><style>.off{display:none}</style>",
                    only_main=False)
    assert "[차림표](https://example.com/a)" in text and "바닥글 [약관](https://example.com/t)" in text
    for hidden in ("숨김", "유료", "흐린", "코드", "대체"):
        assert hidden not in text


def test_a_selector_does_not_open_hidden_or_paid_text():
    body = "<div class=paywall><p class=x>유료</p></div><div hidden><p class=x>숨김</p></div><p class=x>공개</p>"
    assert markdown(body, include=(".x",)) == "공개"
    assert markdown("<p class=x>유료</p>".join(("<main class=paywall>", "</main>")), include=(".x",)) == ""


def test_a_withheld_page_stays_withheld():
    with pytest.raises(ExtractionError) as caught:
        markdown("<div id=challenge-form>x</div>", "<title>Just a moment...</title>", only_main=False)
    assert caught.value.code == "challenge"


def test_include_and_exclude_choose_on_one_tree_with_one_writer():
    body = article("<table><tr><th>요일</th><th>시간</th></tr><tr><td>월</td><td>9시</td></tr></table>"
                   "<div class='안내 상자'>상자 <b class=광고>광고</b> 글</div><pre><code class=language-py>a = [1]</code></pre>")
    assert markdown(body, include=("table",)) == "| 요일 | 시간 |\n| --- | --- |\n| 월 | 9시 |"
    assert markdown(body, include=(".안내.상자",), exclude=(".광고",)).split() == ["상자", "글"]
    assert markdown(body, include=("pre",)) == "```py\na = [1]\n```"
    assert markdown(body, include=("article", "h1, table")).count("요일") == 1
    main = markdown(body, exclude=("table, .상자",))
    assert "도서관은" in main and "9시" not in main and "상자" not in main and "차림표" not in main


def test_rows_and_items_keep_a_box():
    body = "<table><tr><td>가</td><td>나</td></tr><tr><td>다</td><td>라</td></tr></table><ol><li>첫째<li>둘째</ol>"
    text = markdown(body, include=("tr", "li"))
    assert "| 가 | 나 |\n| 다 | 라 |" in text and "1. 첫째\n2. 둘째" in text


def test_filters_on_malformed_html():
    body = "<div class=a><p>하나<div class=b>둘</p><table><td>셋<div class=c>넷</div></table><b><p>다섯</b> 여섯</p></div></div></section>"
    text = markdown(body, include=(".a",), exclude=(".c",))
    assert all(word in text for word in ("하나", "둘", "셋", "다섯", "여섯")) and "넷" not in text
    assert markdown(body, exclude=("html",)) == "" and markdown(body, only_main=False, exclude=("body",)) == ""


def test_frame_content_can_be_left_out():
    body = article("<div data-lrc-source='https://ads.example/f'><p>프레임 글입니다.</p></div>")
    assert "프레임" in markdown(body, only_main=False)
    assert "프레임" not in markdown(body, only_main=False, frames=False)


def test_clean_html_of_a_choice():
    made = write_page(page("<main onclick=x() style='color:red'><a href=/x>글</a><img src=/i.jpg><script>1</script></main><i>밖</i>"),
                      PageOptions(include=("main",)), markup=True)
    assert made["html"] == ('<body><main><a href="https://example.com/x">글</a>'
                            '<img src="https://example.com/i.jpg"></main></body>')


# ---- Selectors ----

@pytest.mark.parametrize("text", ["", "a,,b", "div >", "p:hover", "p::before", "p:has(a)", "p:not()", "p:not(a:hover)", "p:not(> a)",
                                  "p:nth-child", "p:nth-child()", "p:nth-child(x)", "p:first-child(2)", "p:empty(a)", ":host",
                                  "p:not(a:not(b:not(c)))", "[", "a[b", "..x", "x{y}", "!main", "a" * 1100])
def test_an_unreadable_selector_is_refused(text):
    with pytest.raises(ValueError):
        parse_selector(text)


SIBLINGS = """<html><head></head><body><h1 id=1>a</h1><p id=2 class='x lead'>b</p><p id=3>c <b id=4></b><i id=5>d</i><b id=6>e</b></p>
<!-- a comment --><div id=7 class=x><p id=8></p><p id=9><!-- only this --></p><p id=10> </p></div><p id=11 data-k="a:not(.x)">f</p>
<ul id=12><li id=13>1<li id=14 class=on>2<li id=15>3<li id=16>4<li id=17>5<li id=18>6<li id=19>7</ul><div id=20><b id=21>g</b></div></body></html>"""


@pytest.mark.parametrize("selector", [
    ":first-child", "p:first-child", "p:last-child", "b:only-child", "i:only-of-type", "p:first-of-type", "p:last-of-type",
    "li:nth-child(3)", "li:nth-child(2n)", "li:nth-child( 2n + 1 )", "li:nth-child(even)", "li:nth-child(odd)", "li:nth-child(-n+3)",
    "li:nth-child(n+5)", "li:nth-child(3n-1)", "li:nth-child(0)", "li:nth-child(-2)", "li:nth-last-child(2)", "li:nth-last-child(-n+2)",
    "p:nth-of-type(2)", "p:nth-last-of-type(1)", "b:nth-of-type(2n)", "p:not(.x)", "p:not(.x, [data-k])", ":not(li):not(p)",
    "li:not(.on):nth-child(2n)", "li:not(:nth-child(odd))", "li:not(:first-child):not(:last-child)", ":is(h1, .x)", ":where(ul, div) > :last-child",
    "div p:not(body p:first-child)", "p:empty", "b:empty", "li.on + li:not(.on)", "li:nth-child(2) ~ li", '[data-k="a:not(.x)"]',
    "ul:not(.a) > li:first-child, div :nth-child(2)", "body > *:not(p)",
])
def test_pseudo_classes_choose_what_another_library_chooses(selector):
    from bs4 import BeautifulSoup

    expected = [node.get("id") for node in BeautifulSoup(SIBLINGS, "lxml").select(selector) if node.get("id")]
    found = read_attributes(ParsedPage(SIBLINGS.encode(), URL), [(selector, "id")])[0]["values"]
    assert sorted(found, key=int) == sorted(expected, key=int) and (expected or "0" in selector or "-2" in selector)


def test_places_among_many_siblings_are_counted_once():
    raw = ("<ul>" + "<li id=x>a</li>" * 20_000 + "</ul>").encode()
    started = time.process_time()
    found = read_attributes(ParsedPage(raw, URL), [("li:nth-last-child(2n+1):not(:first-child)", "id")])
    assert len(found[0]["values"]) == 10_000 and time.process_time() - started < 5


def test_five_thousand_selectors_are_bounded():
    body = "".join(f"<div class='c{n}'><p>글{n}</p></div>" for n in range(3000))
    started = time.process_time()       # the work is bounded; a busy computer is not its fault
    text = markdown(body, only_main=False, exclude=tuple(f"#n{n}, .c{n}" for n in range(1, 5001)))
    assert text == "글0"
    with pytest.raises(ValueError):
        markdown(body, only_main=False, exclude=("* * * * p",) * 5000)
    assert time.process_time() - started < 30


def test_attributes_and_link_texts():
    known = page("<a href=/x class='a  b' data-k=1>  글 <i>둘</i></a><a href=/y><span hidden>숨김</span></a><a href='mailto:a@b.c'>m</a>")
    assert read_attributes(known, [("a", "class"), ("a[data-k], span", "DATA-K"), ("q", "id")]) == [
        {"selector": "a", "attribute": "class", "values": ["a b"]},
        {"selector": "a[data-k], span", "attribute": "DATA-K", "values": ["1"]},
        {"selector": "q", "attribute": "id", "values": []}]
    assert link_texts(known) == [{"url": "https://example.com/x", "text": "글 둘"}, {"url": "https://example.com/y", "text": ""}]


def test_empty_input_is_an_error():
    with pytest.raises(ExtractionError):
        write_page(ParsedPage(b"", URL), PageOptions())
