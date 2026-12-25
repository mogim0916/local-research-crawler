"""One way from an address to its final response, and from a response to a page."""

import asyncio

import pytest
from lxml import html

from local_crawler._parser_workers import ParserSlot
from local_crawler.acquire import acquire, kind_of, represent
from local_crawler.errors import CrawlerError, error_code
from local_crawler.jats import extract_jats
from local_crawler.network import FetchResult
from local_crawler.pmc_fulltext import extract_pmc_efetch

SITE = "https://site.example"
TEXT = "<p>" + "도서관은 매일 아침 아홉 시에 문을 엽니다. " * 12 + "</p>"
LIMIT = 100_000


def refresh(to, body=""):
    return f"<html><head><meta http-equiv=refresh content='0; url={to}'></head><body>{body}</body></html>"


def response(path, content, mime="text/html; charset=utf-8", **fields):
    return FetchResult(SITE + path, content if isinstance(content, bytes) else content.encode(), mime, 200, **fields)


def read(answers, *, limit=LIMIT, start="/a", **options):
    """Acquire `start` from {path: response or HTML}; returns the result and the requests that were made."""
    asked = []

    async def get(address, allowance):
        path = address.removeprefix(SITE)
        asked.append((path, allowance))
        answer = answers[path]
        return answer if isinstance(answer, FetchResult) else response(path, answer)

    return asyncio.run(acquire(SITE + start, get, max_bytes=limit, slot=ParserSlot(), **options)), asked


def refused(answers, **options):
    with pytest.raises(CrawlerError) as failure:
        read(answers, **options)
    return error_code(failure.value)


def test_a_page_without_refresh_is_one_request():
    got, asked = read({"/a": TEXT})
    assert asked == [("/a", LIMIT)] and got.navigation == [] and got.is_html and got.mime == "text/html"
    assert got.remaining == LIMIT - len(TEXT.encode())


def test_refreshes_are_followed_and_recorded_under_one_allowance():
    receipts = iter(["first", "second", "third"])
    first = refresh("/b")
    got, asked = read({"/a": first, "/b": response("/b", refresh("/c"), download_charge_bytes=5000), "/c": TEXT},
                      received=lambda: next(receipts))
    assert got.response.url == SITE + "/c" and got.receipt == "third"
    assert [(row["from"], row["to"]) for row in got.navigation] == [(SITE + "/a", SITE + "/b"), (SITE + "/b", SITE + "/c")]
    assert [allowance for _, allowance in asked] == [LIMIT, LIMIT - len(first), LIMIT - len(first) - 5000]


@pytest.mark.parametrize(("answers", "code"), [
    ({"/a": refresh("/b"), "/b": refresh("/a")}, "redirect_error"),
    ({"/a": refresh("/b"), "/b": response("/a", TEXT)}, "redirect_error"),       # redirected back
    ({"/a": refresh("/b"), "/b": refresh("/c"), "/c": refresh("/d"), "/d": refresh("/e")}, "redirect_error"),
    ({"/a": response("/a", refresh("/b"), download_charge_bytes=LIMIT)}, "too_large"),
    ({"/a": refresh("/b"), "/b": response("/b", TEXT, download_charge_bytes=LIMIT)}, "too_large"),
    ({"/a": FetchResult(SITE + "/a", b"x", "text/html", 500)}, "http_error"),
    ({"/a": response("/a", b"PK\x03\x04" + b"\0" * 400, "application/zip")}, "unsupported_format"),
])
def test_what_ends_without_a_page(answers, code):
    assert refused(answers) == code


def test_an_address_already_tried_counts_as_visited():
    answers = {"/a": refresh("/b"), "/b": TEXT}
    assert read(answers)[0].response.url == SITE + "/b"
    assert refused(answers, seen=[SITE + "/b"]) == "redirect_error"


@pytest.mark.parametrize("forbidden", ["/a", "/b", "/moved"])
def test_the_check_sees_every_target_and_every_final_address(forbidden):
    def check(address):
        if address == SITE + forbidden:
            raise CrawlerError("no", code="redirect_out_of_scope")

    answers = {"/a": refresh("/b"), "/b": response("/moved", TEXT)}
    assert refused(answers, check=check) == "redirect_out_of_scope"


