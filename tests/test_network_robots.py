"""What an actual robots.txt redirect chain establishes about each origin."""

import asyncio
from types import SimpleNamespace

import httpx
import pytest

from local_crawler import network
from local_crawler.network import CrawlerNetworkError, HTTPBudget, RequestPolicy
from test_network import PUBLIC_IP, make_fetcher

HTTP = "http://www.library.example"
HTTPS = "https://www.library.example"
SITE = "https://library.example"
ROBOTS = "/robots.txt"
RULES = "User-agent: *\nDisallow: /\n\nUser-agent: LocalResearchCrawler\nDisallow: /private\n"


def address(request):
    return f"{request.url.scheme}://{request.headers['host']}{request.url.raw_path.decode('ascii')}"


def redirect(url):
    return httpx.Response(301, headers={"location": url})


@pytest.mark.parametrize("closed", [False, True])
async def test_policy_redirects_cover_the_page_redirects_and_https_upgrade(closed):
    sent, checked = [], []

    def reply(request):
        url = address(request)
        sent.append(url)
        if url.startswith(HTTP + "/"):
            if closed:
                raise httpx.ConnectError("refused")
            return redirect(HTTPS + request.url.path)
        if url.startswith(HTTPS + "/"):
            return redirect(SITE + request.url.path)
        if url == SITE + ROBOTS:
            return httpx.Response(200, text=RULES)
        return httpx.Response(200, text="도서 목록")

    budget = HTTPBudget(12, 1024)
    policy = RequestPolicy(budget=budget, check_page=checked.append)
    async with make_fetcher(reply) as fetcher:
        page = await fetcher.fetch(HTTP + "/", policy=policy)
        assert page.url == SITE + "/"
        assert checked == [HTTP + "/", HTTPS + "/", SITE + "/"]
        assert await fetcher.robots_rules(SITE + "/private", policy=policy) == (None, [])
        assert len(checked) == 3  # Looking up the rules does not ask to read that page.
        with pytest.raises(CrawlerNetworkError) as denied:
            await fetcher.check_robots(SITE + "/private", policy=policy)
        assert denied.value.code == "robots_disallowed" and checked[-1] == SITE + "/private"
    pages = [HTTPS + "/", SITE + "/"] if closed else checked[:3]
    assert sent == [HTTP + ROBOTS, HTTPS + ROBOTS, SITE + ROBOTS, *pages]
    assert budget.requests == len(sent)


@pytest.mark.parametrize("path", ["/error.html", "/static/robots.txt", "/robots.txt?v=2", "/%72obots.txt"])
async def test_a_different_resource_does_not_supply_its_hosts_policy(path):
    sent = []

    def reply(request):
        url = address(request)
        sent.append(url)
        if url == HTTPS + ROBOTS:
            return redirect(SITE + path)
        if url == SITE + ROBOTS:
            return httpx.Response(200, text=RULES)
        return httpx.Response(200)

    async with make_fetcher(reply) as fetcher:
        await fetcher.check_robots(HTTPS + "/private")
        with pytest.raises(CrawlerNetworkError, match="disallows"):
            await fetcher.fetch(SITE + "/private")
    assert sent == [HTTPS + ROBOTS, SITE + path, SITE + ROBOTS]


@pytest.mark.parametrize("status", [404, 410])
async def test_missing_file_policy_expires_together_for_all_visited_origins(monkeypatch, status):
    now, sent = [1.0], []
    monkeypatch.setattr(network, "time", SimpleNamespace(monotonic=lambda: now[0]))

    def reply(request):
        url = address(request)
        sent.append(url)
        if url == HTTPS + ROBOTS:
            return redirect(SITE + ROBOTS)
        return httpx.Response(status) if now[0] < 11 else httpx.Response(200, text=RULES)

    async with make_fetcher(reply, robots_ttl=10) as fetcher:
        await fetcher.check_robots(HTTPS + "/private")
        now[0] = 10.9
        await fetcher.check_robots(SITE + "/private")
        assert sent == [HTTPS + ROBOTS, SITE + ROBOTS]
        now[0] = 11
        for origin in (HTTPS, SITE):
            with pytest.raises(CrawlerNetworkError, match="disallows"):
                await fetcher.check_robots(origin + "/private")
    assert sent == [HTTPS + ROBOTS, SITE + ROBOTS] * 2


@pytest.mark.parametrize("cause", ["unavailable", "oversized", "disconnected"])
async def test_failed_policy_is_not_published_on_any_hop(cause):
    sent = []

    def reply(request):
        url = address(request)
        sent.append(url)
        if url == HTTP + ROBOTS:
            return redirect(HTTPS + ROBOTS)
        if url == HTTPS + ROBOTS:
            return redirect(SITE + ROBOTS)
        if cause == "disconnected":
            raise httpx.ReadError("reset")
        if cause == "oversized":
            return httpx.Response(200, headers={"Content-Length": str(512 * 1024 + 1)})
        return httpx.Response(503)

    async with make_fetcher(reply) as fetcher:
        for origin in (HTTP, HTTPS, SITE):
            with pytest.raises(CrawlerNetworkError) as error:
                await fetcher.fetch(origin + "/")
            assert error.value.code == ("network_error" if cause == "disconnected" else "robots_unavailable")
    assert sent == [HTTP + ROBOTS, HTTPS + ROBOTS, SITE + ROBOTS, HTTPS + ROBOTS, SITE + ROBOTS, SITE + ROBOTS]


