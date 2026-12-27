"""Stage 1 G3 tests: settings, options/cache, auto mode, flatten/egress wiring, capture_page, doctor."""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass, field, replace
import hashlib
import importlib.util
import json
from pathlib import Path
import struct
import zlib

from fastapi.testclient import TestClient
from fastmcp import Client
import pytest

from local_crawler import browser as browser_module, page_scrape, rendered_page, server, service as service_module
from local_crawler.browser import BrowserRenderError, BrowserUnavailable, JS_SHELL_WARNING
from local_crawler.config import Settings
from local_crawler.errors import error_code
from local_crawler.html_dom import ExtractionError
from local_crawler.network import CrawlerNetworkError
from local_crawler.render_contract import (
    CapturedFrame, FlattenedHtml, RenderDecision, RenderOptions, Screenshot,
)
from local_crawler.scrape_fields import select_fields
from local_crawler.server import TOOL_NAMES, build_mcp, create_http_app
from local_crawler.service import CrawlerService, MAX_CAPTURE_PNG_BYTES, inspect_browser_status
from local_crawler.visual_source import MAX_IMAGE_BYTES
from test_browser import ARTICLE, RenderFetcher, SHELL_HTML, page_html

URL = "https://site.example/page"
TOKEN = "test-only-render-wiring-token-over-32-chars"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
PNG_1X1 = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108000000003a7e9b55"
    "0000000a49444154789c636000000002000148afa4710000000049454e44ae426082"
)


def make_png(width: int, height: int, *, level: int = 6) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    body = b"\0" * ((width + 1) * height)
    data = zlib.compress(body, level=level)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    return PNG_1X1[:8] + chunk(b"IHDR", ihdr) + chunk(b"IDAT", data) + chunk(b"IEND", b"")


@dataclass(frozen=True)
class RichRenderedPage:
    html: bytes
    final_url: str
    settled: bool = True
    seconds: float = 0.2
    requests: int = 3
    bytes_received: int = 1234
    blocked: dict = field(default_factory=dict)
    limits_hit: tuple[str, ...] = ()
    frames: tuple[CapturedFrame, ...] = ()
    screenshot: Screenshot | None = None
    settle_reason: str | None = "networkidle"
    selector_found: bool | None = None
    frames_omitted: dict = field(default_factory=dict)
    scrolled: bool = True


class FakeRenderer:
    """Fake implementing the new BrowserRenderer.render(url, options=None) contract."""

    def __init__(self, result=None, *, enabled: bool = True):
        self.enabled = enabled
        self.result = result
        self.calls: list[tuple[str, RenderOptions | None]] = []
        self.closed = False

    def require_enabled(self) -> None:
        if not self.enabled:
            raise BrowserUnavailable("동적 브라우저 렌더링이 꺼져 있습니다. CRAWLER_BROWSER=on")

    async def render(self, url: str, options: RenderOptions | None = None):
        self.require_enabled()
        self.calls.append((url, options))
        if callable(self.result):
            value = self.result(url, options)
            return await value if asyncio.iscoroutine(value) else value
        if isinstance(self.result, BaseException):
            raise self.result
        if self.result is not None:
            return self.result
        html = page_html().encode("utf-8")
        return RichRenderedPage(html=html, final_url=url, selector_found=True if options and options.wait_for_selector else None)

    async def aclose(self) -> None:
        self.closed = True


def make_service(tmp_path: Path, *, browser_mode: str = "on", fetcher=None, renderer=None,
                 concurrency: int = 3, driver_factory=None) -> tuple[CrawlerService, RenderFetcher]:
    inbox = tmp_path / "inbox"
    inbox.mkdir(exist_ok=True)
    fetcher = fetcher or RenderFetcher()
    settings = Settings(
        db_path=tmp_path / "archive.db",
        document_root=inbox,
        bearer_token=TOKEN,
        browser_mode=browser_mode,
        browser_concurrency=concurrency,
    )
    service = CrawlerService(settings, fetcher=fetcher, browser_driver_factory=driver_factory)
    if renderer is not None:
        service.browser = renderer
    return service, fetcher


def replace_in_service(monkeypatch, **attrs):
    for name, value in attrs.items():
        module = next(m for m in (service_module, page_scrape, rendered_page) if hasattr(m, name))
        monkeypatch.setattr(module, name, value)


# ---- 1. Settings --------------------------------------------------------------------------

@pytest.mark.parametrize("raw,mode,enabled", [
    ("", "off", False), ("off", "off", False), ("OFF", "off", False), ("0", "off", False),
    ("false", "off", False), ("no", "off", False),
    ("auto", "auto", True), (" AUTO ", "auto", True),
    ("on", "on", True), ("1", "on", True), ("true", "on", True), ("yes", "on", True),
])
def test_browser_mode_env_parsing(monkeypatch, tmp_path, raw, mode, enabled):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CRAWLER_BROWSER", raw)
    settings = Settings.from_env()
    assert settings.browser_mode == mode and settings.browser is enabled


@pytest.mark.parametrize("raw", ["maybe", "both", "enabled", "2"])
def test_browser_mode_env_rejects_unknown(monkeypatch, tmp_path, raw):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CRAWLER_BROWSER", raw)
    with pytest.raises(ValueError, match="CRAWLER_BROWSER"):
        Settings.from_env()


