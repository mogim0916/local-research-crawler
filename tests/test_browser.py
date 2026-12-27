"""Optional browser rendering: policy, handoff to extraction, auto mode. No Chromium is started.

A scripted fake driver stands in for Playwright; it issues the same `gate.decide` calls a real
page's requests would, so the safety rules are exercised exactly where the real driver applies them.
"""

import asyncio
import sys
import time

import httpx
import pytest
from test_service import FakeFetcher

from local_crawler import browser as browser_module
from local_crawler.browser import (
    JS_SHELL_WARNING, BrowserRenderError, BrowserRenderer, BrowserUnavailable, PlaywrightDriver,
    RawRender, RenderGate, RenderLimits, RenderedPage, RequestInfo, _encode_for_extraction,
    _is_poll_or_analytics_url, _skip_frame_reason, annotate_rendered_page, browser_status,
    detect_challenge, discover_browser, js_shell_signals,
)
from local_crawler.config import Settings
from local_crawler.network import CrawlerNetworkError, SafeFetcher
from local_crawler.render_contract import CapturedFrame, RenderOptions, Screenshot
from local_crawler.service import CrawlerService

PUBLIC_IP = "93.184.216.34"
URL = "https://app.example/article"
ARTICLE = ("<p>" + "Rendered research prose with several sentences about the topic. " * 12 + "</p>")


def page_html(body=ARTICLE, title="Rendered article", head=""):
    return (f"<html><head><title>{title}</title>{head}</head>"
            f"<body><article><h1>{title}</h1>{body}</article></body></html>")


SHELL_HTML = ("<html><head><title>App</title></head><body><div id=\"root\"></div>"
              "<noscript>You need to enable JavaScript to run this app.</noscript>"
              "<script src=\"/a.js\"></script></body></html>")


class RenderFetcher(FakeFetcher):
    """FakeFetcher plus the two public checks the renderer calls."""

    def __init__(self):
        super().__init__()
        self.robots_calls: list[str] = []
        self.robots_refused: set[str] = set()
        self.private_hosts: set[str] = set()

    async def check_robots(self, url):
        self.robots_calls.append(url)
        if url in self.robots_refused:
            raise CrawlerNetworkError("robots.txt disallows this URL.", url=url)

    async def assert_public_host(self, url):
        if httpx.URL(url).host in self.private_hosts:
            raise CrawlerNetworkError("Blocked non-public destination.", url=url)


class FakeDriver:
    def __init__(self, script=None, *, html=None, status=200, headers=None, settled=True):
        self.script = script
        self.html = html if html is not None else page_html()
        self.status, self.headers, self.settled = status, headers or {}, settled
        self.renders = 0
        self.active = 0
        self.max_active = 0
        self.closed = False
        self.gates: list[RenderGate] = []

    async def render(self, url, gate, limits):
        self.renders += 1
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        self.gates.append(gate)
        try:
            if self.script:
                await self.script(url, gate, limits)
            html = self.html(url) if callable(self.html) else self.html
            return RawRender(html=html, final_url=url, status=self.status,
                             headers=self.headers, settled=self.settled)
        finally:
            self.active -= 1

    async def close(self):
        self.closed = True


def make_service(tmp_path, driver=None, *, browser=True, fetcher=None):
    inbox = tmp_path / "inbox"
    inbox.mkdir(exist_ok=True)
    fetcher = fetcher or RenderFetcher()
    created = []

    def factory():
        created.append(driver)
        return driver

    service = CrawlerService(
        Settings(db_path=tmp_path / "archive.db", document_root=inbox, browser=browser),
        fetcher=fetcher, browser_driver_factory=factory)
    return service, fetcher, created


# ---- settings ---------------------------------------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    ("", False), ("off", False), ("OFF", False), ("0", False), ("on", True), (" On ", True),
    ("true", True), ("1", True),
])
def test_browser_setting_parsing(raw, expected):
    assert Settings._browser_from_env(raw) is expected


def test_browser_setting_rejects_unknown_value():
    with pytest.raises(ValueError, match="CRAWLER_BROWSER"):
        Settings._browser_from_env("maybe")


def test_browser_is_off_by_default_and_read_from_env(monkeypatch, tmp_path):
    assert Settings().browser is False and Settings().browser_executable == ""
    monkeypatch.chdir(tmp_path)  # no .env here
    monkeypatch.delenv("CRAWLER_BROWSER", raising=False)
    assert Settings.from_env().browser is False
    monkeypatch.setenv("CRAWLER_BROWSER", "on")
    monkeypatch.setenv("CRAWLER_BROWSER_EXECUTABLE", " C:/chrome.exe ")
    settings = Settings.from_env()
    assert settings.browser is True and settings.browser_executable == "C:/chrome.exe"


def test_browser_status_never_launches(tmp_path):
    exe = tmp_path / "chrome"
    exe.write_bytes(b"x")
    status = browser_status(Settings(browser=True, browser_executable=str(exe)))
    assert status["enabled"] is True and status["executable_found"] is True
    assert browser_status(Settings())["executable_found"] is None


# ---- disabled / unavailable ---------------------------------------------------------------

async def test_dynamic_mode_when_disabled_explains_how_to_enable(tmp_path):
    driver = FakeDriver()
    service, fetcher, created = make_service(tmp_path, driver, browser=False)
    with pytest.raises(BrowserUnavailable, match="CRAWLER_BROWSER=auto") as caught:
        await service.scrape_url(URL, mode="dynamic")
    assert "playwright install chromium" in str(caught.value)
    assert fetcher.calls == [] and fetcher.robots_calls == [] and created == []
    assert service.archive.get(URL, 3600) is None


async def test_dynamic_mode_when_chromium_cannot_start_is_a_clear_error(tmp_path):
    class Broken(FakeDriver):
        async def render(self, url, gate, limits):
            raise BrowserUnavailable("Chromium을 시작하지 못했습니다. 설치: ...")

    service, fetcher, _ = make_service(tmp_path, Broken())
    with pytest.raises(BrowserUnavailable, match="Chromium"):
        await service.scrape_url(URL, mode="dynamic")
    assert service.archive.get(URL, 3600) is None


async def test_playwright_driver_without_playwright_installed(monkeypatch):
    monkeypatch.setitem(sys.modules, "playwright", None)
    monkeypatch.setitem(sys.modules, "playwright.async_api", None)
    driver = PlaywrightDriver()
    with pytest.raises(BrowserUnavailable, match=r"Playwright.*pip install"):
        await driver.render(URL, RenderGate(URL, RenderLimits(), check_public=_ok, check_robots=_ok),
                            RenderLimits())
    await driver.close()


