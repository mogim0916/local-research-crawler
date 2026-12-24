"""First pages that hold nothing but a script which sends the visitor on. The script is read, never evaluated."""

import pytest

from local_crawler.site_navigation import immediate_hop, immediate_refresh, navigation_links

ROOT = "https://www.example.go.kr/"


@pytest.mark.parametrize("script", [
    'location.href="/main.do?s=home"',
    "location.href = '/main.do?s=home';",
    'document.location.href="/main.do?s=home";',
    'window.location = "/main.do?s=home"',
    "location.replace('/main.do?s=home');",
    'document.location.assign( "/main.do?s=home" )',
    'top.window.location.href="https://www.example.go.kr/main.do?s=home"',
    'window.onload=function(){window.location.href="/main.do?s=home"}',
    'window.onload = function () { location.href = "/main.do?s=home"; };',
    '<!--\nlocation.href="/main.do?s=home";\n//-->',
], ids=range(10))
def test_one_literal_statement_is_followed(script):
    raw = f"<html><head><title>대표 누리집</title><script>{script}</script></head><body></body></html>".encode()
    assert immediate_hop(raw, ROOT) == {"url": ROOT + "main.do?s=home", "source": "script_location"}


def test_a_fallback_for_visitors_without_scripts_is_no_text():
    raw = b'<script src="/log.js"></script><script>location.href="/kr/";</script><noscript><p><a href="/kr/">go</a></p></noscript>'
    assert immediate_refresh(raw, ROOT) == ROOT + "kr/"


@pytest.mark.parametrize("raw", [
    "<script>alert('게시판이 삭제되었거나 존재하지 않습니다.'); location.href='/main.do'</script>",
    '<script>document.cookie="seen=1"; location.href="/main.do"</script>',
    '<script>if (lang == "ko") location.replace("/kor"); else location.replace("/eng")</script>',
    '<script>/* location.href="/old" */ var a = 1;</script>',
    '<script>location.href="/main.do" + location.search</script>',
    '<script>location.href="\\/main.do"</script>',
    '<script>location.href="/main.do</script>',
    '<script>location.replace("/main.do"</script>',
    '<script>window.onload=function(){location.href="/main.do"</script>',
    '<script>setTimeout(function(){location.href="/main.do"}, 3000)</script>',
    '<script>location.href="/one"</script><script>location.href="/two"</script>',
    '<script>location.href="/main.do"</script><p>점검 중입니다.</p>',
    '<div>점검</div> 중입니다. <script>location.href="/main.do"</script>',
    '<script>location.href="/main.do"</script><iframe src="/notice"></iframe>',
    '<script>location.href="javascript:void(0)"</script>',
    '<script>location.href="http://127.0.0.1/"</script>',
    '<script>location.href="https://other.example.org/"</script>',
    '<script>location.href="/"</script>',
    '<meta http-equiv="refresh" content="0;url=/one"><script>location.href="/two"</script>',
], ids=range(19))
def test_everything_else_stays_the_page_it_is(raw):
    assert immediate_refresh(raw.encode(), ROOT) is None


def test_the_same_address_twice_is_one_and_another_site_is_only_listed():
    both = b'<meta http-equiv="refresh" content="0;url=/one"><script>location.href="/one"</script>'
    assert immediate_refresh(both, ROOT) == ROOT + "one"
    assert navigation_links(b'<script>location.href="https://other.example.org/"</script>', ROOT) == [
        {"url": "https://other.example.org/", "source": "script_location"}]


def test_a_long_script_costs_nothing():
    raw = b"<script>" + b"location." * 200_000 + b"</script>"
    assert navigation_links(raw, ROOT) == []
    assert navigation_links(b"<script>" + b"window." * 300 + b"</script>", ROOT) == []
