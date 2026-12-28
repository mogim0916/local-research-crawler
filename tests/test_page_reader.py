"""ServicePageReader: one page for a crawl, through the real service with a mock network."""

from __future__ import annotations

import asyncio
import gzip
import socket
import ssl
from email.utils import formatdate

import httpx
import pytest

from local_crawler.config import Settings
from local_crawler.crawl_contract import ReadOptions, ReadProblem, Validators
from local_crawler.network import CrawlerNetworkError, SafeFetcher, guard_redirects
from local_crawler.page_reader import ServicePageReader, parse_retry_after, robots_directives
from local_crawler.render_contract import Screenshot
from local_crawler.service import CrawlerService
from local_crawler.browser import RawRender
from pdf_factory import make_blank_pdf, make_text_pdf

SITE = "https://site.example"
URL = SITE + "/docs/page"
PROSE = "<p>" + "This sentence describes the documented behaviour of the product in detail. " * 30 + "</p>"
HTML = {"content-type": "text/html; charset=utf-8"}
PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108000000003a7e9b55"
                    "0000000a49444154789c636000000002000148afa4710000000049454e44ae426082")


def doc(body: str = PROSE, head: str = "<title>Guide</title>") -> str:
    return f"<!doctype html><html lang='en'><head>{head}</head><body><article><h1>Guide</h1>{body}</article></body></html>"


class Scope:
    def __init__(self, prefix=SITE + "/docs"):
        self.prefix, self.seen = prefix, []

    def reason(self, url):
        self.seen.append(url)
        return None if url.startswith(self.prefix) else "outside"


class Site:
    """Routes by path: str, bytes, (status, headers, body), a callable or an exception."""

    def __init__(self, routes=None, robots=""):
        self.routes, self.robots, self.requests = routes or {}, robots, []

    async def __call__(self, request):
        url = f"https://{request.headers['host']}{request.url.raw_path.decode()}"
        self.requests.append((url, dict(request.headers)))
        path = request.url.path
        if path == "/robots.txt" and path not in self.routes:
            return httpx.Response(200, content=self.robots.encode())
        value = self.routes.get(path, (404, {}, b""))
        if callable(value):
            value = value(request)
            if asyncio.iscoroutine(value):
                value = await value
        if isinstance(value, BaseException):
            raise value
        if isinstance(value, str):
            value = (200, HTML, value.encode())
        elif isinstance(value, bytes):
            value = (200, HTML, value)
        # A stream, so a compressed body arrives unread as it does from a real connection.
        return httpx.Response(value[0], headers=value[1], stream=httpx.ByteStream(value[2]))

    def paths(self):
        return [url.removeprefix(SITE) for url, _ in self.requests if not url.endswith("robots.txt")]


class Driver:
    """A fake browser: optional in-page navigations go through the real gate."""

    def __init__(self, html=None, *, navigate=(), final=None, screenshot=None, delay=0.0):
        self.html, self.navigate, self.final = html or doc(), navigate, final
        self.screenshot, self.delay, self.renders, self.reasons = screenshot, delay, 0, []

    async def render(self, url, gate, limits, options=None):
        self.renders += 1
        await asyncio.sleep(self.delay)
        for target in self.navigate:
            # Playwright calls the gate from its own tasks, which do not inherit ours.
            reason = await asyncio.get_running_loop().create_task(
                gate.check_navigation_target(target, is_main=True), context=__import__("contextvars").Context())
            self.reasons.append(reason)
        if gate.main_block:
            raise ValueError("blocked")
        return RawRender(html=self.html, final_url=self.final or url, status=200, headers={},
                         screenshot=self.screenshot)

    async def close(self):
        pass


async def public(host, port):
    return ["93.184.216.34"]


@pytest.fixture
async def make(tmp_path):
    services = []

    def build(site, *, driver=None, resolver=public, **fetch):
        settings = Settings(db_path=tmp_path / f"a{len(services)}.db", document_root=tmp_path,
                            browser_mode="on" if driver else "off")
        fetcher = SafeFetcher(transport=httpx.MockTransport(site), resolver=resolver, interval=0, **fetch)
        service = CrawlerService(settings, fetcher=fetcher,
                                 browser_driver_factory=(lambda: driver) if driver else None)
        services.append(service)
        return ServicePageReader(service)

    yield build
    for service in services:
        await service.aclose()


