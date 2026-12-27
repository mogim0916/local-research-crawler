"""Caller-directed actions against a local site. No external services or browser profiles."""

import asyncio
import importlib.util
import math
import os
from urllib.parse import urlsplit

import pytest
from render_site.server import HOST_A, HOST_B, Route, Site, _Handler

from local_crawler.browser import (
    BrowserRenderError, BrowserRenderer, PlaywrightDriver, RenderGate, RenderLimits, RequestInfo, discover_browser,
)
from local_crawler.config import Settings
from local_crawler.page_actions import ActionProblem, parse_actions
from local_crawler.page_session import PageSessions
from local_crawler.render_contract import RenderOptions
from local_crawler.render_egress import EgressProxy


def step(kind, **args):
    return {"type": kind, **args}


def click(selector):
    return step("click", selector=selector)


def script(source):
    return step("executeJavascript", script=source)


def options(*steps, **kwargs):
    return RenderOptions(scroll=False, actions=parse_actions(steps), **kwargs)


@pytest.mark.parametrize("bad", [
    None, True, 7, {}, [0], [{"type": []}], [{}], [step("scrape")] * 51,
    [click("")], [click("a" * 501)], [step("click", ref="e-1")], [step("click", selector="a", ref="e1")],
    [step("wait")], [step("wait", milliseconds=1, selector="a")], [step("wait", milliseconds=-1)],
    [step("wait", milliseconds=True)], [step("wait", milliseconds=10**300)], [script("1" * 1000000)],
    [step("press", key=[])], [step("scroll", direction="left")], [step("select", value=0)],
    [step("screenshot", viewport={"width": 50, "height": -5})], [step("screenshot", format="bmp")],
    [step("screenshot", fullPage=True, selector="#a")], [step("screenshot", clip=[1, 2, 3, 4])],
    [step("screenshot", quality=101)], [step("pdf", scale=math.nan)], [step("pdf", landscape=1)],
    [step("pdf", format="letter")], [step("write", text="\ud800")], [step("write", text=1)],
])
def test_bad_actions(bad):
    with pytest.raises(ActionProblem, match="actions"):
        parse_actions(bad)


def test_secrets_and_paths():
    with pytest.raises(ActionProblem, match=r"actions\[2\].selector") as exc:
        parse_actions([step("scrape"), click("a"), step("write", selector="", text="TEST_SECRET")])
    cfg = options(step("write", text="TEST_SECRET"), script("'TEST_SECRET'"), sign_in={"cookies": ["TEST_SECRET"]})
    assert "TEST_SECRET" not in repr(cfg) + str(exc.value)
    assert len(parse_actions([step("scrape")] * 50)) == 50
    for args in [{"allow_writes": 1}, {"sign_in": "path"}, {"actions": ({"type": "scrape"},)}]:
        with pytest.raises(ValueError):
            RenderOptions(**args)


async def test_site_policy():
    async def ok(url):
        pass

    gate = RenderGate("https://abc.example.co.kr/", RenderLimits(), check_public=ok, check_robots=ok)
    # As in every render, a page may load its own content by POST until an action has touched it.
    assert await gate.decide(RequestInfo("https://api.example.org/graphql", "fetch", "POST")) is None
    gate.touched = True
    for method in ("PUT", "POST", "PATCH", "DELETE"):
        req = RequestInfo("https://sibling.example.co.kr/x", "fetch", method)
        assert await gate.decide(req) == "method"
        gate.allow_writes = True
        assert await gate.decide(req) is None
        assert await gate.decide(RequestInfo("https://badexample.co.kr/x", "fetch", method)) == "method"
        gate.allow_writes = False


class LocalOnly:
    def __init__(self, site):
        self.site = site
        self.visited = []

    async def assert_public_host(self, url):
        parts = urlsplit(url)
        if parts.hostname not in (HOST_A, HOST_B) or parts.port not in self.site.ports.values():
            raise ValueError("non-public")

    async def check_robots(self, url):
        await self.assert_public_host(url)
        self.visited.append(urlsplit(url).path)
        if urlsplit(url).path.startswith("/private"):
            raise ValueError("robots.txt")


@pytest.fixture(scope="module")
async def rig():
    if importlib.util.find_spec("playwright") is None or not discover_browser()["found"]:
        pytest.skip("Chrome or Playwright unavailable")
    launch = {"chromium_sandbox": False} if os.environ.get("CRAWLER_TEST_CHROME_BARE") == "1" else {}
    driver = PlaywrightDriver(launch_options=launch)
    with Site({}) as site:
        async def resolve(host, port):
            return ["93.184.216.34"] if host in (HOST_A, HOST_B) else []

        async def connect(ip, port):
            assert ip == "93.184.216.34" and port in site.ports.values()
            return await asyncio.open_connection("127.0.0.1", port)

        async with EgressProxy(resolver=resolve, connector=connect, allowed_ports=set(site.ports.values())) as proxy:
            limits = RenderLimits(settle_seconds=1.5, min_settle_seconds=0.05, quiet_seconds=0.06)
            renderer = BrowserRenderer(Settings(browser=True), LocalOnly(site), egress=proxy,
                                       driver_factory=lambda: driver, limits=limits)
            try:
                yield site, renderer
            finally:
                await renderer.aclose()


