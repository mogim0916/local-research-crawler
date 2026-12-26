"""The app's crawl screen: proxy boundary, static safety and a real-browser walk-through on loopback."""
import asyncio
import json
import threading
import time

import httpx
import pytest
import uvicorn

from local_crawler.desktop.logs import Redactor
from local_crawler.desktop.proxy import OperationProxy, _OPERATIONS
from local_crawler.desktop.verified_transport import ProxyError
from local_crawler.desktop.session import Sessions
from local_crawler.desktop.sockets import reserve_socket
from local_crawler.desktop.ui_app import create_ui_app
from local_crawler import server
from local_crawler.crawl_contract import TaskError
from local_crawler.service import CrawlerService

from test_crawl_tools import TOKEN, FakeManager, NoNetwork, doc, settings_at

HOSTILE = '<img src=x onerror="window.pwned=1">'


def backend_app(tmp_path, manager):
    settings = settings_at(tmp_path)
    return server.create_http_app(settings, CrawlerService(settings, fetcher=NoNetwork()), manager=manager)


async def test_proxy_reaches_only_the_listed_job_operations(tmp_path):
    manager = FakeManager([doc(1)])
    proxy = OperationProxy(8765, TOKEN, Redactor([TOKEN]),
                           transport=httpx.ASGITransport(backend_app(tmp_path, manager)))
    try:
        job, status = await proxy.call("start_crawl", {"url": "https://a.example/"})
        assert status == 200
        for operation in ("crawl_status", "crawl_documents", "crawl_page", "cancel_crawl"):
            assert operation in _OPERATIONS
            assert (await proxy.call(operation, {"job_id": job["job_id"]}))[1] == 200
        missing, status = await proxy.call("crawl_status", {"job_id": "00000000-0000-0000-0000-000000000000"})
        assert status == 404 and missing["code"] == "job_not_found"
        for operation, body in (("start_crawl", {"url": "https://a.example/", "headers": {"x": "1"}}),
                                ("crawl_page", {"job_id": job["job_id"], "index": -1})):
            with pytest.raises(ProxyError) as error:
                await proxy.call(operation, body)
            assert error.value.status == 422
        with pytest.raises(ProxyError):
            await proxy.call("crawl_delete", {})
    finally:
        await proxy.aclose()


def test_static_screen_is_labelled_and_never_parses_markup():
    from pathlib import Path
    import re

    root = Path(server.__file__).parent / "desktop/static"
    script, page = (root / "app.js").read_text(encoding="utf-8"), (root / "index.html").read_text(encoding="utf-8")
    for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert forbidden not in script
    assert "style=" not in page and not re.search(r"<script(?![^>]*src=)", page)     # CSP
    ids = re.findall(r' id="([^"]+)"', page)
    assert len(ids) == len(set(ids))
    for used in re.findall(r'\$\("((?:job|jobs)-[a-z-]+)"\)', script):
        assert used in ids, used
    section = page.split('id="pane-crawl"')[1].split('id="pane-docs"')[0]
    for tag in re.findall(r"<(?:input|select|textarea)[^>]*>", section):
        start = section.index(tag)
        named = re.search(r' id="([^"]+)"', tag).group(1)
        wrapped = section[:start].rfind("<label") > section[:start].rfind("</label>")
        assert wrapped or f'<label for="{named}">' in section, tag


class Serving:
    """One uvicorn server on an ephemeral loopback port, in its own thread."""

    def __init__(self, make_app):
        self.socket = reserve_socket(0)
        self.port = self.socket.getsockname()[1]
        self.server = uvicorn.Server(uvicorn.Config(make_app(self.port), log_config=None, lifespan="on"))
        self.thread = threading.Thread(target=lambda: asyncio.run(self.server.serve(sockets=[self.socket])),
                                       daemon=True)

    def __enter__(self):
        self.thread.start()
        deadline = time.monotonic() + 15
        while not self.server.started:
            assert self.thread.is_alive() and time.monotonic() < deadline
            time.sleep(0.02)
        return self

    def __exit__(self, *_):
        self.server.should_exit = True
        self.thread.join(10)
        self.socket.close()


