"""Only synthetic pages, sessions, credentials and model responses."""

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI

from local_crawler.api_v2 import build_v2_router
from local_crawler.archive import Archive
from local_crawler.browser import BrowserDisconnected, RenderedPage
from local_crawler.config import Settings
from local_crawler.crawl_contract import PageRead
from local_crawler.login_profiles import Profile
from local_crawler.page_actions import ActionOutcome, ActionResults, JavascriptReturn, ScrapedState
from page_fixture import Sessions
from local_crawler.page_tools import LocalPages, pages
from local_crawler.render_contract import Screenshot
from local_crawler.server import TokenMiddleware

URL = "https://book.example.org/reading"
CLICK = {"type": "click", "selector": "button"}
WRITE = {"type": "write", "text": "typed-canary"}
TOKEN = "synthetic-test-token" * 2
HEADERS = {"Authorization": "Bearer " + TOKEN}
HTML = b"""<html><head><title>Test</title><style>.quiet {display:none}</style></head>
<body><main><h1>Published</h1><p>Available text for a visitor.</p>
<p hidden>hidden-canary</p><p class="quiet">style-canary</p>
<div data-private>locked-canary</div><div class="paywall">wall-canary</div>
<textarea>field-canary</textarea><input type=password value="password-canary">
<button id="go">Continue</button><a href="/more">Next</a></main></body></html>"""


def render(**kwargs):
    return replace(RenderedPage(HTML, URL, True, 1, 2, 100, {}, ()), **kwargs)


@pytest.fixture
def service(tmp_path, monkeypatch):
    browser = SimpleNamespace(result=render(), act=Mock(), require_enabled=Mock())
    browser.render = AsyncMock(side_effect=lambda *_: browser.result)
    sessions = Sessions(browser)
    monkeypatch.setattr("local_crawler.page_tools.PageSessions", lambda *args, **kwargs: sessions)
    reader = SimpleNamespace(read=AsyncMock(return_value=PageRead(URL, URL, 200, "Book", "First edition")))
    return SimpleNamespace(browser=browser, reader=reader, sessions=sessions, archive=Mock(),
                           settings=Settings(db_path=tmp_path / "archive.db"))


@pytest.fixture
async def client(service):
    app = FastAPI()
    app.include_router(build_v2_router(service=service, reader=service.reader, manager=Mock(), settings=service.settings))
    app.add_middleware(TokenMiddleware, token=TOKEN)
    async with httpx.AsyncClient(base_url="http://test", transport=httpx.ASGITransport(app=app), headers=HEADERS) as c:
        yield c
    await pages(service).aclose()


async def test_public_single_submit_and_cleanup(service):
    tool = pages(service)
    assert tool is pages(service)
    assert (await tool.call("list", {})) == {"sessions": []}
    opened = await tool.call("open", dict(url=URL, allow_writes=True, actions=[CLICK]))
    assert opened["private"] is False and opened["title"] == "Published" and "Published" in opened["markdown"]
    assert "canary" not in json.dumps(opened)
    key = opened["session_id"]
    assert (await tool.call("list", {}))["sessions"][0]["session_id"] == key
    acted = await tool.call("act", dict(session_id=key, actions=[{"type": "click", "ref": "e2"}]))
    assert acted["elements"][0]["ref"] == "e2"
    assert service.browser.act.call_args.kwargs["allow_writes"] is False
    assert await tool.call("close", {"session_id": key}) == {"closed": True}
    assert await tool.call("close", {"session_id": key}) == {"closed": False}
    service.browser.render.side_effect = BrowserDisconnected("debug-canary")
    with pytest.raises(ValueError) as err:
        await tool.call("read", dict(url=URL, actions=[CLICK], allow_writes=True))
    assert "canary" not in str(err.value)
    assert service.browser.render.await_count == 2 and not service.reader.read.called
    assert not service.archive.mock_calls
    await tool.aclose()
    await tool.aclose()
    service.sessions.aclose.assert_awaited_once()


