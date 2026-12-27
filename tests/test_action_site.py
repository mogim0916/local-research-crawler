"""Check the fixtures independently of the crawler with plain Playwright and one disposable browser."""

from __future__ import annotations

import asyncio
import os
from collections import Counter
from types import SimpleNamespace

import pytest
import pytest_asyncio

from action_site.run import errors, media_errors, page_errors, request_errors, scenarios, visible
from action_site.site import OTHER, Request, Site

CASES = scenarios()


def test_table_and_assertions():
    assert len({c["id"] for c in CASES}) == len(CASES) == 60
    assert Counter(c["group"] for c in CASES) == dict(
        load=12, form=8, dialog=6, dom=5, navigation=5, mutation=6, refusal=8, script=5, media=5)
    assert visible(b"<body>ok<script>bad</script><p hidden>no</p></body>") == "ok"
    expect = next(c["expect"] for c in CASES if c["id"] == "post-allowed")
    requests = [Request("GET", "", "/post", b""), Request("POST", "", "/receipt", b"wrong")]
    assert list(request_errors(expect, requests))
    assert list(page_errors(expect, "", "/receipt"))
    assert list(media_errors([], [], [b"not a pdf"]))


def test_grading_catches_extra_actions_requests_and_late_scrapes():
    refused = next(c for c in CASES if c["id"] == "robots")
    seen = [Request("GET", "", path, b"") for path in ["/robots", "/excluded?x=2"]]
    assert list(request_errors(refused["expect"], seen)) == ["forbidden GET /excluded"]
    click = SimpleNamespace(index=0, kind="click", ok=False, problem="refused_navigation", detail="")
    result = SimpleNamespace(outcomes=[click], returns=[], screenshots=[], pdfs=[], scrapes=[])
    page = SimpleNamespace(html="<p>전시 안내</p>".encode(), final_url="/robots", actions=result)
    assert not list(errors(refused, page))
    result.outcomes.append(SimpleNamespace(index=1, kind="scrape", ok=True, problem="", detail=""))
    assert "2 outcomes, expected 1" in list(errors(refused, page))

    tabs = next(c for c in CASES if c["id"] == "tabs")
    page.html, page.final_url = "<p>여름 소식</p>".encode(), "/tabs"
    result.outcomes = [SimpleNamespace(index=i, kind=a["type"], ok=True, problem="", detail="")
                       for i, a in enumerate(tabs["actions"])]
    result.scrapes = [SimpleNamespace(html=page.html, url="/tabs")] * 2
    assert list(errors(tabs, page)) == ["scrape 0"]


def target(page, selector):
    if page.url.endswith(("/frame", "/nested", "/framed-shadow")):
        return page.frames[-1].locator(selector)
    return page.locator(selector)


async def blocked(page, case, action, playwright):
    """Show the obstacle, then operate the control without the crawler's policy."""
    name = case["id"]
    if name in {"cover", "disable", "remove"}:
        if name == "disable":
            assert await page.is_disabled("#go")
        elif name == "cover":
            assert await page.is_visible("#veil")
        else:
            assert await page.locator("#go").count() == 0
        with pytest.raises(playwright.TimeoutError):
            await page.click("#go", timeout=350)
        await page.click({"cover": "#dismiss", "disable": "#unlock", "remove": "#restore"}[name])
        await page.click("#go")
        assert await page.inner_text("#result") == "상세 도착"
    elif name == "chooser":
        async with page.expect_file_chooser() as event:
            await page.click("#go")
        await (await event.value).set_files({"name": "sample.txt", "mimeType": "text/plain", "buffer": b"x"})
        assert await page.inner_text("#result") == "선택됨"
    elif name == "download":
        async with page.expect_download() as event:
            await page.click("#go")
        download = await event.value
        assert download.suggested_filename == "guide.txt"
        assert (await download.path()).read_bytes() == b"Exhibition"
    elif name in {"password", "otp"}:
        await page.keyboard.type(action["text"])
        assert await page.input_value("#q") == action["text"]
        assert await page.inner_text("#result") in {"입력됨", "Entered"}
    elif name == "error":
        with pytest.raises(playwright.Error, match="test"):
            await page.evaluate("()=>{" + action["script"] + "}")
    elif name == "large":
        assert len((await page.evaluate(action["script"])).encode()) > 256 * 1024
    elif name == "endless":
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(page.evaluate(action["script"]), 5.2)
    else:
        url, text = {
            "private": ("/internal", "Local only"), "robots": ("/excluded", "비공개 목록"),
            "checkpoint": ("/guard", "사람인지 확인 중"), "post-denied": ("/receipt", "전송 완료"),
            "cross": ("/other", "Other site received"),
        }[name]
        await page.click(action["selector"])
        await page.wait_for_url("**" + url)
        assert text in await page.inner_text("body")
        if name == "cross":
            assert f"//{OTHER}:" in page.url


