"""HTTP origins which answer only on HTTPS. All connections, including probes, are local doubles."""

import asyncio
import ssl
import time
from types import SimpleNamespace

import httpx
import pytest

from local_crawler import network
from local_crawler.network import CrawlerNetworkError, HTTPBudget, RequestPolicy, normalize_url
from test_network import PUBLIC_IP, S2_URL, keyed, make_fetcher
from test_request_policy import Net, wired

HTTP = "http://library.example"
HTTPS = "https://library.example"


@pytest.mark.parametrize("failure", [httpx.ConnectError, httpx.ReadError, httpx.RemoteProtocolError])
async def test_no_answer_switches_once_for_robots_and_pages_until_expiry(monkeypatch, failure):
    now, seen = [0.0], []
    monkeypatch.setattr(network, "time", SimpleNamespace(monotonic=lambda: now[0]))

    def reply(request):
        assert request.url.host == PUBLIC_IP
        assert request.headers["host"] == request.extensions["sni_hostname"] == "library.example"
        seen.append((request.url.scheme, request.url.path))
        if request.url.scheme == "http":
            raise failure("no answer")
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=f"User-agent: *\nDisallow: /restricted\nSitemap: {HTTPS}/map.xml")
        return httpx.Response(200, text="본문")

    async with make_fetcher(reply, robots_ttl=30) as fetcher:
        path = "/책/目錄?part=1%2B2&part=3"
        result = await fetcher.fetch(HTTP + ":80" + path)
        assert result.url == normalize_url(HTTPS + path)
        assert (await fetcher.fetch(HTTP + "/next")).url == HTTPS + "/next"
        assert await fetcher.robots_rules(HTTP) == (None, [HTTPS + "/map.xml"])
        with pytest.raises(CrawlerNetworkError) as denied:
            await fetcher.fetch(HTTP + "/restricted")
        assert (denied.value.code, denied.value.url) == ("robots_disallowed", HTTPS + "/restricted")
        assert seen == [("http", "/robots.txt"), ("https", "/robots.txt"), ("https", "/책/目錄"),
                        ("https", "/next")]
        now[0] += 31
        await fetcher.fetch(HTTP + "/later")
        assert seen[-3:] == [("http", "/robots.txt"), ("https", "/robots.txt"), ("https", "/later")]


async def test_silent_port_probes_only_pinned_ip_then_rechecks_https(monkeypatch):
    probes, lookups = [], []

    async def probe(address, port):
        probes.append((address, port))

    async def resolve(host, port):
        lookups.append((host, port))
        return [PUBLIC_IP if port == 80 else "1.1.1.1"]

    def reply(request):
        timeout = request.extensions["timeout"]
        if request.url.scheme == "http":
            assert timeout["connect"] == 5 and timeout["read"] == 20
            raise httpx.ConnectTimeout("silent")
        assert timeout["connect"] == 20 and request.url.host == "1.1.1.1"
        return httpx.Response(200)

    monkeypatch.setattr(network, "_tcp_connect", probe)
    async with make_fetcher(reply, resolver=resolve) as fetcher:
        result = await fetcher.fetch(HTTP, respect_robots=False)
    assert result.url == HTTPS + "/"
    assert probes == [(PUBLIC_IP, 443)]
    assert lookups == [("library.example", 80), ("library.example", 443)]


@pytest.mark.parametrize("alive", [True, False])
async def test_closed_443_leaves_the_rest_of_the_same_deadline_to_http(monkeypatch, alive):
    limits = []

    async def refused(address, port):
        assert (address, port) == (PUBLIC_IP, 443)
        raise ConnectionRefusedError

    async def reply(request):
        assert request.url.scheme == "http"
        limits.append(request.extensions["timeout"]["connect"])
        if len(limits) == 1:
            raise httpx.ConnectTimeout("silent")
        if not alive:
            await asyncio.Event().wait()
        return httpx.Response(200)

    monkeypatch.setattr(network, "_tcp_connect", refused)
    budget = HTTPBudget(2, 100)
    async with make_fetcher(reply, timeout=0.12) as fetcher, asyncio.timeout(1):
        started = time.monotonic()
        with budget.active():
            if alive:
                assert (await fetcher.fetch(HTTP, respect_robots=False)).url == HTTP + "/"
            else:
                with pytest.raises(CrawlerNetworkError, match="ConnectTimeout") as error:
                    await fetcher.fetch(HTTP, respect_robots=False)
                assert error.value.code == "timeout" and error.value.url == HTTP + "/"
        assert time.monotonic() - started < 0.5
    assert budget.requests == 2 and 0 < limits[0] < limits[1] == 0.12