async def test_playwright_driver_missing_executable(monkeypatch, tmp_path):
    fake = type(sys)("playwright.async_api")
    fake.async_playwright = lambda: pytest.fail("must not start Playwright")
    monkeypatch.setitem(sys.modules, "playwright", type(sys)("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.async_api", fake)
    driver = PlaywrightDriver(executable_path=str(tmp_path / "missing-chrome"))
    with pytest.raises(BrowserUnavailable, match="CRAWLER_BROWSER_EXECUTABLE"):
        await driver.version()


async def _ok(url):
    return None


# ---- robots and addresses -----------------------------------------------------------------

async def test_robots_refusal_stops_before_any_browser_starts(tmp_path):
    driver = FakeDriver()
    service, fetcher, created = make_service(tmp_path, driver)
    fetcher.robots_refused.add(URL)
    with pytest.raises(CrawlerNetworkError, match="robots.txt"):
        await service.scrape_url(URL, mode="dynamic")
    assert created == [] and driver.renders == 0
    assert service.archive.get(URL, 3600) is None


async def test_robots_is_checked_with_the_page_url_first(tmp_path):
    driver = FakeDriver()
    service, fetcher, _ = make_service(tmp_path, driver)
    await service.scrape_url(URL + "?utm_source=x#frag", mode="dynamic")
    assert fetcher.robots_calls == [URL]
    assert fetcher.calls == []  # the page itself is never fetched by the static fetcher


@pytest.fixture
def real_fetcher():
    table = {
        "public.test": [PUBLIC_IP], "app.example": [PUBLIC_IP], "loop.test": ["127.0.0.1"], "lan.test": ["192.168.1.5"],
        "mixed.test": [PUBLIC_IP, "10.0.0.5"], "meta.test": ["169.254.169.254"],
        "v6loop.test": ["::1"], "empty.test": [],
    }

    async def resolver(host, port):
        if host in table:
            return table[host]
        return [host]  # IP literals resolve to themselves

    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(404)

    fetcher = SafeFetcher(transport=httpx.MockTransport(handler), resolver=resolver, interval=0)
    fetcher.seen_requests = requests
    return fetcher


def gate_for(fetcher, start=URL, limits=None, robots=_ok, **options):
    return RenderGate(start, limits or RenderLimits(), check_public=fetcher.assert_public_host,
                      check_robots=robots, **options)


@pytest.mark.parametrize("url", [
    "http://loop.test/a", "https://lan.test/", "http://mixed.test/", "http://meta.test/latest",
    "http://127.0.0.1:8765/mcp/", "http://[::1]/", "http://10.1.2.3/", "http://169.254.169.254/",
    "http://v6loop.test/", "http://empty.test/", "http://0.0.0.0/",
])
async def test_private_loopback_and_unresolvable_subrequests_are_blocked(real_fetcher, url):
    gate = gate_for(real_fetcher)
    assert await gate.decide(RequestInfo(url, "xhr")) == "non_public"
    assert gate.blocked["non_public"] == 1 and gate.allowed == 1  # counted, never sent
    assert real_fetcher.seen_requests == []


@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "ftp://public.test/x", "ws://public.test/socket", "wss://public.test/s",
    "data:text/html,hi", "blob:https://public.test/uuid", "chrome://settings", "javascript:alert(1)",
    "about:blank", "https://user:pw@public.test/",
])
async def test_non_http_schemes_and_credentials_are_blocked(real_fetcher, url):
    gate = gate_for(real_fetcher)
    assert await gate.decide(RequestInfo(url, "fetch")) in {"scheme", "invalid_url"}
    assert gate.allowed == 0


async def test_public_subrequests_are_allowed_and_resolution_is_shared_per_host(real_fetcher):
    calls = []
    original = real_fetcher._resolver

    async def counting(host, port):
        calls.append(host)
        return await original(host, port)

    real_fetcher._resolver = counting
    gate = gate_for(real_fetcher)
    results = await asyncio.gather(*(gate.decide(RequestInfo(f"https://public.test/a{i}.js", "script"))
                                     for i in range(5)))
    assert results == [None] * 5
    assert calls == ["public.test"]


@pytest.mark.parametrize("rtype", ["image", "media", "font"])
async def test_images_media_and_fonts_are_not_fetched(real_fetcher, rtype):
    gate = gate_for(real_fetcher)
    assert await gate.decide(RequestInfo("https://public.test/x.bin", rtype)) == "resource_type"
    assert gate.allowed == 0


async def test_scripts_stylesheets_and_xhr_are_allowed(real_fetcher):
    gate = gate_for(real_fetcher)
    for rtype in ("script", "stylesheet", "xhr", "fetch"):
        assert await gate.decide(RequestInfo("https://public.test/r", rtype)) is None


async def test_iframes_popups_and_unsafe_methods_are_refused(real_fetcher):
    gate = gate_for(real_fetcher)
    assert await gate.decide(RequestInfo("https://public.test/frame", "document")) == "subframe"
    assert await gate.decide(RequestInfo("https://public.test/api", "xhr", "DELETE")) == "method"
    assert await gate.decide(RequestInfo("https://public.test/api", "xhr", "POST")) is None
    assert await gate.decide(RequestInfo("https://public.test/", "document",
                                         is_main_navigation=True)) is None


async def test_main_navigation_redirect_is_rechecked_against_robots(real_fetcher):
    seen = []

    async def robots(url):
        seen.append(url)
        if "private-area" in url:
            raise CrawlerNetworkError("robots.txt disallows this URL.", url=url)

    gate = gate_for(real_fetcher, robots=robots)
    start = RequestInfo(URL, "document", is_main_navigation=True)
    assert await gate.decide(start) is None
    assert seen == []  # the page URL was checked by the renderer, not twice
    assert await gate.decide(RequestInfo("https://public.test/ok", "document",
                                         is_main_navigation=True)) is None
    assert await gate.decide(RequestInfo("https://public.test/private-area", "document",
                                         is_main_navigation=True)) == "navigation_refused"
    assert "robots.txt" in gate.main_block


async def test_request_count_cap(real_fetcher):
    gate = gate_for(real_fetcher, limits=RenderLimits(max_requests=3))
    results = [await gate.decide(RequestInfo(f"https://public.test/{i}.js", "script"))
               for i in range(5)]
    assert results == [None, None, None, "request_cap", "request_cap"]
    assert gate.summary()["limits_hit"] == ["request_cap"] and gate.summary()["requests"] == 3


async def test_response_byte_caps_stop_the_render(real_fetcher):
    gate = gate_for(real_fetcher, limits=RenderLimits(max_response_bytes=1000, max_total_bytes=1500))
    gate.add_response_bytes(900)
    assert gate.stop_reason is None
    gate.add_response_bytes(700)  # total 1600
    assert gate.stop_reason == "total_bytes" and gate.stopped.is_set()
    assert await gate.decide(RequestInfo("https://public.test/more.js", "script")) == "stopped"
    single = gate_for(real_fetcher, limits=RenderLimits(max_response_bytes=1000))
    single.check_declared_size(5000)
    assert single.stop_reason == "response_bytes"