def test_screen_in_a_real_browser(tmp_path):
    sync_api = pytest.importorskip("playwright.sync_api")
    documents = [doc(i, "본문 " + HOSTILE, f"{HOSTILE} 제목 {i}") for i in range(25)]
    errors = [TaskError("https://a.example/" + HOSTILE, "login", HOSTILE, 1.0)]
    manager = FakeManager(documents, errors, notes={"duplicate": 2})
    sessions = Sessions()
    with Serving(lambda _port: backend_app(tmp_path, manager)) as backend:
        def ui_app(port):
            return create_ui_app(port=port, state={"backend_mode": "owned_ephemeral"}, control_key=b"k" * 32,
                                 sessions=sessions, proxy=OperationProxy(backend.port, TOKEN, Redactor([TOKEN])),
                                 get_status=lambda: {"status": "ready", "version": "t"}, shutdown=lambda: None)

        with Serving(ui_app) as ui, sync_api.sync_playwright() as play:
            try:
                browser = play.chromium.launch(channel="chrome")
            except sync_api.Error:
                pytest.skip("installed Chrome is not available")
            try:
                page = browser.new_page(viewport={"width": 390, "height": 800}, accept_downloads=True)
                page.set_default_timeout(10_000)
                problems = []
                page.on("pageerror", lambda error: problems.append(str(error)))
                page.on("console", lambda m: m.type == "error" and "Content Security" in m.text
                        and problems.append(m.text))
                page.goto(f"http://127.0.0.1:{ui.port}/?b={sessions.issue()}")
                page.get_by_role("button", name="사이트 수집").click()
                page.get_by_label("시작 주소").fill("https://a.example/docs/")
                page.get_by_label("시작 주소").press("Tab")
                page.locator("#jobs-submit").press("Enter")           # keyboard only
                page.locator("#job-message").filter(has_text="수집 중").wait_for()
                sync_api.expect(page.locator("#job-title")).to_be_focused()
                assert page.locator("#job-rows article").count() == 20
                page.locator("#job-failures summary").click()
                assert "로그인이 필요함" in page.locator("#job-failures").inner_text()
                assert "같은 내용의 페이지 · 2건" in page.locator("#job-notes").inner_text()
                # Polling must leave focus where the reader put it.
                page.locator("#job-rows button").nth(2).focus()
                calls = len(manager.calls)
                page.wait_for_timeout(2600)
                assert len(manager.calls) > calls
                assert page.evaluate("document.activeElement.dataset.key") == "0:2"
                page.locator("#job-next").click()
                page.locator("#job-rows article").filter(has_text="제목 24").wait_for()
                page.locator("#job-rows button").last.click()
                page.locator("#results pre").first.wait_for()
                assert page.locator("#results pre").first.inner_text() == "본문 " + HOSTILE
                with page.expect_download() as download:
                    page.locator("#job-export-jsonl").click()
                lines = open(download.value.path(), encoding="utf-8").read().strip().split("\n")
                assert len(lines) == 25 and json.loads(lines[24])["url"] == "https://example.org/24"
                assert "완료 상태가 아니어서" in page.locator("#job-export-note").inner_text()
                page.on("dialog", lambda dialog: dialog.accept())
                page.locator("#job-cancel").click()
                page.locator("#job-message").filter(has_text="취소됨").wait_for()
                assert page.locator("#job-cancel").is_hidden()
                assert page.evaluate("window.pwned") is None and page.locator("main img").count() == 0
                assert page.evaluate("document.documentElement.scrollWidth") <= 390
                page.get_by_role("button", name="내 보관함").click()
                stopped = len(manager.calls)
                page.wait_for_timeout(2600)
                assert len(manager.calls) == stopped                   # no polling off screen
                assert problems == []
            finally:
                browser.close()
