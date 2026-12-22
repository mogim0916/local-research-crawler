"""Ordinary HTTP behaviour that sites rely on: a cookie set by a redirect, and gzip sent regardless."""

import gzip

import httpx
import pytest

from local_crawler.network import CrawlerNetworkError, SafeFetcher, _ChainCookies, _own_domain

PAGE = "https://www.agency.example.org/index.do"


async def _public(host, port):
    return ["93.184.216.34"]


def _fetcher(handler, **options):
    return SafeFetcher(transport=httpx.MockTransport(handler), resolver=_public, interval=0, **options)


def _streamed(body, encoding="gzip", **headers):
    return httpx.Response(200, headers={"content-type": "text/html", "content-encoding": encoding, **headers},
                          stream=httpx.ByteStream(body))


async def test_cookie_redirect_to_the_same_address_is_followed_and_then_forgotten():
    sent = []

    def reply(request):
        cookie = request.headers.get("cookie", "")
        sent.append((request.url.path, cookie))
        if "gate=ok" not in cookie:
            return httpx.Response(307, headers={"location": str(request.url.copy_with(host="www.agency.example.org")),
                                                "set-cookie": "gate=ok; Path=/; Secure; HttpOnly"})
        return httpx.Response(200, text="User-agent: *\nAllow: /" if request.url.path == "/robots.txt" else "<p>본문</p>")

    fetcher = _fetcher(reply)
    first = await fetcher.fetch(PAGE)
    assert "본문" in first.content.decode() and "gate" not in repr(first)
    await fetcher.fetch(PAGE)
    pages = [cookie for path, cookie in sent if path == "/index.do"]
    assert pages == ["", "gate=ok", "", "gate=ok"]   # a later read starts with no memory
    await fetcher.aclose()


async def test_a_loop_that_sets_no_new_cookie_still_stops():
    def reply(request):
        return httpx.Response(302, headers={"location": PAGE, "set-cookie": "same=1"})

    with pytest.raises(CrawlerNetworkError, match="Redirect loop"):
        await _fetcher(reply).fetch(PAGE, respect_robots=False)


async def test_cookies_never_reach_another_site():
    seen = {}

    def reply(request):
        host = request.headers["host"]
        seen[host] = request.headers.get("cookie")
        if host == "www.agency.example.org":
            return httpx.Response(302, headers=[("location", "https://other.example.net/"), ("set-cookie", "a=1"),
                                                ("set-cookie", "b=2; Domain=example.net"), ("set-cookie", "c=3; Domain=org")])
        return httpx.Response(200, text="ok")

    await _fetcher(reply).fetch(PAGE, respect_robots=False)
    assert seen["other.example.net"] is None


def test_cookie_scope_and_malformed_values():
    jar = _ChainCookies()
    jar.store("https://id.press.example.org/a", [
        "s=1; Domain=.press.example.org; Secure", "own=2", "bad name=3", "noequals", "crlf=a\r\nX: y", "ctl=\x01",
        "big=" + "x" * 5000, "gone=4", "gone=; Max-Age=0"])
    assert jar.header("https://id.press.example.org/") == "s=1; own=2"
    assert jar.header("https://link.press.example.org/") == "s=1"
    assert jar.header("http://link.press.example.org/") == ""
    assert jar.header("https://xpress.example.org/") == ""
    assert [_own_domain(name) for name in ("example.org", "go.kr", "co.uk", "org", "mofa.go.kr", "a..kr")] == [
        True, False, False, False, True, False]


async def test_unrequested_gzip_is_read_under_the_same_limit():
    text = "<p>" + "압축된 본문입니다. " * 200 + "</p>"
    body = gzip.compress(text.encode())
    fetcher = _fetcher(lambda _: _streamed(body, **{"content-length": str(len(body))}))
    assert (await fetcher.fetch(PAGE, respect_robots=False)).content.decode() == text


@pytest.mark.parametrize("body,encoding,code", [
    (gzip.compress(b"a" * 5_000_000), "gzip", "too_large"),
    (gzip.compress(b"a" * 5000)[:-12], "gzip", "decode_error"),
    (b"not gzip at all", "gzip", "decode_error"),
    (b"\x0b\x02\x80brotli\x03", "br", "decode_error"),
    (gzip.compress(gzip.compress(b"twice")), "gzip, gzip", "decode_error"),
])
async def test_bombs_damaged_and_other_encodings_are_refused(body, encoding, code):
    fetcher = _fetcher(lambda _: _streamed(body, encoding), max_bytes=100_000)
    with pytest.raises(CrawlerNetworkError) as caught:
        await fetcher.fetch(PAGE, respect_robots=False)
    assert caught.value.code == code