async def test_runaway_request_loops_are_cut_off(real_fetcher):
    gate = gate_for(real_fetcher, limits=RenderLimits(max_decisions=10, max_requests=1000))
    reasons = [await gate.decide(RequestInfo("https://public.test/x.png", "image")) for _ in range(12)]
    assert reasons[:10] == ["resource_type"] * 10 and reasons[10] == "request_cap"
    assert gate.stop_reason == "request_cap"


# ---- renderer: time, concurrency, challenges ------------------------------------------------

def renderer_for(fetcher, driver, **limits):
    created = []

    def factory():
        created.append(driver)
        return driver

    renderer = BrowserRenderer(Settings(browser=True), fetcher, driver_factory=factory,
                               limits=RenderLimits(**limits) if limits else None)
    return renderer, created


async def test_wall_clock_cap_cancels_a_stuck_page():
    cancelled = []

    async def stuck(url, gate, limits):
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    renderer, _ = renderer_for(RenderFetcher(), FakeDriver(stuck), navigation_seconds=0.05,
                               settle_seconds=0.02, grace_seconds=0.03)
    with pytest.raises(BrowserRenderError, match="한도"):
        await renderer.render(URL)
    assert cancelled == [True]


async def test_default_concurrency_is_three_and_configurable():
    async def slow(url, gate, limits):
        await asyncio.sleep(0.05)

    driver = FakeDriver(slow)
    renderer, _ = renderer_for(RenderFetcher(), driver)
    await asyncio.gather(*(renderer.render(f"https://host{i}.example/") for i in range(6)))
    assert driver.renders == 6 and driver.max_active == 3

    serial_driver = FakeDriver(slow)
    serial = BrowserRenderer(Settings(browser=True), RenderFetcher(),
                             driver_factory=lambda: serial_driver, concurrency=1)
    await asyncio.gather(*(serial.render(f"https://host{i}.example/") for i in range(4)))
    assert serial_driver.renders == 4 and serial_driver.max_active == 1


async def test_driver_is_started_lazily_once_and_closed_by_aclose(tmp_path):
    driver = FakeDriver()
    service, _, created = make_service(tmp_path, driver)
    assert created == []
    await service.scrape_url(URL, mode="dynamic", ttl_hours=0)
    await service.scrape_url(URL + "2", mode="dynamic", ttl_hours=0)
    assert created == [driver] and driver.renders == 2 and not driver.closed
    await service.aclose()
    assert driver.closed and service.fetcher.closed
    with pytest.raises(BrowserUnavailable):
        await service.browser.render(URL)


async def test_aclose_without_any_render_does_not_start_a_browser(tmp_path):
    service, _, created = make_service(tmp_path, FakeDriver())
    await service.aclose()
    assert created == []


async def test_unexpected_driver_failure_does_not_leak_raw_text():
    async def boom(url, gate, limits):
        raise RuntimeError("Target closed at C:\\secret\\path call log: token=abc")

    renderer, _ = renderer_for(RenderFetcher(), FakeDriver(boom))
    with pytest.raises(BrowserRenderError) as caught:
        await renderer.render(URL)
    assert "secret" not in str(caught.value) and "token" not in str(caught.value)


async def test_refused_main_navigation_reports_the_reason():
    async def redirect_to_forbidden(url, gate, limits):
        await gate.decide(RequestInfo(URL, "document", is_main_navigation=True))
        fetcher.robots_refused.add("https://app.example/login")
        assert await gate.decide(RequestInfo("https://app.example/login", "document",
                                             is_main_navigation=True)) == "navigation_refused"
        raise BrowserRenderError("브라우저가 페이지를 열지 못했습니다.")

    fetcher = RenderFetcher()
    renderer, _ = renderer_for(fetcher, FakeDriver(redirect_to_forbidden))
    with pytest.raises(BrowserRenderError, match="robots.txt disallows"):
        await renderer.render(URL)


CF = '<script src="/cdn-cgi/challenge-platform/h/b/orchestrate/chl_page/v1"></script>'
IMPERVA = '<script src="/_Incapsula_Resource?SWJIYLWA=1a2b"></script>'      # on every page that Imperva protects
IMPERVA_PAGE = ('<iframe id="main-iframe" src="/_Incapsula_Resource?SWUDNSAI=31&amp;incident_id=1-2">'
                "Request unsuccessful. Incident ID: 1-2</iframe>")


@pytest.mark.parametrize("html,status,headers", [
    ("<html><head><title>Just a moment...</title>" + CF + "</head><body>Checking</body></html>", 403, {}),
    ("<html><head><title>Just a moment...</title></head><body>wait</body></html>", 200, {}),
    ("<html><head><title>x</title></head><body>hi</body></html>", 403, {"CF-Mitigated": "challenge"}),
    ("<html><body><form id=\"challenge-form\"></form>" + CF + "</body></html>", 503, {}),
    ("<html><body><div class=\"g-recaptcha\"></div><p>Please verify</p></body></html>", 200, {}),
    ("<html><head>" + IMPERVA + "</head><body>" + IMPERVA_PAGE + "</body></html>", 200, {}),
])
async def test_bot_challenges_stop_the_render_and_are_never_solved(html, status, headers):
    driver = FakeDriver(html=html, status=status, headers=headers)
    renderer, _ = renderer_for(RenderFetcher(), driver)
    with pytest.raises(BrowserRenderError, match="우회하지 않습니다"):
        await renderer.render(URL)
    assert driver.renders == 1  # no retry, no second attempt


async def test_http_403_and_429_are_reported_not_retried_or_bypassed():
    for status in (403, 429):
        driver = FakeDriver(html="<html><body>Forbidden</body></html>", status=status)
        renderer, _ = renderer_for(RenderFetcher(), driver)
        with pytest.raises(BrowserRenderError, match=f"HTTP {status}"):
            await renderer.render(URL)
        assert driver.renders == 1


def test_ordinary_pages_with_bot_management_scripts_or_captcha_forms_are_not_challenges():
    long_text = "word " * 800
    html = page_html(long_text, head=CF) + '<div class="g-recaptcha"></div>'
    assert detect_challenge(html, 200, {}) is None
    assert detect_challenge(page_html(long_text, title="Just a moment of silence"), 200, {}) is None
    assert detect_challenge("<html><head>" + IMPERVA + "</head><body><p>Short page.</p></body></html>", 200, {}) is None
    assert detect_challenge(page_html(long_text) + IMPERVA_PAGE, 200, {}) is None


# ---- extraction handoff -----------------------------------------------------------------------