chrome = pytest.mark.asyncio(loop_scope="module")


@chrome
async def test_action_sequence(rig):
    site, render = rig
    site.routes["/form"] = Route("""
        <label for=q>질문</label><input id=q><select id=s><option>처음</option><option value=2>東京</option></select>
        <div id=h></div><iframe src="/inside"></iframe>
        <script>
        q.onkeydown=e=>{if(e.key==='Enter')document.title=q.value};
        h.attachShadow({mode:"open"}).innerHTML='<button id="shadow" onclick="document.title+=1">추가</button>';
        </script>""")
    site.routes["/inside"] = Route('<button id=inner onclick="top.document.title+=2">داخل</button>')
    page = await render.render(site.url("/form"), options(
        step("wait", selector="#q"), click("#q"), step("write", text="질문🌏"), step("press", key="Enter"),
        click("#shadow"), click("#inner"), step("select", selector="#s", value="東京"), step("scrape"),
        script("return [document.title,s.value]"), script("({value: 2+3})"), wait_for_selector="#q"))
    results = page.actions
    assert page.selector_found and len(results.outcomes) == 10 and all(o.ok for o in results.outcomes), results
    assert results.returns[0].value == ["질문🌏12", "2"] and results.returns[1].value == {"value": 5}
    assert results.scrapes[0].url.endswith("/form") and "질문🌏12".encode() in results.scrapes[0].html
    assert "질문🌏" not in repr(page)


@chrome
async def test_drawing(rig):
    site, renderer = rig
    site.routes["/draw"] = Route('<div id=panel style="width:60px;height:44px;overflow:auto">'
                                  '<p style="height:200px">文</p></div><div style="height:1800px">글</div>')
    page = await renderer.render(site.url("/draw"), options(
        step("screenshot", selector="#panel"),
        step("screenshot", viewport={"width": 600, "height": 300}, format="jpeg", quality=70),
        step("screenshot", clip={"x": 1, "y": 3, "width": 10, "height": 20}, format="webp"),
        step("screenshot", fullPage=True), step("pdf", format="A4", landscape=True, scale=0.8),
        step("scroll", selector="#panel", direction="down"), step("scroll", direction="down"),
        script("[scrollY,panel.scrollTop]")))
    a = page.actions
    assert all(o.ok for o in a.outcomes), a
    assert [(s.width, s.height) for s in a.screenshots[:3]] == [(60, 44), (600, 300), (10, 20)]
    assert a.screenshots[0].png.startswith(b"\x89PNG") and a.screenshots[1].png.startswith(b"\xff\xd8")
    assert a.screenshots[2].png[8:12] == b"WEBP" and a.screenshots[3].height > 1800
    assert a.pdfs[0].startswith(b"%PDF") and all(n > 0 for n in a.returns[0].value)


@chrome
async def test_dialogs(rig):
    site, renderer = rig
    site.routes["/dialog"] = Route("""<input id=f type=file><button onclick="alert('경고');document.title =
        confirm('진행')+':'+(prompt('이름')===null)">누르기</button>""")
    for enabled, title in ((False, 'false:true'), (True, 'true:false')):
        page = await renderer.render(site.url("/dialog"), options(
            click("button"), script("[document.title,f.files.length]"), allow_writes=enabled))
        a = page.actions
        assert a.returns[0].value == [title, 0]
        assert all(text in a.outcomes[0].detail for text in ["경고", "진행", "이름"])


@chrome
async def test_posts(rig, monkeypatch):
    site, renderer = rig
    bodies = []

    def receive(handler):
        assert len(handler.headers.get_all("content-length")) == 1
        bodies.append(handler.rfile.read(int(handler.headers["content-length"])))
        handler._serve(send_body=True)

    monkeypatch.setattr(_Handler, "do_POST", receive)
    site.routes["/submit"] = Route("""
      <script>fetch('/store',{method:'POST',body:'early'}).catch(()=>{})</script>
      <button id=one onclick="fetch('/store',{method:'POST',body:'한글🧪'}).catch(()=>{})">쓰기</button>
      <button id=two onclick="fetch('{{B}}/store',{method:'POST',body:'bad'}).catch(()=>{})">전송</button>
      <button id=three onclick="fetch('/redirect',{method:'POST',body:'body'}).catch(()=>{})">이동</button>""")
    site.routes["/store"] = Route("OK")
    site.routes["/redirect"] = Route(status=307, headers={"Location": "{{B}}/store"})
    for target, writes, code in (("#one", False, "refused_method"), ("#one", True, ""),
                                 ("#two", True, "refused_method"), ("#three", True, "refused_method")):
        page = await renderer.render(site.url("/submit"), options(click(target), allow_writes=writes))
        assert page.actions.outcomes[0].problem == code, page
    # The page's own request on arrival is the page's business; what a click sets off needs the permission.
    assert bodies.count(b"early") == 4
    assert [body for body in bodies if body != b"early"] == ["한글🧪".encode(), b"body"]