def test_settings_legacy_bool_and_tri_state_compatibility():
    default = Settings()
    assert default.browser is False and default.browser_mode == "off" and default.browser_concurrency == 3
    assert Settings(browser=True).browser is True and Settings(browser=True).browser_mode == "on"
    assert Settings(browser=False).browser is False and Settings(browser=False).browser_mode == "off"
    assert Settings(browser="auto").browser is True and Settings(browser="auto").browser_mode == "auto"
    assert Settings(browser_mode="auto").browser is True and Settings(browser_mode="auto").browser_mode == "auto"
    assert Settings(browser_mode="on").browser is True and Settings(browser_mode="on").browser_mode == "on"
    assert Settings(browser_mode="off").browser is False and Settings(browser_mode="off").browser_mode == "off"
    assert replace(default, browser=True).browser_mode == "on"
    assert replace(Settings(browser_mode="auto"), browser=False).browser_mode == "off"
    with pytest.raises(ValueError, match="conflict"):
        Settings(browser="off", browser_mode="on")
    with pytest.raises(ValueError, match="CRAWLER_BROWSER"):
        Settings(browser=1)
    with pytest.raises(ValueError, match="CRAWLER_BROWSER"):
        Settings(browser_mode=1)


@pytest.mark.parametrize("raw,expected", [("", 3), ("1", 1), ("6", 6), (" 03 ", 3)])
def test_browser_concurrency_env_valid(monkeypatch, tmp_path, raw, expected):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CRAWLER_BROWSER_CONCURRENCY", raw)
    assert Settings.from_env().browser_concurrency == expected


@pytest.mark.parametrize("raw", ["0", "7", "-1", "3.0", "+2", "three", "\u0663", "9" * 10000])
def test_browser_concurrency_env_invalid(monkeypatch, tmp_path, raw):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CRAWLER_BROWSER_CONCURRENCY", raw)
    with pytest.raises(ValueError, match="CRAWLER_BROWSER_CONCURRENCY"):
        Settings.from_env()


@pytest.mark.parametrize("value", [0, 7, -1, True, 3.0, "3"])
def test_browser_concurrency_dataclass_validation(value):
    with pytest.raises(ValueError, match="CRAWLER_BROWSER_CONCURRENCY"):
        Settings(browser_concurrency=value)


def test_browser_robots_setting(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CRAWLER_BROWSER_ROBOTS", raising=False)
    assert Settings.from_env().browser_robots == Settings().browser_robots == "page"
    monkeypatch.setenv("CRAWLER_BROWSER_ROBOTS", " ALL ")
    assert Settings.from_env().browser_robots == "all"
    monkeypatch.setenv("CRAWLER_BROWSER_ROBOTS", "none")
    with pytest.raises(ValueError, match="CRAWLER_BROWSER_ROBOTS"):
        Settings.from_env()


# ---- 2. off mode & auto browser detection / doctor ----------------------------------------

async def test_off_mode_never_renders_or_creates_egress(tmp_path, monkeypatch):
    egress_created = []

    class FakeEgress:
        def __init__(self, **kwargs):
            egress_created.append(kwargs)

    replace_in_service(monkeypatch, EgressProxy=FakeEgress)
    replace_in_service(monkeypatch, decide_render=lambda html, md, **kw: RenderDecision(True, ("forced",), True),
    )
    service, fetcher = make_service(tmp_path, browser_mode="off")
    fetcher.add(URL, page_html(title="Static ok").encode("utf-8"))
    page = await service.scrape_url(URL, mode="auto")
    assert "rendering" not in page and JS_SHELL_WARNING in page["warnings"]
    assert egress_created == []
    with pytest.raises(BrowserUnavailable):
        await service.scrape_url(URL, mode="dynamic")
    with pytest.raises(BrowserUnavailable):
        await service.scrape_url(URL, mode="auto", wait_for_selector=".item")
    with pytest.raises(BrowserUnavailable):
        await service.capture_page(URL)
    await service.aclose()


async def test_auto_mode_without_installed_browser_behaves_as_off_with_note(tmp_path, monkeypatch):
    monkeypatch.setattr(browser_module, "_find_playwright_chromium", lambda: None)
    monkeypatch.setattr(browser_module, "_system_browser_candidates",
                        lambda kind: ([], ()))
    replace_in_service(monkeypatch, decide_render=lambda html, md, **kw: RenderDecision(True, ("empty_root",), True),
    )
    service, fetcher = make_service(tmp_path, browser_mode="auto")
    fetcher.add(URL, page_html(title="Static fallback").encode("utf-8"))
    status = inspect_browser_status(service.settings)
    assert status["mode"] == "auto" and status["effective_mode"] == "off"
    assert status["enabled"] is False and status["available"] is False and status["launch_verified"] is False
    assert "CRAWLER_BROWSER=auto" in status["note"]
    page = await service.scrape_url(URL, mode="auto")
    assert any("CRAWLER_BROWSER=auto" in w for w in page["warnings"])
    assert JS_SHELL_WARNING in page["warnings"]
    with pytest.raises(BrowserUnavailable, match="CRAWLER_BROWSER=auto"):
        await service.scrape_url(URL, mode="dynamic")
    with pytest.raises(BrowserUnavailable, match="CRAWLER_BROWSER=auto"):
        await service.capture_page(URL)
    await service.aclose()


def test_doctor_reports_browser_modes_honestly(tmp_path, monkeypatch, capsys):
    exe = tmp_path / "chrome-secret-path.exe"
    exe.write_bytes(b"bin")
    monkeypatch.setattr(browser_module, "_find_playwright_chromium", lambda: None)
    monkeypatch.setattr(browser_module, "_system_browser_candidates",
                        lambda kind: ([exe] if kind == "chrome" else [], ()))
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: object() if name == "playwright" else None)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CRAWLER_BROWSER", "auto")
    monkeypatch.setenv("CRAWLER_BROWSER_CONCURRENCY", "4")
    monkeypatch.delenv("CRAWLER_BROWSER_EXECUTABLE", raising=False)
    monkeypatch.setattr("sys.argv", ["local-crawler", "--project-dir", str(tmp_path), "doctor"])
    server.main()
    auto_ok = json.loads(capsys.readouterr().out)["browser"]
    assert auto_ok["mode"] == "auto" and auto_ok["effective_mode"] == "auto"
    assert auto_ok["enabled"] is True and auto_ok["concurrency"] == 4
    assert auto_ok["detected_source"] == "chrome" and auto_ok["launch_verified"] is False

    # Configured missing executable must NOT fall back silently to system Chrome.
    missing = tmp_path / "does-not-exist-secret.exe"
    monkeypatch.setenv("CRAWLER_BROWSER_EXECUTABLE", str(missing))
    monkeypatch.setattr("sys.argv", ["local-crawler", "--project-dir", str(tmp_path), "doctor"])
    server.main()
    auto_missing = json.loads(capsys.readouterr().out)["browser"]
    assert auto_missing["effective_mode"] == "off" and auto_missing["enabled"] is False
    assert auto_missing["browser_detected"] is False and auto_missing["available"] is False
    assert "does-not-exist-secret" not in json.dumps(auto_missing)

    monkeypatch.setenv("CRAWLER_BROWSER_EXECUTABLE", str(exe))
    monkeypatch.setenv("CRAWLER_BROWSER", "on")
    monkeypatch.setattr("sys.argv", ["local-crawler", "--project-dir", str(tmp_path), "doctor"])
    server.main()
    on_found = json.loads(capsys.readouterr().out)["browser"]
    assert on_found["mode"] == "on" and on_found["enabled"] is True
    assert on_found["detected_source"] == "configured" and on_found["launch_verified"] is False
    assert "chrome-secret-path" not in json.dumps(on_found)


