"""Pacing, request policies and kept connections of the shared fetcher, offline."""

from __future__ import annotations

import ast
import asyncio
import contextvars
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
from httpcore._backends.base import AsyncNetworkBackend, AsyncNetworkStream

from local_crawler import network
from local_crawler.browser import BrowserRenderer, BrowserRenderError, RawRender
from local_crawler.config import Settings
from local_crawler.crawl_manager import SiteMaps
from local_crawler.errors import ERROR_CODES, error_code
from local_crawler.network import CrawlerNetworkError, HTTPBudget, SafeFetcher, guard_redirects
from local_crawler.request_policy import RequestPolicy
from local_crawler.site_map_reader import read_sitemaps

FIRST_IP, OTHER_IP = "93.184.216.34", "93.184.216.35"
SLACK = 0.02          # time.monotonic() is quantized (~15.6 ms) on Windows


async def public(host, port):
    return [FIRST_IP]


class Site:
    """A fake transport that notes when each request starts and how many are in flight."""

    def __init__(self, seconds=0.0, robots="", answer=None):
        self.seconds, self.robots, self.answer = seconds, robots, answer
        self.starts: list[tuple[str, str, float]] = []
        self.running = self.peak = 0

    async def __call__(self, request):
        host, path = request.headers["host"], request.url.path
        if path == "/robots.txt":
            return httpx.Response(200, text=self.robots)
        self.starts.append((host, path, time.monotonic()))
        self.running += 1
        self.peak = max(self.peak, self.running)
        try:
            await asyncio.sleep(self.seconds)
        finally:
            self.running -= 1
        return self.answer(request) if self.answer else httpx.Response(200, text="ok")

    def gaps(self):
        times = [at for _, _, at in self.starts]
        return [later - earlier for earlier, later in zip(times, times[1:])]

    def fetcher(self, **values):
        values.setdefault("interval", 0)
        return SafeFetcher(transport=httpx.MockTransport(self), resolver=public, **values)


def urls(count, host="a.example"):
    return [f"https://{host}/{index}" for index in range(count)]


async def all_of(fetcher, addresses, **values):
    return await asyncio.gather(*(fetcher.fetch(url, **values) for url in addresses))


@asynccontextmanager
async def longest_stall():
    """How long the event loop stood still at worst. That delays a request that has already been given its start."""
    worst = [0.0]

    async def watch():
        while True:
            before = time.monotonic()
            await asyncio.sleep(0.001)
            worst[0] = max(worst[0], time.monotonic() - before)

    task = asyncio.create_task(watch())
    try:
        yield worst
    finally:
        task.cancel()


async def test_starts_keep_their_interval_under_load_and_two_are_in_flight_in_order():
    for _ in range(6):
        site = Site(seconds=0.2)
        async with site.fetcher(interval=0.05, concurrency=6) as fetcher, longest_stall() as stall:
            await all_of(fetcher, urls(8))
        if min(site.gaps()) >= 0.05 - SLACK or stall[0] < SLACK:
            break       # otherwise the computer stood still: measure again
    assert min(site.gaps()) >= 0.05 - SLACK
    assert site.peak == 2
    assert [path for _, path, _ in site.starts] == [f"/{index}" for index in range(8)]   # first come, first served


async def test_a_slow_response_does_not_hold_the_host():
    gate = asyncio.Event()

    async def handler(request):
        if request.url.path == "/slow":
            await gate.wait()
        return httpx.Response(200, text="ok")

    async with SafeFetcher(interval=0, resolver=public, transport=httpx.MockTransport(handler)) as fetcher:
        slow = asyncio.create_task(fetcher.fetch("https://a.example/slow", respect_robots=False))
        await asyncio.sleep(0)
        async with asyncio.timeout(5):
            await fetcher.fetch("https://a.example/quick", respect_robots=False)
        assert not slow.done()
        gate.set()
        await slow


@pytest.mark.parametrize("parallel", [1, 4])
async def test_a_policy_sets_the_requests_in_flight(parallel):
    site = Site(seconds=0.05)
    async with site.fetcher() as fetcher:
        await all_of(fetcher, urls(8), policy=RequestPolicy(interval=0, parallel=parallel))
    assert site.peak == parallel


async def test_crawl_delay_keeps_one_request_in_flight_whatever_the_policy_asks():
    site = Site(seconds=0.15, robots="User-agent: *\nCrawl-delay: 0.1\n")
    async with site.fetcher(interval=1.0) as fetcher:
        await all_of(fetcher, urls(3), policy=RequestPolicy(interval=0, parallel=8))
    assert site.peak == 1
    assert min(site.gaps()) >= 0.1 - SLACK