@chrome
async def test_navigation(rig):
    site, renderer = rig
    site.routes["/source"] = Route("""
        <a id=ok target=_blank href=/arrival>새 창</a>
        <a id=challenge href=/challenge>검사</a>
        <a id=private href=/private/robots>거부</a>
        <a id=local href=http://127.0.0.1:80/secret>로컬</a>
        <button id=bad onclick="history.pushState({},'', '/private/history')">이동</button>
        <a id=file download href=/down>다운로드</a>""")
    site.routes["/challenge"] = Route("<title>Verify you are human</title><button>금지</button>")
    site.routes["/arrival"] = Route("""<button onclick="history.replaceState({},'', '/changed')">탭</button>""")
    site.routes["/down"] = Route("file", headers={"Content-Disposition": "attachment"})
    result = await renderer.render(site.url("/source"), options(click("#ok"), click("button")))
    assert result.final_url == site.url("/changed")
    assert "/arrival" in renderer.fetcher.visited and "/changed" in renderer.fetcher.visited
    for target in ("#private", "#local", "#bad", "#challenge", "#file"):
        page = await renderer.render(site.url("/source"), options(click(target), click("button")))
        assert len(page.actions.outcomes) == 1, (target, page)
        code = "challenge" if target == "#challenge" else "refused_navigation"
        assert page.actions.outcomes[0].problem == code, (target, page)
    assert not any(path.startswith("/private") for _, _, path in site.requests)


@chrome
async def test_scripts(rig):
    site, renderer = rig
    site.routes["/scripts"] = Route("<p>내용</p>")
    for source, code in (("'한'.repeat(100000)", "limit"), ("throw Error('private')", "script_error"),
                         ("while(true) {}", "timeout")):
        async with asyncio.timeout(15):
            page = await renderer.render(site.url("/scripts"), options(script(source), step("scrape")))
        assert len(page.actions.outcomes) == 1 and page.actions.outcomes[0].problem == code, page
        assert "private" not in repr(page)
    assert "내용".encode() in (await renderer.render(site.url("/scripts"))).html


@chrome
async def test_fields(rig):
    site, renderer = rig
    site.routes["/fields"] = Route("""
        <input id=p type=password><input id=o autocomplete="section-user one-time-code">
        <input id=c autocomplete="billing cc-number"><input id=n autocomplete=new-password>
        <input id=e onfocus="this.type='password'"><input id=x oninput="alert(this.value)">""")
    sessions = PageSessions(renderer)
    try:
        answer = await sessions.open(site.url("/fields"))
        assert answer.elements[0].state == "password"
        for key in "pocne":
            answer = await sessions.act(answer.session_id, parse_actions([
                step("write", selector="#" + key, text="비밀문자"), step("scrape")]))
            assert answer.page.actions.outcomes[0].problem == "refused_field"
            assert not answer.page.actions.scrapes and "비밀문자" not in repr(answer)
        answer = await sessions.act(answer.session_id, parse_actions([
            step("write", selector="#x", text="비밀문자"), script("Array.from(document.querySelectorAll('input'),i=>i.value)")]))
        assert answer.page.actions.returns[0].value == [""] * 5 + ["비밀문자"]
        assert "비밀문자" not in repr(answer)
    finally:
        await sessions.aclose()


@chrome
async def test_stale_and_serial(rig):
    site, renderer = rig
    site.routes["/refs"] = Route("""
        <label for=f>이름</label><input id=f value=never>
        <button id=b onclick="this.outerHTML='<button id=b>교체</button>'">교체 전</button>
        <select><option>처음</option><option>둘째</option></select>
        <div style="display:none" id=h><button>늦음</button></div>""")
    sessions = PageSessions(renderer)
    try:
        answer = await sessions.open(site.url("/refs"))
        sid = answer.session_id
        a, b, c = answer.elements
        assert a.name == "이름" and a.role == "textbox" and b.name == "교체 전"
        assert "never" not in repr(answer)
        answer = await sessions.act(sid, parse_actions([step("write", ref=a.ref, text="שלום"),
                                                        step("select", ref=c.ref, value="둘째"),
                                                        step("click", ref=b.ref), step("click", ref=b.ref)]))
        assert [o.problem for o in answer.page.actions.outcomes] == ["", "", "", "not_found"]
        assert answer.elements[1].name == "교체" and all(e.ref != b.ref for e in answer.elements)
        stale = await sessions.act(sid, parse_actions([step("click", ref=b.ref)]))
        assert stale.page.actions.outcomes[0].problem == "not_found"
        first, second = await asyncio.gather(
            sessions.act(sid, parse_actions([step("wait", milliseconds=100), script("h.style.display='block'")])),
            sessions.act(sid, parse_actions([script("h.style.display")])))
        assert first.elements[-1].name == "늦음" and second.page.actions.returns[0].value == "block"
        assert second.page.requests >= answer.page.requests and second.page.bytes_received >= answer.page.bytes_received
    finally:
        await sessions.aclose()


@chrome
async def test_bad_target(rig):
    site, renderer = rig
    site.routes["/cover"] = Route("""
        <button id=a>버튼</button><div style="position:fixed;inset:0" id=consent>동의</div>
        <button hidden id=b>숨김</button><button disabled id=c>안됨</button>""")
    for target, why in [("#a", "covered"), ("#b", "not_visible"), ("#c", "disabled"), ("#d", "not_found")]:
        page = await renderer.render(site.url("/cover"), options(click(target), step("scrape")))
        outcome, = page.actions.outcomes
        assert outcome.problem == why and "버튼".encode() in page.html
        if why == "covered":
            assert "consent" in outcome.detail


