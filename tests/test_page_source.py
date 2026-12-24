"""One page is decoded and parsed once, and sharing it changes no result."""

import copy
import threading

import pytest
from lxml import etree, html

from local_crawler import html_tree, page_source
from local_crawler.extraction import extract_html_page
from local_crawler.html_dom import ExtractionError
from local_crawler.page_reader import _clean_html, _document_facts
from local_crawler.page_source import ParsedPage
from local_crawler.render_decision import decide_render
from local_crawler.site_navigation import immediate_refresh, navigation_links

URL = "https://example.org/news/item"
PARAGRAPH = "지역 도서관은 이번 달부터 평일 저녁에도 열람실을 열고 주민에게 자료를 빌려준다. " * 8
RAW = ("<!doctype html><html lang='ko'><head><title>도서관 소식</title></head><body>"
       f"<main><h1>도서관 소식</h1><p>{PARAGRAPH}</p><p><a href='/next'>다음 소식 전체 보기</a></p></main>"
       "<script src='/app.js'></script></body></html>").encode()


@pytest.fixture
def counts(monkeypatch):
    """Decoder calls, and parses of the page's own decoded text, through the shared parser or any other."""
    seen = {"decode": 0, "parse": 0}
    decode, parse = page_source.decode_html, html.document_fromstring

    def counted_decode(*args, **kwargs):
        seen["decode"] += 1
        return decode(*args, **kwargs)

    def counted_parse(source, *args, **kwargs):
        # Renderers parse fragments; only whole documents are the page. It declares no charset in its
        # markup, so the charset sniffer has nothing to parse.
        if isinstance(source, bytes) and b"<html" in source[:200]:
            seen["parse"] += 1
        return parse(source, *args, **kwargs)

    monkeypatch.setattr(page_source, "decode_html", counted_decode)
    monkeypatch.setattr(html, "document_fromstring", counted_parse)
    return seen


def test_one_decode_and_one_parse_for_a_whole_read(counts):
    page = ParsedPage(RAW, URL, "text/html")
    result = extract_html_page(RAW, URL, content_type="text/html", page=page)
    assert immediate_refresh(RAW, URL, content_type="text/html", page=page) is None
    decide_render(RAW, result["markdown"], url=URL, content_type="text/html", page=page)
    facts = _document_facts(page)
    assert facts["metadata"]["title"] == "도서관 소식"
    assert counts == {"decode": 1, "parse": 1}


def test_readers_never_change_the_shared_tree():
    raw = RAW.replace(b"<main>", b"<style>.x{display:none}</style><nav>menu</nav><!-- note --><main><p class='x'>hid</p>")
    raw = raw.replace(b"<head>", b"<head><meta http-equiv='refresh' content='0; url=/moved'>")
    page = ParsedPage(raw, URL)
    before = etree.tostring(page.root)
    result = extract_html_page(raw, URL, page=page)
    assert immediate_refresh(raw, URL, page=page) == "https://example.org/moved"
    decide_render(raw, result["markdown"], url=URL, page=page)
    _document_facts(page)
    assert "menu" in _clean_html(page)
    assert etree.tostring(page.root) == before
    assert "hid</p>" not in _clean_html(ParsedPage(raw.replace(b"class='x'", b"hidden"), URL))


def test_shared_page_gives_the_same_results_as_bytes():
    page = ParsedPage(RAW, URL, "text/html")
    shared = extract_html_page(RAW, URL, content_type="text/html", page=page)
    assert shared == extract_html_page(RAW, URL, content_type="text/html")
    assert shared == extract_html_page(RAW, URL, content_type="text/html", page=page)
    assert _document_facts(page) == _document_facts(ParsedPage(RAW, URL, "text/html"))


def test_encoding_notes_of_one_reading_do_not_leak_into_the_page():
    raw = "<html><head><meta charset='utf-8'></head><body><p>값 &#1; 확인</p></body></html>".encode()
    page = ParsedPage(raw, URL)
    before = copy.deepcopy((page.encoding, page.warnings))
    first = extract_html_page(raw, URL, page=page)
    assert first["encoding"]["uncertain"]
    assert (page.encoding, page.warnings) == before
    assert extract_html_page(raw, URL, page=page) == first


@pytest.mark.parametrize("raw", [b"", b"   ", b"\x00" * 4000, b"\x1f\x8b\x08\x00" + b"\x00" * 40,
                                 b"%PDF-1.7\n" + b"x" * 100])
def test_unreadable_input_fails_as_it_always_did(raw):
    page = ParsedPage(raw, URL)
    assert page.root is None and page.copy() is None and page.base_url == URL
    assert immediate_refresh(raw, URL, page=page) is None
    assert navigation_links(raw, URL) == []
    assert html_tree.parse_html_tree(raw, URL) is None
    with pytest.raises(ValueError):     # ExtractionError is a ValueError
        extract_html_page(raw, URL, page=page)
    with pytest.raises((ValueError, etree.LxmlError)):
        _document_facts(ParsedPage(raw, URL))
    with pytest.raises((ValueError, etree.LxmlError)):
        _clean_html(ParsedPage(raw, URL))


def test_empty_page_is_an_extraction_error():
    with pytest.raises(ExtractionError):
        extract_html_page(b"  ", URL)


@pytest.mark.parametrize("base, expected", [
    ("<base href='/docs/'>", "https://example.org/docs/"),
    ("<base href=''><base href='https://cdn.example.net/a/'>", "https://cdn.example.net/a/"),
    ("<base href='javascript:alert(1)'>", URL),
    ("<base href='#top'>", URL),
    ("", URL),
])
def test_base_url_honours_one_valid_base(base, expected):
    page = ParsedPage(f"<html><head>{base}</head><body><a href='x'>x</a></body></html>".encode(), URL)
    assert page.base_url == expected


def test_parser_threads_share_one_parse(counts):
    raw = RAW.replace(b"</main>", "<p>긴 문단</p>".encode() * 20_000 + b"</main>")
    page, roots = ParsedPage(raw, URL), []
    threads = [threading.Thread(target=lambda: roots.append(page.root)) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(roots) == 8 and all(root is roots[0] for root in roots)
    assert counts == {"decode": 1, "parse": 1}


def test_characters_that_xml_cannot_hold_never_reach_the_tree():
    # Newer versions of libxml2 keep them, and lxml then refuses to move the text beside them.
    shown = "&#9;&#10;&#13;&#31;0 &#310; &#x1f600; &#553; &#65533; &#xfffd; &#xd7ff; &#57344; &#x1;f &#12."
    body = ("<p title='a&#1;b\x02c'>가\x01나&#1;다&#x1F;라&#0031;마&#55357;&#56832;바&#xD83D;사&#65535;아&#xFFFE;자\ufffe차\x0c카</p>"
            f"<p>{shown}</p>" + "<p>본문 문장이 충분히 길게 이어집니다.</p>" * 20)
    page = ParsedPage(f"<html><body>{body}</body></html>".encode(), URL)
    first, second = page.root.findall(".//p")[:2]
    assert first.text.replace(" ", "") == "가나다라마바사아자차카" and first.get("title") == "abc"
    assert second.text.split() == ["0", "\u0136", "\U0001f600", "\u0229", "\ufffd", "\ufffd", "\ud7ff", "\ue000", "f", "."]
    first.text = first.text + "!"        # raises for a character that XML cannot hold
    assert "가나다라마" in extract_html_page(page.raw, URL)["markdown"]
