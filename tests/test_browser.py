"""Optional browser rendering: policy, handoff to extraction, auto mode. No Chromium is started.

A scripted fake driver stands in for Playwright; it issues the same `gate.decide` calls a real
page's requests would, so the safety rules are exercised exactly where the real driver applies them.
"""

import asyncio
import sys

import httpx
import pytest
from test_service import FakeFetcher

from local_crawler import browser as browser_module
from local_crawler.browser import (
    JS_SHELL_WARNING, BrowserRenderError, BrowserRenderer, BrowserUnavailable, PlaywrightDriver,
    RawRender, RenderGate, RenderLimits, RequestInfo, _encode_for_extraction, browser_status,
    detect_challenge, js_shell_signals,
)
from local_crawler.config import Settings
from local_crawler.network import CrawlerNetworkError, SafeFetcher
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
    with pytest.raises(BrowserUnavailable, match="CRAWLER_BROWSER=on") as caught:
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


def gate_for(fetcher, start=URL, limits=None, robots=_ok):
    return RenderGate(start, limits or RenderLimits(), check_public=fetcher.assert_public_host,
                      check_robots=robots)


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


async def test_only_one_render_runs_at_a_time():
    async def slow(url, gate, limits):
        await asyncio.sleep(0.02)

    driver = FakeDriver(slow)
    renderer, _ = renderer_for(RenderFetcher(), driver)
    await asyncio.gather(*(renderer.render(f"https://app.example/{i}") for i in range(4)))
    assert driver.renders == 4 and driver.max_active == 1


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


@pytest.mark.parametrize("html,status,headers", [
    ("<html><head><title>Just a moment...</title>" + CF + "</head><body>Checking</body></html>", 403, {}),
    ("<html><head><title>Just a moment...</title></head><body>wait</body></html>", 200, {}),
    ("<html><head><title>x</title></head><body>hi</body></html>", 403, {"CF-Mitigated": "challenge"}),
    ("<html><body><form id=\"challenge-form\"></form>" + CF + "</body></html>", 503, {}),
    ("<html><body><div class=\"g-recaptcha\"></div><p>Please verify</p></body></html>", 200, {}),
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
    assert limits.max_requests == 150 and limits.navigation_seconds == 20.0
    assert limits.settle_seconds == 3.0 and limits.deadline == 28.0
    assert {"image", "media", "font"} <= limits.blocked_resource_types
    assert browser_module.USER_AGENT.startswith("LocalResearchCrawler/")
