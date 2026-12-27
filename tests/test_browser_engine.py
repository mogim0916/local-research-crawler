"""Real-Chrome integration tests for the Stage 1 browser render engine.

Runs against an in-process localhost fixture server with a test-only `check_public` permitting
that server's port. Skipped automatically when Playwright or Chromium/Chrome/Edge is unavailable.
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import struct
import threading
import time
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import pytest

from local_crawler.browser import (
    BrowserRenderError, BrowserRenderer, PlaywrightDriver, RenderLimits, discover_browser,
)
from local_crawler.config import Settings
from local_crawler.network import USER_AGENT, CrawlerNetworkError
from local_crawler.render_contract import FRAME_ATTRIBUTE, RenderOptions

pytestmark = [
    pytest.mark.skipif(
        importlib.util.find_spec("playwright") is None or not discover_browser()["found"],
        reason="Playwright or Chromium/Chrome/Edge is not available.",
    ),
    pytest.mark.asyncio(loop_scope="module"),
]


def _tiny_png(width: int = 8, height: int = 8, rgb: tuple[int, int, int] = (20, 120, 220)) -> bytes:
    raw = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


TINY_PNG = _tiny_png()


class FixtureServer:
    def __init__(self):
        self.requests: list[tuple[str, str]] = []
        self.lock = threading.Lock()
        self.poll_hits = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def _send(self, body: bytes, content_type: str = "text/html; charset=utf-8",
                      status: int = 200, headers: dict[str, str] | None = None):
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:
                    pass

            def do_GET(self):
                path = urlsplit(self.path).path
                ua = self.headers.get("User-Agent", "")
                with outer.lock:
                    outer.requests.append((path, ua))

                if path == "/pic.png":
                    return self._send(TINY_PNG, "image/png")
                if path == "/robots.txt":
                    return self._send(b"User-agent: *\nDisallow: /blocked/\nDisallow: /frame-blocked/\n", "text/plain")
                if path == "/reader":
                    return self._send(
                        b"<html><body><p>Public report</p><p id='result'></p><script>"
                        b"Promise.all(['/blocked/data','/to-locked','/to-open'].map(async path => {"
                        b"try {return await (await fetch(path)).text()} catch {return 'no'}}))"
                        b".then(values => document.querySelector('#result').textContent = values.join('/'));"
                        b"</script></body></html>"
                    )
                if path in {"/to-open", "/to-locked"}:
                    target = "/open" if path == "/to-open" else "/blocked/through-redirect"
                    return self._send(b"", status=302, headers={"Location": target})
                if path in {"/open", "/blocked/data", "/blocked/through-redirect"}:
                    return self._send(b"ok" if path == "/open" else b"denied", "text/plain")
                if path == "/late-hydration":
                    return self._send(
                        b"<!doctype html><html><body><div id='app'></div><script>"
                        b"setTimeout(() => { document.getElementById('app').innerHTML = "
                        b"'<article><h1>Hydrated</h1><p>\xeb\x8a\xa6\xec\x9d\x80 \xed\x95\x9c\xea\xb5\xad\xec\x96\xb4 \xeb\xb3\xb8\xeb\xac\xb8\xec\x9e\x85\xeb\x8b\x88\xeb\x8b\xa4.</p></article>'; }, 400);"
                        b"</script></body></html>"
                    )
                if path == "/skeleton":
                    return self._send(
                        b"<!doctype html><html><body>"
                        b"<div id='sk' class='skeleton' style='width:200px;height:40px' aria-busy='true'></div>"
                        b"<div id='content'></div><script>"
                        b"setTimeout(() => { document.getElementById('sk').remove(); "
                        b"document.getElementById('content').textContent = 'Skeleton cleared article text'; }, 550);"
                        b"</script></body></html>"
                    )
                if path == "/stuck-skeleton":
                    return self._send(
                        b"<!doctype html><html><body>"
                        b"<p>Partial usable headline</p>"
                        b"<div class='spinner' style='width:40px;height:40px' aria-busy='true'></div>"
                        b"</body></html>"
                    )
                if path == "/api/poll":
                    with outer.lock:
                        outer.poll_hits += 1
                        n = outer.poll_hits
                    return self._send(f'{{"tick": {n}}}'.encode(), "application/json")
                if path == "/polling":
                    return self._send(
                        b"<!doctype html><html><body><main><p>Polling page content ready.</p></main>"
                        b"<script>setInterval(() => fetch('/api/poll').catch(() => {}), 150);</script>"
                        b"</body></html>"
                    )
                if path == "/slow-stream":
                    time.sleep(5)
                    return self._send(b"done", "text/plain")
                if path == "/long-poll":
                    return self._send(
                        b"<!doctype html><html><body><main><p>Long poll page content ready.</p></main>"
                        b"<script>fetch('/slow-stream?longpoll=1').catch(() => {});</script>"
                        b"</body></html>"
                    )
                if path == "/infinite-scroll":
                    return self._send(
                        b"<!doctype html><html><body style='margin:0'>"
                        b"<div id='feed'></div><script>"
                        b"const feed = document.getElementById('feed'); let n = 0;"
                        b"const add = () => { for (let i = 0; i < 6; i++) {"
                        b"  const d = document.createElement('div'); d.style.height='400px';"
                        b"  d.textContent = 'Feed item ' + (n++); feed.appendChild(d); } };"
                        b"add(); window.addEventListener('scroll', () => { add(); });"
                        b"</script></body></html>"
                    )
                if path == "/lazy-observer":
                    return self._send(
                        b"<!doctype html><html><body style='margin:0'>"
                        b"<div style='height:1400px'><p>Top section text</p></div>"
                        b"<div id='lazy' style='height:400px'>pending</div>"
                        b"<script>"
                        b"const io = new IntersectionObserver((entries) => {"
                        b"  for (const e of entries) if (e.isIntersecting) {"
                        b"    e.target.textContent = 'LAZY_LOADED_MARKER \xec\xa7\x80\xec\x97\xb0 \xeb\xa1\x9c\xeb\x93\x9c'; io.disconnect(); } });"
                        b"io.observe(document.getElementById('lazy'));"
                        b"</script></body></html>"
                    )
                if path == "/virtual-list":
                    return self._send(
                        b"<!doctype html><html><body style='margin:0'>"
                        b"<ul id='vlist' style='list-style:none;margin:0;padding:0'></ul>"
                        b"<div style='height:2600px'></div><script>"
                        b"const ul = document.getElementById('vlist'); let replaced = false;"
                        b"for (let i = 0; i < 8; i++) {"
                        b"  const li = document.createElement('li'); li.style.height='100px';"
                        b"  li.textContent = 'INITIAL_ROW_' + i + ' \xed\x95\xad\xeb\xaa\xa9'; ul.appendChild(li); }"
                        b"window.addEventListener('scroll', () => {"
                        b"  if (!replaced && window.scrollY > 200) {"
                        b"    replaced = true; ul.innerHTML = '';"
                        b"    for (let i = 50; i < 58; i++) {"
                        b"      const li = document.createElement('li'); li.style.height='100px';"
                        b"      li.textContent = 'SCROLLED_ROW_' + i; ul.appendChild(li); } } });"
                        b"</script></body></html>"
                    )
                if path == "/frame-child":
                    return self._send(
                        b"<!doctype html><html><body><p>Child frame \xeb\xb3\xb8\xeb\xac\xb8</p>"
                        b"<iframe srcdoc='<p>\xec\xa4\x91\xec\xb2\xa9 \xed\x94\x84\xeb\xa0\x88\xec\x9e\x84 \xeb\x82\xb4\xec\x9a\xa9</p>'></iframe>"
                        b"</body></html>"
                    )
                if path == "/frame-blocked/secret":
                    return self._send(b"<html><body><p>FORBIDDEN_FRAME</p></body></html>")
                if path == "/ads/banner":
                    return self._send(b"<html><body><p>AD_FRAME_TEXT</p></body></html>")
                if path == "/cookie-consent":
                    return self._send(b"<html><body><p>CONSENT_FRAME_TEXT</p></body></html>")
                if path == "/frame-captcha":
                    return self._send(b"<html><body><p>CAPTCHA_FRAME_TEXT</p></body></html>")
                if path == "/frame-pixel":
                    return self._send(b"<html><body><p>PIXEL</p></body></html>")
                if path == "/frames-main":
                    return self._send(
                        b"<!doctype html><html><body><h1>Main</h1>"
                        b"<iframe id='c1' src='/frame-child' width='400' height='200'></iframe>"
                        b"<iframe id='sd' srcdoc='<p>srcdoc \xeb\xb3\xb8\xeb\xac\xb8</p>' width='300' height='100'></iframe>"
                        b"<iframe id='ab' width='300' height='100'></iframe>"
                        b"<iframe id='bl' src='/frame-blocked/secret' width='300' height='100'></iframe>"
                        b"<iframe id='ad' src='/ads/banner' width='300' height='100'></iframe>"
                        b"<iframe id='co' src='/cookie-consent' width='300' height='100'></iframe>"
                        b"<iframe id='ca' src='/frame-captcha' width='300' height='100'></iframe>"
                        b"<iframe id='px' src='/frame-pixel' width='1' height='1'></iframe>"
                        b"<iframe id='tn' srcdoc='<p>TINY</p>' width='1' height='1'></iframe>"
                        b"<script>"
                        b"const ab = document.getElementById('ab').contentDocument;"
                        b"ab.open(); ab.write('<p>\xeb\x8f\x99\xec\xa0\x81 \xec\x9e\x91\xec\x84\xb1 \xed\x94\x84\xeb\xa0\x88\xec\x9e\x84</p>'); ab.close();"
                        b"</script></body></html>"
                    )
                if path == "/shadow-dom":
                    return self._send(
                        b"<!doctype html><html><body>"
                        b"<outer-card><span>SLOTTED_LIGHT_DOM</span></outer-card>"
                        b"<script>"
                        b"const host = document.querySelector('outer-card');"
                        b"const sr = host.attachShadow({mode:'open'});"
                        b"sr.innerHTML = '<section><slot></slot><inner-box></inner-box></section>';"
                        b"const inner = sr.querySelector('inner-box');"
                        b"const sr2 = inner.attachShadow({mode:'open'});"
                        b"sr2.innerHTML = '<p>NESTED_SHADOW \xea\xb7\xb8\xeb\xa6\xbc\xec\x9e\x90</p>';"
                        b"</script></body></html>"
                    )
                if path == "/shadow-fallback":
                    return self._send(
                        b"<!doctype html><html><body>"
                        b"<outer-card><span>FALLBACK_SLOTTED</span></outer-card>"
                        b"<script>"
                        b"delete Element.prototype.getHTML;"
                        b"const host = document.querySelector('outer-card');"
                        b"const sr = host.attachShadow({mode:'open'});"
                        b"sr.innerHTML = '<div><slot></slot><p>FALLBACK_SHADOW</p></div>';"
                        b"</script></body></html>"
                    )
                if path == "/screenshot":
                    return self._send(
                        b"<!doctype html><html><body style='margin:0'>"
                        b"<img src='/pic.png' width='64' height='64' alt='box'>"
                        b"<div style='height:4500px;background:linear-gradient(#123,#abc)'>tall</div>"
                        b"</body></html>"
                    )
                if path == "/redirect-ok":
                    return self._send(
                        b"<!doctype html><html><head><meta http-equiv='refresh' content='0;url=/late-hydration'></head>"
                        b"<body>Redirecting...</body></html>"
                    )
                if path == "/redirect-blocked":
                    return self._send(
                        b"<!doctype html><html><head><meta http-equiv='refresh' content='0;url=/blocked/private'></head>"
                        b"<body>Redirecting...</body></html>"
                    )
                if path == "/redirect-302-blocked":
                    return self._send(b"", status=302, headers={"Location": "/blocked/private"})
                if path == "/blocked/private":
                    return self._send(b"<html><body><p>SECRET_ROBOTS_BLOCKED</p></body></html>")
                if path == "/history-blocked":
                    return self._send(
                        b"<!doctype html><html><body><p>SPA</p>"
                        b"<script>history.pushState(null, '', '/blocked/spa');</script>"
                        b"</body></html>"
                    )
                if path == "/redirect-loop":
                    return self._send(
                        b"<!doctype html><html><head><meta http-equiv='refresh' content='0;url=/redirect-loop'></head>"
                        b"<body>Loop</body></html>"
                    )
                if path == "/document-write":
                    return self._send(
                        b"<!doctype html><html><body><p>initial</p><script>"
                        b"setTimeout(() => { document.open(); "
                        b"document.write('<!doctype html><html><body><p>REWRITTEN_\xed\x95\x9c\xea\xb5\xad\xec\x96\xb4</p></body></html>'); "
                        b"document.close(); }, 100);"
                        b"</script></body></html>"
                    )
                if path == "/dialogs":
                    return self._send(
                        b"<!doctype html><html><body><script>"
                        b"window.addEventListener('beforeunload', (e) => { e.preventDefault(); e.returnValue = ''; });"
                        b"alert('hello'); confirm('really?'); prompt('who?');"
                        b"</script><p>DIALOGS_SURVIVED</p></body></html>"
                    )
                if path == "/popup":
                    return self._send(
                        b"<!doctype html><html><body><p>Main safe</p>"
                        b"<a id='lnk' target='_blank' href='/blocked/blank-popup'>open</a>"
                        b"<script>window.open('/blocked/js-popup'); document.getElementById('lnk').click();</script>"
                        b"</body></html>"
                    )
                if path == "/websocket":
                    return self._send(
                        b"<!doctype html><html><body><p>WS page</p><script>"
                        b"try { new WebSocket('ws://' + location.host + '/ws'); } catch (e) {}"
                        b"</script></body></html>"
                    )
                if path == "/endless-loop":
                    return self._send(
                        b"<!doctype html><html><body><p>Hanging</p>"
                        b"<script>setTimeout(() => { while (true) {} }, 40);</script></body></html>"
                    )
                if path == "/huge-dom":
                    return self._send(
                        b"<!doctype html><html><body><div id='root'></div><script>"
                        b"const r = document.getElementById('root'); const f = document.createDocumentFragment();"
                        b"for (let i = 0; i < 10000; i++) { const p = document.createElement('p'); p.textContent = 'row ' + i; f.appendChild(p); }"
                        b"r.appendChild(f);</script></body></html>"
                    )
                if path == "/korean-broken":
                    return self._send(
                        "<!doctype html><html><body><div><p>한국어 깨진 HTML <b>테스트 <i>문장</div><p>끝".encode("utf-8")
                    )
                if path == "/wait-selector":
                    return self._send(
                        b"<!doctype html><html><body><p>Start</p><script>"
                        b"setTimeout(() => { const d = document.createElement('div'); d.id='late'; d.textContent='FOUND'; document.body.appendChild(d); }, 350);"
                        b"</script></body></html>"
                    )
                if path == "/download":
                    return self._send(
                        b"binary-data", "application/octet-stream",
                        headers={"Content-Disposition": 'attachment; filename="test.bin"'},
                    )
                if path == "/user-agent":
                    return self._send(f"<!doctype html><html><body><pre>{ua}</pre></body></html>".encode())
                if path == "/cookie-isolation":
                    return self._send(
                        b"<!doctype html><html><body><div id='out'></div><script>"
                        b"document.getElementById('out').textContent = 'PREV=' + (document.cookie || 'EMPTY');"
                        b"document.cookie = 'leaked=yes; path=/';"
                        b"</script></body></html>"
                    )
                if path == "/simple":
                    return self._send(b"<!doctype html><html><body><p>SIMPLE_OK</p></body></html>")
                return self._send(b"not found", "text/plain", status=404)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def clear_requests(self):
        with self.lock:
            self.requests.clear()
            self.poll_hits = 0

    def paths(self) -> list[str]:
        with self.lock:
            return [path for path, _ in self.requests]

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class FixtureFetcher:
    """Permits only the local fixture server port; still blocks every other host/port."""

    interval = 0.0

    def __init__(self, port: int):
        self.port = port
        self.robots_checked: list[str] = []

    async def assert_public_host(self, url: str) -> None:
        parts = urlsplit(url)
        if parts.hostname != "127.0.0.1" or parts.port != self.port:
            raise CrawlerNetworkError("Blocked non-public destination.", url=url)

    async def check_robots(self, url: str) -> None:
        await self.assert_public_host(url)
        self.robots_checked.append(url)
        path = urlsplit(url).path
        if path.startswith("/blocked/") or path.startswith("/frame-blocked/"):
            raise CrawlerNetworkError("robots.txt disallows this URL.", url=url)


@pytest.fixture(scope="module")
def fixture_server():
    server = FixtureServer()
    try:
        yield server
    finally:
        server.close()


@pytest.fixture(scope="module")
async def launch_options():
    """Keep production chromium_sandbox=True when possible; fall back inside outer OS sandboxes."""
    from local_crawler.browser import BrowserUnavailable

    # Inside an outer OS sandbox the version probe may succeed while every renderer fails.
    if os.environ.get("CRAWLER_TEST_CHROME_BARE") == "1":
        return {"chromium_sandbox": False}
    driver = PlaywrightDriver()
    try:
        await driver.version()
        return {}
    except BrowserUnavailable:
        return {"chromium_sandbox": False}
    finally:
        await driver.close()


@pytest.fixture(scope="module")
async def shared_driver(launch_options):
    """One warm Chrome process shared across ordinary engine tests to keep the suite fast."""
    driver = PlaywrightDriver(launch_options=launch_options)
    await driver.version()
    try:
        yield driver
    finally:
        await driver.close()


def make_renderer(server: FixtureServer, driver_or_opts, robots="page", **limits_kw) -> BrowserRenderer:
    limits = RenderLimits(**limits_kw) if limits_kw else RenderLimits(settle_seconds=6.0, scroll_seconds=3.0)
    if isinstance(driver_or_opts, dict):
        factory = lambda: PlaywrightDriver(launch_options=driver_or_opts)  # noqa: E731
    else:
        factory = lambda: driver_or_opts  # noqa: E731
    return BrowserRenderer(
        Settings(browser=True, browser_robots=robots), FixtureFetcher(server.port),
        driver_factory=factory, limits=limits,
    )


async def test_late_hydration_and_skeleton_settling(fixture_server, shared_driver):
    renderer = make_renderer(fixture_server, shared_driver, settle_seconds=2.5, min_settle_seconds=0.15, quiet_seconds=0.25)
    p1 = await renderer.render(f"{fixture_server.base}/late-hydration", RenderOptions(scroll=False))
    text1 = p1.html.decode("utf-8")
    assert "늦은 한국어 본문입니다." in text1
    assert p1.settled is True and p1.settle_reason == "quiet"

    p2 = await renderer.render(f"{fixture_server.base}/skeleton", RenderOptions(scroll=False))
    assert "Skeleton cleared article text" in p2.html.decode("utf-8")
    assert p2.settled is True and p2.settle_reason == "quiet"

    # Stuck skeleton must NOT count as settled even though the network is quiet.
    stuck = make_renderer(fixture_server, shared_driver, navigation_seconds=3.0, settle_seconds=1.0,
                          grace_seconds=2.0, min_settle_seconds=0.15, quiet_seconds=0.25)
    p3 = await stuck.render(f"{fixture_server.base}/stuck-skeleton", RenderOptions(scroll=False))
    assert p3.settled is False and p3.settle_reason == "loading_indicator"
    assert "Partial usable headline" in p3.html.decode("utf-8")


async def test_polling_and_long_poll_do_not_stall_settling(fixture_server, shared_driver):
    renderer = make_renderer(fixture_server, shared_driver, settle_seconds=8.0, quiet_seconds=0.4)
    p1 = await renderer.render(f"{fixture_server.base}/polling", RenderOptions(scroll=False))
    assert p1.settled is True and p1.settle_reason == "quiet" and p1.seconds < 4.0
    assert "Polling page content ready." in p1.html.decode("utf-8")

    p2 = await renderer.render(f"{fixture_server.base}/long-poll", RenderOptions(scroll=False))
    assert p2.settled is True and p2.settle_reason == "quiet" and p2.seconds < 4.0
    assert "Long poll page content ready." in p2.html.decode("utf-8")


async def test_lazy_observer_infinite_scroll_and_virtual_list(fixture_server, shared_driver):
    renderer = make_renderer(
        fixture_server, shared_driver, settle_seconds=4.0, scroll_seconds=2.5,
        max_scroll_steps=3, max_scroll_height=6000,
    )
    lazy = await renderer.render(f"{fixture_server.base}/lazy-observer", RenderOptions(scroll=True))
    assert lazy.scrolled is True
    assert "LAZY_LOADED_MARKER 지연 로드" in lazy.html.decode("utf-8")

    inf = await renderer.render(f"{fixture_server.base}/infinite-scroll", RenderOptions(scroll=True))
    assert inf.scrolled is True
    assert any(lim in inf.limits_hit for lim in ("scroll_steps", "scroll_height", "scroll_time"))

    virt = await renderer.render(f"{fixture_server.base}/virtual-list", RenderOptions(scroll=True))
    html = virt.html.decode("utf-8")
    assert virt.scrolled is True
    assert "INITIAL_ROW_0 항목" in html and "INITIAL_ROW_7 항목" in html


async def test_frames_nested_srcdoc_blank_and_skip_rules(fixture_server, shared_driver):
    renderer = make_renderer(fixture_server, shared_driver, settle_seconds=4.0)
    page = await renderer.render(
        f"{fixture_server.base}/frames-main", RenderOptions(scroll=False, include_frames=True),
    )
    main_html = page.html.decode("utf-8")
    assert len(page.frames) == 4  # child, nested srcdoc, direct srcdoc, script about:blank
    all_frame_text = "\n".join(f.html for f in page.frames)
    assert "Child frame 본문" in all_frame_text
    assert "중첩 프레임 내용" in all_frame_text
    assert "srcdoc 본문" in all_frame_text
    assert "동적 작성 프레임" in all_frame_text
    for bad in ("FORBIDDEN_FRAME", "AD_FRAME_TEXT", "CONSENT_FRAME_TEXT", "CAPTCHA_FRAME_TEXT", "PIXEL", "TINY"):
        assert bad not in all_frame_text

    by_idx = {f.index: f for f in page.frames}
    for frame in page.frames:
        marker = f'{FRAME_ATTRIBUTE}="{frame.index}"'
        if frame.parent is None:
            assert marker in main_html
        else:
            assert frame.parent in by_idx
            assert marker in by_idx[frame.parent].html
    assert page.frames_omitted.get("ad_frame", 0) >= 1
    assert page.frames_omitted.get("consent_frame", 0) >= 1
    assert page.frames_omitted.get("captcha_frame", 0) >= 1
    assert page.frames_omitted.get("analytics_frame", 0) >= 1
    assert page.frames_omitted.get("hidden_frame", 0) >= 1
    assert page.frames_omitted.get("frame_robots", 0) >= 1


async def test_shadow_dom_serialization_and_fallback(fixture_server, shared_driver):
    renderer = make_renderer(fixture_server, shared_driver, settle_seconds=4.0)
    p1 = await renderer.render(f"{fixture_server.base}/shadow-dom", RenderOptions(scroll=False))
    h1 = p1.html.decode("utf-8")
    assert h1.count('shadowrootmode="open"') == 2
    assert "SLOTTED_LIGHT_DOM" in h1 and "NESTED_SHADOW 그림자" in h1

    p2 = await renderer.render(f"{fixture_server.base}/shadow-fallback", RenderOptions(scroll=False))
    h2 = p2.html.decode("utf-8")
    assert 'shadowrootmode="open"' in h2
    assert "FALLBACK_SLOTTED" in h2 and "FALLBACK_SHADOW" in h2


async def test_screenshot_allows_images_and_caps_tall_pages(fixture_server, shared_driver):
    renderer = make_renderer(fixture_server, shared_driver, settle_seconds=4.0, max_screenshot_height=1000)
    fixture_server.clear_requests()
    await renderer.render(f"{fixture_server.base}/screenshot", RenderOptions(scroll=False, screenshot=None))
    assert "/pic.png" not in fixture_server.paths()

    fixture_server.clear_requests()
    shot_page = await renderer.render(
        f"{fixture_server.base}/screenshot", RenderOptions(scroll=False, screenshot="full"),
    )
    assert "/pic.png" in fixture_server.paths()
    assert shot_page.screenshot is not None
    assert shot_page.screenshot.png.startswith(b"\x89PNG\r\n\x1a\n")
    assert shot_page.screenshot.full_page is True
    assert shot_page.screenshot.truncated is True
    assert shot_page.screenshot.height == 1000


async def test_strict_robots_stop_direct_and_redirected_resource_requests(fixture_server, shared_driver):
    renderer = make_renderer(fixture_server, shared_driver)
    page = await renderer.render(f"{fixture_server.base}/reader", RenderOptions(scroll=False))
    assert b"denied/denied/ok" in page.html and not page.blocked.get("resource_robots")
    fixture_server.clear_requests()
    renderer = make_renderer(fixture_server, shared_driver, robots="all")
    page = await renderer.render(f"{fixture_server.base}/reader", RenderOptions(scroll=False))
    paths = fixture_server.paths()
    assert not any(path.startswith("/blocked/") for path in paths), paths
    assert {"/reader", "/to-locked", "/to-open", "/open"} <= set(paths)
    assert b"no/no/ok" in page.html and b"Public report" in page.html
    assert page.blocked["resource_robots"] == 2


async def test_redirects_history_document_write_dialogs_popups_ws_download(fixture_server, shared_driver):
    renderer = make_renderer(fixture_server, shared_driver, settle_seconds=4.0, max_main_navigations=3)
    # Meta refresh to allowed page
    ok = await renderer.render(f"{fixture_server.base}/redirect-ok", RenderOptions(scroll=False))
    assert ok.final_url.endswith("/late-hydration") and "늦은 한국어 본문입니다." in ok.html.decode("utf-8")

    # Meta refresh to robots-disallowed page
    with pytest.raises(BrowserRenderError, match="robots.txt"):
        await renderer.render(f"{fixture_server.base}/redirect-blocked", RenderOptions(scroll=False))

    # HTTP 302 redirect to robots-disallowed page (skipped by Playwright context.route!)
    with pytest.raises(BrowserRenderError, match="robots.txt"):
        await renderer.render(f"{fixture_server.base}/redirect-302-blocked", RenderOptions(scroll=False))

    # history.pushState to robots-disallowed path
    with pytest.raises(BrowserRenderError, match="robots.txt"):
        await renderer.render(f"{fixture_server.base}/history-blocked", RenderOptions(scroll=False))

    # Meta refresh loop
    with pytest.raises(BrowserRenderError, match="Too many navigations"):
        await renderer.render(f"{fixture_server.base}/redirect-loop", RenderOptions(scroll=False))

    # document.write after load
    dw = await renderer.render(f"{fixture_server.base}/document-write", RenderOptions(scroll=False))
    assert "REWRITTEN_한국어" in dw.html.decode("utf-8")

    # alert / confirm / prompt / beforeunload
    dlg = await renderer.render(f"{fixture_server.base}/dialogs", RenderOptions(scroll=False))
    assert "DIALOGS_SURVIVED" in dlg.html.decode("utf-8")

    # window.open and target=_blank popups refused
    fixture_server.clear_requests()
    pop = await renderer.render(f"{fixture_server.base}/popup", RenderOptions(scroll=False))
    assert "/blocked/js-popup" not in fixture_server.paths()
    assert "/blocked/blank-popup" not in fixture_server.paths()
    assert pop.blocked.get("popup", 0) >= 1

    # WebSocket closed and counted
    ws = await renderer.render(f"{fixture_server.base}/websocket", RenderOptions(scroll=False))
    assert ws.blocked.get("websocket", 0) >= 1 or ws.blocked.get("scheme", 0) >= 1

    # Download refused
    with pytest.raises(BrowserRenderError, match="다운로드"):
        await renderer.render(f"{fixture_server.base}/download", RenderOptions(scroll=False))


async def test_wait_selector_user_agent_broken_korean_and_huge_dom(fixture_server, shared_driver):
    renderer = make_renderer(
        fixture_server, shared_driver,
        navigation_seconds=3.0, settle_seconds=1.5, grace_seconds=2.0,
        min_settle_seconds=0.15, quiet_seconds=0.25,
    )
    found = await renderer.render(
        f"{fixture_server.base}/wait-selector", RenderOptions(scroll=False, wait_for_selector="#late"),
    )
    assert found.selector_found is True

    missing_renderer = make_renderer(
        fixture_server, shared_driver,
        navigation_seconds=1.5, settle_seconds=1.0, grace_seconds=1.2,
        min_settle_seconds=0.1, quiet_seconds=0.2,
    )
    missing = await missing_renderer.render(
        f"{fixture_server.base}/simple", RenderOptions(scroll=False, wait_for_selector="#missing"),
    )
    assert missing.selector_found is False and missing.settled is False
    assert missing.settle_reason == "selector_timeout"

    invalid = await renderer.render(
        f"{fixture_server.base}/simple", RenderOptions(scroll=False, wait_for_selector="div >"),
    )
    assert invalid.selector_found is False and invalid.settle_reason == "invalid_selector"

    # Honest User-Agent preserved on both desktop and mobile
    ua_desk = await renderer.render(f"{fixture_server.base}/user-agent", RenderOptions(scroll=False))
    ua_mob = await renderer.render(f"{fixture_server.base}/user-agent", RenderOptions(scroll=False, mobile=True))
    assert USER_AGENT in ua_desk.html.decode("utf-8")
    assert USER_AGENT in ua_mob.html.decode("utf-8")

    broken = await renderer.render(f"{fixture_server.base}/korean-broken", RenderOptions(scroll=False))
    assert "한국어 깨진 HTML" in broken.html.decode("utf-8")

    huge = await renderer.render(f"{fixture_server.base}/huge-dom", RenderOptions(scroll=False))
    assert "row 9999" in huge.html.decode("utf-8")

    small_cap = make_renderer(fixture_server, shared_driver, settle_seconds=2.5, max_html_bytes=50_000)
    with pytest.raises(BrowserRenderError, match="크기 한도"):
        await small_cap.render(f"{fixture_server.base}/huge-dom", RenderOptions(scroll=False))


async def test_endless_loop_recovery_recycling_and_context_isolation(fixture_server, launch_options):
    # 1. Endless JS loop fails cleanly and the next render recovers on a fresh browser
    driver = PlaywrightDriver(launch_options=launch_options, max_renders_per_browser=2)
    await driver.version()  # warm browser #1 so endless-loop tests the JS hang, not cold launch
    hang_renderer = BrowserRenderer(
        Settings(browser=True), FixtureFetcher(fixture_server.port),
        driver_factory=lambda: driver,
        limits=RenderLimits(navigation_seconds=2.0, settle_seconds=1.5, grace_seconds=1.5),
    )
    renderer = BrowserRenderer(
        Settings(browser=True), FixtureFetcher(fixture_server.port),
        driver_factory=lambda: driver,
        limits=RenderLimits(navigation_seconds=20.0, settle_seconds=2.0, grace_seconds=40.0),
    )
    try:
        with pytest.raises(BrowserRenderError):
            await hang_renderer.render(f"{fixture_server.base}/endless-loop", RenderOptions(scroll=False))
        recovered = await renderer.render(f"{fixture_server.base}/simple", RenderOptions(scroll=False))
        assert "SIMPLE_OK" in recovered.html.decode("utf-8")
        assert driver._generation >= 2

        # 2. Recycling after max_renders_per_browser=2 + context cookie isolation
        gen_before = driver._generation
        c1 = await renderer.render(f"{fixture_server.base}/cookie-isolation", RenderOptions(scroll=False))
        c2 = await renderer.render(f"{fixture_server.base}/cookie-isolation", RenderOptions(scroll=False))
        c3 = await renderer.render(f"{fixture_server.base}/cookie-isolation", RenderOptions(scroll=False))
        assert "PREV=EMPTY" in c1.html.decode("utf-8")
        assert "PREV=EMPTY" in c2.html.decode("utf-8")
        assert "PREV=EMPTY" in c3.html.decode("utf-8")
        assert driver._generation > gen_before

        # 3. Simulated browser disconnect recovers on the next render
        assert driver._current is not None
        gen_disc = driver._generation
        await driver._current.browser.close()
        after_disc = await renderer.render(f"{fixture_server.base}/simple", RenderOptions(scroll=False))
        assert "SIMPLE_OK" in after_disc.html.decode("utf-8")
        assert driver._generation > gen_disc
    finally:
        await renderer.aclose()


async def test_concurrent_renders_and_aclose_during_render(fixture_server, launch_options):
    renderer = make_renderer(fixture_server, launch_options, settle_seconds=4.0, quiet_seconds=0.3)
    try:
        results = await asyncio.gather(
            renderer.render(f"{fixture_server.base}/simple", RenderOptions(scroll=False)),
            renderer.render(f"{fixture_server.base}/cookie-isolation", RenderOptions(scroll=False)),
            renderer.render(f"{fixture_server.base}/late-hydration", RenderOptions(scroll=False)),
        )
        texts = [r.html.decode("utf-8") for r in results]
        assert "SIMPLE_OK" in texts[0] and "PREV=EMPTY" in texts[1] and "늦은 한국어 본문입니다." in texts[2]
        assert all(r.settled for r in results)

        # aclose() cancels an in-flight render cleanly
        task = asyncio.create_task(
            renderer.render(f"{fixture_server.base}/stuck-skeleton", RenderOptions(scroll=False, wait_ms=5000))
        )
        await asyncio.sleep(0.3)
        await renderer.aclose()
        with pytest.raises((asyncio.CancelledError, BrowserRenderError)):
            await task
    finally:
        await renderer.aclose()