# ---- 3. Render option validation across transports ----------------------------------------

@pytest.mark.parametrize("kwargs", [
    {"mode": "static", "wait_for_selector": ".item"},
    {"mode": "static", "wait_ms": 100},
    {"mode": "static", "scroll": False},
    {"mode": "static", "include_frames": False},
    {"mode": "static", "mobile": True},
    {"mode": "dynamic", "pages": "1"},
    {"mode": "auto", "pages": "1", "mobile": True},
    {"mode": "auto", "include_source_images": True, "wait_ms": 10},
    {"mode": "dynamic", "wait_ms": -1},
    {"mode": "dynamic", "wait_ms": 30001},
    {"mode": "dynamic", "wait_ms": True},
    {"mode": "dynamic", "wait_for_selector": ""},
    {"mode": "dynamic", "wait_for_selector": "   "},
    {"mode": "dynamic", "wait_for_selector": "x" * 501},
    {"mode": "dynamic", "scroll": "yes"},
    {"mode": "dynamic", "include_frames": 1},
    {"mode": "dynamic", "mobile": 0},
])
async def test_scrape_url_rejects_invalid_render_options(tmp_path, kwargs):
    renderer = FakeRenderer()
    service, fetcher = make_service(tmp_path, renderer=renderer)
    with pytest.raises(ValueError):
        await service.scrape_url(URL, **kwargs)
    assert renderer.calls == [] and fetcher.calls == []
    await service.aclose()


async def test_render_options_rejected_for_documents_and_non_html(tmp_path):
    renderer = FakeRenderer()
    service, fetcher = make_service(tmp_path, renderer=renderer)
    with pytest.raises(ValueError, match="문서"):
        await service.scrape_url("https://site.example/doc.pdf", mode="dynamic", wait_ms=100)
    with pytest.raises(ValueError, match="문서"):
        await service.scrape_url("https://site.example/doc.hwpx", mode="auto", mobile=True)
    # Disguised PDF (no .pdf extension) detected after static fetch in auto mode.
    from test_documents import make_pdf
    fetcher.add("https://site.example/download?id=9", make_pdf("pdf text"), "application/pdf")
    with pytest.raises(ValueError, match="문서"):
        await service.scrape_url("https://site.example/download?id=9", mode="auto", wait_for_selector=".x")
    # Plain text response in auto mode cannot use render options.
    fetcher.add("https://site.example/plain", b"hello plain text " * 20, "text/plain; charset=utf-8")
    with pytest.raises(ValueError, match="비HTML"):
        await service.scrape_url("https://site.example/plain", mode="auto", mobile=True)
    assert renderer.calls == []
    await service.aclose()


async def test_mcp_and_rest_and_cli_scrape_render_options(tmp_path, monkeypatch, capsys):
    renderer = FakeRenderer()
    service, fetcher = make_service(tmp_path, renderer=renderer)
    fetcher.add(URL, page_html().encode("utf-8"))

    async with Client(build_mcp(service)) as client:
        tools = await client.list_tools()
        names = {t.name for t in tools}
        assert len(tools) == len(TOOL_NAMES) == len(names) == 35
        assert names == set(TOOL_NAMES)
        assert {"extract_data", "interact_page", "manage_monitors", "deep_research"} <= names
        scrape_tool = next(t for t in tools if t.name == "scrape_url")
        assert {"wait_for_selector", "wait_ms", "scroll", "include_frames", "mobile"} <= set(
            scrape_tool.inputSchema["properties"]
        )
        assert len(scrape_tool.description or "") < 700
        ok = await client.call_tool(
            "scrape_url",
            {"url": URL, "mode": "dynamic", "wait_for_selector": "  .card  ",
             "wait_ms": 250, "scroll": False, "include_frames": False, "mobile": True},
        )
        assert ok.data["rendering"] == "browser"
        assert renderer.calls[-1][1] == RenderOptions(
            wait_for_selector=".card", wait_ms=250, scroll=False, include_frames=False, mobile=True
        )
        bad = await client.call_tool(
            "scrape_url", {"url": URL, "mode": "static", "mobile": True}, raise_on_error=False
        )
        assert bad.is_error

    with TestClient(create_http_app(service.settings, service), base_url="http://localhost") as client:
        r_bad_type = client.post("/api/scrape", headers=AUTH, json={"url": URL, "wait_ms": True})
        assert r_bad_type.status_code == 422
        r_static = client.post("/api/scrape", headers=AUTH,
                               json={"url": URL, "mode": "static", "scroll": False})
        assert r_static.status_code == 400
        r_ws = client.post("/api/scrape", headers=AUTH,
                           json={"url": URL, "mode": "dynamic", "wait_for_selector": "   "})
        assert r_ws.status_code == 400
        r_ok = client.post("/api/scrape", headers=AUTH,
                           json={"url": URL, "mode": "auto", "wait_for_selector": ".price", "ttl_hours": 0})
        assert r_ok.status_code == 200 and r_ok.json()["render"]["options"]["wait_for_selector"] == ".price"
    await service.aclose()