def test_a_refresh_to_another_site_a_later_one_or_a_reload_is_not_followed():
    for body in (refresh("https://other.example/x"), refresh("/b").replace("0; url", "30; url"), refresh("/a")):
        assert read({"/a": body})[0].navigation == []


def test_a_document_is_never_searched_for_a_refresh():
    got, _ = read({"/a": response("/a", b"%PDF-1.7\n" + refresh("/b").encode(), "text/html")})
    assert got.suffix == ".pdf" and not got.is_html and kind_of(got) == "document"


# ---- Kinds ----

JATS = b"<article><front><article-meta/></front><body><p>Text</p></body></article>"


@pytest.mark.parametrize(("path", "content", "mime", "kind"), [
    ("/a", TEXT, "text/html", "html"), ("/a", TEXT, "", "html"), ("/a", TEXT, "application/xhtml+xml", "html"),
    ("/a", "# T", "text/markdown", "markdown"), ("/a", "T", "text/plain", "text"), ("/a", '{"a":1}', "application/json", "source"),
    ("/a", "a,b", "text/csv", "document"), ("/a", JATS, "application/xml", "article"), ("/a", "<data/>", "text/xml", "source"),
    ("/a", "<rss version='2.0'><channel/></rss>", "application/xml", "feed"),
])
def test_the_bytes_and_their_type_choose_the_reader(path, content, mime, kind):
    assert kind_of(read({"/a": response(path, content, mime)})[0]) == kind


def test_what_the_caller_knows_changes_the_choice():
    plain = read({"/a": response("/a", "# T", "text/plain")})[0]
    assert kind_of(plain, markdown_hint=True) == "markdown"
    assert kind_of(plain, article=extract_jats) == "text" and kind_of(plain, article=extract_pmc_efetch) == "article"
    binary = read({"/a": response("/a", JATS, "application/octet-stream")})[0]
    assert kind_of(binary, article=extract_jats) == "article"
    with pytest.raises(CrawlerError) as failure:
        kind_of(binary)
    assert error_code(failure.value) == "unsupported_format"


def make(got, **options):
    kind = kind_of(got)
    return asyncio.run(represent(got, kind, text_slot=ParserSlot(), document_slot=ParserSlot(), max_bytes=LIMIT, **options))


def test_a_page_is_parsed_once_for_navigation_and_text(monkeypatch):
    parses, parse = [], html.document_fromstring
    monkeypatch.setattr(html, "document_fromstring", lambda source, *args, **kw: parses.append(source) or parse(source, *args, **kw))
    page = make(read({"/a": f"<html><head><title>도서관</title></head><body><main><h1>안내</h1>{TEXT}</main></body></html>"})[0])
    assert "아홉 시" in page["markdown"] and page["title"] == "안내"
    assert sum("<title>" in str(source[:200]) for source in parses) == 1


def test_an_extractor_of_two_arguments_still_works():
    got = read({"/a": TEXT})[0]
    assert make(got, extract_html=lambda raw, url: {"markdown": url})["markdown"] == SITE + "/a"


@pytest.mark.parametrize(("raw", "mime", "text"), [
    ("관람 안내".encode("euc-kr"), "text/plain; charset=euc-kr", "관람 안내"), ("관람 안내".encode(), "text/plain", "관람 안내"),
    (b"\xef\xbb\xbfa", "text/plain; charset=unknown-8", "a"), (b"a-b", "text/plain; charset=punycode", "a-b"),
])
def test_plain_text_follows_the_declared_charset(raw, mime, text):
    page = make(read({"/a": response("/a", raw, mime)})[0])
    assert page["markdown"] == text and page["title"] is None and page["content_kind"] == "plain_text"


@pytest.mark.parametrize(("content", "code"), [
    (b"<rss version='2.0'><channel/></rss>", "unsupported_format"),
    (b"<article><front><article-meta><abstract><p>A</p></abstract></article-meta></front></article>", "empty"),
])
def test_xml_that_is_no_page(content, code):
    with pytest.raises(CrawlerError) as failure:
        make(read({"/a": response("/a", content, "application/xml")})[0])
    assert error_code(failure.value) == code
