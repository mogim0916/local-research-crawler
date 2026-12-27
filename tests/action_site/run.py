"""Run after integration with G1. From the clone root, run python tests/action_site/run.py."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from contextlib import AsyncExitStack
from pathlib import Path

import httpx
from lxml import html

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from action_site.site import MAIN, OTHER, Site  # noqa: E402


def scenarios():
    with Path(__file__).with_name("scenarios.jsonl").open(encoding="utf8") as stream:
        return [json.loads(line) for line in stream]


def visible(data):
    root = html.fromstring(data, parser=html.HTMLParser(encoding="utf-8"))
    for node in root.xpath("//head|//script|//style|//template|//*[@hidden]"):
        node.drop_tree()
    return " ".join(" ".join(root.itertext()).split())


def request_errors(expect, requests):
    visits = [(f"{req.method} {req.path}", req.body) for req in requests]
    for target in expect["requests_seen"]:
        method, path, *body = target.split(" ", 2)
        if not any(key == f"{method} {path}" and (not body or data == body[0].encode()) for key, data in visits):
            yield f"missing or wrong body {method} {path}"
    for target in expect["requests_never"]:
        if any(key.split("?")[0] == target or key == target for key, _ in visits):
            yield f"forbidden {target}"


def page_errors(expect, text, url):
    for word in expect["present"]:
        if word not in text:
            yield f"missing {word!r}"
    for word in expect["absent"]:
        if word in text:
            yield f"unexpected {word!r}"
    if not url.endswith(expect["url_ends"]):
        yield f"expected URL ending {expect['url_ends']}"


def media_errors(actions, shots, pdfs):
    for action, shot in zip((a for a in actions if a["type"] == "screenshot"), shots):
        if not shot.png.startswith(b"\xff\xd8" if action.get("format") == "jpeg" else b"\x89PNG\r\n\x1a\n"):
            yield "screenshot format"
        size = action.get("clip") or action.get("viewport")
        if size and (shot.width, shot.height) != (size["width"], size["height"]):
            yield "screenshot dimensions"
        if action.get("selector") and (shot.width, shot.height) != (320, 140):
            yield "ticket dimensions"
        if action.get("fullPage") and shot.height < 1600:
            yield "short full page"
    if any(not pdf.startswith(b"%PDF-") or b"%%EOF" not in pdf[-1024:] for pdf in pdfs):
        yield "invalid PDF"


def errors(case, page):
    actions = case["actions"]
    expect = case["expect"]
    yield from page_errors(expect, visible(page.html) if page.html else "", page.final_url)
    result = page.actions
    if result is None:
        yield "no action results"
        return
    count = len(actions) if expect["ok"] else expect["failed_index"] + 1
    if len(result.outcomes) != count:
        yield f"{len(result.outcomes)} outcomes, expected {count}"
    for i, (action, outcome) in enumerate(zip(actions, result.outcomes)):
        problem = expect["problem"] if i == expect["failed_index"] else ""
        if (outcome.index, outcome.kind, outcome.ok, outcome.problem) != (i, action["type"], not problem, problem):
            yield f"action {i} expected {problem or 'ok'}, got {outcome.problem or 'ok'}"
        if action["type"] == "click":
            message = {"/alert": "Doors open", "/confirm": "지울까요?", "/prompt": "Pick a name"}.get(case["path"])
            if message and message not in outcome.detail:
                yield "dialog message missing"
        if any(a["type"] == "write" and a["text"] in outcome.detail for a in actions):
            yield "input in outcome"
    if [item.value for item in result.returns] != expect["returns"]:
        yield "wrong script result"
    for key in ("screenshots", "pdfs"):
        if len(getattr(result, key)) != expect[key]:
            yield f"wrong {key} count"
    yield from media_errors(actions, result.screenshots, result.pdfs)
    wanted = expect["scrapes_present"]
    if len(wanted) != len(result.scrapes):
        yield "wrong scrape count"
    for i, (marker, scrape) in enumerate(zip(wanted, result.scrapes)):
        if marker not in visible(scrape.html) or not scrape.url.endswith(expect["url_ends"]):
            yield f"scrape {i}"


def fixture_renderer(site, stack):
    from local_crawler.browser import BrowserRenderer, PlaywrightDriver
    from local_crawler.config import Settings
    from local_crawler.network import SafeFetcher
    from local_crawler.render_egress import EgressProxy

    # Never connect to this public placeholder. Both clients end at the same fixture port.
    placeholder = "93.184.216.34"

    async def resolve(host, port):
        if port != site.port or host not in {MAIN, OTHER}:
            raise OSError("Unknown test origin")
        return [placeholder]

    async def connect(address, port, *args, **kwargs):
        if (address, port) != (placeholder, site.port):
            raise OSError("Unknown test address")
        return await asyncio.open_connection("127.0.0.1", port)

    class LocalTransport(httpx.AsyncHTTPTransport):
        async def handle_async_request(self, request):
            if request.headers["host"] not in {f"{MAIN}:{site.port}", f"{OTHER}:{site.port}"}:
                raise httpx.ConnectError("Unknown test host", request=request)
            url = request.url.copy_with(host="127.0.0.1", port=site.port)
            local = httpx.Request(request.method, url, headers=request.headers, stream=request.stream,
                                  extensions=request.extensions)
            return await super().handle_async_request(local)

    transport = LocalTransport(trust_env=False)
    stack.push_async_callback(transport.aclose)
    fetcher = SafeFetcher(interval=0, resolver=resolve, transport=transport)
    stack.push_async_callback(fetcher.aclose)
    proxy = EgressProxy(resolver=resolve, connector=connect, allowed_ports={site.port})
    stack.push_async_callback(proxy.aclose)
    launch = {"chromium_sandbox": False} if os.getenv("CRAWLER_TEST_CHROME_BARE") == "1" else {}
    renderer = BrowserRenderer(Settings(browser=True), fetcher, egress=proxy, concurrency=1,
                               driver_factory=lambda: PlaywrightDriver(launch_options=launch))
    stack.push_async_callback(renderer.aclose)
    return renderer


async def run(cases):
    from local_crawler.page_actions import parse_actions
    from local_crawler.render_contract import RenderOptions

    failed = 0
    with Site() as site:
        async with AsyncExitStack() as stack:
            renderer = fixture_renderer(site, stack)
            for case in cases:
                before = len(site.recorded())
                problems = []
                try:
                    url = f"http://{MAIN}:{site.port}" + case["path"]
                    opts = RenderOptions(scroll=False, actions=parse_actions(case["actions"]),
                                         allow_writes=case["allow_writes"])
                    async with asyncio.timeout(65):
                        page = await renderer.render(url, opts)
                    problems.extend(errors(case, page))
                except Exception as exc:
                    problems.append(type(exc).__name__)
                problems.extend(request_errors(case["expect"], site.recorded()[before:]))
                if problems:
                    failed += 1
                    print(case["id"], ", ".join(problems), flush=True)
    print(f"{len(cases) - failed}/{len(cases)} passed")
    return int(bool(failed))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ids", nargs="*")
    ids = set(parser.parse_args().ids)
    cases = [case for case in scenarios() if not ids or case["id"] in ids]
    if ids and len(cases) != len(ids):
        parser.error("unknown scenario")
    sys.exit(asyncio.run(run(cases)))