async def test_rendered_html_goes_through_the_normal_extraction_and_archive(tmp_path):
    seen = {}

    async def script(url, gate, limits):
        seen["decisions"] = [
            await gate.decide(RequestInfo("https://app.example/app.js", "script")),
            await gate.decide(RequestInfo("https://app.example/logo.png", "image")),
            await gate.decide(RequestInfo("http://127.0.0.1/admin", "xhr")),
        ]
        fetcher.private_hosts.add("127.0.0.1")

    driver = FakeDriver(script)
    service, fetcher, _ = make_service(tmp_path, driver)
    fetcher.private_hosts.add("127.0.0.1")
    page = await service.scrape_url(URL, mode="dynamic")
    assert seen["decisions"] == [None, "resource_type", "non_public"]
    assert page["engine"].endswith("+chromium") and page["rendering"] == "browser"
    assert page["render"]["blocked"] == {"resource_type": 1, "non_public": 1}
    assert page["render"]["requests"] == 2 and page["render"]["limits_hit"] == []
    assert "Rendered research prose" in page["markdown"]
    assert any("JavaScript를 실행" in w for w in page["warnings"])
    assert any("non_public 1건" in w for w in page["warnings"])
    assert page["quality"]["rendering"] == "browser" and page["quality"]["status"] == "extracted"
    assert page["final_url"] == URL and page["cached"] is False
    stored = service.archive.get(URL, 3600)
    assert stored["rendering"] == "browser" and stored["markdown"] == page["markdown"]


async def test_limits_hit_or_unsettled_render_is_flagged_for_review(tmp_path):
    async def script(url, gate, limits):
        for _ in range(6):  # each under the per-response cap, together over the total cap
            gate.add_response_bytes(limits.max_response_bytes - 1)

    service, _, _ = make_service(tmp_path, FakeDriver(script))
    page = await service.scrape_url(URL, mode="dynamic")
    assert page["render"]["limits_hit"] == ["total_bytes"]
    assert page["quality"]["status"] == "needs_review"
    assert any("total_bytes" in w for w in page["warnings"])

    other = tmp_path / "unsettled"
    other.mkdir()
    service, _, _ = make_service(other, FakeDriver(settled=False))
    page = await service.scrape_url(URL, mode="dynamic")
    assert page["render"]["settled"] is False and page["quality"]["status"] == "needs_review"


async def test_rendered_interstitial_is_still_caught_by_the_extractor(tmp_path):
    driver = FakeDriver(html="<html><head><title>Access Denied</title></head><body>No.</body></html>")
    service, _, _ = make_service(tmp_path, driver)
    with pytest.raises(ValueError, match="challenge/access-denied"):
        await service.scrape_url(URL, mode="dynamic")
    assert service.archive.get(URL, 3600) is None


async def test_empty_rendered_page_is_not_archived(tmp_path):
    driver = FakeDriver(html="<html><head><title>x</title></head><body><div id=root></div></body></html>")
    service, _, _ = make_service(tmp_path, driver)
    with pytest.raises(ValueError, match="본문"):
        await service.scrape_url(URL, mode="dynamic")
    assert service.archive.get(URL, 3600) is None


async def test_declared_charset_text_survives_the_handoff(tmp_path):
    body = "<p>" + "Größe und 한국어 문장 테스트입니다. " * 25 + "</p>"
    html = page_html(body, head='<meta charset="iso-8859-1">')
    service, _, _ = make_service(tmp_path, FakeDriver(html=html))
    page = await service.scrape_url(URL, mode="dynamic")
    assert "Größe" in page["markdown"] and "한국어 문장 테스트입니다" in page["markdown"]


def test_encode_for_extraction_keeps_unrepresentable_characters():
    data = _encode_for_extraction('<meta charset="iso-8859-1"><p>ü 한</p>')
    assert b"&#54620;" in data and "ü".encode("latin-1") in data
    assert _encode_for_extraction("<p>한</p>") == "<p>한</p>".encode("utf-8")
    assert _encode_for_extraction('<meta charset="no-such-codec"><p>한</p>').endswith("한</p>".encode())


async def test_dynamic_mode_ignores_a_static_capture_but_reuses_a_rendered_one(tmp_path):
    driver = FakeDriver()
    service, fetcher, _ = make_service(tmp_path, driver)
    fetcher.add(URL, page_html("<p>Static copy " + "text " * 120 + "</p>", title="Static").encode())
    static = await service.scrape_url(URL, mode="static")
    assert "rendering" not in static
    rendered = await service.scrape_url(URL, mode="dynamic")
    assert rendered["rendering"] == "browser" and driver.renders == 1
    again = await service.scrape_url(URL, mode="dynamic")
    assert again["cached"] is True and driver.renders == 1


async def test_dynamic_mode_rejects_crawl_scopes(tmp_path):
    service, _, created = make_service(tmp_path, FakeDriver())
    with pytest.raises(ValueError, match="does not support"):
        await service._scrape(URL, "dynamic", 24, scope_prefix="https://app.example/")
    assert created == []


# ---- auto mode ------------------------------------------------------------------------------

def shell_service(tmp_path, driver=None, *, browser=True, static=SHELL_HTML):
    driver = driver or FakeDriver(html=page_html(title="Hydrated app"))
    service, fetcher, created = make_service(tmp_path, driver, browser=browser)
    fetcher.add(URL, static.encode() if isinstance(static, str) else static)
    return service, fetcher, driver


async def test_auto_retries_a_js_shell_once_with_the_browser(tmp_path):
    service, fetcher, driver = shell_service(tmp_path)
    page = await service.scrape_url(URL, mode="auto")
    assert page["rendering"] == "browser" and driver.renders == 1 and len(fetcher.calls) == 1
    assert page["render"]["static_chars"] < 500
    assert any("브라우저 렌더링 후" in w for w in page["warnings"])
    assert page["title"] == "Hydrated app" and page["final_url"] == URL
    assert service.archive.get(URL, 3600)["rendering"] == "browser"


async def test_auto_does_not_use_the_browser_when_it_is_off(tmp_path):
    shell = SHELL_HTML.replace("<div id=\"root\"></div>", "<div id=\"root\"></div><p>Loading menu items here.</p>")
    service, fetcher, driver = shell_service(tmp_path, browser=False, static=shell)
    page = await service.scrape_url(URL, mode="auto")
    assert driver.renders == 0 and "rendering" not in page
    assert JS_SHELL_WARNING in page["warnings"]


async def test_auto_empty_shell_with_browser_off_says_why_nothing_was_saved(tmp_path):
    service, _, driver = shell_service(tmp_path, browser=False)
    with pytest.raises(ValueError, match="CRAWLER_BROWSER=on"):
        await service.scrape_url(URL, mode="auto")
    assert driver.renders == 0 and service.archive.get(URL, 3600) is None


async def test_auto_leaves_long_or_signal_free_pages_alone(tmp_path):
    long_shell = SHELL_HTML.replace("<div id=\"root\"></div>", "<div id=\"root\"></div>" + ARTICLE * 3)
    service, _, driver = shell_service(tmp_path, static=long_shell)
    page = await service.scrape_url(URL, mode="auto")
    assert driver.renders == 0 and "rendering" not in page

    short = "<html><head><title>Note</title></head><body><article><p>" + "Short note. " * 5 + "</p></article></body></html>"
    other = tmp_path / "short"
    other.mkdir()
    service, _, driver = shell_service(other, static=short)
    page = await service.scrape_url(URL, mode="auto")
    assert driver.renders == 0 and "rendering" not in page