async def problem(reader, url=URL, options=ReadOptions(), **kwargs) -> ReadProblem:
    with pytest.raises(ReadProblem) as caught:
        await reader.read(url, options, **kwargs)
    return caught.value


# ---- What a page says ----------------------------------------------------------------------

async def test_links_images_and_declarations_come_from_the_whole_document(make):
    head = ("<title> A  Guide </title><base href='/docs/base/'><link rel=canonical href='../canon?utm_source=x'>"
            "<link rel='shortcut icon' href='/f.ico'><meta name=robots content='NOFOLLOW'>"
            "<meta name=description content='d'><meta name=keywords content='k'><meta property='og:title' content='O'>"
            "<meta property='article:tag' content='one'><meta property='article:tag' content='two'>")
    body = ("<nav><a href='menu'>m</a><a href='menu#part'>again</a></nav>" + PROSE
            + "<img src='data:image/png;base64,AA' data-src='/lazy.png'><a href='mailto:x@y.example'>x</a>"
            "<a href='javascript:void(0)'>x</a><a href='http://[broken'>x</a><a href='#top'>x</a>"
            "<footer><a href='https://other.example/out'>o</a><a href='/docs/page?p=2'>next</a></footer>")
    site = Site({"/docs/page": (200, HTML | {"x-robots-tag": "otherbot: noarchive, LocalResearchCrawler: noindex",
                                             "etag": '"v1"', "last-modified": "Mon, 01 Jun 2026 00:00:00 GMT"},
                                doc(body, head).encode())})
    page = await make(site).read(URL, ReadOptions(), scope=Scope())
    assert page.links == (SITE + "/docs/base/menu", "https://other.example/out", SITE + "/docs/page?p=2")
    assert page.images == (SITE + "/lazy.png",)
    assert page.canonical_url == SITE + "/docs/canon"
    assert page.robots_directives == {"noindex", "nofollow"}
    assert page.metadata["description"] == "d" and page.metadata["og:title"] == "O"
    assert page.metadata["article:tag"] == ["one", "two"] and page.metadata["language"] == "en"
    assert page.metadata["favicon"] == SITE + "/f.ico"
    assert page.validators.etag == '"v1"' and page.validators.last_modified.startswith("Mon")
    assert page.validators.content_sha256 == page.content_sha256
    assert page.status_code == 200 and not page.rendered and page.html is None and page.raw_html is None


def test_robots_directive_forms():
    assert robots_directives(["none"]) == {"noindex", "nofollow"}
    assert robots_directives(["max-snippet: 3, noarchive"], header=True) == {"noarchive"}
    assert robots_directives(["googlebot: noindex, nofollow"], header=True) == set()
    assert robots_directives(["<script>,   ,noindex"]) == {"noindex"}


async def test_link_flood_and_huge_values_are_bounded(make):
    body = PROSE + "".join(f"<a href='/docs/{i}'>.</a>" for i in range(25_000))
    head = f"<title>t</title><meta name=description content='{'x' * 50_000}'>"
    page = await make(Site({"/docs/page": doc(body, head)})).read(URL, ReadOptions())
    assert len(page.links) <= 20_000 and len(page.metadata["description"]) == 2000
    assert any("링크" in item for item in page.warnings)


async def test_korean_cp949_page(make):
    text = "<p>" + "한글로 쓴 안내 문서의 본문입니다. 크롤러가 읽어야 합니다. " * 30 + "</p><a href='/docs/다음'>다음</a>"
    raw = doc(text, "<meta charset=euc-kr><title>안내</title>").encode("cp949")
    page = await make(Site({"/docs/page": (200, {"content-type": "text/html"}, raw)})).read(
        URL, ReadOptions(raw_html=True, html=True))
    assert "한글로 쓴 안내" in page.markdown and page.metadata["title"] == "안내"
    assert page.links == (SITE + "/docs/%EB%8B%A4%EC%9D%8C",)
    assert "한글로 쓴" in page.raw_html and "한글로 쓴" in page.html


async def test_cleaned_html_drops_code_and_hidden_text(make):
    body = (PROSE + "<script>evil()</script><p hidden>secret</p><p style='display: none'>gone</p>"
            "<a href='x' onclick='y()'>l</a><a href='javascript:z()'>j</a><!-- note -->")
    page = await make(Site({"/docs/page": doc(body)})).read(URL, ReadOptions(html=True))
    for word in ("evil", "secret", "gone", "onclick", "javascript:", "note"):
        assert word not in page.html
    assert SITE + "/docs/x" in page.html


