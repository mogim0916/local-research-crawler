"""scrape_url formats, page actions and screenshots.

Fakes exercise the policy where the real driver applies it (the request gate, the service,
the MCP image block). One test drives a real headless Chromium against a local server and
is skipped when Playwright or Chromium is not installed.
"""

import base64
import hashlib
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastmcp import Client
from mcp.types import ImageContent
from test_browser import URL, FakeDriver, RenderFetcher, make_service, page_html

from local_crawler import browser as browser_module
from local_crawler.browser import (
    BrowserUnavailable, PageAction, PlaywrightDriver, RawRender, RenderGate, RenderLimits, RequestInfo,
    normalize_actions,
)
from local_crawler.config import Settings
from local_crawler.server import BROWSER_OFF_NOTE, BROWSER_ON_NOTE, ScrapeInput, build_mcp
from local_crawler.service import CrawlerService

PNG = b"\x89PNG\r\n\x1a\n" + b"synthetic screenshot bytes"
STEPS = [{"type": "click", "text": "Load more"}, {"type": "scroll", "times": 2},
         {"type": "click", "selector": "#vote"}]


class OptionDriver(FakeDriver):
    """A fake that, like PlaywrightDriver, asks the gate about requests before and after actions."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.options = []
        self.decisions = []

    async def render(self, url, gate, limits, options=None):
        self.options.append((options, limits))
        results = []
        if options and options.actions:
            self.decisions.append(await gate.decide(RequestInfo("https://app.example/api", "fetch", "POST")))
            gate.begin_actions()
            for number, action in enumerate(options.actions, 1):
                status = "done"
                if action.selector == "#vote":  # the step whose click would post a form
                    decision = await gate.decide(RequestInfo("https://app.example/vote", "document", "POST", True))
                    self.decisions.append(decision)
                    status = "write_refused" if decision else "done"
                else:
                    self.decisions.append(await gate.decide(RequestInfo("https://app.example/more", "fetch", "GET")))
                results.append({"step": number, **action.record(), "status": status})
        raw = await super().render(url, gate, limits)
        shot = PNG if options and options.screenshot else None
        info = ({"media_type": "image/png", "width": 1280, "height": 800,
                 "full_page": options.screenshot == "full_page", "clipped": False} if shot else None)
        return RawRender(html=raw.html, final_url=raw.final_url, status=raw.status, headers=raw.headers,
                         settled=raw.settled, screenshot=shot, screenshot_info=info,
                         action_results=tuple(results))


async def _allow(_url):
    return None


# ---- request gate and step shapes ----------------------------------------------------------

async def test_gate_lets_a_page_post_while_loading_but_only_read_after_the_first_action():
    gate = RenderGate(URL, RenderLimits(), check_public=_allow, check_robots=_allow)
    assert await gate.decide(RequestInfo("https://app.example/api", "fetch", "POST")) is None
    gate.begin_actions()
    assert await gate.decide(RequestInfo("https://app.example/api", "fetch", "POST")) == "write_after_action"
    assert await gate.decide(RequestInfo("https://app.example/vote", "document", "PUT", True)) == "method"
    assert await gate.decide(RequestInfo("https://app.example/more", "fetch", "GET")) is None
    assert await gate.decide(RequestInfo("https://app.example/more", "fetch", "OPTIONS")) is None
    assert gate.summary()["blocked"] == {"write_after_action": 1, "method": 1}


@pytest.mark.parametrize("step", [
    {"type": "click"}, {"type": "click", "selector": "a", "text": "More"},
    {"type": "click", "text": "More", "times": 2}, {"type": "scroll", "selector": "#feed"},
    {"type": "wait"}, {"type": "wait", "milliseconds": 9000}, {"type": "type", "text": "secret"},
    {"type": "click", "text": "More", "script": "alert(1)"}, {"type": "scroll", "times": 11},
])
def test_page_action_shapes_are_checked(step):
    with pytest.raises(ValueError):
        normalize_actions([step])


def test_page_actions_record_only_what_applies():
    steps = normalize_actions(STEPS + [{"type": "wait", "milliseconds": 500}])
    assert [step.record() for step in steps] == [
        {"type": "click", "text": "Load more"}, {"type": "scroll", "direction": "down", "times": 2},
        {"type": "click", "selector": "#vote"}, {"type": "wait", "milliseconds": 500}]
    with pytest.raises(ValueError, match="At most 10"):
        normalize_actions([{"type": "scroll"}] * 11)
    assert normalize_actions(None) == () and isinstance(steps[0], PageAction)


# ---- service -------------------------------------------------------------------------------

async def test_screenshots_and_actions_need_the_browser_and_say_how_to_turn_it_on(tmp_path):
    service, fetcher, created = make_service(tmp_path, OptionDriver(), browser=False)
    for arguments in ({"formats": ["screenshot"]}, {"actions": STEPS}):
        with pytest.raises(BrowserUnavailable, match="CRAWLER_BROWSER=on"):
            await service.scrape_url(URL, **arguments)
    with pytest.raises(ValueError, match="mode=auto or dynamic"):
        await service.scrape_url(URL, mode="static", actions=STEPS)
    assert fetcher.calls == [] and fetcher.robots_calls == [] and created == []


async def test_screenshot_is_saved_by_digest_and_loads_images_for_the_picture(tmp_path):
    driver = OptionDriver()
    service, _, _ = make_service(tmp_path, driver)
    result = await service.scrape_url(URL, formats=["markdown", "full_page_screenshot"])
    shot = result["screenshot"]
    digest = hashlib.sha256(PNG).hexdigest()
    assert shot["sha256"] == digest and shot["file"] == f"screenshots/{digest[:2]}/{digest}.png"
    assert shot["full_page"] is True and shot["bytes"] == len(PNG) and shot["media_type"] == "image/png"
    assert (tmp_path / shot["file"]).read_bytes() == PNG and service.read_screenshot(shot) == PNG
    assert result["formats"] == ["markdown", "full_page_screenshot"] and "Rendered research prose" in result["markdown"]
    options, limits = driver.options[0]
    assert options.screenshot == "full_page" and options.actions == ()
    assert {"image", "font"}.isdisjoint(limits.blocked_resource_types) and "media" in limits.blocked_resource_types
    # Only a file this service named and whose bytes still match its digest is read back.
    for forged in ({**shot, "sha256": "0" * 64}, {**shot, "file": "../archive.db"},
                   {**shot, "file": shot["file"].replace(digest[:2] + "/", "zz/")}):
        assert service.read_screenshot(forged) is None
    (tmp_path / shot["file"]).write_bytes(b"changed")
    assert service.read_screenshot(shot) is None


async def test_actions_are_recorded_and_a_page_read_after_clicks_is_not_reused_as_the_plain_page(tmp_path):
    driver = OptionDriver()
    service, fetcher, _ = make_service(tmp_path, driver)
    result = await service.scrape_url(URL, actions=STEPS)
    assert [step["status"] for step in result["actions"]] == ["done", "done", "write_refused"]
    assert driver.decisions == [None, None, None, "write_after_action"]
    assert result["rendering"] == "browser" and result["render"]["actions"] == 3
    assert any("동작 3(click '#vote')" in warning and "write_refused" in warning for warning in result["warnings"])
    assert any("write_after_action 1건" in warning for warning in result["warnings"])
    assert driver.options[0][1].action_seconds == browser_module.ACTION_SECONDS
    assert service.archive.get(URL, 3600)["actions"][0] == {"step": 1, "type": "click", "text": "Load more",
                                                           "status": "done"}
    fetcher.add(URL, page_html(title="Plain article").encode())
    plain = await service.scrape_url(URL)
    assert fetcher.calls == [(URL, None)] and "actions" not in plain and plain["title"] == "Plain article"


async def test_links_and_raw_html_formats(tmp_path):
    service, fetcher, _ = make_service(tmp_path, OptionDriver(), browser=False)
    html = page_html(body=("<p>" + "Static prose about the topic in full sentences. " * 12 + "</p>"
                           "<a href='/next'>Next</a> <a href='https://other.example/x'>Other</a>"))
    fetcher.add(URL, html.encode())
    result = await service.scrape_url(URL, formats=["links", "html"])
    assert "markdown" not in result and result["formats"] == ["links", "html"]
    assert result["links"] == ["https://app.example/next", "https://other.example/x"]
    assert result["links_count"] == 2 and result["links_truncated"] is False
    assert result["html"] == html and result["html_source"] == "server_response"
    assert result["html_sha256"] == hashlib.sha256(html.encode()).hexdigest()
    assert (await service.scrape_url(URL, formats=["links"]))["cached"] is True
    assert len(fetcher.calls) == 1
    await service.scrape_url(URL, formats=["html"])  # raw HTML is not stored, so it is fetched again
    assert len(fetcher.calls) == 2


async def test_default_response_is_unchanged_and_formats_are_checked(tmp_path):
    service, fetcher, _ = make_service(tmp_path, OptionDriver(), browser=False)
    fetcher.add(URL, page_html().encode())
    result = await service.scrape_url(URL)
    assert not {"formats", "links", "html", "screenshot", "actions"} & result.keys()
    for formats, message in (([], "non-empty"), (["pdf"], "Unknown format"),
                             (["screenshot", "full_page_screenshot"], "not both")):
        with pytest.raises(ValueError, match=message):
            await service.scrape_url(URL, formats=formats)


def test_rest_input_takes_formats_and_typed_actions():
    body = ScrapeInput(url=URL, formats=["links"], actions=[{"type": "click", "text": "Load more"}])
    assert body.model_dump()["actions"][0]["text"] == "Load more"
    with pytest.raises(ValueError):
        ScrapeInput(url=URL, actions=[{"type": "click", "text": "x", "script": "alert(1)"}])


async def test_mcp_returns_the_screenshot_as_an_image_and_says_whether_the_browser_is_on(tmp_path):
    service, _, _ = make_service(tmp_path, OptionDriver())
    async with Client(build_mcp(service)) as client:
        tool = {tool.name: tool for tool in await client.list_tools()}["scrape_url"]
        assert tool.description.endswith(BROWSER_ON_NOTE)
        assert {"formats", "actions"} <= tool.inputSchema["properties"].keys()
        result = await client.call_tool("scrape_url", {"url": URL, "formats": ["screenshot"],
                                                       "actions": [{"type": "scroll"}]})
    images = [block for block in result.content if isinstance(block, ImageContent)]
    assert len(images) == 1 and base64.b64decode(images[0].data) == PNG and images[0].mimeType == "image/png"
    assert result.structured_content["screenshot"]["sha256"] == hashlib.sha256(PNG).hexdigest()
    assert json.loads(result.content[0].text)["actions"][0]["status"] == "done"
    (tmp_path / "off").mkdir()
    off, _, _ = make_service(tmp_path / "off", OptionDriver(), browser=False)
    async with Client(build_mcp(off)) as client:
        tool = {tool.name: tool for tool in await client.list_tools()}["scrape_url"]
        assert tool.description.endswith(BROWSER_OFF_NOTE)


# ---- real Chromium -------------------------------------------------------------------------

PARAGRAPH = "<p>" + "Measured findings from the field survey are described in plain sentences. " * 6 + "</p>"
LOCAL_PAGE = f"""<html><head><title>Survey results</title></head><body><article><h1>Survey results</h1>
{PARAGRAPH * 24}<div id="more"></div><button id="load">Load more</button>
<form method="post" action="/vote"><button id="vote">Vote</button></form><div id="feed"></div></article>
<script>
document.getElementById('load').addEventListener('click', async () => {{
  document.getElementById('more').innerHTML = await (await fetch('/more')).text(); }});