@chrome
async def test_sessions_and_cleanup(rig):
    site, renderer = rig
    site.routes["/life"] = Route("<button>계속</button>")
    sessions = PageSessions(renderer)
    url = site.url("/life")
    try:
        cards = await asyncio.gather(*(sessions.open(url) for _ in range(3)))
        assert len(set(c.session_id for c in cards)) == len(sessions.list()) == 3
        with pytest.raises(BrowserRenderError, match="세션 수"):
            await sessions.open(url)
        sid = cards[0].session_id
        task = asyncio.create_task(sessions.act(sid, parse_actions([step("wait", milliseconds=12000)])))
        await asyncio.sleep(0.2)
        async with asyncio.timeout(5):
            assert await sessions.close(sid)
            assert not await sessions.close(sid)
            with pytest.raises((BrowserRenderError, asyncio.CancelledError)):
                await task
        sid = cards[1].session_id
        answer = await sessions.act(sid, parse_actions([step("wait", milliseconds=1000)]), seconds=0.15)
        assert answer.page.actions.outcomes[0].problem == "timeout"
        task = asyncio.create_task(sessions.act(sid, parse_actions([step("wait", milliseconds=10000)])))
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert len(sessions.list()) == 1
    finally:
        await sessions.aclose()
    assert not renderer._egress._sessions


@chrome
async def test_expiry_and_sign_in(rig):
    site, renderer = rig
    site.routes["/login"] = Route("""<button>계속</button><script>
        document.title=localStorage.getItem("login")?"회원":"방문자";
        localStorage.setItem("last","today")</script>""")
    url = site.url("/login")
    state = {"cookies": [], "origins": [{"origin": site.origins["A"],
             "localStorage": [{"name": "login", "value": "g3Q1b7S0mZ9k8Ax4T9v5Y3c2"}]}]}
    sessions = PageSessions(renderer, idle_seconds=0.2)
    try:
        answer = await sessions.open(url, options(sign_in=state))
        assert "회원".encode() in answer.page.html
        assert "g3Q1b7S0mZ9k8Ax4T9v5Y3c2" not in repr(answer) + repr(sessions.list())
        assert "today" in str(answer.page.sign_in)
        denied = await sessions.act(answer.session_id, parse_actions([script("localStorage.getItem('login')")]))
        assert denied.page.actions.outcomes[0].problem == "script_error" and not denied.page.actions.returns
        await asyncio.sleep(0.5)
        assert not sessions.list()
    finally:
        await sessions.aclose()
    clean = await renderer.render(url)
    assert "방문자".encode() in clean.html and clean.sign_in is None
    short = PageSessions(renderer, total_seconds=0.05)
    try:
        with pytest.raises(BrowserRenderError):
            await short.open(url, options(step("wait", milliseconds=1000)))
    finally:
        await short.aclose()


@chrome
async def test_browser_dies(rig):
    site, renderer = rig
    site.routes["/gone"] = Route("<button>계속</button>")
    sessions = PageSessions(renderer)
    try:
        card = await sessions.open(site.url("/gone"))
        task = asyncio.create_task(sessions.act(card.session_id, parse_actions([step("wait", milliseconds=30000)])))
        await asyncio.sleep(0.1)
        await renderer._driver._current.browser.close()
        async with asyncio.timeout(5):
            with pytest.raises(BrowserRenderError):
                await task
        assert not sessions.list()
        assert not renderer._egress._sessions
    finally:
        await sessions.aclose()


@chrome
@pytest.mark.parametrize("target,allowed,problem", [
    ("local", False, "refused_method"), ("other", True, "refused_method"),
    ("network", False, "refused_navigation"), ("forbid", False, "refused_navigation"),
    ("fetch", False, "refused_method"), ("external", True, "refused_method"),
])
async def test_keep_last_safe_document(rig, target, allowed, problem):
    site, renderer = rig
    site.routes["/saved"] = Route("""
        <p id=marker>첫 화면</p>
        <form action=/saved method=post><button id=local>쓰기</button></form>
        <form action="{{B}}/unwanted" method=post><button id=other>외부</button></form>
        <a id=network href=http://127.0.0.1:80/unwanted>로컬</a>
        <a id=forbid href=/private/unwanted>금지</a>
        <button id=fetch onclick="fetch('/saved',{method:'POST'}).catch(()=>{})">전송</button>
        <button id=external onclick="fetch('{{B}}/unwanted',{method:'POST'}).catch(()=>{})">외부</button>""")
    site.requests.clear()
    sessions = PageSessions(renderer)
    try:
        initial = await sessions.open(site.url("/saved"), options())
        answer = await sessions.act(initial.session_id, parse_actions([
            script("marker.textContent='직전 화면'; history.replaceState({},'', '/saved?step=2')"),
            click("#" + target), step("scrape")]), allow_writes=allowed)
        result = answer.page
        assert [(o.index, o.problem) for o in result.actions.outcomes] == [(0, ""), (1, problem)]
        assert not result.actions.scrapes
        assert result.final_url == site.url("/saved?step=2") and "직전 화면".encode() in result.html
        assert [r for r in site.requests if r[1] == "POST" or "unwanted" in r[2]] == []
        assert len([r for r in site.requests if r[2].startswith("/saved")]) == 1
        if target in {"fetch", "external"}:
            assert not answer.closed and answer.elements
        else:
            assert answer.closed and not answer.elements and not sessions.list()
            with pytest.raises(BrowserRenderError):
                await sessions.act(initial.session_id, parse_actions([click("button")]))
    finally:
        await sessions.aclose()


