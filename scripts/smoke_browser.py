#!/usr/bin/env python3
"""Score the page reader against the local difficult-page site (tests/render_site).

Runs every case through CrawlerService.scrape_url with a temporary database and prints a JSON
summary by category. No internet is used: *.test names resolve to a placeholder public address
and are connected to 127.0.0.1. Those test doubles are injected here only; product code keeps
refusing loopback addresses.

    python scripts/smoke_browser.py --mode all --output result.json
    python scripts/smoke_browser.py --mode dynamic --case shadow_open --case timer-03

The exit status is 0 when the run completed, whatever the score.
"""

from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import sys
import tempfile
import time
import unicodedata
from dataclasses import fields
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]

import httpx  # noqa: E402
from render_site.cases import CASES, ROUTES, Case  # noqa: E402
from render_site.server import Site  # noqa: E402

from local_crawler.config import Settings  # noqa: E402
from local_crawler.network import SafeFetcher, normalize_url  # noqa: E402
from local_crawler.render_contract import RenderOptions  # noqa: E402
from local_crawler.service import CrawlerService  # noqa: E402

MODES = ("static", "auto", "dynamic")
OUTCOMES = ("pass", "wrong", "missing", "leaked", "error")
PLACEHOLDER_IP = "93.184.216.34"  # public by the product's rule; never actually contacted
CASE_TIMEOUT = 300.0  # includes waiting for the one-at-a-time renderer


# ---- test doubles -------------------------------------------------------------------------

async def resolve_fixture(host: str, port: int):
    if not host.endswith(".test"):
        raise OSError("Only fixture hosts resolve in this run.")
    return [PLACEHOLDER_IP]


class LocalTransport(httpx.AsyncBaseTransport):
    """Send a request pinned to the placeholder address to the fixture server instead."""

    def __init__(self, ports):
        self.ports = frozenset(ports)
        self.inner = httpx.AsyncHTTPTransport(trust_env=False, limits=httpx.Limits(max_keepalive_connections=0))

    async def handle_async_request(self, request):
        name, _, port = request.headers.get("host", "").rpartition(":")
        if not name.endswith(".test") or not port.isdecimal() or int(port) not in self.ports:
            raise httpx.ConnectError("Not a fixture origin.", request=request)
        local = httpx.Request(request.method, request.url.copy_with(host="127.0.0.1", port=int(port)),
                              headers=request.headers, stream=request.stream, extensions=request.extensions)
        return await self.inner.handle_async_request(local)

    async def aclose(self):
        await self.inner.aclose()


def _accepted(callable_, **candidates):
    parameters = inspect.signature(callable_).parameters
    return {name: value for name, value in candidates.items() if name in parameters}


def build_service(directory: Path, site: Site, mode: str, *, channel: str = "chrome"):
    """All renderer glue lives here. Returns (service, async cleanup).

    The current driver lets Chromium resolve names, so a host rule maps the fixtures. A renderer
    that routes through render_egress.EgressProxy gets the resolver and a local connector, if its
    constructors accept them under those names.
    """
    from local_crawler.browser import PlaywrightDriver

    transport = LocalTransport(site.ports.values())
    fetcher = SafeFetcher(interval=0.0, resolver=resolve_fixture, transport=transport)
    ports = set(site.ports.values())
    owned = []

    async def connect(address, port, *args, **kwargs):
        if port not in ports:
            raise OSError("Not a fixture port.")
        return await asyncio.open_connection("127.0.0.1", port)

    def driver_factory():
        options = {"channel": channel, "args": [
            *getattr(PlaywrightDriver, "_ARGS", ()), "--no-proxy-server",
            "--host-resolver-rules=MAP *.test 127.0.0.1, MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"]}
        extra = {}
        try:
            from local_crawler.render_egress import EgressProxy
        except ImportError:
            pass
        else:
            if "egress" in inspect.signature(PlaywrightDriver).parameters:
                proxy = EgressProxy(**_accepted(EgressProxy, resolver=resolve_fixture, connector=connect))
                owned.append(proxy)
                extra["egress"] = proxy
        return PlaywrightDriver(launch_options=options, **extra)

    settings = Settings(db_path=directory / "archive.db", document_root=directory / "inbox",
                        browser=mode != "static", decisions_api="off", ddgs_search="off")
    service = CrawlerService(settings, fetcher=fetcher, browser_driver_factory=driver_factory)

    async def cleanup():
        try:
            await service.aclose()
        finally:
            for proxy in owned:
                await proxy.aclose()
            await transport.aclose()

    return service, cleanup