@pytest.mark.parametrize("bad", [
    {"allow_writes": 1}, {"mobile": None}, {"include_frames": 0}, {"actions": None}, {"actions": (CLICK,)},
    {"actions": [WRITE | {"debug-canary": 1}]}, {"actions": [CLICK] * 51},
    {"actions": [{"type": "write", "text": "a" * 16000}] * 5},
    {"profile_id": "canary"}, {"url": "http://127.1"}, {"url": "https://debug-canary@book.example.org"},
])
async def test_strict_before_navigation(service, bad):
    with pytest.raises(ValueError) as err:
        await pages(service).call("read", {"url": URL, **bad})
    assert "canary" not in str(err.value)
    service.browser.render.assert_not_called()


async def test_action_formats_and_continuation(client, service):
    steps = [CLICK, {"type": "scrape"}, {"type": "screenshot"}, {"type": "pdf"},
             {"type": "executeJavascript", "script": "1+2"}]
    result = ActionResults(tuple(ActionOutcome(i, step["type"], True) for i, step in enumerate(steps)),
                           (Screenshot(b"png", 1, 1, False),), (ScrapedState(URL, HTML),),
                           (JavascriptReturn("number", 3),), (b"pdf",))
    service.browser.result = render(actions=result)
    request = dict(url=URL, actions=steps, keepSession=True, allowWrites=True, includeFrames=False,
                   formats=["markdown", "html", "rawHtml", "links"], includeTags=["main"])
    r = await client.post("/v2/scrape", json=request)
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert "canary" not in data["markdown"] and "hidden-canary" in data["rawHtml"]
    assert "Published" in data["markdown"] and "Published" in data["html"] and data["links"]
    a = data["actions"]
    assert len(a["outcomes"]) == 5 and a["screenshots"] == ["data:image/png;base64,cG5n"]
    assert a["pdfs"] == ["data:application/pdf;base64,cGRm"]
    assert a["javascriptReturns"] == [{"type": "number", "value": 3}]
    assert a["scrapes"][0]["html"] == HTML.decode()
    opts = service.browser.render.call_args.args[1]
    assert opts.allow_writes and not opts.include_frames
    sid = data["metadata"]["scrapeId"]
    path = f"/v2/scrape/{sid}/interact"
    service.browser.result = render(html=b"", actions=ActionResults((ActionOutcome(0, "click", False, "challenge"),)))
    reply = await client.post(path, json={"language": "node", "code": json.dumps([CLICK])})
    assert json.loads(reply.json()["output"])["actions"]["outcomes"][0]["problem"] == "challenge"
    assert not service.browser.act.call_args.kwargs["allow_writes"]
    assert (await client.delete(path)).json()["success"]
    service.browser.render.assert_awaited_once()
    service.reader.read.assert_not_awaited()
    assert not service.archive.mock_calls


async def test_alias_pending_quotas_codes_and_auth(client, service):
    path = "/v2/browser"
    assert (await client.post(path, json={}, headers={"Authorization": ""})).status_code == 401
    assert (await client.post(path, json={}, headers={"Origin": "https://bad.example"})).status_code == 403
    assert (await client.get(path + "/profiles")).status_code == 501
    ids = [(await client.post(path, json={})).json()["id"] for _ in range(3)]
    assert (await client.post("/v2/interact", json={})).status_code >= 400
    assert len((await client.get("/v2/interact?status=active")).json()["sessions"]) == 3
    endpoint = f"/v2/interact/{ids[0]}/execute"
    for bad in [{"prompt": "debug-canary"}, {"language": "bash", "code": "echo debug-canary"},
                {"code": '{"url":"a","url":"b"}'}, {"code": "[]"}, {"code": "{}"},
                {"url": URL, "profile": "canary"}, {"actions": [CLICK], "code": "[]"},
                {"url": URL, "allowWrites": 1}, {"url": URL, "timeout": True}]:
        r = await client.post(endpoint, json=bad)
        assert r.status_code == 400 and "canary" not in r.text, r.text
    assert not service.browser.render.called
    body = {"code": json.dumps({"url": URL, "actions": [CLICK]}), "language": "bash"}
    result = (await client.post(endpoint, json=body)).json()
    assert json.loads(result["output"])["session_id"] == ids[0]
    assert (await client.post(endpoint, json=body)).status_code == 400
    service.browser.render.assert_awaited_once()
    assert (await client.delete(path + "/" + ids[0])).json()["status"] == "destroyed"
    assert not service.sessions.opened