async def test_cancelled_waiters_give_their_slot_back():
    site = Site()
    async with site.fetcher(interval=0.3) as fetcher:
        await fetcher.fetch("https://a.example/first")
        started = time.monotonic()
        waiting = [asyncio.create_task(fetcher.fetch(url)) for url in urls(3)]
        await asyncio.sleep(0.05)
        waiting[0].cancel()      # it holds the turn and sleeps
        waiting[1].cancel()      # it waits for the turn
        await waiting[2]
        results = await asyncio.gather(*waiting[:2], return_exceptions=True)
    assert all(isinstance(each, asyncio.CancelledError) for each in results)
    assert [path for _, path, _ in site.starts] == ["/first", "/2"]
    assert time.monotonic() - started < 0.55      # one interval, not three


async def test_a_cancelled_request_in_flight_frees_its_place():
    site = Site(seconds=30)
    async with site.fetcher(concurrency=1) as fetcher:
        running = asyncio.create_task(fetcher.fetch("https://a.example/1"))
        while not site.starts:
            await asyncio.sleep(0.01)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        site.seconds = 0
        async with asyncio.timeout(5):
            await fetcher.fetch("https://a.example/2")


async def test_budget_counts_parallel_requests_robots_and_redirects():
    def answer(request):
        if request.url.path == "/moved":
            return httpx.Response(302, headers={"location": "/there"}, content=b"12")
        return httpx.Response(200, content=b"12345")

    budget = HTTPBudget(max_requests=50, max_body_bytes=1000)
    site = Site(seconds=0.05, robots="Allow: /\n", answer=answer)
    policy = RequestPolicy(budget=budget, interval=0, parallel=4)
    async with site.fetcher() as fetcher:
        await all_of(fetcher, urls(5) + ["https://a.example/moved"], policy=policy)
        assert (budget.requests, budget.received) == (8, len("Allow: /\n") + 6 * 5 + 2)
        budget.max_requests = 8
        with pytest.raises(CrawlerNetworkError, match="http_request_limit") as error:
            await fetcher.fetch("https://a.example/more", policy=policy)
    assert error.value.code == error_code(error.value) == "budget_exhausted"


async def test_policy_checks_run_on_every_hop_and_combine_with_the_adapters():
    def answer(request):
        if request.url.path in {"/a", "/b"}:
            return httpx.Response(302, headers={"location": {"/a": "/b", "/b": "/c"}[request.url.path]})
        return httpx.Response(200, text="ok")

    seen: dict[str, list[str]] = {"page": [], "redirect": [], "outer": []}

    def note(name):
        return lambda url: seen[name].append(url.split(".example")[1])

    site = Site(answer=answer)

    async def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(302, headers={"location": "/rules"})
        if request.url.path == "/rules":
            return httpx.Response(404)
        return await site(request)

    async with SafeFetcher(interval=0, resolver=public, transport=httpx.MockTransport(handler)) as fetcher:
        with guard_redirects(note("outer")):
            await fetcher.fetch("https://a.example/a",
                                policy=RequestPolicy(check_page=note("page"), check_redirect=note("redirect")))
    assert seen["page"] == ["/a", "/b", "/c"]                                      # never robots.txt
    assert seen["redirect"] == seen["outer"] == ["/rules", "/b", "/c"]             # robots.txt redirects too


async def test_one_chain_cannot_be_counted_against_two_budgets():
    first, second = HTTPBudget(1, 1), HTTPBudget(1, 1)
    assert RequestPolicy(budget=first).combine(RequestPolicy(budget=first)).budget is first
    with pytest.raises(ValueError):
        RequestPolicy(budget=first).combine(RequestPolicy(budget=second))
    tight = RequestPolicy(interval=0.5, parallel=2).combine(RequestPolicy(interval=0.1, parallel=9))
    assert (tight.interval, tight.parallel) == (0.5, 2)


# --- kept connections: the real httpx transport and pool on a fake network ---

class Wire(AsyncNetworkStream):
    """One connection. Each request written is answered by the next entry of `answers`."""

    def __init__(self, address, answers):
        self.address, self.answers = address, answers
        self.buffer, self.sent, self.closed, self.sni = b"", b"", False, None

    async def write(self, data, timeout=None):
        if not data:
            return
        self.sent += data
        answer = self.answers.pop(0) if self.answers else "ok"
        if answer == "ok":
            self.buffer += b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\nContent-Type: text/plain\r\n\r\nbody"

    async def read(self, size, timeout=None):
        data, self.buffer = self.buffer[:size], self.buffer[size:]
        return data           # b"" for any other answer: the server has closed

    async def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        self.sni = server_hostname
        return self

    async def aclose(self):
        self.closed = True

    def get_extra_info(self, info):
        return None