async def test_static_mode_never_uses_the_browser(tmp_path):
    shell = SHELL_HTML.replace("<div id=\"root\"></div>", "<div id=\"root\"></div><p>Loading menu items here.</p>")
    service, _, driver = shell_service(tmp_path, static=shell)
    page = await service.scrape_url(URL, mode="static")
    assert driver.renders == 0 and "rendering" not in page and JS_SHELL_WARNING not in page["warnings"]


@pytest.mark.parametrize("status", [403, 429])
async def test_auto_never_uses_the_browser_to_get_around_http_errors(tmp_path, status):
    driver = FakeDriver()
    service, fetcher, _ = make_service(tmp_path, driver)
    fetcher.responses[URL] = CrawlerNetworkError(f"HTTP {status} while fetching resource.",
                                                 url=URL, status_code=status)
    with pytest.raises(CrawlerNetworkError, match=str(status)):
        await service.scrape_url(URL, mode="auto")
    assert driver.renders == 0 and fetcher.robots_calls == []


async def test_auto_never_uses_the_browser_to_get_around_robots(tmp_path):
    driver = FakeDriver()
    service, fetcher, _ = make_service(tmp_path, driver)
    fetcher.responses[URL] = CrawlerNetworkError("robots.txt disallows this URL.", url=URL)
    with pytest.raises(CrawlerNetworkError, match="robots"):
        await service.scrape_url(URL, mode="auto")
    assert driver.renders == 0 and fetcher.robots_calls == []


async def test_auto_never_uses_the_browser_after_a_static_challenge_page(tmp_path):
    challenge = ("<html><head><title>Just a moment...</title></head><body><form id=\"challenge-form\">"
                 + CF + "</form>Checking your browser</body></html>")
    service, _, driver = shell_service(tmp_path, static=challenge)
    with pytest.raises(ValueError, match="bot challenge"):
        await service.scrape_url(URL, mode="auto")
    assert driver.renders == 0


async def test_auto_keeps_the_static_page_when_the_browser_fails(tmp_path):
    shell = SHELL_HTML.replace("<div id=\"root\"></div>", "<div id=\"root\"></div><p>Loading menu items here.</p>")
    driver = FakeDriver(html="<html><head><title>Just a moment...</title></head><body>wait</body></html>")
    service, _, _ = shell_service(tmp_path, driver, static=shell)
    page = await service.scrape_url(URL, mode="auto")
    assert page["rendering"] == "static" and "Loading menu items" in page["markdown"]
    assert any("재시도에 실패" in w and "우회하지 않습니다" in w for w in page["warnings"])


async def test_auto_keeps_the_static_page_when_rendering_adds_nothing(tmp_path):
    shell = SHELL_HTML.replace("<div id=\"root\"></div>", "<div id=\"root\"></div><p>Loading menu items here.</p>")
    driver = FakeDriver(html=page_html("<p>tiny</p>", title="Still tiny"))
    service, _, _ = shell_service(tmp_path, driver, static=shell)
    page = await service.scrape_url(URL, mode="auto")
    assert page["rendering"] == "static" and driver.renders == 1
    assert any("본문이 늘지 않아" in w for w in page["warnings"])


async def test_auto_inside_a_crawl_scope_never_starts_a_browser(tmp_path):
    service, _, driver = shell_service(tmp_path)
    with pytest.raises(ValueError, match="본문"):
        await service._scrape(URL, "auto", 24, scope_prefix="https://app.example/")
    assert driver.renders == 0


async def test_auto_missing_playwright_degrades_to_the_static_result(tmp_path):
    class Unavailable(FakeDriver):
        async def render(self, url, gate, limits):
            raise BrowserUnavailable("Playwright가 설치되어 있지 않습니다.")

    shell = SHELL_HTML.replace("<div id=\"root\"></div>", "<div id=\"root\"></div><p>Loading menu items here.</p>")
    service, _, _ = shell_service(tmp_path, Unavailable(), static=shell)
    page = await service.scrape_url(URL, mode="auto")
    assert page["rendering"] == "static" and any("Playwright" in w for w in page["warnings"])


# ---- JS-shell signals --------------------------------------------------------------------------

@pytest.mark.parametrize("html,expected", [
    (SHELL_HTML, {"javascript_required_notice", "empty_app_root"}),
    ('<html><body><div id="__next"></div></body></html>', {"empty_app_root"}),
    ('<html><body><app-root></app-root></body></html>', {"empty_app_root"}),
    ('<html><body><p>Please enable JavaScript to view this page.</p></body></html>',
     {"javascript_required_notice"}),
    ('<html><body><noscript>이 사이트는 자바스크립트가 필요합니다</noscript></body></html>',
     {"javascript_required_notice"}),
    ('<html><body><div class="x"></div><script src="a.js"></script><script src="b.js"></script>'
     '<script src="c.js"></script></body></html>', {"script_heavy_empty_body"}),
    ('<html><body><div id="app"><p>' + "Server rendered text. " * 5 + '</p></div></body></html>', set()),
    ("<html><body><p>Plain short page.</p></body></html>", set()),
    ("", set()),
])
def test_js_shell_signals(html, expected):
    assert set(js_shell_signals(html)) == expected


# ---- the fetcher's public wrappers -----------------------------------------------------------------

def robots_fetcher(robots_body, resolver_table=None, status=200):
    table = resolver_table or {}

    async def resolver(host, port):
        return table.get(host, [PUBLIC_IP])

    seen = []

    def handler(request):
        seen.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(status, text=robots_body)
        return httpx.Response(200, text="page")

    return SafeFetcher(transport=httpx.MockTransport(handler), resolver=resolver, interval=0), seen


@pytest.mark.parametrize("kind", ["script", "stylesheet", "xhr", "fetch", "other"])
async def test_strict_robots_cover_resources_without_refusing_the_main_document(kind):
    fetcher, seen = robots_fetcher("User-agent: *\nDisallow: /locked/\nAllow: /locked/public/\n")
    async with fetcher:
        gate = gate_for(fetcher, robots=fetcher.check_robots)
        assert not await gate.decide(RequestInfo("https://app.example/locked/data?q=1", kind))
        assert not seen, "by default only the page, its navigations and frames"
        gate = gate_for(fetcher, robots=fetcher.check_robots, robots_for_all=True)
        gate.allow_writes = True
        for method in ("GET", "POST"):
            assert not await gate.decide(RequestInfo("https://app.example/locked/public/a", kind, method))
            reason = await gate.decide(RequestInfo("https://app.example/locked/data?q=1", kind, method))
            assert reason == "resource_robots"
    assert seen == ["/robots.txt"]
    assert gate.blocked == {"resource_robots": 2} and not gate.main_block and not gate.approved_urls