@pytest.mark.parametrize("cause", ["connect", "tls", "dns", "timeout", "write_timeout", "deadline"])
async def test_https_also_failed_keeps_first_http_error(cause):
    sent = []

    async def resolve(host, port):
        if cause == "dns" and port == 443:
            raise OSError("second lookup failed")
        return [PUBLIC_IP]

    async def reply(request):
        sent.append(request.url.scheme)
        if request.url.scheme == "http":
            raise httpx.ReadError("reset")
        if cause == "deadline":
            await asyncio.Event().wait()
        if cause == "timeout":
            raise httpx.ConnectTimeout("silent")
        if cause == "write_timeout":
            raise httpx.WriteTimeout("silent")
        if cause == "tls":
            raise httpx.ConnectError("TLS") from ssl.SSLCertVerificationError()
        raise httpx.ConnectError("refused")

    async with make_fetcher(reply, timeout=0.15, contact="ops@example.org", resolver=resolve) as fetcher:
        with pytest.raises(CrawlerNetworkError, match="ReadError") as error:
            await fetcher.fetch(HTTP, respect_robots=False)
        assert (error.value.code, error.value.url) == ("network_error", HTTP + "/")
        assert sent == (["http"] if cause == "dns" else ["http", "https"])


@pytest.mark.parametrize("status", [403, 429, 503, 200])
async def test_any_status_even_with_a_broken_body_prevents_upgrade(status):
    sent = []

    class Broken(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"x"
            raise httpx.ReadError("reset")

    def reply(request):
        sent.append(request.url.scheme)
        return httpx.Response(status, stream=Broken() if status == 200 else httpx.ByteStream(b"error"))

    async with make_fetcher(reply) as fetcher:
        with pytest.raises(CrawlerNetworkError) as error:
            await fetcher.fetch(HTTP, respect_robots=False)
    assert sent == ["http"]
    assert error.value.status_code == (None if status == 200 else status)


async def test_dns_other_ports_https_and_keyed_api_do_not_switch():
    sent, lookups = [], []

    async def resolve(host, port):
        lookups.append((host, port))
        if host == "missing.example":
            raise OSError("no DNS")
        return [PUBLIC_IP]

    def reply(request):
        sent.append((request.url.scheme, request.url.port))
        assert request.extensions["timeout"]["connect"] == 20
        raise httpx.ConnectError("refused")

    async with make_fetcher(reply, resolver=resolve) as fetcher:
        for url in ("http://missing.example", HTTP + ":8000/", HTTPS, HTTPS + ":80/"):
            with pytest.raises(CrawlerNetworkError):
                await fetcher.fetch(url, respect_robots=False)
        with pytest.raises(CrawlerNetworkError):
            await keyed(fetcher, S2_URL.replace("https:", "http:"))
        with pytest.raises(CrawlerNetworkError):
            await keyed(fetcher)
    assert [port for _, port in lookups] == [80, 8000, 443, 80, 443]
    assert sent == [("http", 8000), ("https", None), ("https", 80), ("https", None)]


@pytest.mark.parametrize("guard", ["scope", "check_page", "check_redirect", "private", "budget"])
async def test_guards_run_before_any_https_get(guard):
    sent = []

    async def resolve(host, port):
        return ["127.0.0.1" if guard == "private" and port == 443 else PUBLIC_IP]

    def refuse(url):
        if url.startswith("https:"):
            raise CrawlerNetworkError("refused", url=url, code="redirect_out_of_scope")

    def reply(request):
        sent.append(request.url.scheme)
        raise httpx.ConnectError("closed")

    policy = RequestPolicy(check_page=refuse if guard == "check_page" else None,
                           check_redirect=refuse if guard == "check_redirect" else None,
                           budget=HTTPBudget(1, 100) if guard == "budget" else None)
    async with make_fetcher(reply, resolver=resolve) as fetcher:
        with pytest.raises(CrawlerNetworkError) as error:
            await fetcher.fetch(HTTP + "/a", policy=policy, scope_prefix=HTTP if guard == "scope" else None)
    expected = {"private": "non_public_destination", "budget": "budget_exhausted"}
    assert error.value.code == expected.get(guard, "redirect_out_of_scope")
    assert error.value.url.startswith(HTTPS) and sent == ["http"]


async def test_page_failure_after_http_robots_checks_https_rules_and_meters_each_get():
    sent = []

    def reply(request):
        sent.append((request.url.scheme, request.url.path, time.monotonic()))
        if request.url.path == "/robots.txt":
            if request.url.scheme == "http":
                return httpx.Response(404)
            return httpx.Response(200, text="User-agent: *\nDisallow: /no")
        if request.url.scheme == "http":
            raise httpx.RemoteProtocolError("closed")
        return httpx.Response(403, content=b"no")

    budget = HTTPBudget(4, 1024)
    async with make_fetcher(reply, interval=0.03) as fetcher, asyncio.timeout(2):
        with budget.active(), pytest.raises(CrawlerNetworkError) as error:
            await fetcher.fetch(HTTP + "/a")
        assert (error.value.url, error.value.status_code) == (HTTPS + "/a", 403)
        with pytest.raises(CrawlerNetworkError) as denied:
            await fetcher.fetch(HTTP + "/no")
        assert denied.value.code == "robots_disallowed" and denied.value.url == HTTPS + "/no"
    assert budget.requests == 4 and budget.last_status == (403, HTTPS + "/a")
    assert [(scheme, path) for scheme, path, _ in sent] == [
        ("http", "/robots.txt"), ("http", "/a"), ("https", "/robots.txt"), ("https", "/a")]
    assert all(b[2] - a[2] >= 0.025 for a, b in zip(sent, sent[1:]))


async def test_upgrade_keeps_redirect_cap_and_rechecks_cached_target():
    sent, visited = [], []

    def reply(request):
        sent.append(request.url.scheme)
        if request.url.scheme == "http":
            raise httpx.ConnectError("refused")
        if request.url.path == "/a":
            return httpx.Response(302, headers={"Location": "/b"}, content=b"abc")
        return httpx.Response(200, content=b"def")

    async with make_fetcher(reply) as fetcher:
        with pytest.raises(CrawlerNetworkError) as error:
            await fetcher.fetch(HTTP + "/a", respect_robots=False, max_bytes=5)
        assert error.value.code == "too_large" and error.value.download_charge_bytes == 5
        await fetcher.fetch(HTTP + "/b", respect_robots=False, policy=RequestPolicy(check_redirect=visited.append))
    assert visited == [HTTPS + "/b"] and sent == ["http", "https", "https", "https"]


async def test_cancel_during_probe_closes_socket_and_releases_host(monkeypatch):
    started, closed = asyncio.Event(), asyncio.Event()

    class Socket:
        def close(self):
            closed.set()

        async def wait_closed(self):
            started.set()
            await asyncio.Event().wait()

    async def connect(address, port):
        assert (address, port) == (PUBLIC_IP, 443)
        return None, Socket()

    def reply(request):
        raise httpx.ConnectTimeout("silent")

    monkeypatch.setattr(asyncio, "open_connection", connect)
    before = asyncio.all_tasks()
    async with make_fetcher(reply, concurrency=1) as fetcher, asyncio.timeout(2):
        task = asyncio.create_task(fetcher.fetch(HTTP))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert closed.is_set() and not fetcher._host_state("library.example").users
        assert fetcher._connections.quiet and asyncio.all_tasks() == before


@pytest.mark.parametrize("fragment", [b"", b"HTTP/1.1 403 Forbidden\r\n", b"HTTP/1.1 100 Continue\r\n\r\n"])
async def test_httpcore_disconnect_before_or_after_status_line(monkeypatch, fragment):
    from test_request_policy import Wire

    write = Wire.write

    async def send(self, data, timeout=None):
        await write(self, data, timeout)
        if data and self.sni is None and b"GET /second" in self.sent:
            self.buffer = fragment

    monkeypatch.setattr(Wire, "write", send)
    net = Net()
    async with wired(monkeypatch, net) as fetcher:
        await fetcher.fetch(HTTP + "/first", respect_robots=False)
        if fragment:
            with pytest.raises(CrawlerNetworkError, match="RemoteProtocolError"):
                await fetcher.fetch(HTTP + "/second", respect_robots=False)
            assert len(net.wires) == 1  # No stale-connection retry and no upgrade after an answer.
        else:
            result = await fetcher.fetch(HTTP + "/second", respect_robots=False)
            assert result.url == HTTPS + "/second"
            assert [wire.sni for wire in net.wires] == [None, None, "library.example"]
    assert all(wire.closed for wire in net.wires)


async def test_concurrent_robots_checks_share_the_origin_decision():
    seen = []

    async def reply(request):
        seen.append((request.url.scheme, request.url.path))
        await asyncio.sleep(0)
        if request.url.scheme == "http":
            raise httpx.ConnectError("refused")
        return httpx.Response(200)

    async with make_fetcher(reply) as fetcher, asyncio.timeout(3):
        results = await asyncio.gather(*(fetcher.fetch(HTTP + f"/{i}") for i in range(5)))
    assert [result.url for result in results] == [HTTPS + f"/{i}" for i in range(5)]
    assert seen[:2] == [("http", "/robots.txt"), ("https", "/robots.txt")]
    assert len(seen) == 7