async def test_documents_are_read_and_not_offered_as_html(make):
    pdf = make_text_pdf(1, lambda n: "A readable report about measured results.")
    site = Site({"/docs/r.pdf": (200, {"content-type": "application/pdf"}, pdf),
                 "/docs/blank": (200, {"content-type": "application/pdf"}, make_blank_pdf(1)),
                 "/docs/bad": (200, {"content-type": "application/pdf"}, b"%PDF-1.7 broken"),
                 "/docs/bin": (200, {"content-type": "application/octet-stream"}, b"\x00\x01\x02" * 100)})
    reader = make(site, driver=Driver())
    page = await reader.read(SITE + "/docs/r.pdf", ReadOptions(mode="dynamic", screenshot="viewport", raw_html=True))
    assert "measured results" in page.markdown and page.content_type == "application/pdf"
    assert page.raw_html is None and page.screenshot_png is None and page.links == ()
    # Screenshot options do not turn a document without a suffix into a failure either.
    assert (await problem(reader, SITE + "/docs/blank", ReadOptions(wait_ms=1))).code == "empty"
    assert (await problem(reader, SITE + "/docs/bad")).code == "unsupported"
    assert (await problem(reader, SITE + "/docs/bin")).code == "unsupported"


# ---- Failures ------------------------------------------------------------------------------

def _status(code, **headers):
    return (code, HTML | headers, b"<html>no</html>")


@pytest.mark.parametrize("route,code,status,retryable", [
    (_status(404), "http_error", 404, False), (_status(403), "http_error", 403, False),
    (_status(410), "http_error", 410, False), (_status(401), "login", 401, False),
    (_status(402), "login", 402, False), (_status(408), "http_error", 408, True),
    (_status(425), "http_error", 425, True), (_status(429), "http_error", 429, True),
    (_status(500), "http_error", 500, True), (_status(503), "http_error", 503, True),
    (_status(304), "http_error", 304, False),
    (httpx.ReadTimeout("t"), "timeout", None, True), (httpx.ConnectError("reset"), "network", None, True),
    (httpx.RemoteProtocolError("cut"), "network", None, True),
    (RuntimeError("secret-detail"), "internal", None, False),
    ((302, {}, b""), "network", None, False),
    ((302, {"location": "/docs/page"}, b""), "network", None, False),
    ((200, HTML, b""), "empty", None, False),
    ((200, {"content-type": "image/png"}, PNG), "unsupported", None, False),
    ((200, HTML | {"content-encoding": "br"}, b"x"), "network", None, False),
    ((200, HTML | {"content-encoding": "gzip"}, gzip.compress(b"a" * 100_000)), "too_large", None, False),
    ((200, HTML, b"a" * 100_000), "too_large", None, False),
    (doc("<form><input type=password></form>", "<title>Sign in</title>").replace("article", "div"),
     "login", None, False),
    ("<html><head><title>Just a moment...</title></head><body><form id='challenge-form'></form></body></html>",
     "challenge", None, False),
])
async def test_failures_have_stable_codes_and_safe_korean_messages(make, route, code, status, retryable):
    found = await problem(make(Site({"/docs/page": route}), max_bytes=50_000))
    assert (found.code, found.status_code, found.retryable) == (code, status, retryable), str(found)
    assert any("가" <= char <= "힣" for char in str(found)) and "secret" not in str(found)


async def test_tls_dns_address_and_robots_failures(make):
    wrapped = httpx.ConnectError("x")
    wrapped.__cause__ = ssl.SSLCertVerificationError("bad")
    assert (await problem(make(Site({"/docs/page": wrapped})))).code == "tls"

    def resolving(error=None, addresses=()):
        async def resolve(host, port):
            if error:
                raise error
            return list(addresses)
        return resolve

    for resolver, code, retryable in (
            (resolving(socket.gaierror(socket.EAI_NONAME, "none")), "dns", False),
            (resolving(socket.gaierror(socket.EAI_AGAIN, "later")), "dns", True),
            (resolving(addresses=["127.0.0.1"]), "not_public", False),
            (resolving(addresses=["93.184.216.34", "10.0.0.1"]), "not_public", False)):
        found = await problem(make(Site(), resolver=resolver))
        assert (found.code, found.retryable) == (code, retryable)
    denied = Site({"/docs/page": doc()}, robots="User-agent: *\nDisallow: /docs\n")
    found = await problem(make(denied))
    assert (found.code, found.retryable) == ("robots_denied", False) and denied.paths() == []
    busy = Site({"/robots.txt": _status(503, **{"retry-after": "7"})})
    found = await problem(make(busy))
    assert (found.code, found.retryable, found.retry_after) == ("robots_denied", True, 7.0)
    paced = Site({"/docs/page": doc()}, robots="User-agent: *\nCrawl-delay: 500\n")
    found = await problem(make(paced))
    assert (found.code, found.retryable, found.retry_after) == ("timeout", True, pytest.approx(500, abs=1))