async def test_public_boundaries(client, service):
    for path, params in [
        ("browser", {"profile": {"name": "canary"}}), ("interact", {"location": {}}),
        ("browser", {"streamWebView": True}), ("browser", {"ttl": False}),
        ("scrape", {"profile": {"name": "canary"}}), ("scrape", {"cookies": ["canary"]}),
        ("scrape", {"allowWrites": True}), ("scrape", {"actions": [CLICK], "minAge": 1}),
        ("scrape", {"actions": [CLICK], "formats": ["changeTracking"]}),
        ("scrape", {"actions": [CLICK], "keepSession": 1}),
        ("crawl", {"scrapeOptions": {"actions": [CLICK]}}),
        ("batch/scrape", {"urls": [URL], "actions": [CLICK]}),
    ]:
        if path in {"scrape", "crawl"}:
            params["url"] = URL
        r = await client.post("/v2/" + path, json=params)
        assert r.status_code == 400 and "canary" not in r.text, r.text
    for op in ("login_list", "login_read", "login_open", "login_status"):
        with pytest.raises(ValueError):
            await pages(service).call(op, {})
    assert not service.browser.render.called and not service.reader.read.called


async def test_private_profile_boundaries(service, caplog, capsys):
    ordinary = {"theme": "light", "n": "1", "lang": "ko", "name": "hong1234"}
    old = {"cookies": [{"name": k, "value": v} for k, v in ordinary.items()] +
                      [{"name": "session", "value": "old-canary6R7xN8bZ92LpKg"}], "origins": []}
    new = {"cookies": [{"name": "d", "value": "fresh-canary7Bn5A2kZpQ78g2"}],
           "origins": [{"localStorage": [{"name": "k", "value": "store-canary5KB4nM97vC41"}]}]}
    echo = HTML.replace(b"Published", b"Published old-canary6R7xN8bZ92LpKg fresh-canary7Bn5A2kZpQ78g2 light 1 ko hong1234 "
                         b"store-canary5KB4nM97vC41 "
                         b"https://person:user-canary@book.example.org/secret")
    browser = service.browser
    browser.aclose = AsyncMock()
    outcome = ActionOutcome(0, "write", True, detail="debug-canary")
    browser.result = render(html=echo, sign_in=new,
                            actions=ActionResults((outcome,), scrapes=(ScrapedState(URL, echo),)))
    profile = Profile("p1", "학교", "example.org", 12, None)
    profiles = SimpleNamespace(available=True, problems=(), list=Mock(return_value=[profile]),
                               delete=Mock(return_value=True), state_for=Mock(return_value=old), refresh=Mock())
    window = SimpleNamespace(open=AsyncMock(return_value="w1"), aclose=AsyncMock(), cancel=AsyncMock(),
                             status=Mock(return_value={"state": "open", "site": "example.org",
                                                       "profile_id": "", "detail": "", "debug": "debug-canary"}),
                             finish=AsyncMock(return_value=profile))
    local = LocalPages(service.settings, profiles=profiles, browser=browser, window=window)
    p = {"profile_id": "p1", "url": URL}
    assert (await local.call("login_list", {}))["profiles"][0]["id"] == "p1"
    attempt = await local.call("login_open", dict(url=URL, name="학교"))
    assert "canary" not in str(await local.call("login_status", attempt))
    assert (await local.call("login_finish", attempt))["profile"]["name"] == "학교"
    for extra in ({"cookies": old}, {"sign_in": new}, {"allow_writes": "yes"},
                  {"url": "https://debug-canary@book.example.org"}, {"actions": [{"type": "screenshot"}]},
                  {"actions": [{"type": "pdf"}]}, {"actions": [{"type": "executeJavascript", "script": "1"}]}):
        with pytest.raises(ValueError) as err:
            await local.call("login_read", p | extra)
        assert "canary" not in str(err.value)
    browser.render.assert_not_called()
    result = await local.call("login_read", p | {"actions": [WRITE, {"type": "scrape"}]})
    assert result["private"] is True and "Published" in result["markdown"]
    assert "light 1 ko hong1234" in result["markdown"] and "html" not in result["actions"]["scrapes"][0]
    assert "canary" not in json.dumps(result) + repr(local) + repr(browser.render.call_args)
    profiles.state_for.assert_called_once_with("p1", URL)
    profiles.refresh.assert_called_once_with("p1", new, previous=old)
    assert browser.render.call_args.args[1].sign_in == old
    browser.result = render(html=b"<title>Just a moment...</title><div id=challenge-form></div>", sign_in=new)
    blocked = await local.call("login_read", p)
    assert not blocked["markdown"] and "확인" in blocked["warning"]
    browser.result = render(html=b"<title>Login</title><main>Sign in to continue</main>", sign_in=new)
    wall = await local.call("login_read", p)
    assert "Sign in to continue" in wall["markdown"] and "다시 로그인" in wall["warning"]
    for page in (render(), render(final_url="https://debug-canary@book.example.org", sign_in=new)):
        browser.result = page
        with pytest.raises(ValueError) as err:
            await local.call("login_read", p)
        assert "canary" not in str(err.value)
    browser.render.side_effect = ValueError("debug-canary")
    with pytest.raises(ValueError) as err:
        await local.call("login_read", p)
    assert "canary" not in str(err.value) + caplog.text + str(capsys.readouterr())
    profiles.refresh.assert_called_once()
    profiles.state_for.return_value = {"cookies": [], "origins": []}
    with pytest.raises(ValueError):
        await local.call("login_read", p)
    assert browser.render.await_count == 6
    assert (await local.call("login_cancel", attempt))["cancelled"]
    assert (await local.call("login_delete", {"profile_id": "p1"}))["deleted"]
    await local.aclose()
    await local.aclose()
    browser.aclose.assert_awaited_once()
    window.aclose.assert_awaited_once()
    assert not service.settings.db_path.exists()
    archive = Archive(service.settings.db_path)
    try:
        with pytest.raises(ValueError):
            archive.save(dict(result, engine="html"))
        assert not archive.get(URL, 60)
    finally:
        archive.close()