@chrome
async def test_http_window_open(rig):
    site, renderer = rig
    site.routes["/opener"] = Route("""<button onclick="window.open('/finish','_blank')">다음</button>""")
    site.routes["/finish"] = Route("<p>마지막</p>")
    result = await renderer.render(site.url("/opener"), options(click("button")))
    assert result.final_url == site.url("/finish") and "마지막".encode() in result.html


@chrome
async def test_window_open_is_visitor_only(rig):
    site, renderer = rig
    site.routes["/window"] = Route("""
        <div>창 선택</div>
        <button id=g onclick="window.open('/go','_blank')">열기</button>
        <button id=j onclick="window.open('javascript:document.title=99','_blank')">스크립트</button>
        <button id=d onclick="window.open('/denied','_blank')">거절</button>
        <button id=p onclick="window.open('http://127.0.0.1:80/secret')">로컬</button>
        <a id=a href=/auto target=_blank>임의 이동</a>
        <script>window.open('/auto'); a.click()</script>""")
    site.routes["/go"] = Route(status=302, headers={"Location": "/next"})
    site.routes["/next"] = Route("<p>도착</p>")
    site.routes["/denied"] = Route(status=307, headers={"Location": "/private/no"})
    site.requests.clear()
    source = site.url("/window")
    page = await renderer.render(source, options(click("#g")))
    assert page.final_url == site.url("/next") and "도착".encode() in page.html
    assert "/next" in renderer.fetcher.visited
    for selector in ("#d", "#p"):
        denied = await renderer.render(source, options(click(selector)))
        assert denied.actions.outcomes[0].problem == "refused_navigation"
        assert denied.final_url == source and "창 선택".encode() in denied.html
    blocked = await renderer.render(source, options(click("#j")))
    assert blocked.final_url == source and b"<title>99" not in blocked.html
    assert not any(path in ("/private/no", "/auto", "/secret") for _, _, path in site.requests)


@chrome
async def test_challenge_has_approved_url_only(rig):
    site, renderer = rig
    site.routes["/before"] = Route("<a href=/verify>다음</a>")
    site.routes["/verify"] = Route("<title>Verify you are human</title><a href=/never>로봇 확인</a>")
    site.requests.clear()
    result = await renderer.render(site.url("/before"), options(click("a"), click("a")))
    outcome, = result.actions.outcomes
    assert outcome.problem == "challenge" and not result.html and not result.frames
    assert result.final_url == site.url("/verify") and "/verify" in renderer.fetcher.visited
    assert not any(path == "/never" for _, _, path in site.requests)


@chrome
@pytest.mark.parametrize("selector", ["#file", "label"])
async def test_file_is_not_chosen_or_changed(rig, selector):
    site, renderer = rig
    site.routes["/file"] = Route("""<input type=file id=file onchange="document.title='changed'"
        onclick="document.title='clicked'"><label for=file>첨부</label>""")
    sessions = PageSessions(renderer)
    try:
        initial = await sessions.open(site.url("/file"))
        answer = await sessions.act(initial.session_id, parse_actions([click(selector), step("scrape")]))
        assert [o.problem for o in answer.page.actions.outcomes] == ["refused_field"]
        assert not answer.page.actions.scrapes
        checked = await sessions.act(initial.session_id, parse_actions([script("[document.title,file.files.length]")]))
        assert checked.page.actions.returns[0].value == ["", 0]
    finally:
        await sessions.aclose()


@chrome
async def test_focused_frame_sensitive_press(rig):
    site, renderer = rig
    site.routes["/focus"] = Route("""
      <iframe srcdoc="<input id=plain>"></iframe>
      <iframe srcdoc="<input id=code autocomplete=one-time-code oninput='top.document.title=1'>"></iframe>""")
    result = await renderer.render(site.url("/focus"), options(click("#plain"), click("#code"), step("press", key="5")))
    assert [o.problem for o in result.actions.outcomes] == ["", "", "refused_field"]
    assert b"<title>1" not in result.html
    site.routes["/focused-body"] = Route('<body contenteditable autocomplete="cc-number" oninput="document.title=1">')
    result = await renderer.render(site.url("/focused-body"), options(step("press", key="5")))
    assert result.actions.outcomes[0].problem == "refused_field" and b"<title>1" not in result.html