@pytest.mark.parametrize("url", ["ftp://site.example/a", "https://u:p@site.example/", "", "https://site.example:99999/"])
async def test_bad_urls(make, url):
    assert (await problem(make(Site()), url)).code == "unsupported"


@pytest.mark.parametrize("value,expected", [
    ("120", 120.0), ("0", 0.0), ("9" * 90, 3600.0), ("9" * 500, None), ("-5", None), ("soon", None), ("", None),
    (None, None), (formatdate(1000 + 60, usegmt=True), 60.0), (formatdate(10, usegmt=True), 0.0),
    (formatdate(10**9, usegmt=True), 3600.0), ("１２", None),
])
def test_retry_after(value, expected):
    assert parse_retry_after(value, now=1000) == expected


async def test_retry_after_reaches_the_problem(make):
    found = await problem(make(Site({"/docs/page": _status(429, **{"retry-after": "30"})})))
    assert found.retry_after == 30.0


# ---- Scope ---------------------------------------------------------------------------------

def _redirect(target, status=302):
    return (status, {"location": target}, b"")


@pytest.mark.parametrize("routes", [
    {"/docs/page": _redirect("/private/x")},
    {"/docs/page": _redirect("/docs/two"), "/docs/two": _redirect("https://other.example/docs")},
    {"/docs/page": _redirect("/private/x"), "/private/x": _redirect("/docs/back"), "/docs/back": doc()},
    {"/docs/page": "<html><head><meta http-equiv=refresh content='0; url=/private/x'></head><body></body></html>"},
])
async def test_no_hop_leaves_the_scope(make, routes):
    site = Site(routes | {"/private/x": routes.get("/private/x", doc())})
    found = await problem(make(site), scope=Scope())
    assert found.code == "out_of_scope"
    assert not any("private" in path or "other" in path for path in site.paths())


async def test_scope_allows_inside_redirects_and_robots_redirects(make):
    site = Site({"/robots.txt": _redirect("/r.txt"), "/r.txt": (200, {}, b""),
                 "/docs/page": _redirect("/docs/final"), "/docs/final": doc()})
    scope = Scope()
    page = await make(site).read(URL, ReadOptions(), scope=scope)
    assert page.final_url == SITE + "/docs/final" and SITE + "/docs/final" in scope.seen
    outside = await problem(make(site), SITE + "/private", scope=Scope())
    assert outside.code == "out_of_scope"


async def test_scope_error_fails_closed_and_outer_guard_still_works(make):
    class Broken:
        def reason(self, url):
            raise KeyError(url)

    site = Site({"/docs/page": doc()})
    assert (await problem(make(site), scope=Broken())).code == "out_of_scope"
    assert site.requests == []

    def refuse(url):
        raise CrawlerNetworkError("no", url=url, code="redirect_out_of_scope")

    with guard_redirects(refuse):
        found = await problem(make(Site({"/docs/page": _redirect("/docs/two")})))
    assert found.code == "out_of_scope"


# ---- Browser -------------------------------------------------------------------------------

SHELL = "<!doctype html><html><head><title>App</title></head><body><div id=root></div><script src=/a.js></script></body></html>"


@pytest.mark.parametrize("mode", ["static", "auto", "dynamic"])
async def test_https_only_page_is_read_and_rendered_at_its_checked_address(make, mode):
    start = URL.replace("https:", "http:")
    body = doc(PROSE + "<a href='next'>다음</a>")
    site = Site({"/docs/page": SHELL if mode == "auto" else body})
    sent = []

    async def reply(request):
        sent.append((request.url.scheme, request.url.path))
        if request.url.scheme == "http" and (mode != "auto" or request.url.path != "/robots.txt"):
            raise httpx.ReadError("reset")
        return await site(request)

    driver = Driver(body)
    reader = make(reply, driver=driver)
    page = await reader.read(start, ReadOptions(mode=mode))
    assert (page.url, page.final_url, page.links) == (start, URL, (SITE + "/docs/next",))
    assert page.rendered == (mode != "static")
    assert driver.renders == int(page.rendered)
    assert ("https", "/robots.txt") in sent
    assert sent.count(("http", "/docs/page")) == int(mode == "auto")