async def test_cancellation_and_lost_session(service, client):
    started = asyncio.Event()

    async def slow(*args):
        started.set()
        await asyncio.Event().wait()

    service.browser.render.side_effect = slow
    tool = pages(service)
    pending = asyncio.create_task(tool.call("open", {"url": URL, "actions": [CLICK]}))
    await asyncio.wait_for(started.wait(), 2)
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert not (await tool.call("list", {}))["sessions"]
    service.browser.render.side_effect = None
    service.browser.render.return_value = render()
    key = (await tool.call("open", {"url": URL}))["session_id"]
    service.sessions.opened.clear()
    assert (await client.get("/v2/browser")).json()["sessions"] == []
    with pytest.raises(ValueError):
        await tool.call("act", {"session_id": key, "actions": [CLICK]})
    assert not service.browser.act.called


async def test_tracking_persistence_order_walls_and_modes(client, service):
    first = await pages(service).call("compare", {"url": URL, "tag": "editions"})
    assert first["changeTracking"]["changeStatus"] == "new"
    other = SimpleNamespace(settings=service.settings, reader=service.reader)
    opts = {"type": "change_tracking", "tag": "editions", "modes": ["git-diff", "json"]}
    request = {"url": URL, "formats": [opts]}
    read = service.reader.read
    a = read.return_value
    b = replace(a, markdown="Second edition")
    read.return_value = b
    response = await client.post("/v2/scrape", json=request | {"storeInCache": False})
    result = response.json()["data"]["changeTracking"]
    assert result["changeStatus"] == "changed" and result["previousScrapeAt"]
    assert "Second" in result["diff"]["text"] and result["diff"]["json"]
    assert read.call_args.args[1].max_age_seconds == 0
    for bad in [replace(b, status_code=403), replace(b, markdown=""), replace(b, metadata={"private": True}),
                replace(b, metadata={"challenge": True}), ValueError("debug-canary")]:
        read.side_effect = [bad]
        r = await client.post("/v2/scrape", json=request)
        assert r.status_code >= 400 and "canary" not in r.text
    read.side_effect = None
    read.return_value = a
    assert (await pages(other).call("compare", {"url": URL, "tag": "editions"}))["changeTracking"]["changeStatus"] == "same"
    assert (await pages(other).call("compare", {"url": URL}))["changeTracking"]["changeStatus"] == "new"
    started, done = asyncio.Event(), asyncio.Event()

    async def out_of_order(*args):
        if started.is_set():
            return b
        started.set()
        await done.wait()
        return replace(a, markdown="Out of date")

    read.side_effect = out_of_order
    late = asyncio.create_task(pages(other).call("compare", {"url": URL, "tag": "editions"}))
    await asyncio.wait_for(started.wait(), 3)
    await client.post("/v2/scrape", json=request)
    done.set()
    await late
    read.side_effect = None
    read.return_value = b
    assert (await client.post("/v2/scrape", json=request)).json()["data"]["changeTracking"]["changeStatus"] == "same"
    assert not service.settings.db_path.exists()