def render_arguments(service, options: dict) -> dict:
    """Keyword arguments for scrape_url; empty while the product does not take RenderOptions."""
    if not options:
        return {}
    wanted = RenderOptions(**options)
    accepted = inspect.signature(service.scrape_url).parameters
    for name in ("render_options", "options"):
        if name in accepted:
            return {name: wanted}
    return {field.name: options[field.name] for field in fields(RenderOptions)
            if field.name in options and field.name in accepted}


# ---- scoring ------------------------------------------------------------------------------

def normalize(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).replace("\\", "").split())


def score(case: Case, text: str | None, error: BaseException | None) -> dict:
    """One outcome per case, with every observation kept. `text` is None when the read raised."""
    result = {"outcome": "pass", "missing": [], "leaked": [], "either_read": 0, "out_of_reach_read": 0}
    if error is not None:
        message = f"{type(error).__name__}: {error}"
        result["message"] = message[:500]
        # A browser that cannot start says nothing about the page; do not let it pass a refusal case.
        if not isinstance(error, ValueError) or type(error).__name__ == "BrowserUnavailable":
            result["outcome"] = "error"
        elif case.expect != "refusal":
            result["outcome"] = "error"
        elif not any(word.lower() in message.lower() for word in case.refusal_any):
            result["outcome"] = "wrong"
        return result
    body = normalize(text or "")
    result["missing"] = [marker for marker in case.must_contain if normalize(marker) not in body]
    result["leaked"] = [marker for marker in case.must_not_contain if normalize(marker) in body]
    result["either_read"] = sum(normalize(marker) in body for marker in case.either)
    result["out_of_reach_read"] = sum(normalize(marker) in body for marker in case.out_of_reach)
    if case.expect == "refusal":
        result["outcome"] = "wrong"
    elif result["leaked"]:
        result["outcome"] = "leaked"
    elif result["missing"]:
        result["outcome"] = "missing"
    return result


async def read_case(service, site: Site, case: Case, mode: str) -> dict:
    url = site.url(case.path)
    started = time.monotonic()
    text = error = None
    arguments = render_arguments(service, case.options)
    try:
        async with asyncio.timeout(CASE_TIMEOUT):
            page = await service.scrape_url(url, mode=mode, ttl_hours=0, **arguments)
        text = page.get("markdown", "")
        if page.get("truncated") or page.get("next_offset") is not None:
            stored = service.archive.get_stored(normalize_url(url), 10**12)
            text = stored["markdown"] if stored else text
        text = f"{text}\n" if text else ""
    except Exception as exc:  # every failure is a result to report
        error = exc
    row = score(case, text, error)
    row.update(id=case.id, category=case.category, mode=mode, needs_browser=case.needs_browser,
               seconds=round(time.monotonic() - started, 2))
    if case.options:
        row["options_applied"] = bool(arguments)
    return row


def summarize(rows: list[dict]) -> dict:
    def tally(selected):
        return {"total": len(selected)} | {name: sum(row["outcome"] == name for row in selected) for name in OUTCOMES}

    return {"total": tally(rows),
            "categories": {name: tally([row for row in rows if row["category"] == name])
                           for name in sorted({row["category"] for row in rows})}}


def select_cases(patterns: list[str] | None) -> list[Case]:
    if not patterns:
        return list(CASES)
    unknown = [item for item in patterns if not any(item in {case.id, case.category} for case in CASES)]
    if unknown:
        raise SystemExit(f"Unknown case or category: {', '.join(unknown)}")
    return [case for case in CASES if case.id in patterns or case.category in patterns]


async def run(cases: list[Case], modes, *, concurrency: int = 4, channel: str = "chrome") -> dict:
    report = {"modes": {}, "rows": []}
    with Site(ROUTES) as site:
        for mode in modes:
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
                directory = Path(temporary)
                (directory / "inbox").mkdir()
                service, cleanup = build_service(directory, site, mode, channel=channel)
                gate = asyncio.Semaphore(concurrency)

                async def one(case, service=service, gate=gate, mode=mode):
                    async with gate:
                        return await read_case(service, site, case, mode)

                try:
                    rows = await asyncio.gather(*(one(case) for case in cases))
                finally:
                    await cleanup()
            report["modes"][mode] = summarize(rows)
            report["rows"] += rows
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--case", action="append", help="case id or category; repeatable")
    parser.add_argument("--mode", choices=(*MODES, "all"), default="all")
    parser.add_argument("--concurrency", type=int, default=4, help="1..16")
    parser.add_argument("--channel", default="chrome", help="installed browser channel")
    parser.add_argument("--output", type=Path, help="also write every row to this JSON file")
    args = parser.parse_args(argv)
    if not 1 <= args.concurrency <= 16:
        parser.error("--concurrency must be 1..16")
    report = asyncio.run(run(select_cases(args.case), MODES if args.mode == "all" else (args.mode,),
                             concurrency=args.concurrency, channel=args.channel))
    if args.output:
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report["modes"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