class Net(AsyncNetworkBackend):
    def __init__(self, *plans):
        self.plans, self.wires = list(plans), []

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        self.wires.append(Wire(host, self.plans.pop(0) if self.plans else []))
        return self.wires[-1]


def wired(monkeypatch, net, addresses=None, **values):
    async def resolver(host, port):
        return [(addresses or {}).get(host, FIRST_IP)]

    fetcher = SafeFetcher(interval=0, resolver=resolver, **values)
    make = fetcher._new_transport

    def new_transport(context=None):
        transport = make(context)
        transport._pool._network_backend = net
        return transport

    monkeypatch.setattr(fetcher, "_new_transport", new_transport)
    return fetcher


async def get(fetcher, url="https://a.example/", **values):
    return await fetcher.fetch(url, respect_robots=False, **values)


async def test_one_connection_serves_the_next_requests_and_aclose_closes_it(monkeypatch):
    net = Net()
    fetcher = wired(monkeypatch, net)
    for _ in range(3):
        assert (await get(fetcher)).content == b"body"
    assert len(net.wires) == 1 and not net.wires[0].closed
    assert net.wires[0].sent.count(b"GET / HTTP/1.1") == 3
    await fetcher.aclose()
    assert net.wires[0].closed
    assert [task for task in asyncio.all_tasks() if task is not asyncio.current_task()] == []


async def test_no_reuse_after_the_name_points_elsewhere_or_to_a_private_address(monkeypatch):
    net, addresses = Net(), {}
    async with wired(monkeypatch, net, addresses) as fetcher:
        await get(fetcher)
        addresses["a.example"] = OTHER_IP
        await get(fetcher)
        assert [wire.address for wire in net.wires] == [FIRST_IP, OTHER_IP]
        addresses["a.example"] = "10.0.0.1"
        with pytest.raises(CrawlerNetworkError, match="non-public"):
            await get(fetcher)
    assert [wire.sent.count(b"GET ") for wire in net.wires] == [1, 1]


async def test_hosts_on_one_address_never_share_a_connection(monkeypatch):
    net = Net()
    async with wired(monkeypatch, net) as fetcher:
        for host in ("a.example", "b.example", "a.example", "b.example"):
            await get(fetcher, f"https://{host}/")
    assert [(wire.sni, wire.sent.count(b"GET ")) for wire in net.wires] == [("a.example", 2), ("b.example", 2)]


async def test_a_kept_connection_the_server_closed_is_retried_once_on_a_new_one(monkeypatch):
    net, budget = Net(["ok", "gone"]), HTTPBudget(10, 1000)
    async with wired(monkeypatch, net) as fetcher:
        await get(fetcher)
        assert (await get(fetcher, policy=RequestPolicy(budget=budget))).content == b"body"
    assert len(net.wires) == 2 and net.wires[0].closed
    assert budget.requests == 2          # both sends


async def test_a_new_connection_that_fails_is_not_retried(monkeypatch):
    net = Net(["gone"], [])
    async with wired(monkeypatch, net) as fetcher:
        with pytest.raises(CrawlerNetworkError, match="RemoteProtocolError"):
            await get(fetcher)
    assert len(net.wires) == 1


async def test_two_stale_connections_in_a_row_are_an_error_not_a_loop(monkeypatch):
    net = Net(["ok", "gone"], ["gone"])
    async with wired(monkeypatch, net) as fetcher:
        await get(fetcher)
        with pytest.raises(CrawlerNetworkError, match="RemoteProtocolError"):
            await get(fetcher)
    assert len(net.wires) == 2 and all(wire.closed for wire in net.wires)


async def test_a_failed_attempt_retires_its_connection(monkeypatch):
    net = Net()
    async with wired(monkeypatch, net, max_bytes=3) as fetcher:
        for _ in range(2):
            with pytest.raises(CrawlerNetworkError, match="size limit"):
                await get(fetcher)
        assert len(net.wires) == 2 and all(wire.closed for wire in net.wires)