@pytest.mark.parametrize("fmt", [
    {"modes": []}, {"modes": ["json", "json"]}, {"modes": "json"}, {"modes": ["bad"]}, {"tag": ["x"]},
    {"extra": "canary"}, {"modes": ["json"], "prompt": "canary"},
    {"modes": ["json"], "schema": {"type": "object", "properties": {"price": {"type": "integer"}}}},
])
async def test_tracking_validation_and_explicit_model_opt_in(client, service, fmt):
    r = await client.post("/v2/scrape", json={"url": URL, "formats": [{"type": "changeTracking", **fmt}]})
    assert r.status_code == 400 and "canary" not in r.text
    service.reader.read.assert_not_called()

async def test_pending_and_open_expire_before_any_late_action(client, service, monkeypatch):
    loop = asyncio.get_running_loop()
    now = loop.time()
    monkeypatch.setattr(loop, "time", lambda: now)
    first = (await client.post("/v2/browser", json={"activityTtl": 10})).json()["id"]
    second = (await client.post("/v2/browser", json={"activityTtl": 10})).json()["id"]
    r = await client.post(f"/v2/browser/{first}/execute", json={"url": URL, "actions": [CLICK]})
    assert r.status_code == 200
    now += 11
    for _ in range(5):
        await asyncio.sleep(0)
    assert not (await pages(service).call("list", {}))["sessions"]
    assert not service.sessions.opened
    for key in (first, second):
        r = await client.post(f"/v2/browser/{key}/execute", json={"actions": [CLICK]})
        assert r.status_code == 400
    assert not service.browser.act.called
    assert len((await client.get("/v2/browser?status=destroyed")).json()["sessions"]) == 2


async def test_reject_invalid_session_and_debug_before_submit(service, monkeypatch):
    tool = pages(service)
    for key in (None, [], "", 123, "https://book.example.org", "a" * 500):
        with pytest.raises(ValueError):
            await tool.call("act", {"session_id": key, "actions": [CLICK]})
    for bad in (0, False, "30", float("inf"), float("nan"), 301):
        with pytest.raises(ValueError):
            await tool.call("act", {"session_id": "tab", "actions": [CLICK], "seconds": bad})
    monkeypatch.setenv("DEBUGP", "1")
    with pytest.raises(ValueError):
        await tool.call("open", {"url": URL, "actions": [WRITE]})
    assert not service.browser.render.called and not service.browser.act.called


async def test_shutdown_before_browser_and_cache_guard(tmp_path):
    from local_crawler.page_scrape import ScrapeRequest
    from local_crawler.render_contract import RenderOptions
    from local_crawler.service import CrawlerService

    service = CrawlerService(Settings(db_path=tmp_path / "test.db"))
    order = []
    try:
        with pytest.raises(ValueError, match="로그인"):
            ScrapeRequest(URL, "dynamic", 0, render_options=RenderOptions(sign_in={})).checked_url(service)
        pages(service).aclose = AsyncMock(side_effect=lambda: order.append("sessions"))
        original = service.browser.aclose

        async def close_browser():
            order.append("browser")
            await original()

        service.browser.aclose = close_browser
    finally:
        await service.aclose()
    assert order == ["sessions", "browser"]