async def test_resource_policy_unavailable_does_not_disclose_the_url():
    fetcher, _ = robots_fetcher("", status=503)
    async with fetcher:
        gate = gate_for(fetcher, robots=fetcher.check_robots, robots_for_all=True)
        gate.private = True
        assert await gate.decide(RequestInfo("https://public.test/data?private=id", "xhr")) == "resource_robots"
    assert "private" not in str(gate.summary()) and not gate.main_block


async def test_check_robots_uses_the_products_rules_without_fetching_the_page():
    fetcher, seen = robots_fetcher("User-agent: *\nDisallow: /private/\n")
    async with fetcher:
        await fetcher.check_robots("https://site.example/public/page")
        with pytest.raises(CrawlerNetworkError, match="robots.txt disallows"):
            await fetcher.check_robots("https://site.example/private/page")
    assert set(seen) == {"/robots.txt"}


async def test_check_robots_is_fail_closed_and_checks_addresses():
    fetcher, seen = robots_fetcher("", status=500)
    async with fetcher:
        with pytest.raises(CrawlerNetworkError, match="robots.txt unavailable"):
            await fetcher.check_robots("https://site.example/a")
    fetcher, seen = robots_fetcher("", {"internal.test": ["10.0.0.9"]})
    async with fetcher:
        with pytest.raises(CrawlerNetworkError, match="non-public"):
            await fetcher.check_robots("https://internal.test/a")
        with pytest.raises(CrawlerNetworkError, match="non-public"):
            await fetcher.assert_public_host("https://internal.test/a")
        await fetcher.assert_public_host("https://site.example/a")
    assert seen == []


async def test_public_wrappers_refuse_after_close():
    fetcher, _ = robots_fetcher("")
    await fetcher.aclose()
    with pytest.raises(CrawlerNetworkError, match="closed"):
        await fetcher.check_robots("https://site.example/")
    with pytest.raises(CrawlerNetworkError, match="closed"):
        await fetcher.assert_public_host("https://site.example/")


def test_module_exposes_only_documented_limits():
    limits = RenderLimits()
    assert limits.max_requests == 300 and limits.navigation_seconds == 20.0
    assert limits.settle_seconds == 10.0 and limits.deadline == 35.0
    assert {"image", "media", "font"} <= limits.blocked_resource_types
    assert browser_module.USER_AGENT.startswith("LocalResearchCrawler/")


# ---- G2: options, egress, frames, discovery, pacing, lifecycle -----------------------------

class FakeEgressSession:
    def __init__(self, max_total_bytes: int, *, server="http://127.0.0.1:44444",
                 username="tok", password="secret-password", bytes_received=0, refused=None):
        self.max_total_bytes = max_total_bytes
        self.server = server
        self.username = username
        self.password = password
        self._bytes_received = bytes_received
        self._refused = dict(refused or {})
        self.closed = False

    @property
    def bytes_received(self):
        return self._bytes_received

    @property
    def refused(self):
        return self._refused

    async def aclose(self):
        self.closed = True


class FakeEgress:
    def __init__(self, **session_kwargs):
        self.session_kwargs = session_kwargs
        self.sessions: list[FakeEgressSession] = []
        self.closed = False

    async def open_session(self, *, max_total_bytes: int):
        session = FakeEgressSession(max_total_bytes, **self.session_kwargs)
        self.sessions.append(session)
        return session

    async def aclose(self):
        self.closed = True


class ModernFakeDriver:
    def __init__(self, handler=None):
        self.handler = handler
        self.calls: list[dict] = []
        self.closed = False
        self.reset_called = False

    async def render(self, url, gate, limits, options=None, *, proxy=None):
        self.calls.append({"url": url, "gate": gate, "limits": limits, "options": options, "proxy": proxy})
        if self.handler is not None:
            return await self.handler(url, gate, limits, options, proxy)
        return RawRender(html=page_html(), final_url=url, status=200, settle_reason="quiet")

    async def reset(self):
        self.reset_called = True

    async def close(self):
        self.closed = True


async def test_egress_session_proxy_lifecycle_and_refusal_merging():
    egress = FakeEgress(bytes_received=2048, refused={"dns_rebinding": 1, "total_bytes": 1})
    driver = ModernFakeDriver()
    renderer = BrowserRenderer(Settings(browser=True), RenderFetcher(),
                               driver_factory=lambda: driver, egress=egress)
    page = await renderer.render(URL, RenderOptions(scroll=False, include_frames=False))
    assert len(egress.sessions) == 1 and egress.sessions[0].closed is True
    assert egress.closed is False  # caller retains ownership of Egress
    assert driver.calls[0]["proxy"] == {
        "server": "http://127.0.0.1:44444",
        "username": "tok",
        "password": "secret-password",
        "bypass": "<-loopback>",
    }
    assert page.blocked["dns_rebinding"] == 1 and page.blocked["total_bytes"] == 1
    assert "total_bytes" in page.limits_hit
    assert page.bytes_received == 2048
    assert page.settle_reason == "quiet" and page.scrolled is False


async def test_egress_session_closes_on_every_failure_and_never_leaks_credentials():
    # 1. Challenge failure
    egress = FakeEgress(refused={"non_public": 2})

    async def challenge(url, gate, limits, options, proxy):
        return RawRender(html="<html><head><title>Just a moment...</title></head><body>wait</body></html>",
                         final_url=url, status=403)

    renderer = BrowserRenderer(Settings(browser=True), RenderFetcher(),
                               driver_factory=lambda: ModernFakeDriver(challenge), egress=egress)
    with pytest.raises(BrowserRenderError):
        await renderer.render(URL)
    assert egress.sessions[0].closed is True

    # 2. Driver failure enriches refusal codes without leaking password
    egress2 = FakeEgress(refused={"dns_rebinding": 1})

    async def boom(url, gate, limits, options, proxy):
        raise BrowserRenderError("브라우저가 페이지를 열지 못했습니다.")

    renderer2 = BrowserRenderer(Settings(browser=True), RenderFetcher(),
                                driver_factory=lambda: ModernFakeDriver(boom), egress=egress2)
    with pytest.raises(BrowserRenderError) as caught:
        await renderer2.render(URL)
    assert egress2.sessions[0].closed is True
    assert "dns_rebinding 1건" in str(caught.value)
    assert "secret-password" not in str(caught.value)

    # 3. Robots refusal never opens an egress session
    fetcher = RenderFetcher()
    fetcher.robots_refused.add(URL)
    egress3 = FakeEgress()
    renderer3 = BrowserRenderer(Settings(browser=True), fetcher,
                                driver_factory=ModernFakeDriver, egress=egress3)
    with pytest.raises(CrawlerNetworkError):
        await renderer3.render(URL)
    assert egress3.sessions == []

    # 4. Invalid proxy server fails closed and closes the session
    egress4 = FakeEgress(server="ftp://bad")
    renderer4 = BrowserRenderer(Settings(browser=True), RenderFetcher(),
                                driver_factory=ModernFakeDriver, egress=egress4)
    with pytest.raises(BrowserRenderError, match="프록시 주소"):
        await renderer4.render(URL)
    assert egress4.sessions[0].closed is True

    # 5. Legacy 3-arg driver fails closed when egress is configured
    egress5 = FakeEgress()
    renderer5 = BrowserRenderer(Settings(browser=True), RenderFetcher(),
                                driver_factory=FakeDriver, egress=egress5)
    with pytest.raises(BrowserRenderError, match="프록시 설정을 지원하지 않습니다"):
        await renderer5.render(URL)
    assert egress5.sessions[0].closed is True