def test_cli_scrape_render_options(tmp_path, monkeypatch, capsys):
    renderer = FakeRenderer()
    service, _ = make_service(tmp_path, renderer=renderer)
    monkeypatch.setattr(server.Settings, "from_env", lambda: service.settings)
    monkeypatch.setattr(server, "CrawlerService", lambda settings: service)
    monkeypatch.setattr("sys.argv", [
        "local-crawler", "scrape", URL, "--mode", "dynamic",
        "--wait-for-selector", ".cli", "--wait-ms", "150", "--no-scroll", "--no-include-frames", "--mobile",
        "--ttl-hours", "0",
    ])
    server.main()
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["render"]["options"] == {
        "wait_for_selector": ".cli", "wait_ms": 150, "scroll": False, "include_frames": False, "mobile": True,
    }


# ---- 4. Option-aware caching & legacy compatibility ---------------------------------------

async def test_cache_distinguishes_render_options_and_legacy_archives(tmp_path):
    renderer = FakeRenderer()
    service, fetcher = make_service(tmp_path, renderer=renderer)
    fetcher.add(URL, page_html("<p>Static " + "body " * 80 + "</p>", title="Static").encode("utf-8"))

    first = await service.scrape_url(URL, mode="dynamic", wait_for_selector=".a")
    assert first["cached"] is False and len(renderer.calls) == 1
    same = await service.scrape_url(URL, mode="dynamic", wait_for_selector=" .a ")
    assert same["cached"] is True and len(renderer.calls) == 1

    # Each differing option must bypass the cached capture.
    for kwargs in (
        {"wait_for_selector": ".b"},
        {"wait_for_selector": ".a", "wait_ms": 10},
        {"wait_for_selector": ".a", "scroll": False},
        {"wait_for_selector": ".a", "include_frames": False},
        {"wait_for_selector": ".a", "mobile": True},
        {},  # default desktop must not reuse wait_for_selector=".a"
    ):
        reply = await service.scrape_url(URL, mode="dynamic", **kwargs)
        assert reply["cached"] is False

    # Latest cache is default options; mobile auto request must not reuse it.
    mobile = await service.scrape_url(URL, mode="dynamic", mobile=True)
    assert mobile["cached"] is False
    # Default auto request must not return a mobile cached capture.
    auto_desktop = await service.scrape_url(URL, mode="auto")
    assert auto_desktop["cached"] is False

    # Legacy browser capture without render.options matches default dynamic, not explicit options.
    legacy = service.archive.get_stored(URL, 10**12)
    legacy["rendering"] = "browser"
    legacy["engine"] = "trafilatura+chromium"
    legacy["render"] = {"requests": 1, "bytes": 100, "seconds": 0.1, "settled": True,
                        "blocked": {}, "limits_hit": []}
    expected_sha = hashlib.sha256(legacy["markdown"].encode("utf-8")).hexdigest()
    service.archive.save(legacy)
    assert service.read_archive(URL, expected_content_sha256=expected_sha)["markdown"] == legacy["markdown"]
    calls_before = len(renderer.calls)
    assert (await service.scrape_url(URL, mode="dynamic"))["cached"] is True
    assert len(renderer.calls) == calls_before
    assert (await service.scrape_url(URL, mode="dynamic", scroll=True))["cached"] is False
    assert len(renderer.calls) == calls_before + 1
    await service.aclose()


# ---- 5. Auto mode: decide_render + content comparison + empty/error/cancel ----------------

async def test_auto_mode_uses_decide_render_even_above_500_chars(tmp_path, monkeypatch):
    long_static = page_html("<p>" + "한국어 정적 기사 문장입니다. " * 60 + "</p>", title="긴 정적 글")
    assert len(long_static) > 500
    calls = []

    def fake_decide(html, markdown, *, url="", content_type="", page=None):
        calls.append((url, len(markdown)))
        return RenderDecision(render=True, reasons=("stale_ssr_hydration",), strong=True)

    replace_in_service(monkeypatch, decide_render=fake_decide)
    rendered_html = long_static.replace(
        "</article>",
        "<section><h2>추가 댓글과 부록</h2><p>"
        + "렌더링 뒤에 불러온 추가 설명과 수치 자료가 여기에 표시됩니다. " * 15
        + "</p></section></article>",
    )
    renderer = FakeRenderer(RichRenderedPage(html=rendered_html.encode("utf-8"), final_url=URL))
    service, fetcher = make_service(tmp_path, renderer=renderer)
    fetcher.add(URL, long_static.encode("utf-8"))
    page = await service.scrape_url(URL, mode="auto")
    assert calls and calls[0][0] == URL
    assert page["rendering"] == "browser" and len(renderer.calls) == 1
    assert "추가 댓글과 부록" in page["markdown"]
    assert page["render"]["decision"] == {
        "render": True, "strong": True, "reasons": ["stale_ssr_hydration"],
    }
    await service.aclose()