async def test_scopes_ignored_reasons_and_bounded_history(service, client):
    import sqlite3
    from contextlib import closing

    choices = {"type": "changeTracking", "modes": ["git-diff"]}
    request = {"url": URL, "formats": [choices]}
    read = service.reader.read
    for count in range(6):
        read.return_value = PageRead(URL, URL, 200, markdown=f"Book title\n\nViews: {10 + count}")
        r = await client.post("/v2/scrape", json=request)
        assert r.status_code == 200
    result = r.json()["data"]["changeTracking"]
    assert result["changeStatus"] == "same" and result["ignored"]
    assert "json" not in result and result["ignored"][0]["reason"]
    with closing(sqlite3.connect(service.settings.db_path.with_name("archive.changes.db"))) as db:
        assert db.execute("SELECT COUNT(*) FROM copies").fetchone() == (4,)
    read.return_value = replace(read.return_value, raw_html=HTML.decode())
    for sel in ("main", "h1"):
        r = await client.post("/v2/scrape", json=request | {"includeTags": [sel]})
        assert r.json()["data"]["changeTracking"]["changeStatus"] == "new"
    r = await client.post("/v2/scrape", json=request | {"includeTags": ["main"]})
    assert r.json()["data"]["changeTracking"]["changeStatus"] == "same"


async def test_verified_tracking_with_stand_in(service):
    from local_crawler.model_provider import ModelAnswer

    service.settings = replace(service.settings, llm="on")
    service.extraction_model = SimpleNamespace(ask=AsyncMock())
    app = FastAPI()
    app.include_router(build_v2_router(service=service, reader=service.reader, manager=Mock(), settings=service.settings))
    schema = {"type": "object", "properties": {"color": {"type": "string"}}, "required": ["color"]}
    fmt = {"type": "changeTracking", "modes": ["json"], "schema": schema}
    request = {"url": URL, "formats": [fmt]}

    async def scrape(color, proposed, body=request):
        service.reader.read.return_value = PageRead(URL, URL, 200, markdown=f"Color: {color}")
        answer = {"color": {"v": proposed, "at": "1"}}
        service.extraction_model.ask.return_value = ModelAnswer(answer, "fake", 10, 0, 5, 0)
        return await client.post("/v2/scrape", json=body)

    async with httpx.AsyncClient(base_url="http://test", transport=httpx.ASGITransport(app=app)) as client:
        first = await scrape("Orange", "Orange")
        assert first.status_code == 200, first.text
        assert first.json()["data"]["changeTracking"]["changeStatus"] == "new"
        assert (await scrape("Blue", "not-on-page")).status_code >= 400
        r = await scrape("Blue", "Blue")
        data = r.json()["data"]["changeTracking"]
        assert data["json"] == {"/color": {"previous": "Orange", "current": "Blue"}}
        assert "text" not in data["diff"]
        separate = await scrape("Blue", "Blue", dict(request, formats=[dict(fmt, prompt="Read color")]))
        assert separate.json()["data"]["changeTracking"]["changeStatus"] == "new"
        count = service.extraction_model.ask.await_count
        service.reader.read.return_value = PageRead(URL, URL, 200, markdown="private-canary", private=True)
        r = await client.post("/v2/scrape", json=request)
        assert r.status_code == 400 and "canary" not in r.text
        assert service.extraction_model.ask.await_count == count

async def test_inline_open_uses_one_tab_and_blocks_private_caches(service, client):
    r = await client.post("/v2/browser", json={"url": URL, "actions": [CLICK]})
    assert r.status_code == 200, r.text
    key = r.json()["id"]
    assert json.loads(r.json()["output"])["session_id"] == key
    assert "cdpUrl" not in r.json()
    assert (await pages(service).call("list", {}))["sessions"][0]["session_id"] == key
    assert (await client.post(f"/v2/browser/{key}/execute", json={"actions": [CLICK]})).status_code == 200
    assert (await client.delete(f"/v2/interact/{key}")).json()["closed"]
    assert not service.sessions.opened
    service.archive.get.return_value = {"url": URL, "private": True, "markdown": "private-canary"}
    r = await client.post("/v2/scrape", json={"url": URL, "minAge": 1})
    assert r.status_code == 400 and "canary" not in r.text
    service.browser.result = render(sign_in={"cookies": [{"value": "canary"}]})
    r = await client.post("/v2/scrape", json={"url": URL, "actions": [CLICK], "keepSession": True})
    assert r.status_code == 400 and "canary" not in r.text
    assert not service.sessions.opened
    assert not service.reader.read.called