async def test_first_page_on_the_second_host_keeps_the_new_crawl_delay():
    sent = []

    def reply(request):
        url = address(request)
        sent.append(url)
        if url == HTTPS + ROBOTS:
            return redirect(SITE + ROBOTS)
        return httpx.Response(200, text=f"User-agent: *\nCrawl-delay: 10\nSitemap: {SITE}/map.xml")

    async with make_fetcher(reply, max_pacing_wait=0) as fetcher:
        assert await fetcher.robots_rules(HTTPS) == (10, [SITE + "/map.xml"])
        assert fetcher.cached_sitemaps(SITE) == [SITE + "/map.xml"]
        assert await fetcher.robots_rules(SITE) == (10, [SITE + "/map.xml"])
        with pytest.raises(CrawlerNetworkError) as delayed:
            await fetcher.fetch(SITE + "/book")
        assert delayed.value.code == "robots_pacing_limit" and delayed.value.retry_after > 0
    assert sent == [HTTPS + ROBOTS, SITE + ROBOTS]


async def test_a_fresh_policy_at_the_destination_is_not_replaced():
    sent = []

    def reply(request):
        url = address(request)
        sent.append(url)
        if url == HTTPS + ROBOTS:
            return redirect(SITE + ROBOTS)
        if url == SITE + ROBOTS:
            return httpx.Response(200, text=RULES if len(sent) == 1 else "User-agent: *\nCrawl-delay: 10")
        return httpx.Response(200)

    async with make_fetcher(reply, max_pacing_wait=0) as fetcher:
        await fetcher.robots_rules(SITE)
        assert await fetcher.robots_rules(HTTPS) == (10, [])
        assert await fetcher.robots_rules(SITE) == (None, [])
        with pytest.raises(CrawlerNetworkError, match="disallows"):
            await fetcher.check_robots(SITE + "/private")
        await fetcher.fetch(SITE + "/book")
    assert sent == [SITE + ROBOTS, HTTPS + ROBOTS, SITE + ROBOTS, SITE + "/book"]


async def test_entering_from_both_ends_does_not_require_the_other_hosts_lock():
    meeting = asyncio.Barrier(2)
    sent = []

    async def reply(request):
        url = address(request)
        sent.append(url)
        if sent.count(url) == 1:
            await meeting.wait()
            return redirect((SITE if url == HTTPS + ROBOTS else HTTPS) + ROBOTS)
        return httpx.Response(200, text=RULES)

    async with make_fetcher(reply) as fetcher, asyncio.timeout(3):
        await asyncio.gather(fetcher.robots_rules(HTTPS), fetcher.robots_rules(SITE))
        for origin in (HTTPS, SITE):
            with pytest.raises(CrawlerNetworkError, match="disallows"):
                await fetcher.check_robots(origin + "/private")
            assert sent.count(origin + ROBOTS) == 2
    assert len(sent) == 4


async def test_skipped_http_origin_gets_no_policy_even_if_its_https_file_is_read():
    sent = []

    def reply(request):
        url = address(request)
        sent.append(url)
        if url == HTTP + "/first":
            raise httpx.ConnectError("closed")
        if url == SITE + ROBOTS:
            return redirect(HTTP + ROBOTS)
        return httpx.Response(200, text=f"Sitemap: {HTTP}/a.xml\nSitemap: {HTTPS}/b.xml")

    async with make_fetcher(reply) as fetcher:
        await fetcher.fetch(HTTP + "/first", respect_robots=False)
        await fetcher.robots_rules(SITE)
        assert fetcher.cached_sitemaps(HTTP) == []
        assert fetcher.cached_sitemaps(HTTPS) == [HTTPS + "/b.xml"]
    assert sent == [HTTP + "/first", HTTPS + "/first", SITE + ROBOTS, HTTPS + ROBOTS]


async def test_private_target_is_blocked_both_before_and_after_policy_is_cached():
    sent, public = [], False

    async def resolve(host, port):
        return [PUBLIC_IP if public or host == "www.library.example" else "127.0.0.1"]

    def reply(request):
        url = address(request)
        sent.append(url)
        return redirect(SITE + ROBOTS) if url == HTTPS + ROBOTS else httpx.Response(200, text=RULES)

    async with make_fetcher(reply, resolver=resolve) as fetcher:
        with pytest.raises(CrawlerNetworkError, match="non-public"):
            await fetcher.robots_rules(HTTPS)
        public = True
        await fetcher.robots_rules(HTTPS)
        public = False
        with pytest.raises(CrawlerNetworkError, match="non-public"):
            await fetcher.check_robots(SITE + "/private")
    assert sent == [HTTPS + ROBOTS, HTTPS + ROBOTS, SITE + ROBOTS]


async def test_cancelled_redirect_chain_leaves_no_rules_or_locks():
    entered = asyncio.Event()
    sent = []

    async def reply(request):
        url = address(request)
        sent.append(url)
        if url == HTTPS + ROBOTS:
            return redirect(SITE + ROBOTS)
        if not entered.is_set():
            entered.set()
            await asyncio.Event().wait()
        return httpx.Response(200, text=RULES)

    async with make_fetcher(reply) as fetcher, asyncio.timeout(3):
        task = asyncio.create_task(fetcher.robots_rules(HTTPS))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        for origin in (HTTPS, SITE):
            with pytest.raises(CrawlerNetworkError, match="disallows"):
                await fetcher.check_robots(origin + "/private")
    assert sent == [HTTPS + ROBOTS, SITE + ROBOTS] * 2


async def test_aliases_share_the_256_origin_limit():
    sent = []

    def reply(request):
        sent.append(address(request))
        if request.url.scheme == "http":
            return redirect("https://" + request.headers["host"] + ROBOTS)
        return httpx.Response(404)

    async with make_fetcher(reply) as fetcher:
        for number in range(129):
            await fetcher.robots_rules(f"http://s{number}.example")
        assert len(fetcher._robots) == 256
        await fetcher.robots_rules("https://s128.example")
        assert len(sent) == 258
        await fetcher.robots_rules("https://s0.example")
        assert len(sent) == 259