async def test_auto_mode_weak_decision_renders_and_a_plain_page_does_not(tmp_path, monkeypatch):
    replace_in_service(
        monkeypatch, decide_render=lambda html, md, **kw: RenderDecision(True, ("minor_script",), strong=False))
    renderer = FakeRenderer()
    service, fetcher = make_service(tmp_path, renderer=renderer)
    fetcher.add(URL, page_html(title="Static").encode("utf-8"))
    await service.scrape_url(URL, mode="auto")
    assert len(renderer.calls) == 1

    replace_in_service(monkeypatch, decide_render=lambda html, md, **kw: RenderDecision(False, ("prose",), False))
    page = await service.scrape_url(URL, mode="auto", ttl_hours=0)
    assert len(renderer.calls) == 1 and not any("JS 렌더링" in w for w in page["warnings"])
    await service.aclose()


async def test_auto_mode_reports_a_weak_clue_when_no_browser_is_available(tmp_path, monkeypatch):
    replace_in_service(
        monkeypatch, decide_render=lambda html, md, **kw: RenderDecision(True, ("minor_script",), strong=False))
    service, fetcher = make_service(tmp_path, renderer=FakeRenderer())
    monkeypatch.setattr(service, "_browser_available_for_mode", lambda: (False, "브라우저 없음"))
    fetcher.add(URL, page_html(title="Static").encode("utf-8"))
    page = await service.scrape_url(URL, mode="auto")
    assert "rendering" not in page
    assert any("약한 JS 렌더링 단서" in w and "minor_script" in w for w in page["warnings"])
    await service.aclose()


@pytest.mark.parametrize("html,markdown,reasons,expected", [
    (b"<p>short</p><script>go()</script>", "short", (), True),
    (b"<p>short</p><script type='application/ld+json'>{}</script>", "short", (), False),
    (b"<p>short</p>", "short", (), False),
    (b"<p>short</p><iframe src='/a'></iframe>", "short", (), True),
    (b"<p>short</p><my-card></my-card>", "short", (), True),
    (b"<div><template shadowrootmode='open'><p>x</p></template></div>", "short", (), True),
    (b"<body><p>a</p></body></html><p>b</p>", "short", (), True),
    (b"<p>long</p><script>go()</script>", "long " * 400, (), False),
    (b"<p>sign in</p><script>go()</script>", "short", ("login_or_challenge",), False),
])
def test_second_look_is_limited_to_short_pages_that_may_be_incomplete(html, markdown, reasons, expected):
    assert rendered_page.worth_a_second_look(html, markdown, reasons) is expected


@pytest.mark.parametrize("bad_html,expected_note", [
    (page_html("<p>We use cookies to improve your experience. Manage cookies. Accept all cookies. Reject all.</p>" * 4,
               title="Cookie Preferences"), "쿠키/동의"),
    (page_html("<p>필수 쿠키와 선택 쿠키 설정 안내입니다. 모두 동의 또는 모두 거부 후 동의하고 계속하세요.</p>" * 5,
               title="쿠키 설정"), "쿠키/동의"),
    (page_html("<p>Sorry, this page could not be found on our server.</p>" * 6, title="404 Not Found"), "오류/접근 제한"),
    (page_html("<p>요청하신 페이지를 찾을 수 없습니다. 주소를 다시 확인해 주세요.</p>" * 6, title="오류"), "오류/접근 제한"),
    (page_html("<p>" + "Completely unrelated sidebar advertisement promo text. " * 25 + "</p>",
               title="Other Page"), "상당 부분이 사라져"),
    (page_html("<p>" + "word " * 120 + "</p>", title="Repeat"), "반복 문구"),
])
async def test_auto_mode_rejects_bad_rendered_replacements(tmp_path, monkeypatch, bad_html, expected_note):
    good_static = page_html(
        "<p>연구팀은 실험 장치의 온도와 압력을 세밀하게 측정하여 재현 가능한 결과를 확인했습니다. "
        "또한 비교 집단의 자료를 함께 분석하고 해석의 한계를 구체적으로 정리했습니다. "
        "추가 관측 자료는 부록 표에 공개되어 있으며 원문 출처와 날짜를 대조할 수 있습니다.</p>",
        title="좋은 정적 기사",
    )
    replace_in_service(monkeypatch, decide_render=lambda html, md, **kw: RenderDecision(True, ("suspicious",), strong=True),
    )
    renderer = FakeRenderer(RichRenderedPage(html=bad_html.encode("utf-8"), final_url=URL))
    service, fetcher = make_service(tmp_path, renderer=renderer)
    fetcher.add(URL, good_static.encode("utf-8"))
    page = await service.scrape_url(URL, mode="auto")
    assert page["rendering"] == "static"
    assert "재현 가능한 결과" in page["markdown"]
    assert any(expected_note in w for w in page["warnings"]), page["warnings"]
    await service.aclose()


async def test_auto_mode_empty_static_and_raised_static_error_still_try_browser(tmp_path, monkeypatch):
    replace_in_service(monkeypatch, decide_render=lambda html, md, **kw: RenderDecision(True, ("empty_dom",), strong=True),
    )
    renderer = FakeRenderer(RichRenderedPage(html=page_html(title="From Browser").encode("utf-8"), final_url=URL))
    service, fetcher = make_service(tmp_path, renderer=renderer)
    fetcher.add(URL, SHELL_HTML.encode("utf-8"))
    page = await service.scrape_url(URL, mode="auto")
    assert page["rendering"] == "browser" and page["title"] == "From Browser"

    # Now make _html_page raise a non-refusal ExtractionError; strong decision must still try browser.
    real_html_page = service_module._html_page
    raised_once = []

    def flaky_html(content, url, **kwargs):
        if not raised_once:
            raised_once.append(True)
            raise ExtractionError("HTML could not be parsed.")
        return real_html_page(content, url, **kwargs)

    monkeypatch.setattr(service_module, "_html_page", flaky_html)
    page2 = await service.scrape_url(URL, mode="auto", ttl_hours=0)
    assert page2["rendering"] == "browser" and raised_once == [True]
    await service.aclose()


