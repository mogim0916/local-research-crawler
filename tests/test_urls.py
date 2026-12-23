"""The rules of urls.py as tables: what is one address, one host, one site, and how long Retry-After says to wait."""
from email.utils import formatdate
import itertools
import random

import pytest

from local_crawler import urls
from local_crawler.crawl_contract import CrawlRequest, ReadOptions
from local_crawler.crawl_dedupe import PageUrlPolicy
from local_crawler.crawl_engine import CompiledScope
from local_crawler.network import CrawlerNetworkError
from local_crawler.site_map_reader import _Site


@pytest.mark.parametrize("raw, expected", [
    ("https://example.com", "https://example.com/"),
    ("  HTTPS://Example.COM:443/A?b=1#c ", "https://example.com/A?b=1"),
    ("http://example.com:80/", "http://example.com/"),
    ("http://example.com:8080/", "http://example.com:8080/"),
    ("https://example.com/a/./b/../c", "https://example.com/a/c"),
    ("https://example.com/a b", "https://example.com/a%20b"),
    ("https://example.com/경로?q=값", "https://example.com/%EA%B2%BD%EB%A1%9C?q=%EA%B0%92"),
    ("https://한글.kr/", "https://xn--bj0bj06e.kr/"),
    ("https://faß.de/", "https://xn--fa-hia.de/"),
    ("https://example.com/?utm_source=x&id=2&fbclid=3", "https://example.com/?id=2"),
    ("https://example.com/?", "https://example.com/"),
])
def test_one_spelling_of_an_address(raw, expected):
    assert urls.normalize_url(raw) == expected


@pytest.mark.parametrize("raw", [
    "", "   ", "javascript:alert(1)", "mailto:a@b.kr", "ftp://example.com/", "https://", "//example.com/",
    "https://user:pw@example.com/", "https://user@example.com/", "https://a\\b.com/", "https://ex%41mple.com/",
    "https://example.com:0/", "https://example.com:65536/", "https://999.999.999.999/", "https://exa\nmple.com/",
    "https://[bad/", "https://ｅｘａｍｐｌｅ.com/", "https://example.com/" + "a" * 8192,
])
def test_refused_addresses(raw):
    with pytest.raises(CrawlerNetworkError):
        urls.normalize_url(raw)


def _outcome(function, url):
    try:
        return function(url)
    except CrawlerNetworkError as exc:
        return "refused: " + str(exc)


def test_the_plain_fast_path_never_differs_from_the_full_parser():
    hosts = ["example.com", "a-b_c.example", "xn--bj0bj06e.kr", "localhost", "1.2.3.4", "999.1.1.1", "a.1", "example.com.",
             "a..b", "-a.com", "EXAMPLE.com", "example.com:80", "u@example.com"]
    pieces = ["", "/", "/a", "/.", "/..", "/.well-known", "/a..b", "//x", "%20", "%zz", "%", "?", "?&", "?a=1&utm_x=2",
              "#", "#é", "?#", " ", "\\", "|", "^", "`", "{", "}", "<", '"', "'", "[", "]", "@", ":", "é", "~"]
    random.seed(7)
    cases = [f"{s}://{h}{p}" for s, h, p in itertools.product(("http", "https"), hosts, pieces)]
    cases += [f"https://{random.choice(hosts)}/" + "".join(random.choices(pieces, k=5)) for _ in range(4000)]
    for case in cases:
        case = case.strip()
        assert _outcome(urls.normalize_url, case) == _outcome(urls._parse_and_normalize, case), case


@pytest.mark.parametrize("raw, plain, with_fragment", [
    ("b#s", "https://example.com/d/b", "https://example.com/d/b#s"),
    ("  /x  ", "https://example.com/x", "https://example.com/x"),
    ("//other.example/p", "https://other.example/p", "https://other.example/p"),
    ("", "https://example.com/d/a", "https://example.com/d/a"),
    (None, "https://example.com/d/a", "https://example.com/d/a"),
    ("javascript:void(0)", None, None),
    ("https://u:p@example.com/", None, None),
    ("http://[bad", None, None),
    ("x" * 9000, None, None),
])
def test_links_as_written_on_a_page(raw, plain, with_fragment):
    base = "https://example.com/d/a"
    assert urls.absolute_url(raw, base) == plain
    assert urls.absolute_url(raw, base, keep_fragment=True) == with_fragment


@pytest.mark.parametrize("host, domain, expected", [
    ("example.com", "example.com", True), ("A.Example.COM.", "example.com", True),
    ("xn--bj0bj06e.kr", "한글.kr", True), ("www.한글.kr", "xn--bj0bj06e.kr", True),
    ("badexample.com", "example.com", False), ("example.com", "a.example.com", False), ("", "example.com", False),
    ("example.com", "", False),
])
def test_host_below_a_domain(host, domain, expected):
    assert urls.host_matches(host, domain) is expected