async def test_single_action_not_cached_and_challenge_retained(client, service):
    from local_crawler.browser import BrowserRenderError

    req = dict(url=URL, actions=[CLICK])
    for _ in range(2):
        r = await client.post("/v2/scrape", json=req)
        assert r.status_code == 200
        assert "scrapeId" not in r.json()["data"]["metadata"]
    service.browser.render.side_effect = BrowserRenderError("debug-canary", code="challenge")
    r = await client.post("/v2/scrape", json=req)
    assert r.status_code == 403 and r.json()["code"] == "BOT_CHALLENGE" and "canary" not in r.text
    assert service.browser.render.await_count == 3
    assert not service.archive.mock_calls and not service.reader.read.called

async def test_oversize_after_open_releases_virtual_and_real_tab(service, monkeypatch):
    monkeypatch.setattr("local_crawler.page_interaction.MAX_REPLY", 128)
    service.browser.result = render(actions=ActionResults(pdfs=(b"x" * 129,)))
    with pytest.raises(ValueError):
        await pages(service).call("open", {"url": URL, "actions": [{"type": "pdf"}]})
    assert not service.sessions.opened and not (await pages(service).call("list", {}))["sessions"]


async def test_typed_search_is_kept_on_later_commands_and_in_js(service):
    tool = pages(service)
    key = (await tool.call("open", {"url": URL, "actions": [WRITE]}))["session_id"]
    service.browser.result = render(
        html=HTML.replace(b"Published", b"Published typed-canary"),
        actions=ActionResults(returns=(JavascriptReturn("object", {
            "cookie": "state-canary", "debug": "debug-canary", "value": "typed-canary", "safe": 42,
            "items": ["locked-canary", "wall-canary", "password-canary", "hidden-canary"],
        }),)),
    )
    follow = await tool.call("act", {"session_id": key, "actions": [{"type": "executeJavascript", "script": "42"}]})
    assert "typed-canary" in follow["markdown"]
    assert follow["actions"]["javascriptReturns"][0]["value"] == service.browser.result.actions.returns[0].value
    await tool.aclose()


async def test_tracking_does_not_create_history_when_storage_is_off(service, client):
    body = {"url": URL, "formats": ["changeTracking"], "storeInCache": False}
    for _ in range(2):
        r = await client.post("/v2/scrape", json=body)
        assert r.json()["data"]["changeTracking"]["changeStatus"] == "new"
    assert not list(service.settings.db_path.parent.glob("*.db"))
    for opts in ({"url": URL, "modes": None}, {"tag": "x" * 129}, {"modes": ["json"], "schema": {}}):
        with pytest.raises(ValueError):
            await pages(service).call("compare", {"url": URL, **opts})
    assert service.reader.read.await_count == 2


@pytest.mark.parametrize("age,save", [(0, True), (12345, False), (14400000, True)])
async def test_action_cache_preferences_never_store_or_replay(client, service, age, save):
    request = {"url": URL, "actions": [CLICK], "maxAge": age, "storeInCache": save, "origin": "another-client"}
    for _ in range(2):
        r = await client.post("/v2/scrape", json=request)
        assert r.status_code == 200, r.text
        if save:
            assert "저장" in r.json()["data"]["warning"]
    assert service.browser.render.await_count == 2
    service.reader.read.assert_not_awaited()
    assert not service.archive.mock_calls


async def test_tracking_refreshes_even_if_client_allows_saved_pages(client, service):
    request = {"url": URL, "formats": ["markdown", "changeTracking"], "maxAge": 240000, "storeInCache": True}
    for expected, reads in (("new", 1), ("changed", 3)):
        result = await client.post("/v2/scrape", json=request)
        assert result.status_code == 200, result.text
        assert result.json()["data"]["changeTracking"]["changeStatus"] == expected
        assert service.reader.read.await_count == reads
        service.reader.read.return_value = PageRead(URL, URL, 200, "Book", "Revised edition. The fee is 700 won.")
    assert all(not c.args[1].store and c.args[1].max_age_seconds == 0 for c in service.reader.read.await_args_list)
    assert not service.archive.mock_calls
    denied = await client.post("/v2/scrape", json=dict(request, minAge=0))
    assert denied.status_code == 400 and service.reader.read.await_count == 3