async def test_auto_mode_never_renders_after_non_retryable_errors_or_challenges(tmp_path, monkeypatch):
    replace_in_service(monkeypatch, decide_render=lambda html, md, **kw: RenderDecision(True, ("always",), strong=True),
    )
    renderer = FakeRenderer()
    service, fetcher = make_service(tmp_path, renderer=renderer)
    for err in (
        CrawlerNetworkError("HTTP 403", url=URL, status_code=403),
        CrawlerNetworkError("HTTP 500", url=URL, status_code=500),
        CrawlerNetworkError("robots.txt disallows", url=URL),
    ):
        fetcher.responses[URL] = err
        with pytest.raises(CrawlerNetworkError):
            await service.scrape_url(URL, mode="auto")
    login_html = (
        b"<html><head><title>Login</title></head>"
        b"<body><form><input type='password'></form></body></html>"
    )
    fetcher.add(URL, login_html)
    with pytest.raises(ExtractionError, match="login"):
        await service.scrape_url(URL, mode="auto")
    assert renderer.calls == []
    await service.aclose()


@pytest.mark.parametrize("code", ["challenge", "login_required"])
async def test_a_check_or_login_page_in_the_browser_is_the_reason_when_the_answer_had_no_text(tmp_path, monkeypatch, code):
    replace_in_service(monkeypatch, decide_render=lambda html, md, **kw: RenderDecision(True, ("always",), strong=True))

    async def stopped(url, options):
        raise BrowserRenderError("The browser met a page that it does not pass.", code=code)

    renderer = FakeRenderer(stopped)
    service, fetcher = make_service(tmp_path, renderer=renderer)
    fetcher.add(URL, b'<html><head><script src="/_Incapsula_Resource?SWJIYLWA=1a2b"></script></head><body></body></html>')
    with pytest.raises(BrowserRenderError, match="does not pass") as failure:
        await service.scrape_url(URL, mode="auto")
    assert error_code(failure.value) == code and len(renderer.calls) == 1
    assert service.archive.get_stored(URL, 10**12) is None
    fetcher.add(URL, page_html(title="Kept static").encode("utf-8"))      # text that is there stays
    page = await service.scrape_url(URL, mode="auto")
    assert page["title"] == "Kept static" and any("does not pass" in w for w in page["warnings"])
    await service.aclose()