@chrome
async def test_open_is_private_until_ready(rig, monkeypatch):
    site, renderer = rig
    site.routes["/pending"] = Route("<button>열림</button>")
    sessions = PageSessions(renderer, limit=1)
    blocked, release = asyncio.Event(), asyncio.Event()
    real = renderer.fetcher.check_robots

    async def paused(url):
        blocked.set()
        await release.wait()
        await real(url)

    monkeypatch.setattr(renderer.fetcher, "check_robots", paused)
    for cancel in (False, True):
        blocked.clear()
        release.clear()
        opened = asyncio.create_task(sessions.open(site.url("/pending")))
        calls = [opened]
        try:
            await asyncio.wait_for(blocked.wait(), 2)
            published = sessions.list()
            sid = next(iter(sessions._sessions))
            early = asyncio.create_task(sessions.act(sid, parse_actions([click("button")])))
            calls.append(early)
            await asyncio.sleep(0)
            with pytest.raises(BrowserRenderError):
                await sessions.open(site.url("/pending"))
            if cancel:
                assert await sessions.close(sid)
                with pytest.raises(BrowserRenderError):
                    await opened
            release.set()
            assert not published
            with pytest.raises(BrowserRenderError):
                await asyncio.wait_for(early, 1)
            if not cancel:
                first = await asyncio.wait_for(opened, 14)
                assert first.session_id == sid and sessions.list()[0]["session_id"] == sid
                await sessions.close(sid)
            assert not sessions.list()
        finally:
            release.set()
            for task in calls:
                task.cancel()
            await asyncio.gather(*calls, return_exceptions=True)
            if sessions.list():
                await sessions.aclose()


@chrome
@pytest.mark.parametrize("busy", ["session", "renderer"])
async def test_action_deadline_includes_queue(rig, monkeypatch, busy):
    site, renderer = rig
    site.routes["/serial"] = Route("<p>기다리기</p>")
    sessions = PageSessions(renderer)
    pending = None
    try:
        sid = (await sessions.open(site.url("/serial"))).session_id
        if busy == "session":
            pending = asyncio.create_task(sessions.act(sid, parse_actions([step("wait", milliseconds=1300)])))
            await asyncio.sleep(0.1)
        else:
            monkeypatch.setattr(renderer, "_sem", asyncio.Semaphore(0))
        with pytest.raises(BrowserRenderError) as exc:
            await asyncio.wait_for(sessions.act(sid, parse_actions([script("document.title='late'")]), seconds=0.1), 0.8)
        assert exc.value.code == "timeout"
        if pending:
            assert (await pending).page.actions.outcomes[0].ok
        else:
            renderer._sem.release()
        answer = await sessions.act(sid, parse_actions([script("document.title")]))
        assert answer.page.actions.returns[0].value == ""
    finally:
        await sessions.aclose()
        if pending:
            await asyncio.gather(pending, return_exceptions=True)


@chrome
async def test_handle_lifetime(rig, monkeypatch):
    from playwright.async_api import Frame, JSHandle

    opened, disposed = set(), set()

    def track(owner, name):
        original = getattr(owner, name)

        async def counted(self, *args, **kwargs):
            handle = await original(self, *args, **kwargs)
            if name == "dispose":
                disposed.add(self)
            elif handle:
                opened.add(handle)
            return handle

        monkeypatch.setattr(owner, name, counted)

    for method in ("query_selector", "frame_element", "evaluate_handle"):
        track(Frame, method)
    for method in ("get_property", "dispose"):
        track(JSHandle, method)
    site, renderer = rig
    site.routes["/handles"] = Route(
        "<input id=q>" + "<button>칸</button>" * 210 +
        '<iframe srcdoc="<p>empty</p>"></iframe><iframe srcdoc="<button id=child>안</button>"></iframe>')
    sessions = PageSessions(renderer)
    try:
        first = await sessions.open(site.url("/handles"))
        steps = [click("#child"), step("click", ref=first.elements[0].ref), step("write", text="문자")]
        second = await sessions.act(first.session_id, parse_actions(steps))
        assert all(o.ok for o in second.page.actions.outcomes)
        assert len(second.elements) == 200
        assert opened and len(opened - disposed) <= 1
    finally:
        await sessions.aclose()
    assert not opened - disposed


def profile(site):
    return {"origins": [{"origin": site.origins["A"],
                         "localStorage": [{"name": "login", "value": "synthetic-489-ABcD1FgH2JkLm34"}]}],
            "cookies": [{"name": "token", "value": "synthetic-260-CDtZ9mJcT2Av57",
                         "domain": HOST_A, "path": "/", "secure": False, "sameSite": "Lax"}]}


@chrome
async def test_profile_never_executes_caller_script(rig):
    site, renderer = rig
    site.routes["/split"] = Route("<p>읽기</p>")
    url = site.url("/split")
    attack = script("document.title='ran'; return localStorage.login.split('-')")
    sessions = PageSessions(renderer)
    try:
        for state in (profile(site), {"cookies": [], "origins": []}):
            page = await renderer.render(url, options(attack, step("scrape"), sign_in=state))
            assert [o.problem for o in page.actions.outcomes] == ["script_error"]
            assert "로그인" in page.actions.outcomes[0].detail and b"<title>ran" not in page.html
            assert not page.actions.returns and not page.actions.scrapes
            sid = (await sessions.open(url, options(sign_in=state))).session_id
            answer = await sessions.act(sid, parse_actions([attack]))
            assert answer.page.actions.outcomes[0].problem == "script_error" and b"<title>ran" not in answer.page.html
            assert not answer.page.actions.returns
            await sessions.close(sid)
        public = await renderer.render(url, options(script("return 7")))
        assert public.actions.returns[0].value == 7
    finally:
        await sessions.aclose()