async def test_an_old_connection_is_not_offered_again(monkeypatch):
    from local_crawler import host_traffic

    monkeypatch.setattr(host_traffic, "KEEP_SECONDS", -1.0)
    net = Net()
    async with wired(monkeypatch, net) as fetcher:
        await get(fetcher)
        await get(fetcher)
    assert len(net.wires) == 2 and all(wire.closed for wire in net.wires)


async def test_kept_connections_are_bounded(monkeypatch):
    from local_crawler import host_traffic

    monkeypatch.setattr(host_traffic, "_MAX_IDLE", 3)
    net = Net()
    async with wired(monkeypatch, net) as fetcher:
        for index in range(8):
            await get(fetcher, f"https://h{index}.example/")
        assert sum(not wire.closed for wire in net.wires) == 3
    assert all(wire.closed for wire in net.wires)


# --- error codes ---

def test_every_network_error_names_its_code():
    source = Path(network.__file__).parent
    for name in ("network", "urls", "tls_chain", "host_traffic"):
        for node in ast.walk(ast.parse((source / f"{name}.py").read_text("utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "").endswith(("NetworkError", "ResponseError")):
                given = {keyword.arg: keyword.value for keyword in node.keywords}
                assert "code" in given, f"{name}.py:{node.lineno}"
                if isinstance(given["code"], ast.Constant):
                    assert given["code"].value in ERROR_CODES


@pytest.mark.parametrize("call, code", [
    (lambda fetcher: fetcher.fetch("ftp://a.example/"), "invalid_public_url"),
    (lambda fetcher: fetcher.fetch("https://user:pass@a.example/"), "invalid_public_url"),
    (lambda fetcher: fetcher.fetch("https://a.example/", max_bytes=0), "too_large"),
    (lambda fetcher: fetcher.fetch_api("https://a.example/works"), "network_error"),
    (lambda fetcher: fetcher.fetch_api("https://api.openalex.org/works/%5c"), "network_error"),
    (lambda fetcher: fetcher.fetch_api_keyed("https://a.example/", header_name="x-api-key", header_value="k",
                                             scope_prefix="https://a.example/"), "redirect_out_of_scope"),
    (lambda fetcher: fetcher.fetch_sec_api("https://a.example/", contact_email="a@b.example"), "network_error"),
    (lambda fetcher: fetcher.fetch("https://www.sec.gov/x", respect_robots=False), "network_error"),
])
async def test_a_refused_request_names_its_reason(call, code):
    async with Site().fetcher() as fetcher:
        with pytest.raises(CrawlerNetworkError) as error:
            await call(fetcher)
    assert error_code(error.value) == error.value.code == code


# --- sitemaps ---

NAMESPACE = 'xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"'


def sitemap_index(count):
    files = "".join(f"<sitemap><loc>https://a.example/s{i}.xml</loc></sitemap>" for i in range(count))
    return f"<sitemapindex {NAMESPACE}>{files}</sitemapindex>"


def urlset(number, count=10):
    pages = "".join(f"<url><loc>https://a.example/{number}-{i}</loc></url>" for i in range(count))
    return f"<urlset {NAMESPACE}>{pages}</urlset>"


def sitemap_answer(files, statuses=None):
    def answer(request):
        path = request.url.path
        if status := (statuses or {}).get(path):
            return httpx.Response(status)
        if path == "/sitemap.xml":
            return httpx.Response(200, text=sitemap_index(files))
        return httpx.Response(200, text=urlset(path.strip("/s.xml")))
    return answer


async def test_sitemap_files_are_read_several_at_a_time_in_listed_order():
    site = Site(seconds=0.6, robots="Sitemap: https://a.example/sitemap.xml\n", answer=sitemap_answer(8))
    async with site.fetcher(interval=1.0) as fetcher:
        entries, warnings = await SiteMaps(fetcher)("https://a.example/", timeout_seconds=20)
    assert site.peak == 4 and warnings == []
    assert [entry["url"] for entry in entries][::10] == [f"https://a.example/{i}-0" for i in range(8)]


async def test_a_busy_sitemap_host_is_read_one_file_at_a_time():
    site = Site(robots="Sitemap: https://a.example/sitemap.xml\n", answer=sitemap_answer(7, {"/s0.xml": 429}))
    async with site.fetcher(interval=1.0) as fetcher:
        entries, warnings = await SiteMaps(fetcher)("https://a.example/", timeout_seconds=20)
    assert len(entries) == 60 and any("429" in warning for warning in warnings)
    assert max(site.gaps()[-2:]) >= 1.0 - SLACK      # the files asked after the 429 keep the ordinary interval


async def test_a_crawl_delay_is_kept_between_sitemap_files():
    site = Site(robots="User-agent: *\nCrawl-delay: 0.2\nSitemap: https://a.example/sitemap.xml\n", answer=sitemap_answer(3))
    async with site.fetcher(interval=1.0) as fetcher:
        entries, _ = await SiteMaps(fetcher)("https://a.example/", timeout_seconds=20)
    assert len(entries) == 30 and site.peak == 1 and min(site.gaps()) >= 0.2 - SLACK


async def test_a_slow_site_without_a_named_sitemap_is_not_searched():
    site = Site(robots="User-agent: *\nCrawl-delay: 15\n", answer=sitemap_answer(3))
    async with site.fetcher(interval=1.0) as fetcher:
        started = time.monotonic()
        entries, warnings = await SiteMaps(fetcher)("https://a.example/", timeout_seconds=51)
    assert entries == [] and time.monotonic() - started < 5 and any("/sitemap.xml" in warning for warning in warnings)


async def test_titles_of_llms_txt_reach_the_crawl_engine():
    def answer(request):
        found = request.url.path == "/llms.txt"
        return httpx.Response(200, text="- [시작](/a.md): 설명") if found else httpx.Response(404)

    async with Site(answer=answer).fetcher(interval=1.0) as fetcher:
        entries, _ = await SiteMaps(fetcher)("https://a.example/", timeout_seconds=20)
    assert entries == [{"url": "https://a.example/a.md", "title": "시작", "description": "설명"}]


async def test_no_more_files_are_awaited_than_the_wanted_pages_need():
    asked, seen = [], []

    async def fetch(url):
        asked.append(url)
        if url.endswith(("s1.xml", "s2.xml", "s3.xml")):
            await asyncio.sleep(30)             # never needed
        number = url.rsplit("/", 1)[1].strip("s.xml")
        text = sitemap_index(9) if url.endswith("sitemap.xml") else urlset(number)
        return httpx.Response(200, text=text, request=httpx.Request("GET", url))

    class Result:
        def __init__(self, response, url):
            self.url, self.content, self.content_type = url, response.content, ""

    async def wrapped(url):
        return Result(await fetch(url), url)

    def enough(url):
        seen.append(url)
        return len(seen) >= 5

    started = time.monotonic()
    listing = await read_sitemaps(wrapped, "https://a.example/", enough=enough)
    assert len(listing.entries) == 5 and listing.truncated and time.monotonic() - started < 10
    assert len(asked) <= 5                      # the index and at most one window of files
    assert [task for task in asyncio.all_tasks() if task is not asyncio.current_task()] == []


async def test_what_has_arrived_is_returned_when_the_time_is_up():
    async def fetch(url):
        if url.endswith("s0.xml"):
            await asyncio.sleep(30)
        number = url.rsplit("/", 1)[1].strip("s.xml")
        text = sitemap_index(6) if url.endswith("sitemap.xml") else urlset(number)

        class Result:
            content, content_type = text.encode(), ""
        Result.url = url
        return Result

    listing = await read_sitemaps(fetch, "https://a.example/", timeout_seconds=1.0)
    assert len(listing.entries) >= 30 and listing.truncated
    assert any("시간 초과" in warning for warning in listing.warnings)


async def test_the_page_check_of_a_render_holds_in_the_browsers_own_tasks():
    """The policy travels with `render`, not with the context: the browser calls the gate from tasks of its own."""
    def inside(url):
        if "/outside" in url:
            raise CrawlerNetworkError("outside the crawl", url=url, code="redirect_out_of_scope")

    class Driver:
        async def render(self, url, gate, limits):
            async def navigate(target):
                return await asyncio.create_task(gate.check_navigation_target(target, is_main=True),
                                                 context=contextvars.Context())
            self.reasons = [await navigate(url), await navigate(url + "outside")]
            if gate.main_block:
                raise ValueError("stopped")
            return RawRender(html="<p>x</p>", final_url=url, status=200, headers={})

        async def close(self):
            pass

    driver = Driver()
    async with Site().fetcher() as fetcher:
        browser = BrowserRenderer(Settings(browser_mode="on"), fetcher, driver_factory=lambda: driver)
        with pytest.raises(BrowserRenderError):
            await browser.render("https://a.example/", policy=RequestPolicy(check_page=inside))
        assert driver.reasons == [None, "navigation_refused"]
        await browser.render("https://a.example/")          # and it ends with that render
        assert driver.reasons == [None, None]
        await browser.aclose()