async def test_auto_mode_renders_and_reads_links_of_the_rendered_document(make):
    driver = Driver(doc(PROSE + "<nav><a href='/docs/made-by-script'>s</a></nav>"))
    site = Site({"/docs/page": (200, HTML | {"etag": '"shell"', "x-robots-tag": "noindex"}, SHELL.encode())})
    page = await make(site, driver=driver).read(URL, ReadOptions(raw_html=True), scope=Scope())
    assert page.rendered and page.links == (SITE + "/docs/made-by-script",)
    assert "id=root" in page.raw_html and page.robots_directives == {"noindex"}
    assert page.validators.etag is None     # the shell's tag cannot vouch for the rendered text


@pytest.mark.parametrize("driver_args", [
    {"navigate": (SITE + "/private/x",)},
    {"navigate": (SITE + "/private/x", SITE + "/docs/page")},
    {"final": SITE + "/private/x"},
])
async def test_browser_navigation_outside_scope_is_refused(make, driver_args):
    driver = Driver(**driver_args)
    reader = make(Site({"/docs/page": SHELL}), driver=driver)
    found = await problem(reader, options=ReadOptions(mode="dynamic"), scope=Scope())
    assert found.code == "out_of_scope"
    assert reader.service.archive.get(URL, 3600) is None
    if driver.reasons:
        assert driver.reasons[0] == "navigation_refused"


async def test_screenshot_and_missing_browser(make):
    driver = Driver(screenshot=Screenshot(png=PNG, width=1, height=1, full_page=False))
    site = Site({"/docs/page": doc()})
    page = await make(site, driver=driver).read(URL, ReadOptions(screenshot="viewport"))
    assert page.screenshot_png == PNG and page.rendered
    without = make(site)
    page = await without.read(URL, ReadOptions(screenshot="viewport", wait_ms=5))
    assert page.screenshot_png is None and any("브라우저" in item for item in page.warnings)
    assert (await problem(without, options=ReadOptions(mode="dynamic"))).code == "unsupported"
    assert (await problem(without, options=ReadOptions(wait_ms=10**9))).code == "unsupported"


# ---- Conditional reads and the cache -------------------------------------------------------

async def test_not_modified_and_servers_that_ignore_validators(make):
    def answer(request):
        if request.headers.get("if-none-match") == '"v1"':
            return (304, {"content-length": "999999999", "etag": '"v1"'}, b"")
        return (200, HTML | {"etag": '"v2"'}, doc().encode())

    site = Site({"/docs/page": answer, "/docs/plain": doc()})
    reader = make(site, max_bytes=100_000)
    old = Validators(etag='"v1"', last_modified="Mon, 01 Jun 2026 00:00:00 GMT", content_sha256="abc")
    page = await reader.read(URL, ReadOptions(max_age_seconds=3600), validators=old)
    assert page.not_modified and page.status_code == 304 and page.markdown == ""
    assert page.content_sha256 == "abc" and page.validators.etag == '"v1"'
    assert reader.service.archive.get(URL, 3600) is None
    assert site.requests[-1][1]["if-modified-since"] == old.last_modified
    page = await reader.read(URL, ReadOptions(), validators=Validators(etag='"old"'))
    assert not page.not_modified and page.validators.etag == '"v2"' and page.markdown
    page = await reader.read(SITE + "/docs/plain", ReadOptions(), validators=old)
    assert not page.not_modified and page.markdown
    # A header cannot be smuggled through a stored validator.
    await reader.read(URL, ReadOptions(), validators=Validators(etag='x\r\nCookie: a=1'))
    assert "if-none-match" not in site.requests[-1][1] and "cookie" not in site.requests[-1][1]


async def test_saved_copy_keeps_menu_links_and_an_old_scrape_is_read_again(make):
    site = Site({"/docs/page": doc("<nav><a href='/docs/menu'>m</a></nav>" + PROSE)})
    reader = make(site)
    options = ReadOptions(max_age_seconds=3600)
    await reader.service.scrape_url(URL)
    first = await reader.read(URL, options)
    assert SITE + "/docs/menu" in first.links and len(site.paths()) == 2
    again = await reader.read(URL, options)
    assert again.links == first.links and again.bytes_downloaded == 0 and len(site.paths()) == 2
    assert again.validators == first.validators
    scraped = await reader.service.scrape_url(URL)
    assert "crawl_read" not in scraped
    await reader.read(URL, ReadOptions())
    assert len(site.paths()) == 3