async def test_egress_session_closes_on_timeout_and_resets_driver():
    async def hang(url, gate, limits, options, proxy):
        await asyncio.sleep(30)

    egress = FakeEgress()
    driver = ModernFakeDriver(hang)
    renderer = BrowserRenderer(
        Settings(browser=True), RenderFetcher(), driver_factory=lambda: driver, egress=egress,
        limits=RenderLimits(navigation_seconds=0.05, settle_seconds=0.02, grace_seconds=0.03),
    )
    with pytest.raises(BrowserRenderError, match="한도"):
        await renderer.render(URL)
    assert egress.sessions[0].closed is True and driver.reset_called is True


async def test_screenshot_option_allows_images_and_fonts_for_that_render_only():
    driver = ModernFakeDriver()
    renderer = BrowserRenderer(Settings(browser=True), RenderFetcher(), driver_factory=lambda: driver)
    await renderer.render(URL, RenderOptions(screenshot="viewport"))
    await renderer.render(URL, RenderOptions(screenshot=None))
    shot_blocked = driver.calls[0]["limits"].blocked_resource_types
    plain_blocked = driver.calls[1]["limits"].blocked_resource_types
    assert "image" not in shot_blocked and "font" not in shot_blocked and "media" in shot_blocked
    assert "image" in plain_blocked and "font" in plain_blocked
    assert "image" in renderer.limits.blocked_resource_types


async def test_render_rejects_invalid_options_and_constructor_bounds():
    renderer = BrowserRenderer(Settings(browser=True), RenderFetcher(), driver_factory=ModernFakeDriver)
    with pytest.raises(TypeError):
        await renderer.render(URL, options={"wait_ms": 100})  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        BrowserRenderer(Settings(browser=True), RenderFetcher(), concurrency=0)
    with pytest.raises(ValueError):
        BrowserRenderer(Settings(browser=True), RenderFetcher(), concurrency=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        BrowserRenderer(Settings(browser=True), RenderFetcher(), max_renders_per_browser=0)


async def test_frames_gate_allows_public_robots_ok_and_blocks_disallowed_popups_and_caps(real_fetcher):
    robots_seen = []

    async def robots(url):
        robots_seen.append(url)
        if "blocked-frame" in url:
            raise CrawlerNetworkError("robots.txt disallows this URL.", url=url)

    gate = RenderGate(URL, RenderLimits(max_frames=2, max_frame_depth=2),
                      check_public=real_fetcher.assert_public_host, check_robots=robots, include_frames=True)
    # Popup (is_subframe=False) stays refused
    assert await gate.decide(RequestInfo("https://public.test/pop", "document", is_subframe=False)) == "subframe"
    # Robots-refused subframe does not set main_block
    assert await gate.decide(RequestInfo("https://public.test/blocked-frame", "document",
                                         is_subframe=True, frame_depth=1)) == "frame_robots"
    assert gate.main_block is None
    # Non-public subframe refused
    assert await gate.decide(RequestInfo("http://127.0.0.1/f", "document",
                                         is_subframe=True, frame_depth=1)) == "non_public"
    # Ad/consent/captcha/analytics subframes refused by general rules
    assert await gate.decide(RequestInfo("https://public.test/ads/slot", "document",
                                         is_subframe=True, frame_depth=1)) == "ad_frame"
    assert await gate.decide(RequestInfo("https://public.test/consent-modal", "document",
                                         is_subframe=True, frame_depth=1)) == "consent_frame"
    # Depth cap
    assert await gate.decide(RequestInfo("https://public.test/deep", "document",
                                         is_subframe=True, frame_depth=3)) == "frame_depth"
    # Allowed up to max_frames
    assert await gate.decide(RequestInfo("https://public.test/f1", "document",
                                         is_subframe=True, frame_depth=1)) is None
    assert await gate.decide(RequestInfo("https://public.test/f2", "document",
                                         is_subframe=True, frame_depth=2)) is None
    assert await gate.decide(RequestInfo("https://public.test/f3", "document",
                                         is_subframe=True, frame_depth=1)) == "frame_cap"
    assert "frame_depth" in gate.limits_hit and "frame_cap" in gate.limits_hit
    assert robots_seen == ["https://public.test/blocked-frame", "https://public.test/f1", "https://public.test/f2"]


async def test_gate_caps_main_navigation_loops_and_checks_redirect_targets(real_fetcher):
    async def robots(url):
        if "private" in url:
            raise CrawlerNetworkError("robots.txt disallows this URL.", url=url)

    gate = RenderGate(URL, RenderLimits(max_main_navigations=2),
                      check_public=real_fetcher.assert_public_host, check_robots=robots)
    assert await gate.decide(RequestInfo(URL, "document", is_main_navigation=True)) is None
    assert await gate.decide(RequestInfo("https://public.test/b", "document", is_main_navigation=True)) is None
    assert await gate.decide(RequestInfo("https://public.test/c", "document",
                                         is_main_navigation=True)) == "navigation_limit"
    assert gate.main_block is not None and gate.stop_reason == "navigation_limit"

    gate2 = RenderGate(URL, RenderLimits(), check_public=real_fetcher.assert_public_host, check_robots=robots)
    assert await gate2.check_navigation_target("http://127.0.0.1/secret", is_main=True) == "non_public"
    assert gate2.main_block is not None

    gate3 = RenderGate(URL, RenderLimits(), check_public=real_fetcher.assert_public_host, check_robots=robots)
    assert await gate3.check_navigation_target("https://public.test/private", is_main=True) == "navigation_refused"
    assert "robots.txt" in gate3.main_block

    gate4 = RenderGate(URL, RenderLimits(), check_public=real_fetcher.assert_public_host, check_robots=robots)
    assert await gate4.check_navigation_target("javascript:alert(1)", is_main=True) == "scheme"


@pytest.mark.parametrize("url,expected", [
    ("https://site.test/embed/article", None),
    ("https://site.test/docs/address-book", None),
    ("https://site.test/docs/header-guide", None),
    ("https://site.test/collections/item-1", None),
    ("https://ads.site.test/slot", "ad_frame"),
    ("https://site.test/ad-banner", "ad_frame"),
    ("https://site.test/g/collect?v=2", "analytics_frame"),
    ("https://site.test/analytics/frame", "analytics_frame"),
    ("https://site.test/recaptcha/anchor", "captcha_frame"),
    ("https://site.test/cookie-banner", "consent_frame"),
])
def test_skip_frame_reason_general_rules(url, expected):
    assert _skip_frame_reason(url) == expected
    assert _skip_frame_reason("https://site.test/f", width=1, height=1) == "hidden_frame"


@pytest.mark.parametrize("url,expected", [
    ("https://site.test/api/articles", False),
    ("https://site.test/api/poll", True),
    ("https://site.test/g/collect?tid=1", True),
    ("https://site.test/heartbeat", True),
    ("https://site.test/telemetry/event", True),
    ("https://site.test/updates?longpoll=1", True),
    ("https://site.test/events/stream", True),
])
def test_poll_or_analytics_url_detection(url, expected):
    assert _is_poll_or_analytics_url(url) is expected


def test_browser_discovery_priority(monkeypatch, tmp_path):
    # 1. Explicit executable wins; missing explicit never falls back.
    explicit = tmp_path / "custom-browser"
    explicit.write_bytes(b"x")
    assert discover_browser(str(explicit)) == {
        "source": "configured", "executable": str(explicit), "channel": None, "found": True,
    }
    missing = discover_browser(str(tmp_path / "does-not-exist"))
    assert missing["source"] == "configured" and missing["found"] is False

    # 2. Playwright Chromium wins over system Chrome/Edge, newest revision and full over shell.
    pw_dir = tmp_path / "pw"
    old_exe = pw_dir / "chromium-1000" / ("chrome-win/chrome.exe" if sys.platform == "win32" else "chrome-linux/chrome")
    new_exe = pw_dir / "chromium-1200" / ("chrome-win/chrome.exe" if sys.platform == "win32" else "chrome-linux/chrome")
    shell_exe = pw_dir / "chromium_headless_shell-1300" / (
        "chrome-headless-shell-win64/chrome-headless-shell.exe"
        if sys.platform == "win32" else "chrome-headless-shell-linux64/chrome-headless-shell"
    )
    for exe in (old_exe, new_exe, shell_exe):
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.write_bytes(b"x")
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(pw_dir))
    found = discover_browser()
    assert found["source"] == "playwright_chromium" and found["executable"] == str(new_exe)

    # 3. Chrome wins over Edge when Playwright cache is empty.
    empty_pw = tmp_path / "empty-pw"
    empty_pw.mkdir()
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(empty_pw))
    chrome_exe = tmp_path / "chrome.exe"
    edge_exe = tmp_path / "msedge.exe"
    chrome_exe.write_bytes(b"x")
    edge_exe.write_bytes(b"x")
    monkeypatch.setattr(browser_module, "_system_browser_candidates",
                        lambda kind: ([chrome_exe if kind == "chrome" else edge_exe], ()))
    assert discover_browser()["source"] == "chrome"

    # 4. Edge used when Chrome is absent.
    monkeypatch.setattr(browser_module, "_system_browser_candidates",
                        lambda kind: ([edge_exe] if kind == "msedge" else [], ()))
    assert discover_browser()["source"] == "msedge"

    # 5. None found when nothing exists.
    monkeypatch.setattr(browser_module, "_system_browser_candidates", lambda kind: ([], ()))
    assert discover_browser() == {"source": None, "executable": None, "channel": None, "found": False}