async def exercise(context, case, site, playwright):
    page = await context.new_page()
    page.set_default_timeout(5000)

    async def handle(d):
        if d.type == "alert" or case["allow_writes"]:
            await d.accept()
        else:
            await d.dismiss()

    page.on("dialog", handle)
    before = len(site.recorded())
    await page.goto(site.url + case["path"])
    expect = case["expect"]
    shots, pdfs, scrapes, values = [], [], [], []
    for i, action in enumerate(case["actions"]):
        if i == expect["failed_index"]:
            await blocked(page, case, action, playwright)
            if case["id"] in {"post-denied", "cross"}:
                req = next(r for r in site.recorded()[before:] if r.method == "POST")
                assert req.body == b"topic=%EB%B3%84+%26+sky"
            return
        selector = action.get("selector")
        match action["type"]:
            case "click":
                if case["id"] in {"window", "blank"}:
                    async with page.expect_popup() as popup:
                        await page.click(selector)
                    page = await popup.value
                    await page.wait_for_load_state()
                else:
                    await target(page, selector).click()
            case "write":
                await page.keyboard.insert_text(action["text"])
            case "select":
                await page.select_option(selector, label=action["value"])
            case "press":
                await page.keyboard.press(action["key"])
            case "scroll":
                if selector:
                    await page.hover(selector)
                await page.mouse.wheel(0, 550 if action["direction"] == "down" else -550)
                await page.wait_for_function("document.getElementById('result').textContent.length || scrollY")
            case "wait":
                if selector:
                    await page.wait_for_selector(selector)
                else:
                    await page.wait_for_timeout(action["milliseconds"])
            case "scrape":
                scrapes.append(visible((await page.content()).encode()))
            case "executeJavascript":
                code = action["script"]
                values.append(await page.evaluate("()=>{" + code + "}" if "return" in code else code))
            case "pdf":
                pdfs.append(await page.pdf(**{k: v for k, v in action.items() if k != "type"}))
            case "screenshot":
                if "viewport" in action:
                    await page.set_viewport_size(action["viewport"])
                if selector:
                    data = await page.locator(selector).screenshot(type=action["format"], quality=action["quality"])
                    size = await page.locator(selector).bounding_box()
                else:
                    data = await page.screenshot(full_page=action.get("fullPage", False), clip=action.get("clip"))
                    size = action.get("clip") or page.viewport_size
                    if action.get("fullPage"):
                        size = await page.evaluate("({height:document.body.scrollHeight, width:innerWidth})")
                shots.append(SimpleNamespace(png=data, width=size["width"], height=size["height"]))
            case _:
                pytest.fail("unknown action")
    await page.wait_for_url("**" + expect["url_ends"])
    for word in expect["present"]:
        await page.wait_for_function("s=>document.body.innerText.includes(s)", arg=word)
    assert not list(page_errors(expect, await page.inner_text("body"), page.url))
    assert not list(page_errors(expect, visible((await page.content()).encode()), page.url))
    assert not list(request_errors(expect, site.recorded()[before:]))
    assert values == expect["returns"]
    assert len(shots) == expect["screenshots"] and len(pdfs) == expect["pdfs"]
    assert not list(media_errors(case["actions"], shots, pdfs))
    assert all(s in text for s, text in zip(expect["scrapes_present"], scrapes, strict=True))


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("case", CASES, ids=lambda c: c["id"])
async def test_plain_browser(browser_site, case):
    browser, site, playwright = browser_site
    async with asyncio.timeout(20):
        context = await browser.new_context()
        try:
            await exercise(context, case, site, playwright)
        finally:
            await context.close()


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def browser_site():
    playwright = pytest.importorskip("playwright.async_api")
    from local_crawler.browser import discover_browser

    executable = discover_browser()
    if not executable["found"]:
        pytest.skip("No local Chromium browser")
    with Site() as site:
        async with playwright.async_playwright() as pw:
            browser = await pw.chromium.launch(
                executable_path=executable["executable"], headless=True, timeout=15000,
                chromium_sandbox=os.getenv("CRAWLER_TEST_CHROME_BARE") != "1",
                args=[f"--host-resolver-rules=MAP {OTHER} 127.0.0.1, EXCLUDE 127.0.0.1, MAP * ~NOTFOUND", "--no-proxy-server"],
            )
            try:
                yield browser, site, playwright
            finally:
                await browser.close()