@pytest.mark.parametrize("host, internal", [
    ("localhost", True), ("LOCALHOST.", True), ("a.localhost", True), ("127.0.0.1", True), ("127.1", True),
    ("0x7f000001", True), ("0177.0.0.1", True), ("2130706433", True), ("::1", True), ("::ffff:127.0.0.1", True),
    ("10.0.0.1", True), ("8.8.8.8", False), ("example.com", False), ("1" * 500, False),
])
def test_names_that_stay_inside(host, internal):
    assert urls.is_internal_host(host) is internal


# start, link, the answer of every part of the crawler ("same", "subdomain" or "external")
SITES = [
    ("https://example.com/", "http://example.com/p", "same"),
    ("https://www.dnb.de/", "https://dnb.de/p", "same"),
    ("https://www.co.kr/", "https://other.co.kr/p", "external"),
    ("https://www.a.github.io/", "https://a.github.io/p", "same"),
    ("https://www.gov.uk/", "https://gov.uk/p", "same"),
    ("https://example.com/", "https://www.example.com/p", "same"),
    ("https://www.example.com/", "https://example.com./p", "same"),
    ("https://example.com/", "https://example.com:443/p", "same"),
    ("https://example.com/", "https://example.com:8443/p", "external"),
    ("http://example.com:8080/", "http://example.com:8080/p", "same"),
    ("http://example.com:8080/", "http://example.com/p", "external"),
    ("https://docs.example.com/", "https://api.example.com/p", "subdomain"),
    ("https://docs.example.com/", "https://example.com/p", "subdomain"),
    ("https://news.example.co.kr/", "https://m.example.co.kr/p", "subdomain"),
    ("https://example.co.kr/", "https://other.co.kr/p", "external"),
    ("https://a.github.io/", "https://b.github.io/p", "external"),
    ("https://example.com/", "https://example.com.evil.net/p", "external"),
    ("https://faß.de/", "https://fass.de/p", "external"),
    ("https://8.8.8.8/", "https://1.8.8.8.8/p", "external"),
]


@pytest.mark.parametrize("start, link, expected", SITES)
def test_engine_sitemap_and_dedupe_agree_on_the_site(start, link, expected):
    scope = CompiledScope(CrawlRequest(kind="crawl", urls=(start,), limit=5, crawl_entire_domain=True,
                                       allow_subdomains=True, read=ReadOptions(mode="static", timeout_seconds=60)))
    reason = scope.reason(link)
    flags = _Site(urls.normalize_url(start)).flags(urls.normalize_url(link))
    assert (reason is None) is (expected != "external")
    assert (flags is None) is (expected == "external")
    if flags is not None:
        assert ("subdomain" in flags) is (expected == "subdomain")

    def key_host(url):
        return PageUrlPolicy().key(url).lstrip("/").split("/")[0]
    assert (key_host(start) == key_host(link)) is (expected == "same")


def test_same_document_and_credentials():
    assert urls.same_document("https://E.com/a#1", "https://e.com/a#2")
    assert urls.same_document("https://e.com", "https://e.com/")
    assert not urls.same_document("https://e.com/a", "https://e.com/a?utm_source=1")
    assert urls.without_credentials("https://u:p@e.com/a?b#c") == "https://e.com/a?b#c"
    assert urls.without_credentials("http://[bad") == ""


@pytest.mark.parametrize("value, expected", [
    ("120", 120.0), (" 7 ", 7.0), ("1.5", 1.5), (0, 0.0), (2.5, 2.5), ("0", 0.0),
    (10**400, 3600.0), ("9" * 90, 3600.0), ("9" * 500, None),
    (-1, None), ("-5", None), (float("nan"), None), (float("inf"), None), (True, None), (None, None), (b"5", None),
    ("", None), ("soon", None), ("1e3", None), ("１２", None), ("5, 5", None),
    (formatdate(1060, usegmt=True), 60.0), (formatdate(10, usegmt=True), 0.0), (formatdate(10**9, usegmt=True), 3600.0),
    ("Thu, 01 Jan 1970 00:17:40", 60.0), ("Thu, 01 Jan 99999 00:00:00 GMT", None),
])
def test_retry_after_seconds(value, expected):
    assert urls.retry_after_seconds(value, now=1000) == expected


def test_each_caller_keeps_its_cap():
    assert urls.retry_after_seconds("500", cap=300.0) == 300.0
    assert urls.retry_after_seconds("500", cap=0.0) == 0.0