async def test_saved_copy_from_outside_the_scope_is_refused(make):
    site = Site({"/docs/page": _redirect("/private/x"), "/private/x": doc()})
    reader = make(site)
    await reader.read(URL, ReadOptions())
    found = await problem(reader, options=ReadOptions(max_age_seconds=3600), scope=Scope())
    assert found.code == "out_of_scope"


# ---- Time, cancellation, concurrency -------------------------------------------------------

async def _hang(request):
    await asyncio.sleep(30)


@pytest.mark.parametrize("seconds", [0.05, 0, -1, float("nan")])
async def test_timeout_covers_the_whole_read(make, seconds):
    found = await problem(make(Site({"/docs/page": _hang})), options=ReadOptions(timeout_seconds=seconds))
    assert found.code == "timeout" and found.retryable


async def test_timeout_during_rendering(make):
    reader = make(Site({"/docs/page": SHELL}), driver=Driver(delay=30))
    assert (await problem(reader, options=ReadOptions(timeout_seconds=0.2))).code == "timeout"


async def test_text_that_is_already_here_survives_a_rendering_that_takes_too_long(make):
    driver = Driver(doc("<p>Much more text.</p>" * 90), delay=30)
    reader = make(Site({"/docs/page": doc("<p>A short notice.</p><script src=/a.js></script>")}), driver=driver)
    found = await reader.read(URL, ReadOptions(timeout_seconds=10))
    assert driver.renders == 1 and "A short notice." in found.markdown and not found.rendered
    assert any("시간이 모자라" in warning for warning in found.warnings)


async def test_cancellation_is_not_swallowed_and_the_reader_still_works(make):
    started = asyncio.Event()

    async def slow(request):
        started.set()
        await asyncio.sleep(30)

    reader = make(Site({"/docs/page": slow, "/docs/ok": doc()}))
    task = asyncio.create_task(reader.read(URL, ReadOptions()))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert (await reader.read(SITE + "/docs/ok", ReadOptions())).markdown


async def test_concurrent_reads_keep_their_own_scope(make):
    site = Site({"/a/1": _redirect("/b/1"), "/b/1": doc(), "/docs/page": doc()})
    reader = make(site)
    wide, narrow = Scope(SITE), Scope(SITE + "/a")
    results = await asyncio.gather(
        reader.read(SITE + "/a/1", ReadOptions(), scope=wide),
        reader.read(SITE + "/a/1", ReadOptions(), scope=narrow),
        *(reader.read(URL, ReadOptions()) for _ in range(5)), return_exceptions=True)
    assert results[0].final_url == SITE + "/b/1"
    assert isinstance(results[1], ReadProblem) and results[1].code == "out_of_scope"
    assert all(item.markdown for item in results[2:])


async def test_a_read_that_others_keep_overtaking_still_returns_its_page(make, monkeypatch):
    site = Site({"/docs/page": doc()})
    reader = make(site)
    save, tries = reader.service._save_capture, []

    def overtaken(page, *, fetched_at):
        tries.append(fetched_at)
        save(page, fetched_at=fetched_at + 60)          # what a later read of the same address saves in the meantime
        return save(page, fetched_at=fetched_at)

    monkeypatch.setattr(reader.service, "_save_capture", overtaken)
    page = await reader.read(URL, ReadOptions())
    assert page.markdown.startswith("# Guide")
    assert len(tries) == 2 and site.paths().count("/docs/page") == 3
    assert reader.service.archive.get_stored(URL, 10**12)["markdown"] == page.markdown


async def test_crawl_delay_and_sitemaps(make):
    robots = "User-agent: *\nCrawl-delay: 2\nSitemap: https://site.example/s.xml\nSitemap: junk\n"
    site = Site(robots=robots)
    reader = make(site)
    assert await reader.crawl_delay(URL) == 2.0
    assert await reader.service.fetcher.robots_rules(URL) == (2.0, [SITE + "/s.xml"])
    assert len(site.requests) == 1
    assert await make(Site()).crawl_delay(URL) is None
    with pytest.raises(ReadProblem):
        await make(Site({"/robots.txt": _status(500)})).crawl_delay(URL)