let loaded = false;
window.addEventListener('scroll', async () => {{
  if (loaded || window.scrollY + innerHeight < document.body.scrollHeight - 50) return;
  loaded = true;
  document.getElementById('feed').insertAdjacentHTML('beforeend', await (await fetch('/page2')).text()); }});
</script></body></html>"""
LOCAL_PARTS = {"/": LOCAL_PAGE,
               "/more": "<p>Second batch of findings arrived after the click on the button.</p>",
               "/page2": "<p class='late'>Infinite scroll delivered the third batch of observations.</p>"}


@pytest.fixture
def local_site():
    posts = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            body = LOCAL_PARTS.get(self.path)
            self.send_response(200 if body else 404)
            self.send_header("content-type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write((body or "missing").encode())

        def do_POST(self):
            posts.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"<html><body>Thanks for voting</body></html>")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/", posts
    finally:
        server.shutdown()


async def test_real_chromium_clicks_scrolls_refuses_writes_and_takes_a_screenshot(tmp_path, local_site, monkeypatch):
    pytest.importorskip("playwright.async_api")
    url, posts = local_site
    executable = os.environ.get("CRAWLER_BROWSER_EXECUTABLE") or None
    service = CrawlerService(  # the fake fetcher answers robots and treats 127.0.0.1 as public
        Settings(db_path=tmp_path / "archive.db", document_root=tmp_path, browser=True),
        fetcher=RenderFetcher(), browser_driver_factory=lambda: PlaywrightDriver(executable_path=executable))
    steps = [{"type": "click", "text": "Load more"}, {"type": "click", "selector": "#vote"},
             {"type": "scroll", "times": 3}, {"type": "wait", "selector": ".late"}]
    try:
        try:
            result = await service.scrape_url(url, formats=["markdown", "full_page_screenshot"], actions=steps)
        except BrowserUnavailable as exc:
            pytest.skip(f"Chromium is not available: {exc}")
        assert [step["status"] for step in result["actions"]] == ["done", "write_refused", "done", "done"]
        assert posts == [] and result["final_url"] == url
        assert "Second batch of findings" in result["markdown"] and "third batch" in result["markdown"]
        shot = service.read_screenshot(result["screenshot"])
        assert shot.startswith(b"\x89PNG") and result["screenshot"]["height"] > 800
        # Without the in-page form guard the refused post leaves Chromium on an error page;
        # the page as it was before that step is what gets read, and nothing was posted.
        monkeypatch.setattr(browser_module, "_FORM_GUARD", "")
        fallback = await service.scrape_url(url, formats=["screenshot"], actions=steps[:3])
        assert [step["status"] for step in fallback["actions"]] == ["done", "write_refused", "skipped_page_lost"]
        assert posts == [] and fallback["final_url"] == url and fallback["screenshot"] is None
        assert "Second batch of findings" in (service.archive.get(url, 3600) or {}).get("markdown", "")
    finally:
        await service.aclose()


def test_static_page_lists_tabs_and_buttons_whose_content_may_load_on_click():
    from local_crawler.extraction import extract_html_page

    raw = (b"<html><head><title>Trail Watch 2</title></head><body><nav><button>Menu</button></nav><main>"
           b"<h1>Trail Watch 2</h1><p>A light GPS watch for trail runners.</p>"
           b"<div role='tablist'><button role='tab' aria-selected='true'>Overview</button>"
           b"<button role='tab'>Specifications</button><button role='tab' aria-selected='false'>Reviews</button></div>"
           b"<button aria-expanded='false' aria-controls='faq'>Shipping questions</button>"
           b"<button aria-expanded='true'>Open already</button><button>  Load   more </button><button aria-label='Close'>x</button>"
           b"<button><svg></svg></button><form method='get'><input name='q'><button>Search</button></form>"
           b"<button hidden>Hidden</button></main><footer><button>Top</button></footer></body></html>")
    page = extract_html_page(raw, "https://shop.example.test/watch")
    assert page["page_controls"] == [
        {"text": "Specifications", "kind": "tab"}, {"text": "Reviews", "kind": "tab"},
        {"text": "Shipping questions", "kind": "expander"}, {"text": "Load more", "kind": "button"},
        {"text": "Close", "kind": "button"}]
    assert any("page_controls" in warning for warning in page["warnings"])
    # The visible text itself is unchanged: button labels stay out of the Markdown.
    assert "Specifications" not in page["markdown"]
    # A page without such controls carries no field and no warning.
    plain = extract_html_page(b"<html><body><main><h1>A</h1><p>" + b"Body text. " * 40 + b"</p></main></body></html>",
                              "https://shop.example.test/a")
    assert "page_controls" not in plain and not any("page_controls" in w for w in plain["warnings"])


def test_a_short_page_with_an_attached_document_points_to_the_document():
    from local_crawler.extraction import extract_html_page

    raw = (b"<html><head><title>Group stage concludes</title></head><body><main><h1>Group stage concludes</h1>"
           b"<p>Download the full standings (PDF) below.</p>"
           b"<a href='/media/download/standings-2026.pdf'>Final standings</a></main></body></html>")
    page = extract_html_page(raw, "https://www.fed.example.org/news/standings")
    short = [warning for warning in page["warnings"] if warning.startswith("본문이 짧습니다.")]
    assert len(short) == 1
    assert "https://www.fed.example.org/media/download/standings-2026.pdf" in short[0] and "JS" not in short[0]
    # Without a document the warning still names JavaScript rendering.
    plain = extract_html_page(b"<html><body><main><h1>Hi</h1><p>Short.</p></main></body></html>",
                              "https://www.fed.example.org/a")
    assert any(w.startswith("본문이 짧습니다.") and "JS" in w for w in plain["warnings"])