async def test_auto_mode_decide_render_error_fails_soft(tmp_path, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("bad heuristic")

    replace_in_service(monkeypatch, decide_render=boom)
    renderer = FakeRenderer()
    service, fetcher = make_service(tmp_path, renderer=renderer)
    fetcher.add(URL, page_html(title="Kept static").encode("utf-8"))
    page = await service.scrape_url(URL, mode="auto")
    assert renderer.calls == [] and page["title"] == "Kept static"
    assert any("판별에 실패" in w for w in page["warnings"])
    await service.aclose()


async def test_render_cancellation_propagates_without_archiving(tmp_path):
    async def cancelled(url, options):
        raise asyncio.CancelledError()

    service, _ = make_service(tmp_path, renderer=FakeRenderer(cancelled))
    with pytest.raises(asyncio.CancelledError):
        await service.scrape_url(URL, mode="dynamic")
    assert service.archive.get_stored(URL, 10**12) is None
    await service.aclose()


# ---- 6. Pipeline: flatten_rendered_html, egress, truthful metadata, scrape_fields ---------

async def test_rendered_html_flattens_frames_and_archives_truthfully(tmp_path, monkeypatch):
    seen_flatten = []

    def fake_flatten(html: str, frames=(), *, url: str = "") -> FlattenedHtml:
        seen_flatten.append((url, len(frames), frames[0].html if frames else ""))
        inlined = html.replace(
            '<iframe data-lrc-frame="0"></iframe>',
            f"<section><h2>프레임 본문</h2><p>{frames[0].html}</p></section>",
        )
        return FlattenedHtml(
            html=inlined, frames_inlined=1, shadow_roots=2, removed={"cookie_banner": 1}
        )

    replace_in_service(monkeypatch, flatten_rendered_html=fake_flatten)
    raw = (
        '<html><head><title>Main</title></head><body><article><h1>Main</h1>'
        f'{ARTICLE}<iframe data-lrc-frame="0"></iframe></article></body></html>'
    ).encode("utf-8")
    rendered = RichRenderedPage(
        html=raw,
        final_url=URL,
        frames=(CapturedFrame(index=0, url="https://site.example/f", html="한국어 프레임 내용입니다."),),
        settle_reason="timeout_quiet",
        selector_found=False,
        frames_omitted={"frame_cap": 2},
        scrolled=True,
    )
    service, _ = make_service(tmp_path, renderer=FakeRenderer(rendered))
    page = await service.scrape_url(URL, mode="dynamic", wait_for_selector=".missing")
    assert seen_flatten == [(URL, 1, "한국어 프레임 내용입니다.")]
    assert "한국어 프레임 내용입니다." in page["markdown"]
    meta = page["render"]
    assert meta["frames_inlined"] == 1 and meta["shadow_roots"] == 2
    assert meta["removed"] == {"cookie_banner": 1}
    assert meta["frames_captured"] == 1 and meta["frames_omitted"] == {"frame_cap": 2}
    assert meta["settle_reason"] == "timeout_quiet" and meta["selector_found"] is False
    assert meta["scrolled"] is True and meta["partial"] is True
    assert page["quality"]["status"] == "needs_review"
    assert any("선택자" in w for w in page["warnings"])
    assert any("iframe" in w for w in page["warnings"])

    stored = service.archive.get_stored(URL, 10**12)
    assert stored["render"] == meta
    fields_view = select_fields(stored, ["metadata", "markdown"], service.archive)
    assert fields_view["rendering"] == "browser" and fields_view["render"]["partial"] is True
    await service.aclose()


async def test_flatten_error_fails_soft_and_oversize_fails_closed(tmp_path, monkeypatch):
    def broken(html, frames=(), *, url=""):
        raise RuntimeError("malformed frame")

    replace_in_service(monkeypatch, flatten_rendered_html=broken)
    service, _ = make_service(tmp_path, renderer=FakeRenderer())
    page = await service.scrape_url(URL, mode="dynamic")
    assert page["render"]["flatten_failed"] is True and page["render"]["partial"] is True
    assert page["quality"]["status"] == "needs_review"

    def bomb(html, frames=(), *, url=""):
        return FlattenedHtml(html="<p>" + "A" * (service.settings.max_download_bytes + 100) + "</p>")

    replace_in_service(monkeypatch, flatten_rendered_html=bomb)
    with pytest.raises(ValueError, match="크기 한도"):
        await service.scrape_url(URL, mode="dynamic", ttl_hours=0)
    await service.aclose()


async def test_service_wires_egress_and_concurrency_when_supported(tmp_path, monkeypatch):
    created = {}

    class FakeEgress:
        def __init__(self, *, resolver=None):
            created["resolver"] = resolver
            created["closed"] = False

        async def open_session(self, *, max_total_bytes: int):
            raise NotImplementedError

        async def aclose(self):
            created["closed"] = True

    class NewBrowserRenderer:
        def __init__(self, settings, fetcher, *, driver_factory=None, limits=None, egress=None, concurrency=3):
            created["concurrency"] = concurrency
            created["egress"] = egress
            self.enabled = bool(settings.browser)

        async def aclose(self):
            pass

    replace_in_service(monkeypatch, EgressProxy=FakeEgress)
    monkeypatch.setattr(service_module, "BrowserRenderer", NewBrowserRenderer)

    async def resolver(host, port):
        return ["93.184.216.34"]

    fetcher = RenderFetcher()
    fetcher._resolver = resolver
    service, _ = make_service(tmp_path, browser_mode="on", fetcher=fetcher, concurrency=5)
    assert created["concurrency"] == 5 and created["resolver"] is resolver
    assert isinstance(created["egress"], FakeEgress)
    await service.aclose()
    assert created["closed"] is True


# ---- 7. capture_page across MCP, REST, CLI ------------------------------------------------

async def test_capture_page_mcp_rest_cli_and_safety(tmp_path, monkeypatch, capsys):
    png = make_png(64, 48)
    shot = Screenshot(png=png, width=64, height=48, full_page=True, truncated=False)
    renderer = FakeRenderer(
        RichRenderedPage(html=b"<p>x</p>", final_url=URL, screenshot=shot, settle_reason="idle", scrolled=True)
    )
    service, fetcher = make_service(tmp_path, renderer=renderer)

    # Disallowed URLs, document suffix, non-bool flags, robots refusal.
    for bad in ("file:///etc/passwd", "http://127.0.0.1/", "http://10.0.0.5/", "https://site.example/a.pdf"):
        with pytest.raises(ValueError):
            await service.capture_page(bad)
    with pytest.raises(ValueError):
        await service.capture_page(URL, full_page="yes")
    fetcher.robots_refused.add(URL)
    with pytest.raises(CrawlerNetworkError, match="robots"):
        await service.capture_page(URL)
    fetcher.robots_refused.clear()
    assert renderer.calls == []

    # MCP returns metadata JSON + typed PNG ImageContent, never archived.
    async with Client(build_mcp(service)) as client:
        res = await client.call_tool("capture_page", {"url": URL, "full_page": True, "mobile": True})
        assert len(res.content) == 2
        meta = json.loads(res.content[0].text)
        assert res.content[1].type == "image" and res.content[1].mimeType == "image/png"
        assert base64.b64decode(res.content[1].data) == png
        assert meta["archived"] is False and meta["full_page"] is True and meta["mobile"] is True
        assert meta["image_sha256"] == hashlib.sha256(png).hexdigest()
        assert renderer.calls[-1][1] == RenderOptions(screenshot="full", mobile=True)
        assert service.archive.get_stored(URL, 10**12) is None

    # REST enforces auth/Origin and returns metadata only (no pixels).
    with TestClient(create_http_app(service.settings, service), base_url="http://localhost") as client:
        assert client.post("/api/capture-page", json={"url": URL}).status_code == 401
        assert client.post("/api/capture-page", headers=AUTH | {"Origin": "https://evil.example"},
                           json={"url": URL}).status_code == 403
        assert client.post("/api/capture-page", headers=AUTH,
                           json={"url": URL, "mobile": 1}).status_code == 422
        resp = client.post("/api/capture-page", headers=AUTH, json={"url": URL, "full_page": True})
        assert resp.status_code == 200
        body = resp.json()
        assert body["pixel_delivery"] == "mcp_only" and body["pixels_delivered"] is False
        assert body["archived"] is False and "data" not in body
    await service.aclose()


def test_cli_capture_page_writes_new_file_and_never_overwrites(tmp_path, monkeypatch, capsys):
    png = make_png(64, 48)
    shot = Screenshot(png=png, width=64, height=48, full_page=True, truncated=False)
    renderer = FakeRenderer(
        RichRenderedPage(html=b"<p>x</p>", final_url=URL, screenshot=shot, settle_reason="idle", scrolled=True)
    )
    service, _ = make_service(tmp_path, renderer=renderer)
    out_file = tmp_path / "out" / "shot.png"
    monkeypatch.setattr(server.Settings, "from_env", lambda: service.settings)
    monkeypatch.setattr(server, "CrawlerService", lambda settings: service)
    monkeypatch.setattr("sys.argv", [
        "local-crawler", "capture-page", URL, "--output", str(out_file), "--full-page", "--mobile",
    ])
    server.main()
    cli_meta = json.loads(capsys.readouterr().out)
    assert out_file.read_bytes() == png and cli_meta["pixel_delivery"] == "file"
    assert cli_meta["archived"] is False

    # Existing file refused BEFORE invoking browser.
    calls_before = len(renderer.calls)
    monkeypatch.setattr("sys.argv", [
        "local-crawler", "capture-page", URL, "--output", str(out_file),
    ])
    with pytest.raises(SystemExit) as exc:
        server.main()
    assert exc.value.code == 1 and len(renderer.calls) == calls_before
    assert out_file.read_bytes() == png

    # Symlink target refused BEFORE invoking browser.
    link_path = tmp_path / "out" / "link.png"
    orig_is_symlink = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda self: True if self == link_path else orig_is_symlink(self))
    monkeypatch.setattr("sys.argv", [
        "local-crawler", "capture-page", URL, "--output", str(link_path),
    ])
    with pytest.raises(SystemExit) as exc:
        server.main()
    assert exc.value.code == 1 and len(renderer.calls) == calls_before
    monkeypatch.setattr(Path, "is_symlink", orig_is_symlink)

    # Failed capture exits 1 without creating the output file.
    missing_out = tmp_path / "out" / "none.png"
    service.browser = FakeRenderer(RichRenderedPage(html=b"<p>x</p>", final_url=URL, screenshot=None))
    monkeypatch.setattr("sys.argv", [
        "local-crawler", "capture-page", URL, "--output", str(missing_out),
    ])
    with pytest.raises(SystemExit) as exc:
        server.main()
    assert exc.value.code == 1 and not missing_out.exists()
    assert service.archive.get_stored(URL, 10**12) is None