@chrome
async def test_no_reflected_state_in_answers(rig):
    site, renderer = rig
    site.routes["/echo"] = Route("""
      <section>회원에게 보이는 문장</section><button id=btn>메뉴</button>
      <script>
      const old=localStorage.login, before=document.cookie.split('=')[1];
      const fresh=['rotated','792','EFh3FgHaB94wAr6Q'].join('-'), updated=['rotated','502','GH56KjH05QP8fBdr'].join('-');
      localStorage.login=fresh;
      document.cookie='token='+updated+'; path=/';
      const values=[old,before,fresh,updated].join(' ');
      btn.textContent='이름 '+values; btn.setAttribute("aria-label",values);
      btn.id=fresh;
      document.querySelector('button').onclick=()=>alert(values);
      history.replaceState({},'', '/echo?q='+encodeURIComponent(values));
      const frame=document.createElement('iframe'); frame.src='/child?q='+encodeURIComponent(values);
      document.body.append(frame);
      </script>""")
    site.routes["/child"] = Route("""<p>프레임 본문</p><script>
      document.body.append(new URLSearchParams(location.search).get('q'))</script>""")
    sessions = PageSessions(renderer)
    try:
        answer = await sessions.open(site.url("/echo"), options(click("button"), step("scrape"), sign_in=profile(site)))
        page = answer.page
        assert "회원에게 보이는 문장".encode() in page.html and "프레임 본문" in page.frames[0].html
        assert all(o.ok for o in page.actions.outcomes)
        assert "rotated-792-EFh3FgHaB94wAr6Q" in str(page.sign_in) and "rotated-502-GH56KjH05QP8fBdr" in str(page.sign_in)
        scrape, = page.actions.scrapes
        assert "회원에게 보이는 문장".encode() in scrape.html
        channels = [repr(answer), str(answer.elements), page.html.decode(), page.final_url,
                    page.frames[0].html, page.frames[0].url, scrape.html.decode(), scrape.url,
                    page.actions.outcomes[0].detail]
        assert all(value not in surface for value in (
            "synthetic-489-ABcD1FgH2JkLm34", "synthetic-260-CDtZ9mJcT2Av57",
            "rotated-792-EFh3FgHaB94wAr6Q", "rotated-502-GH56KjH05QP8fBdr"
        ) for surface in channels)
    finally:
        await sessions.aclose()


@chrome
async def test_debug_protocol_never_prints_state(rig, monkeypatch, capsys):
    site, renderer = rig
    site.routes["/debug"] = Route("<p>페이지</p>")
    monkeypatch.setenv("DEBUGP", "1")
    try:
        result = await renderer.render(site.url("/debug"), options(sign_in=profile(site)))
    except BrowserRenderError as exc:
        assert "로그인" in str(exc)
    else:
        assert result.sign_in
    captured = capsys.readouterr()
    tokens = ("synthetic-489-ABcD1FgH2JkLm34", "synthetic-260-CDtZ9mJcT2Av57")
    assert not any(s in captured.out + captured.err for s in tokens)


@chrome
async def test_challenge_while_waiting_for_target(rig):
    site, renderer = rig
    site.routes["/delayed"] = Route("""<button onclick="setTimeout(()=>location='/check-human',2100)">이동</button>""")
    site.routes["/check-human"] = Route('<title>Verify you are human</title><a id=late href=/not-clicked>확인</a>')
    site.routes["/not-clicked"] = Route("unexpected")
    site.requests.clear()
    answer = await renderer.render(site.url("/delayed"), options(click("button"), click("#late")))
    assert not any(path == "/not-clicked" for _, _, path in site.requests)
    assert answer.actions.outcomes[-1].problem == "challenge"
    assert answer.final_url == site.url("/check-human") and not answer.html


@chrome
async def test_long_and_encoded_profile_value(rig):
    site, renderer = rig
    site.routes["/long"] = Route("""<button>선택</button><script>
        const value = localStorage.login, el = document.querySelector('button');
        el.textContent='읽을 수 있는 이름 '+value; el.id=value;
        history.replaceState({},'', '/long?q='+encodeURIComponent(value));
        </script>""")
    state = profile(site)
    state["origins"][0]["localStorage"][0]["value"] = '9-name.한글!?&< encoded-marker-' + 'x9KzR' * 28
    sessions = PageSessions(renderer)
    try:
        result = await sessions.open(site.url("/long"), options(sign_in=state))
        assert "읽을 수 있는 이름" in result.elements[0].name
        assert "encoded-marker" not in repr(result)
        assert "encoded-marker" not in result.page.final_url and b"encoded-marker" not in result.page.html
    finally:
        await sessions.aclose()


@chrome
async def test_private_navigation_failure_message(rig, monkeypatch):
    site, renderer = rig
    site.routes["/wall"] = Route("<script>location='/restricted?token='+localStorage.login</script>")
    real = renderer.fetcher.check_robots

    async def deny(url):
        if "/restricted" in url:
            raise ValueError("robots " + url)
        await real(url)

    monkeypatch.setattr(renderer.fetcher, "check_robots", deny)
    with pytest.raises(BrowserRenderError) as exc:
        await renderer.render(site.url("/wall"), options(sign_in=profile(site)))
    assert "synthetic-489-ABcD1FgH2JkLm34" not in repr(exc.value)


