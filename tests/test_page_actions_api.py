"""One synthetic localhost site and one headless browser, using the engine's guarded fixture."""

from types import SimpleNamespace

from test_page_actions import Route, chrome, rig as rig

from local_crawler.page_tools import pages


@chrome
async def test_public_form_submitted_exactly_once(rig):
    site, browser = rig
    site.routes["/book"] = Route("""
        <title>책</title><main>첫 화면<form method="post" action="/save">
        <input type="text" id="query" name="q"><button id="save">저장</button></form>
        <p hidden>hidden-canary</p><p class="paywall">locked-canary</p></main>""")
    site.routes["/save"] = Route("<title>저장</title><main>작업을 마쳤습니다.</main>")
    tool = pages(SimpleNamespace(browser=browser))
    try:
        opened = await tool.call("open", {"url": site.url("/book")})
        assert "canary" not in str(opened)
        ref = next(e["ref"] for e in opened["elements"] if e["selector"] == "#save")
        result = await tool.call("act", {"session_id": opened["session_id"], "allow_writes": True, "actions": [
            {"type": "write", "selector": "#query", "text": "typed-canary"},
            {"type": "click", "ref": ref}, {"type": "scrape"},
        ]})
        assert all(o["ok"] for o in result["actions"]["outcomes"]), result["actions"]
        assert "작업을 마쳤습니다" in result["markdown"] and "canary" not in str(result)
        assert sum(path == "/save" for _, _, path in site.requests) == 1
    finally:
        await tool.aclose()