async def test_capture_page_bounds_and_invalid_png(tmp_path):
    # Invalid bytes
    bad_shot = Screenshot(png=b"not-a-png", width=1, height=1, full_page=False)
    service, _ = make_service(
        tmp_path, renderer=FakeRenderer(RichRenderedPage(html=b"<p>x</p>", final_url=URL, screenshot=bad_shot))
    )
    res = await service.capture_page(URL, pixels=True)
    assert res.metadata["visual_status"] == "visual_unavailable" and res._png is None

    # Exceeds MCP byte limit (192 KiB) via valid uncompressed PNG (no disallowed tEXt chunks)
    big_mcp_png = make_png(256, 770, level=0)
    assert len(big_mcp_png) > MAX_IMAGE_BYTES
    big_shot = Screenshot(png=big_mcp_png, width=256, height=770, full_page=True)
    service.browser = FakeRenderer(RichRenderedPage(html=b"<p>x</p>", final_url=URL, screenshot=big_shot))
    res_big = await service.capture_page(URL, pixels=True)
    assert res_big.metadata["reason"] == "image_byte_limit" and res_big._png is None
    # Still within CLI 2 MiB limit:
    res_cli = await service.capture_page(URL, pixels=True, max_png_bytes=MAX_CAPTURE_PNG_BYTES)
    assert res_cli._png == big_mcp_png
    assert res_cli.metadata["width"] == 256 and res_cli.metadata["height"] == 770
    # Exceeds CLI 2 MiB limit:
    huge = Screenshot(png=b"\x89PNG\r\n\x1a\n" + b"\0" * (MAX_CAPTURE_PNG_BYTES + 10),
                      width=16, height=16, full_page=True)
    service.browser = FakeRenderer(RichRenderedPage(html=b"<p>x</p>", final_url=URL, screenshot=huge))
    res_huge = await service.capture_page(URL, pixels=True, max_png_bytes=MAX_CAPTURE_PNG_BYTES)
    assert res_huge.metadata["reason"] == "image_byte_limit" and res_huge._png is None

    # Near wire limit (valid PNG, <= MAX_IMAGE_BYTES, but base64 + metadata > MAX_IMAGE_WIRE_BYTES)
    near_wire = make_png(256, 764, level=0)
    assert len(near_wire) <= MAX_IMAGE_BYTES
    service.browser = FakeRenderer(
        RichRenderedPage(html=b"<p>x</p>", final_url=URL, screenshot=Screenshot(near_wire, 256, 764, False))
    )
    assert (await service.capture_page(URL, pixels=True)).metadata["reason"] == "image_wire_limit"

    # Cancellation leaves archive clean.
    async def cancelled(url, options):
        raise asyncio.CancelledError()

    service.browser = FakeRenderer(cancelled)
    with pytest.raises(asyncio.CancelledError):
        await service.capture_page(URL, pixels=True)
    assert service.archive.get_stored(URL, 10**12) is None
    await service.aclose()


# ---- 8. batch_scrape and crawl_docs remain static ----------------------------------------

async def test_batch_scrape_and_crawl_docs_never_use_browser(tmp_path, monkeypatch):
    replace_in_service(monkeypatch, decide_render=lambda html, md, **kw: RenderDecision(True, ("shell",), True),
    )
    renderer = FakeRenderer()
    service, fetcher = make_service(tmp_path, browser_mode="on", renderer=renderer)
    shell = SHELL_HTML.replace("</div>", "</div><p>Loading content...</p>").encode("utf-8")
    fetcher.add(URL, shell)
    batch = await service.batch_scrape([URL], save_to_archive=False)
    assert batch["mode"] == "static" and renderer.calls == []
    crawled = await service.crawl_docs(URL, max_depth=0)
    assert crawled["saved"] == 1 and renderer.calls == []
    await service.aclose()