async def test_per_host_politeness_spaces_same_host_renders():
    starts: dict[str, list[float]] = {}

    class TimedFetcher(RenderFetcher):
        interval = 0.08

    async def record(url, gate, limits, options, proxy):
        host = httpx.URL(url).host
        starts.setdefault(host, []).append(asyncio.get_running_loop().time())
        return RawRender(html=page_html(), final_url=url, status=200)

    renderer = BrowserRenderer(Settings(browser=True), TimedFetcher(),
                               driver_factory=lambda: ModernFakeDriver(record), concurrency=3)
    await asyncio.gather(
        renderer.render("https://same.example/1"),
        renderer.render("https://same.example/2"),
        renderer.render("https://other.example/1"),
    )
    same_times = sorted(starts["same.example"])
    assert same_times[1] - same_times[0] >= 0.06


async def test_aclose_cancels_active_renders_and_closes_egress_sessions():
    started = asyncio.Event()
    cancelled = []

    async def slow(url, gate, limits, options, proxy):
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    egress = FakeEgress()
    driver = ModernFakeDriver(slow)
    renderer = BrowserRenderer(Settings(browser=True), RenderFetcher(),
                               driver_factory=lambda: driver, egress=egress)
    task = asyncio.create_task(renderer.render(URL))
    await started.wait()
    await asyncio.gather(renderer.aclose(), renderer.aclose())
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancelled == [True] and egress.sessions[0].closed is True and driver.closed is True
    with pytest.raises(BrowserUnavailable):
        await renderer.render(URL)


def test_annotate_rendered_page_reports_new_fields():
    rendered = RenderedPage(
        html=b"<html></html>", final_url=URL, settled=False, seconds=1.23, requests=3, bytes_received=100,
        blocked={"ad_frame": 1}, limits_hit=(),
        frames=(CapturedFrame(0, "https://app.example/f", "<p>x</p>"),),
        screenshot=Screenshot(png=b"\x89PNGdata", width=800, height=600, full_page=True, truncated=True),
        settle_reason="selector_timeout", selector_found=False,
        frames_omitted={"frame_robots": 1}, scrolled=True,
    )
    page = annotate_rendered_page({"engine": "html", "markdown": "ok", "warnings": [], "quality": {}}, rendered)
    assert page["render"]["settle_reason"] == "selector_timeout"
    assert page["render"]["selector_found"] is False
    assert page["render"]["scrolled"] is True
    assert page["render"]["frames"] == 1
    assert page["render"]["frames_omitted"] == {"frame_robots": 1}
    assert page["render"]["screenshot"]["truncated"] is True
    assert page["quality"]["status"] == "needs_review"
    assert any("선택자" in w for w in page["warnings"])
    assert any("frame_robots 1건" in w for w in page["warnings"])
    assert any("스크린샷용 이미지" in w and "JavaScript를 실행" in w for w in page["warnings"])


@pytest.mark.parametrize("piece", ["<script", "<", "<title", "</script ", "<style>", "<noscript><"])
def test_challenge_detection_stays_linear_on_unclosed_markup(piece):
    started = time.perf_counter()
    assert detect_challenge(piece * 150_000, 200, {}) is None
    assert time.perf_counter() - started < 5   # the old expressions needed minutes


@pytest.mark.parametrize("html,length", [
    ("<p>ab  cd</p>", 5), ("a<script>hidden</script >b", 3), ("<script>open <b>x</b>", 6),
    ("<STYLE>x</style>y<noscript>z</noscript>", 1), ("a < b", 5), ("<title>제목</title>본문", 5)])
def test_visible_length_counts_only_text_outside_tags(html, length):
    assert browser_module._visible_length(html) == length