@chrome
async def test_private_reflection_not_in_image_or_pdf(rig):
    site, renderer = rig
    site.routes["/visible"] = Route("<h1>개인 문서</h1><script>document.body.append(localStorage.login)</script>")
    for kind in ("screenshot", "pdf"):
        answer = await renderer.render(site.url("/visible"), options(step(kind), sign_in=profile(site),
                                                                    screenshot="viewport"))
        assert answer.screenshot is None and not answer.actions.screenshots and not answer.actions.pdfs
        assert "개인 문서".encode() in answer.html and not answer.actions.outcomes[0].ok


@chrome
async def test_form_submit_once_and_refused_copy(rig):
    site, renderer = rig
    site.routes["/post-form"] = Route('<form method=post action=/receive><button>요청 보내기</button></form>')
    site.routes["/receive"] = Route("<p>응답 완료</p>")
    site.requests.clear()
    start = site.url("/post-form")
    refusal = await renderer.render(start, options(click("button"), step("scrape")))
    assert refusal.final_url == start and "요청 보내기".encode() in refusal.html
    assert [o.problem for o in refusal.actions.outcomes] == ["refused_method"] and not refusal.actions.scrapes
    assert not [r for r in site.requests if r[1] == "POST"]
    success = await renderer.render(start, options(click("button"), allow_writes=True))
    assert "응답 완료".encode() in success.html and success.final_url == site.url("/receive")
    assert [path for _, method, path in site.requests if method == "POST"] == ["/receive"]


@chrome
async def test_press_refuses_redirected_focus(rig):
    site, renderer = rig
    site.routes["/switch"] = Route("""
        <input id=public onkeydown="secret.focus()">
        <input id=secret type=password oninput="document.title='typed'">""")
    answer = await renderer.render(site.url("/switch"), options(click("#public"), step("press", key="x")))
    assert b"<title>typed" not in answer.html
    assert answer.actions.outcomes[-1].problem == "refused_field"


@chrome
async def test_private_text_without_screenshot(rig):
    site, renderer = rig
    site.routes["/member"] = Route("<h1>회원 본문</h1><button>다음 페이지</button>")
    page = await renderer.render(site.url("/member"), options(step("scrape"), step("screenshot"), sign_in=profile(site)))
    assert not page.actions.screenshots and page.actions.outcomes[1].problem == "refused_field"
    assert "회원 본문".encode() in page.actions.scrapes[0].html and "회원 본문".encode() in page.html


@chrome
async def test_delayed_redirect_and_fetch_after_click(rig):
    site, renderer = rig
    site.routes["/slow-link"] = Route("""<button onclick="setTimeout(()=>location='/jump',250)">다음</button>""")
    site.routes["/jump"] = Route(status=302, headers={"Location": "/slow-result"})
    site.routes["/slow-result"] = Route("<main>새 문서</main>", delay=3)
    page = await renderer.render(site.url("/slow-link"), options(click("button")))
    assert page.actions.outcomes[0].ok and page.final_url == site.url("/slow-result")
    assert "새 문서".encode() in page.html
    site.routes["/load"] = Route("""<button onclick="fetch('/details').then(r=>r.text())
        .then(t=>document.body.textContent=t)">읽기</button>""")
    site.routes["/details"] = Route("늦게 도착한 본문", delay=2)
    page = await renderer.render(site.url("/load"), options(click("button")))
    assert page.actions.outcomes[0].ok and "늦게 도착한 본문".encode() in page.html


@chrome
async def test_search_keeps_its_words_and_control_names(rig):
    site, renderer = rig
    site.routes["/find"] = Route("""<input placeholder="검색어"><input type=button value="검색하기"
        onclick="document.querySelector('p').innerText=document.querySelector('input').value">
        <button aria-label="메뉴 열기"></button><button value="다음"></button><p></p>""")
    sessions = PageSessions(renderer)
    try:
        result = await sessions.open(site.url("/find"), options(click("input"), step("write", text="한글 日本語"),
                                                               click("input[type=button]")))
        assert all(o.ok for o in result.page.actions.outcomes)
        assert "한글 日本語".encode() in result.page.html
        assert {e.name for e in result.elements} >= {"검색어", "검색하기", "메뉴 열기", "다음"}
    finally:
        await sessions.aclose()


@chrome
async def test_action_deadline_does_not_return_a_previous_document_as_finished(rig):
    site, renderer = rig
    site.routes["/leaving"] = Route('<button onclick="location=\'/not-yet\'">출발</button>')
    site.routes["/not-yet"] = Route("늦은 응답", delay=4)
    sessions = PageSessions(renderer)
    try:
        sid = (await sessions.open(site.url("/leaving"))).session_id
        async with asyncio.timeout(5):
            answer = await sessions.act(sid, parse_actions([click("button")]), seconds=1.5)
        assert answer.closed == answer.page.actions.outcomes[0].problem == "timeout"
        assert not answer.page.html and not answer.page.settled
    finally:
        await sessions.aclose()
