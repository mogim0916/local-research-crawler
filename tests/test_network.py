import asyncio
import ssl
import time

import httpx
import pytest

from local_crawler.network import (
    CrawlerNetworkError, SafeFetcher, connectable_addresses, diagnose_dns, normalize_url,
    proxy_environment_configured, url_in_scope,
)


PUBLIC_IP = "93.184.216.34"


async def public_resolver(host, port):
    return [PUBLIC_IP]


def make_fetcher(handler, **kwargs):
    return SafeFetcher(
        transport=httpx.MockTransport(handler),
        resolver=kwargs.pop("resolver", public_resolver),
        interval=kwargs.pop("interval", 0),
        **kwargs,
    )


def test_normalize_preserves_signed_query_and_meaningful_parameters():
    assert normalize_url(
        "HTTPS://Example.COM/docs?sig=a%2Fb%20c&ref_id=12&blank=&utm_source=x&gclid=foo#part"
    ) == "https://example.com/docs?sig=a%2Fb%20c&ref_id=12&blank="
    assert normalize_url("https://example.com") == "https://example.com/"


@pytest.mark.parametrize(("url", "canonical"), [
    ("HTTPS://Example.TEST:443/a", "https://example.test/a"),
    ("https://Example.TEST:443/a", "https://example.test/a"),
    ("hTtPs://Example.TEST:0443/a", "https://example.test/a"),
    ("HTTP://Example.TEST:80/a", "http://example.test/a"),
    ("http://Example.TEST:80/a", "http://example.test/a"),
    ("hTtP://Example.TEST:080/a", "http://example.test/a"),
    ("HTTPS://Example.TEST:8443/a/", "https://example.test:8443/a/"),
    ("HTTPS://Example.TEST:80/a%2Fb", "https://example.test:80/a%2Fb"),
    ("HTTP://Example.TEST:443/a/b", "http://example.test:443/a/b"),
    ("HTTPS://[2001:0DB8::1]:443/A", "https://[2001:0DB8::1]/A"),
    ("HTTPS://bücher.example.test:443/a", "https://xn--bcher-kva.example.test/a"),
    (
        "HTTPS://Example.TEST:443/a?b=2&sig=a%2Fb%20c&blank=&empty&utm_source=x&fbclid=y#part",
        "https://example.test/a?b=2&sig=a%2Fb%20c&blank=&empty",
    ),
])
def test_normalize_scheme_and_port_is_idempotent(url, canonical):
    assert normalize_url(url) == canonical
    assert normalize_url(canonical) == canonical


@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "ftp://example.com/", "http://user:pass@example.com/",
    "http://example.com:0/", "http://example.com:65536/", "http://example.com\\@evil.org/",
    "http://%31%32%37.0.0.1/", "https://example.com/a\x00b", "https:///empty",
    "HTTPS://user:pass@example.test:443/a", "HTTP://example.test:80/a\tb",
    "HTTPS://example.test:0/a", "HTTP://example.test:65536/a",
])
def test_invalid_urls(url):
    with pytest.raises(CrawlerNetworkError):
        normalize_url(url)


def test_scope_origin_and_path_boundary():
    assert url_in_scope("https://example.com/docs/a?x=1", "https://example.com/docs/")
    assert url_in_scope("https://example.com/docs", "https://example.com/docs/")
    assert not url_in_scope("https://example.com/docs-other", "https://example.com/docs")
    assert not url_in_scope("https://example.com.evil.org/docs", "https://example.com/docs")
    assert not url_in_scope("http://example.com/docs", "https://example.com/docs")
    assert not url_in_scope("https://example.com:8443/docs", "https://example.com/docs")
    assert not url_in_scope("https://example.com/docs/%2e%2e/private", "https://example.com/docs")


@pytest.mark.asyncio
@pytest.mark.parametrize("addresses", [
    ["127.0.0.1"], ["10.0.0.1"], ["169.254.169.254"], ["::1"], ["0.0.0.0"],
    ["100.64.0.1"], ["224.0.0.1"], ["::ffff:127.0.0.1"], ["2002:7f00:1::"],
    ["64:ff9b::7f00:1"], [PUBLIC_IP, "192.168.0.1"], [],
])
async def test_private_or_mixed_dns_is_blocked_before_request(addresses):
    requests = []

    async def resolver(host, port):
        return addresses

    async with make_fetcher(lambda request: requests.append(request), resolver=resolver) as fetcher:
        with pytest.raises(CrawlerNetworkError, match="non-public"):
            await fetcher.fetch("http://unsafe.example/a")
    assert requests == []


@pytest.mark.parametrize("answer, usable", [
    ([PUBLIC_IP], [PUBLIC_IP]),
    # DNS64 adds a translated spelling of every IPv4 address: harmless, but never connected to.
    ([PUBLIC_IP, "64:ff9b::5db8:d822"], [PUBLIC_IP]),
    (["64:ff9b::808:808", PUBLIC_IP], [PUBLIC_IP]),
    (["64:ff9b::5db8:d822"], []),
    # A private address stays private in that spelling, and only the well-known prefix is recognised.
    ([PUBLIC_IP, "64:ff9b::7f00:1"], []), ([PUBLIC_IP, "64:ff9b::a00:1"], []), ([PUBLIC_IP, "64:ff9b::a9fe:a9fe"], []),
    ([PUBLIC_IP, "64:ff9b:1::5db8:d822"], []), ([PUBLIC_IP, "::ffff:93.184.216.34"], []), ([PUBLIC_IP, "2002:5db8:d822::1"], []),
    ([PUBLIC_IP, "10.0.0.1"], []), ([PUBLIC_IP, "not an address"], []), ([], []),
])
def test_connectable_addresses_of_one_dns_answer(answer, usable):
    assert connectable_addresses(answer) == usable


@pytest.mark.asyncio
async def test_a_dns64_network_does_not_hide_ipv4_only_sites():
    requests = []

    async def resolver(host, port):
        return [PUBLIC_IP, "64:ff9b::5db8:d822"]

    def handler(request):
        requests.append(request.url.host)
        return httpx.Response(200, headers={"content-type": "text/plain"}, content=b"body")

    async with make_fetcher(handler, resolver=resolver) as fetcher:
        assert (await fetcher.fetch("https://example.com/a", respect_robots=False)).content == b"body"
    assert requests == [PUBLIC_IP]


@pytest.mark.asyncio
async def test_dns_pin_preserves_host_and_tls_name():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, headers={"content-type": "text/plain"}, content=b"body")

    async with make_fetcher(handler) as fetcher:
        result = await fetcher.fetch("https://example.com:8443/a", respect_robots=False)
    request = requests[0]
    assert request.url.host == PUBLIC_IP
    assert request.url.port == 8443
    assert request.headers["host"] == "example.com:8443"
    assert request.extensions["sni_hostname"] == "example.com"
    assert request.headers["accept-encoding"] == "identity"
    assert result.url == "https://example.com:8443/a"
    assert result.content == b"body"


@pytest.mark.asyncio
async def test_rebinding_between_robots_and_page_is_blocked():
    calls = 0
    requests = []

    async def resolver(host, port):
        nonlocal calls
        calls += 1
        return [PUBLIC_IP] if calls < 3 else ["127.0.0.1"]

    def handler(request):
        requests.append(request.url.path)
        return httpx.Response(404)

    async with make_fetcher(handler, resolver=resolver) as fetcher:
        with pytest.raises(CrawlerNetworkError, match="non-public"):
            await fetcher.fetch("https://example.com/private")
    assert requests == ["/robots.txt"]


@pytest.mark.asyncio
async def test_private_redirect_is_never_requested():
    requests = []

    async def resolver(host, port):
        return ["127.0.0.1"] if host == "localhost" else [PUBLIC_IP]

    def handler(request):
        requests.append(request.url.path)
        return httpx.Response(302, headers={"location": "http://localhost/secret"})

    async with make_fetcher(handler, resolver=resolver) as fetcher:
        with pytest.raises(CrawlerNetworkError, match="non-public"):
            await fetcher.fetch("https://example.com/start", respect_robots=False)
    assert requests == ["/start"]


@pytest.mark.asyncio
async def test_redirect_destination_robots_is_checked():
    requests = []

    def handler(request):
        host, path = request.headers["host"], request.url.path
        requests.append((host, path))
        if path == "/robots.txt":
            if host == "target.example":
                return httpx.Response(200, text="User-agent: *\nDisallow: /private/*\n")
            return httpx.Response(404)
        return httpx.Response(302, headers={"location": "https://target.example/private/report"})

    async with make_fetcher(handler) as fetcher:
        with pytest.raises(CrawlerNetworkError, match="disallows"):
            await fetcher.fetch("https://example.com/start")
    assert ("target.example", "/robots.txt") in requests
    assert ("target.example", "/private/report") not in requests


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403, 429, 500, 503])
async def test_robots_unavailable_is_fail_closed(status):
    requests = []

    def handler(request):
        requests.append(request.url.path)
        return httpx.Response(status)

    async with make_fetcher(handler) as fetcher:
        with pytest.raises(CrawlerNetworkError, match="robots.txt unavailable"):
            await fetcher.fetch("https://example.com/a")
    assert requests == ["/robots.txt"]


@pytest.mark.asyncio
async def test_robots_network_error_is_fail_closed():
    def handler(request):
        raise httpx.ConnectError("unavailable", request=request)

    async with make_fetcher(handler) as fetcher:
        with pytest.raises(CrawlerNetworkError, match="HTTP request failed"):
            await fetcher.fetch("https://example.com/a")


@pytest.mark.asyncio
async def test_robots_wildcards_and_end_anchors():
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /*?\nDisallow: /exact$\n")
        return httpx.Response(200, text="ok")

    async with make_fetcher(handler) as fetcher:
        for path in ("/a?secret=1", "/exact"):
            with pytest.raises(CrawlerNetworkError, match="disallows"):
                await fetcher.fetch("https://example.com" + path)
        assert (await fetcher.fetch("https://example.com/exact/child")).content == b"ok"


@pytest.mark.asyncio
async def test_robots_cache_single_flight_and_ttl(monkeypatch):
    from types import SimpleNamespace
    from local_crawler import network
    # Windows timers may wake early; advance only the fetcher's cache clock,
    # leaving asyncio's real clock and single-flight scheduling intact.
    now = [0.0]
    monkeypatch.setattr(network, "time", SimpleNamespace(monotonic=lambda: now[0]))
    robots_requests = 0

    async def handler(request):
        nonlocal robots_requests
        if request.url.path == "/robots.txt":
            robots_requests += 1
            await asyncio.sleep(0.01)
            return httpx.Response(404)
        return httpx.Response(200, text="ok")

    async with make_fetcher(handler, robots_ttl=0.05) as fetcher:
        await asyncio.gather(*(fetcher.fetch(f"https://example.com/{i}") for i in range(5)))
        assert robots_requests == 1
        now[0] += 0.06
        await fetcher.fetch("https://example.com/later")
        assert robots_requests == 2


def crawl_delay_handler(requests, delay, *, redirect_first=False, page_sleep=0.0):
    async def handler(request):
        requests.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=f"User-agent: *\nCrawl-delay: {delay}\n")
        if redirect_first and request.url.path == "/a":
            return httpx.Response(302, headers={"location": "/b"})
        await asyncio.sleep(page_sleep)
        return httpx.Response(200, text="ok")

    return handler


@pytest.mark.asyncio
async def test_crawl_delay_longer_than_timeout_is_waited_outside_the_network_budget():
    requests = []
    # The 0.3s Crawl-delay exceeds the 0.2s network budget but not the pacing allowance.
    async with make_fetcher(crawl_delay_handler(requests, 0.3), timeout=0.2, max_pacing_wait=1.0) as fetcher:
        started = time.monotonic()
        result = await fetcher.fetch("https://example.com/article")
        assert time.monotonic() - started >= 0.28
    assert result.content == b"ok" and requests == ["/robots.txt", "/article"]


@pytest.mark.asyncio
async def test_actual_request_time_is_still_bounded_after_a_paced_wait():
    requests = []
    handler = crawl_delay_handler(requests, 0.1, page_sleep=0.4)
    async with make_fetcher(handler, timeout=0.15, max_pacing_wait=1.0) as fetcher:
        started = time.monotonic()
        with pytest.raises(CrawlerNetworkError, match="total time limit"):
            await fetcher.fetch("https://example.com/article")
        assert time.monotonic() - started < 0.35


@pytest.mark.asyncio
async def test_crawl_delay_beyond_pacing_allowance_fails_fast_and_keeps_pacing():
    requests = []
    async with make_fetcher(crawl_delay_handler(requests, 0.3), timeout=0.5, max_pacing_wait=0.1) as fetcher:
        started = time.monotonic()
        with pytest.raises(CrawlerNetworkError, match=r"asks for a 0s wait.*beyond the 0s left of this request's 0\.1s pacing allowance.*not sent"):
            await fetcher.fetch("https://example.com/article")
        assert time.monotonic() - started < 0.2
        assert requests == ["/robots.txt"]
        await asyncio.sleep(0.3)
        result = await fetcher.fetch("https://example.com/article")
    assert result.content == b"ok" and requests == ["/robots.txt", "/article"]


@pytest.mark.asyncio
async def test_pacing_allowance_is_cumulative_within_one_fetch():
    requests = []
    handler = crawl_delay_handler(requests, 0.15, redirect_first=True)
    async with make_fetcher(handler, timeout=0.3, max_pacing_wait=0.2) as fetcher:
        # The first hop spends 0.15s of the 0.2s allowance; the same-host redirect needs 0.15s more.
        with pytest.raises(CrawlerNetworkError, match=r"asks for a 0s wait.*beyond the 0s left of this request's 0\.2s pacing allowance"):
            await fetcher.fetch("https://example.com/a")
    assert requests == ["/robots.txt", "/a"]


@pytest.mark.asyncio
async def test_pacing_allowance_is_not_shared_between_fetches():
    requests = []
    async with make_fetcher(crawl_delay_handler(requests, 0.15), timeout=0.2, max_pacing_wait=0.2) as fetcher:
        await fetcher.fetch("https://example.com/one")
        await fetcher.fetch("https://example.com/two")
    assert requests == ["/robots.txt", "/one", "/two"]


@pytest.mark.asyncio
async def test_api_pacing_still_counts_against_its_flat_timeout():
    requests = []

    def handler(request):
        requests.append(request.url.path)
        return httpx.Response(200, text="ok")

    # A large pacing allowance must not change the API route's contract.
    async with make_fetcher(handler, interval=0.6, timeout=0.4, max_pacing_wait=5.0) as fetcher:
        await fetcher.fetch_api("https://api.openalex.org/works/W1")
        started = time.monotonic()
        with pytest.raises(CrawlerNetworkError, match=r"longer than the 0\.4s request limit.*not sent"):
            await fetcher.fetch_api("https://api.openalex.org/works/W2")
        assert time.monotonic() - started < 0.3
    assert requests == ["/works/W1"]


@pytest.mark.parametrize("value", [-1.0, float("nan"), float("inf")])
def test_invalid_pacing_allowance_is_rejected(value):
    with pytest.raises(ValueError):
        SafeFetcher(max_pacing_wait=value)


PROXY_VARS = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy")


def clear_proxy_env(monkeypatch):
    for name in PROXY_VARS:
        monkeypatch.delenv(name, raising=False)


def test_proxy_environment_configured_detects_any_non_empty_variable(monkeypatch):
    clear_proxy_env(monkeypatch)
    assert not proxy_environment_configured()
    monkeypatch.setenv("https_proxy", "  ")
    assert not proxy_environment_configured()
    for name in PROXY_VARS:
        clear_proxy_env(monkeypatch)
        monkeypatch.setenv(name, "http://proxy.invalid:3128")
        assert proxy_environment_configured(), name


@pytest.mark.asyncio
async def test_dns_failure_mentions_unsupported_proxy_without_leaking_its_value(monkeypatch):
    async def failing(host, port):
        raise OSError("name resolution failed")

    clear_proxy_env(monkeypatch)
    async with make_fetcher(lambda _: httpx.Response(200), resolver=failing) as fetcher:
        with pytest.raises(CrawlerNetworkError, match="could not be resolved") as plain:
            await fetcher.fetch("https://example.com/a", respect_robots=False)
        assert "proxy" not in str(plain.value)
        monkeypatch.setenv("HTTPS_PROXY", "http://user:secret@proxy.invalid:3128")
        with pytest.raises(CrawlerNetworkError, match="could not be resolved") as hinted:
            await fetcher.fetch("https://example.com/a", respect_robots=False)
    message = str(hinted.value)
    assert "proxy-only networks are unsupported" in message
    assert "secret" not in message and "proxy.invalid" not in message


@pytest.mark.asyncio
async def test_non_public_destination_message_has_no_proxy_hint(monkeypatch):
    async def private(host, port):
        return ["10.0.0.1"]

    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
    async with make_fetcher(lambda _: httpx.Response(200), resolver=private) as fetcher:
        with pytest.raises(CrawlerNetworkError, match="non-public") as error:
            await fetcher.fetch("https://example.com/a", respect_robots=False)
    assert "proxy" not in str(error.value)


@pytest.mark.asyncio
async def test_diagnose_dns_tcp_check_classifies_and_never_reports_addresses():
    attempts = []

    async def resolver(host, port):
        if host == "ok.example":
            return ["2606:2800:220:1:248:1893:25c8:1946", PUBLIC_IP]
        if host == "blocked.example":
            return [PUBLIC_IP]
        if host == "slow.example":
            return [PUBLIC_IP]
        if host == "private.example":
            return ["10.0.0.1"]
        raise OSError("boom")

    async def connector(address, port):
        attempts.append((address, port))

    tls_attempts = []

    async def tls_probe(host, address, port):
        tls_attempts.append((host, address, port))

    hosts = ["ok.example", "private.example", "missing.example"]
    report = await diagnose_dns(hosts, resolver, check_connect=True, connector=connector, tls_probe=tls_probe)
    assert report == [
        {"host": "ok.example", "status": "ok", "address_count": 2, "tcp": "ok", "tls": "ok"},
        {"host": "private.example", "status": "non_public", "address_count": 1, "tcp": "skipped", "tls": "skipped"},
        {"host": "missing.example", "status": "unresolved", "address_count": 0, "tcp": "skipped", "tls": "skipped"},
    ]
    assert attempts == [(PUBLIC_IP, 443)]  # IPv4 preferred; skipped hosts are never contacted
    assert tls_attempts == [("ok.example", PUBLIC_IP, 443)]  # SNI host, same pinned address
    assert "2606" not in str(report)

    async def refuse(address, port):
        raise ConnectionRefusedError

    async def hang(address, port):
        await asyncio.sleep(1)

    refused = (await diagnose_dns(["blocked.example"], resolver, check_connect=True, connector=refuse,
                                  tls_probe=tls_probe))[0]
    assert (refused["tcp"], refused["tls"]) == ("failed", "skipped")
    assert (await diagnose_dns(["slow.example"], resolver, check_connect=True, connector=hang,
                               tls_probe=tls_probe, timeout=0.05))[0]["tcp"] == "failed"
    # Without the opt-in the DNS-only output keeps its original shape.
    assert "tcp" not in (await diagnose_dns(["blocked.example"], resolver))[0]


@pytest.mark.asyncio
async def test_diagnose_dns_tls_probe_classifies_certificate_and_other_failures():
    async def resolver(host, port):
        return [PUBLIC_IP]

    async def connector(address, port):
        pass

    async def probe(host, address, port):
        if host == "intercepted.example":
            raise ssl.SSLCertVerificationError(1, "self-signed certificate in certificate chain")
        if host == "reset.example":
            raise ssl.SSLError("handshake failure")
        if host == "hang.example":
            await asyncio.sleep(1)

    hosts = ["ok.example", "intercepted.example", "reset.example", "hang.example"]
    report = await diagnose_dns(hosts, resolver, check_connect=True, connector=connector,
                                tls_probe=probe, timeout=0.05)
    assert [item["tls"] for item in report] == ["ok", "untrusted_certificate", "failed", "failed"]
    assert "self-signed" not in str(report)


@pytest.mark.asyncio
async def test_connect_failure_mentions_proxy_only_when_configured_and_never_its_value(monkeypatch):
    def handler(request):
        raise httpx.ConnectError("secret-detail")

    clear_proxy_env(monkeypatch)
    async with make_fetcher(handler) as fetcher:
        with pytest.raises(CrawlerNetworkError, match=r"HTTP request failed \(ConnectError\)\.") as plain:
            await fetcher.fetch("https://example.com/a", respect_robots=False)
        assert "proxy" not in str(plain.value)
        monkeypatch.setenv("HTTPS_PROXY", "http://user:secret@proxy.invalid:3128")
        with pytest.raises(CrawlerNetworkError, match="proxy-only networks are unsupported") as hinted:
            await fetcher.fetch("https://example.com/a", respect_robots=False)
        with pytest.raises(CrawlerNetworkError, match="proxy-only networks are unsupported") as authed:
            await fetcher.fetch_api("https://api.openalex.org/works", authorization="Bearer tok")
    for error in (hinted.value, authed.value):
        assert "secret" not in str(error) and "proxy.invalid" not in str(error) and "tok" not in str(error)
    assert authed.value.__cause__ is None


@pytest.mark.asyncio
async def test_certificate_verification_failure_gets_specific_message_without_details(monkeypatch):
    def handler(request):
        # Nest the error as httpx/httpcore do: ConnectError <- ... <- SSLCertVerificationError.
        try:
            raise ssl.SSLCertVerificationError(1, "self-signed certificate in certificate chain")
        except ssl.SSLCertVerificationError as inner:
            wrapper = OSError("wrap")
            wrapper.__cause__ = inner
            raise httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] secret-detail") from wrapper

    clear_proxy_env(monkeypatch)
    async with make_fetcher(handler) as fetcher:
        with pytest.raises(CrawlerNetworkError, match=r"TLS certificate verification failed; a TLS-intercepting") as plain:
            await fetcher.fetch("https://example.com/a", respect_robots=False)
        assert "proxy-only" not in str(plain.value)
        monkeypatch.setenv("HTTPS_PROXY", "http://user:secret@proxy.invalid:3128")
        with pytest.raises(CrawlerNetworkError, match="proxy-only networks are unsupported") as hinted:
            await fetcher.fetch("https://example.com/a", respect_robots=False)
        with pytest.raises(CrawlerNetworkError, match="TLS certificate verification failed") as authed:
            await fetcher.fetch_api("https://api.openalex.org/works", authorization="Bearer tok")
    for error in (plain.value, hinted.value, authed.value):
        text = str(error)
        assert "self-signed" not in text and "secret" not in text and "proxy.invalid" not in text and "tok" not in text
    assert authed.value.__cause__ is None and authed.value.__context__ is None


@pytest.mark.asyncio
async def test_non_connect_http_error_gets_no_proxy_hint(monkeypatch):
    def handler(request):
        raise httpx.ReadError("x")

    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
    async with make_fetcher(handler) as fetcher:
        with pytest.raises(CrawlerNetworkError, match=r"ReadError") as error:
            await fetcher.fetch("https://example.com/a", respect_robots=False)
    assert "proxy" not in str(error.value)


@pytest.mark.asyncio
async def test_diagnose_dns_classifies_hosts_without_reporting_addresses():
    async def resolver(host, port):
        assert port == 443
        if host == "ok.example":
            return [PUBLIC_IP, "2606:2800:220:1:248:1893:25c8:1946"]
        if host == "private.example":
            return [PUBLIC_IP, "192.168.0.1"]
        if host == "empty.example":
            return []
        if host == "slow.example":
            await asyncio.sleep(1)
        raise OSError("boom")

    hosts = ["ok.example", "private.example", "empty.example", "missing.example", "slow.example"]
    report = await diagnose_dns(hosts, resolver, timeout=0.05)
    assert report == [
        {"host": "ok.example", "status": "ok", "address_count": 2},
        {"host": "private.example", "status": "non_public", "address_count": 2},
        {"host": "empty.example", "status": "unresolved", "address_count": 0},
        {"host": "missing.example", "status": "unresolved", "address_count": 0},
        {"host": "slow.example", "status": "unresolved", "address_count": 0},
    ]


class ChunkStream(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks
        self.closed = False

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk

    async def aclose(self):
        self.closed = True


@pytest.mark.asyncio
async def test_stream_size_limit_and_cleanup():
    stream = ChunkStream([b"1234", b"5678", b"9"])
    async with make_fetcher(lambda _: httpx.Response(200, stream=stream), max_bytes=6) as fetcher:
        with pytest.raises(CrawlerNetworkError, match="size limit"):
            await fetcher.fetch("https://example.com/big", respect_robots=False)
    assert stream.closed


@pytest.mark.asyncio
async def test_content_length_and_compression_are_bounded():
    for headers, content in [
        ({"content-length": "1000"}, b"short"),
        ({"content-encoding": "deflate"}, b"any"),
    ]:
        async with make_fetcher(lambda _: httpx.Response(200, headers=headers, content=content), max_bytes=50) as fetcher:
            with pytest.raises(CrawlerNetworkError):
                await fetcher.fetch("https://example.com/big", respect_robots=False)


@pytest.mark.asyncio
async def test_total_timeout_also_bounds_slow_body():
    async def handler(request):
        await asyncio.sleep(0.1)
        return httpx.Response(200, text="too late")

    async with make_fetcher(handler, timeout=0.02) as fetcher:
        with pytest.raises(CrawlerNetworkError, match="total time limit"):
            await fetcher.fetch("https://example.com/slow", respect_robots=False)


@pytest.mark.asyncio
async def test_per_domain_spacing_and_global_concurrency():
    starts = []
    active, peak = 0, 0

    async def handler(request):
        nonlocal active, peak
        starts.append((request.headers["host"], time.monotonic()))
        active += 1
        peak = max(active, peak)
        await asyncio.sleep(0.01)
        active -= 1
        return httpx.Response(200, text="ok")

    async with make_fetcher(handler, interval=0.03, concurrency=2) as fetcher:
        urls = ["https://example.com/a", "https://example.com/b", "https://other.example/a", "https://third.example/a"]
        await asyncio.gather(*(fetcher.fetch(url, respect_robots=False) for url in urls))
    same_host = [stamp for host, stamp in starts if host == "example.com"]
    # time.monotonic() is quantized (~15.6 ms on Windows), so allow one tick of slack.
    slack = max(0.005, time.get_clock_info("monotonic").resolution)
    assert same_host[1] - same_host[0] >= 0.03 - slack
    assert peak == 2


@pytest.mark.asyncio
async def test_host_pacing_survives_early_sleep_wakeups(monkeypatch):
    # Windows' loop clock resolution lets asyncio.sleep return before time.monotonic()
    # reaches the target; simulate that by waking at half the requested delay.
    real_sleep = asyncio.sleep
    sleeps = []

    async def early_sleep(delay, *args):
        sleeps.append(delay)
        await real_sleep(delay / 2 if delay > 0 else delay)

    starts = []

    def handler(request):
        starts.append(time.monotonic())
        return httpx.Response(200, text="ok")

    async with make_fetcher(handler, interval=0.2) as fetcher:
        await fetcher.fetch("https://example.com/a", respect_robots=False)
        next_request = fetcher._host_state("example.com").next_request
        monkeypatch.setattr(asyncio, "sleep", early_sleep)
        await fetcher.fetch("https://example.com/b", respect_robots=False)
    assert len(starts) == 2
    assert any(delay > 0 for delay in sleeps)
    assert starts[1] >= next_request


@pytest.mark.asyncio
async def test_redirect_loop_fails_and_fetcher_close_is_final():
    fetcher = make_fetcher(lambda _: httpx.Response(302, headers={"location": "/loop"}))
    with pytest.raises(CrawlerNetworkError, match="loop"):
        await fetcher.fetch("https://example.com/loop", respect_robots=False)
    await fetcher.aclose()
    with pytest.raises(CrawlerNetworkError, match="closed"):
        await fetcher.fetch("https://example.com/")


@pytest.mark.asyncio
async def test_scope_rejects_initial_url_before_any_request():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, text="must not fetch")

    async with make_fetcher(handler) as fetcher:
        with pytest.raises(CrawlerNetworkError, match="crawl scope"):
            await fetcher.fetch("https://example.com/other", scope_prefix="https://example.com/docs")
    assert requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize("redirect", [
    "/other", "/docs-other", "/docs/%2e%2e/private", "https://other.example/docs/a",
])
async def test_scope_rejects_redirect_before_target_request(redirect):
    requests = []

    def handler(request):
        requests.append((request.headers["host"], request.url.path))
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(302, headers={"location": redirect})

    async with make_fetcher(handler) as fetcher:
        with pytest.raises(CrawlerNetworkError, match="crawl scope"):
            await fetcher.fetch("https://example.com/docs/a", scope_prefix="https://example.com/docs")
    # robots.txt is intentionally outside /docs, but page redirect targets are never fetched.
    assert requests == [("example.com", "/robots.txt"), ("example.com", "/docs/a")]


@pytest.mark.asyncio
async def test_scope_allows_in_scope_redirect_and_robots_redirect():
    requests = []

    def handler(request):
        path = request.url.path
        requests.append(path)
        if path == "/robots.txt":
            return httpx.Response(302, headers={"location": "/policy/robots.txt"})
        if path == "/policy/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if path == "/docs/a":
            return httpx.Response(302, headers={"location": "/docs/b"})
        return httpx.Response(200, text="ok")

    async with make_fetcher(handler) as fetcher:
        result = await fetcher.fetch("https://example.com/docs/a", scope_prefix="https://example.com/docs")
    assert result.url == "https://example.com/docs/b"
    assert requests == ["/robots.txt", "/policy/robots.txt", "/docs/a", "/docs/b"]


@pytest.mark.asyncio
async def test_api_bearer_preserves_transport_and_does_not_leak_to_public_fetch():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, headers={"content-type": "application/json"}, content=b'{}')

    async with make_fetcher(handler) as fetcher:
        result = await fetcher.fetch_api(
            "https://api.openalex.org/works?search=moral+reasoning", authorization="Bearer test-secret",
        )
        await fetcher.fetch("https://api.openalex.org/works?search=learning", respect_robots=False)
    first, second = requests
    assert first.url.host == PUBLIC_IP
    assert first.headers["host"] == "api.openalex.org"
    assert first.extensions["sni_hostname"] == "api.openalex.org"
    assert first.headers["accept-encoding"] == "identity"
    assert first.headers["authorization"] == "Bearer test-secret"
    assert "authorization" not in second.headers
    assert "test-secret" not in result.url


@pytest.mark.asyncio
@pytest.mark.parametrize("destination", [
    "/works/W123", "https://api.openalex.org/works/W456",
    "https://evil.example/collect", "https://user:test-secret@evil.example/collect",
])
async def test_authenticated_api_never_follows_redirect(destination):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(302, headers={"location": destination})

    async with make_fetcher(handler) as fetcher:
        with pytest.raises(CrawlerNetworkError, match="redirects are disabled") as error:
            await fetcher.fetch_api("https://api.openalex.org/works", authorization="Bearer test-secret")
    assert len(requests) == 1
    assert error.value.url == "https://api.openalex.org/works"
    assert "test-secret" not in str(error.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("url", [
    "http://api.openalex.org/works", "https://api.openalex.org:8443/works",
    "https://api.openalex.org.evil.example/works", "https://evil.example/works",
    "https://api.openalex.org/api-keys", "https://api.openalex.org/works-other",
    "https://api.openalex.org/works/../works", "https://api.openalex.org/works/%252e%252e/works",
    "https://api.openalex.org/works/%5csecret", "https://api.openalex.org/works/%250aheader",
    "https://api.openalex.org/works?api_key=test-secret",
    "https://api.openalex.org/works?%2561pi_key=test-secret",
    "https://api.openalex.org/works?ACCESS_TOKEN=test-secret",
])
async def test_api_endpoint_or_query_credential_rejected_before_request(url):
    requests = []
    async with make_fetcher(lambda request: requests.append(request)) as fetcher:
        with pytest.raises(CrawlerNetworkError) as error:
            await fetcher.fetch_api(url, authorization="Bearer test-secret")
    assert requests == []
    assert not error.value.url
    assert "test-secret" not in str(error.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("authorization", ["", "Basic test-secret", "Bearer test-secret\r\nX-Header: value"])
async def test_api_header_injection_rejected(authorization):
    requests = []
    async with make_fetcher(lambda request: requests.append(request)) as fetcher:
        with pytest.raises(CrawlerNetworkError, match="valid bearer header") as error:
            await fetcher.fetch_api("https://api.openalex.org/works", authorization=authorization)
    assert requests == []
    assert "test-secret" not in str(error.value)


@pytest.mark.asyncio
async def test_api_credentials_not_retained_in_network_error_chain():
    def handler(request):
        raise httpx.ConnectError("remote error echoed test-secret", request=request)

    async with make_fetcher(handler) as fetcher:
        with pytest.raises(CrawlerNetworkError, match="ConnectError") as error:
            await fetcher.fetch_api("https://api.openalex.org/works", authorization="Bearer test-secret")
    assert "test-secret" not in str(error.value)
    assert error.value.__cause__ is None
    assert error.value.__context__ is None


@pytest.mark.asyncio
async def test_api_dns_rebinding_protection_remains_active():
    requests = []

    async def private_resolver(host, port):
        return ["127.0.0.1"]

    async with make_fetcher(lambda request: requests.append(request), resolver=private_resolver) as fetcher:
        with pytest.raises(CrawlerNetworkError, match="non-public"):
            await fetcher.fetch_api("https://api.openalex.org/works", authorization="Bearer test-secret")
    assert requests == []


@pytest.mark.asyncio
async def test_api_limits_and_ordinary_xml_robots_still_apply():
    requests = []

    def handler(request):
        requests.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /\n")
        return httpx.Response(200, stream=ChunkStream([b"12345", b"67890"]))

    async with make_fetcher(handler, max_bytes=8) as fetcher:
        with pytest.raises(CrawlerNetworkError, match="size limit"):
            await fetcher.fetch_api("https://api.openalex.org/works", authorization="Bearer test-secret")
        with pytest.raises(CrawlerNetworkError, match="disallows"):
            await fetcher.fetch("https://ordinary.example/article.xml")
    assert requests == ["/works", "/robots.txt"]


@pytest.mark.asyncio
async def test_api_timeout_and_closed_state():
    async def handler(request):
        await asyncio.sleep(0.1)
        return httpx.Response(200, text="too late")

    fetcher = make_fetcher(handler, timeout=0.01)
    with pytest.raises(CrawlerNetworkError, match="total time limit") as error:
        await fetcher.fetch_api("https://api.openalex.org/works", authorization="Bearer test-secret")
    assert error.value.__context__ is None
    assert error.value.__cause__ is None
    await fetcher.aclose()
    with pytest.raises(CrawlerNetworkError, match="closed"):
        await fetcher.fetch_api("https://api.openalex.org/works")


@pytest.mark.asyncio
async def test_sec_api_declared_contact_is_header_only_and_ordinary_redirect_does_not_leak_it():
    requests = []
    contact = "test-operator@research.example"

    def handler(request):
        requests.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/Archives/document.htm":
            return httpx.Response(302, headers={"location": "https://external.example/document.htm"})
        return httpx.Response(200, content=b"{}")

    async with make_fetcher(handler, sec_contact_email=contact) as fetcher:
        result = await fetcher.fetch_sec_api("https://data.sec.gov/submissions/CIK0000320193.json")
        await fetcher.fetch("https://www.sec.gov/Archives/document.htm")
    assert result.url == "https://data.sec.gov/submissions/CIK0000320193.json"
    for request in requests:
        host = request.headers["host"]
        assert (contact in request.headers["user-agent"]) == (host in {"www.sec.gov", "data.sec.gov"})
        assert contact not in str(request.url)
        assert "authorization" not in request.headers
        assert request.headers["accept-encoding"] == "identity"
    assert requests[0].url.host == PUBLIC_IP
    assert requests[0].extensions["sni_hostname"] == "data.sec.gov"
    assert requests[-1].headers["host"] == "external.example"


@pytest.mark.asyncio
async def test_sec_missing_contact_and_header_injection_use_no_http_requests():
    requests = []
    async with make_fetcher(lambda request: requests.append(request)) as fetcher:
        with pytest.raises(CrawlerNetworkError, match="SEC_CONTACT_EMAIL"):
            await fetcher.fetch_sec_api("https://data.sec.gov/submissions/CIK0000320193.json")
        with pytest.raises(CrawlerNetworkError, match="SEC_CONTACT_EMAIL"):
            await fetcher.fetch("https://www.sec.gov/Archives/document.htm")
        with pytest.raises(CrawlerNetworkError, match="SEC_CONTACT_EMAIL"):
            await fetcher.fetch_sec_api("https://www.sec.gov/files/company_tickers.json",
                                        contact_email="test@research.example\r\nInjected: true")
    assert not requests


@pytest.mark.asyncio
@pytest.mark.parametrize("url", [
    "https://evil.example/files/company_tickers.json",
    "https://data.sec.gov/submissions/../submissions/CIK0000320193.json",
    "https://data.sec.gov/submissions/CIK0000320193.json?contact=secret",
    "https://www.sec.gov/Archives/edgar/data/320193/report.htm",
    "http://data.sec.gov/submissions/CIK0000320193.json",
])
async def test_sec_api_does_not_create_general_robots_bypass(url):
    requests = []
    async with make_fetcher(lambda request: requests.append(request)) as fetcher:
        with pytest.raises(CrawlerNetworkError, match="official SEC"):
            await fetcher.fetch_sec_api(url, contact_email="test-operator@research.example")
    assert not requests


@pytest.mark.asyncio
async def test_sec_api_redirect_is_not_followed_and_contact_is_not_in_exception():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(302, headers={"location": "https://elsewhere.example/report"})

    async with make_fetcher(handler) as fetcher:
        with pytest.raises(CrawlerNetworkError, match="redirects are disabled") as error:
            await fetcher.fetch_sec_api("https://data.sec.gov/submissions/CIK0000320193.json",
                                        contact_email="test-operator@research.example")
    assert len(requests) == 1
    assert "test-operator" not in str(error.value)


@pytest.mark.asyncio
async def test_sec_network_failure_does_not_retain_contact_in_exception_chain():
    def handler(request):
        raise httpx.ConnectError("echoed test-operator@research.example", request=request)

    async with make_fetcher(handler) as fetcher:
        with pytest.raises(CrawlerNetworkError, match="ConnectError") as error:
            await fetcher.fetch_sec_api("https://data.sec.gov/submissions/CIK0000320193.json",
                                        contact_email="test-operator@research.example")
    assert error.value.__context__ is None and error.value.__cause__ is None
    assert "test-operator" not in str(error.value)


S2_PREFIX = "https://api.semanticscholar.org/graph/v1/"
S2_URL = S2_PREFIX + "paper/search?query=working+memory&limit=5"


async def keyed(fetcher, url=S2_URL, **overrides):
    arguments = {"header_name": "x-api-key", "header_value": "s2-test-secret", "scope_prefix": S2_PREFIX}
    arguments.update(overrides)
    return await fetcher.fetch_api_keyed(url, **arguments)


@pytest.mark.asyncio
async def test_keyed_api_sends_key_only_in_its_header_and_pins_dns():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, headers={"content-type": "application/json"}, content=b'{}')

    async with make_fetcher(handler) as fetcher:
        result = await keyed(fetcher)
        await fetcher.fetch(S2_URL, respect_robots=False, scope_prefix=S2_PREFIX)
    first, second = requests
    assert first.headers["x-api-key"] == "s2-test-secret"
    assert first.url.host == PUBLIC_IP and first.headers["host"] == "api.semanticscholar.org"
    assert first.extensions["sni_hostname"] == "api.semanticscholar.org"
    assert "authorization" not in first.headers
    assert "s2-test-secret" not in str(first.url) and "s2-test-secret" not in result.url
    assert "x-api-key" not in second.headers


@pytest.mark.asyncio
@pytest.mark.parametrize("url", [
    "http://api.semanticscholar.org/graph/v1/paper/search?query=a",
    "https://api.semanticscholar.org:8443/graph/v1/paper/search?query=a",
    "https://api.semanticscholar.org.evil.example/graph/v1/paper/search?query=a",
    "https://evil.example/graph/v1/paper/search?query=a",
    "https://user:pw@api.semanticscholar.org/graph/v1/paper/search?query=a",
    "https://api.semanticscholar.org/graph/v2/paper/search?query=a",
    "https://api.semanticscholar.org/graph/v1",
    "https://api.semanticscholar.org/graph/v1/",
    "https://api.semanticscholar.org/graph/v1/../v2/x",
    "https://api.semanticscholar.org/graph/v1/%252e%252e/v2/x",
    "https://api.semanticscholar.org/graph/v1/paper/%5csecret",
    "https://api.semanticscholar.org/graph/v1/paper/%250aheader",
    "https://api.semanticscholar.org/graph/v1/paper/search?api_key=s2-test-secret",
    "https://api.semanticscholar.org/graph/v1/paper/search?%2561pi_key=s2-test-secret",
    "https://api.semanticscholar.org/graph/v1/paper/search?KEY=s2-test-secret",
    "https://api.semanticscholar.org/graph/v1/paper/search?x-api-key=s2-test-secret",
])
async def test_keyed_api_rejects_other_origins_paths_and_key_like_queries_before_any_request(url):
    requests = []
    async with make_fetcher(lambda request: requests.append(request)) as fetcher:
        with pytest.raises(CrawlerNetworkError) as error:
            await keyed(fetcher, url)
    assert requests == []
    assert "s2-test-secret" not in str(error.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("prefix", [
    "https://api.openalex.org/works", "https://api.semanticscholar.org/", "https://api.semanticscholar.org/graph/",
    "http://api.semanticscholar.org/graph/v1/", "https://api.semanticscholar.org/graph/v1/?a=b",
    "https://evil.example/graph/v1/",
])
async def test_keyed_api_requires_a_scope_from_the_fixed_table(prefix):
    requests = []
    async with make_fetcher(lambda request: requests.append(request)) as fetcher:
        with pytest.raises(CrawlerNetworkError, match="fixed official API scopes"):
            await keyed(fetcher, "https://api.openalex.org/works" if "openalex" in prefix else S2_URL,
                        scope_prefix=prefix)
    assert requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["Authorization", "X-Api-Key2", "x-api-key\r\nX: y", "cookie", "", "Host"])
async def test_keyed_api_rejects_any_other_header_name(name):
    requests = []
    async with make_fetcher(lambda request: requests.append(request)) as fetcher:
        with pytest.raises(CrawlerNetworkError, match="does not accept the requested key header") as error:
            await keyed(fetcher, header_name=name)
    assert requests == []
    assert "s2-test-secret" not in str(error.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [
    "", "has space", "tab\there", "line\r\nX-Evil: 1", "non-ascii-é", "١٢٣", "a" * 1025, "semi;colon",
    None, 123,
])
async def test_keyed_api_rejects_non_token_values(value):
    requests = []
    async with make_fetcher(lambda request: requests.append(request)) as fetcher:
        with pytest.raises(CrawlerNetworkError, match="plain ASCII token") as error:
            await keyed(fetcher, header_value=value)
    assert requests == []
    if isinstance(value, str) and value:
        assert value not in str(error.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("destination", [
    "/graph/v1/paper/x", "https://api.semanticscholar.org/graph/v1/paper/x", "https://evil.example/collect",
])
async def test_keyed_api_never_follows_redirects(destination):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(302, headers={"location": destination})

    async with make_fetcher(handler) as fetcher:
        with pytest.raises(CrawlerNetworkError, match="redirects are disabled") as error:
            await keyed(fetcher)
    assert len(requests) == 1
    assert error.value.status_code == 302
    assert "s2-test-secret" not in str(error.value) and "s2-test-secret" not in error.value.url


@pytest.mark.asyncio
async def test_keyed_api_http_errors_carry_status_but_never_the_key():
    def handler(request):
        return httpx.Response(429, text="echo s2-test-secret")

    async with make_fetcher(handler) as fetcher:
        with pytest.raises(CrawlerNetworkError, match="HTTP 429") as error:
            await keyed(fetcher)
    assert error.value.status_code == 429
    assert "s2-test-secret" not in str(error.value) and "s2-test-secret" not in error.value.url


@pytest.mark.asyncio
async def test_keyed_api_key_not_retained_in_network_error_chain():
    def handler(request):
        raise httpx.ConnectError("remote error echoed s2-test-secret", request=request)

    async with make_fetcher(handler) as fetcher:
        with pytest.raises(CrawlerNetworkError, match="ConnectError") as error:
            await keyed(fetcher)
    assert "s2-test-secret" not in str(error.value)
    assert error.value.__cause__ is None and error.value.__context__ is None


@pytest.mark.asyncio
async def test_keyed_api_timeout_closed_state_and_private_dns():
    requests = []

    async def slow(request):
        await asyncio.sleep(0.1)
        return httpx.Response(200, text="too late")

    fetcher = make_fetcher(slow, timeout=0.01)
    with pytest.raises(CrawlerNetworkError, match="total time limit") as error:
        await keyed(fetcher)
    assert error.value.__context__ is None and error.value.__cause__ is None
    await fetcher.aclose()
    with pytest.raises(CrawlerNetworkError, match="closed"):
        await keyed(fetcher)

    async def private_resolver(host, port):
        return ["127.0.0.1"]

    async with make_fetcher(lambda request: requests.append(request), resolver=private_resolver) as other:
        with pytest.raises(CrawlerNetworkError, match="non-public"):
            await keyed(other)
    assert requests == []


@pytest.mark.asyncio
async def test_existing_openalex_api_route_still_rejects_the_key_header_scope():
    requests = []
    async with make_fetcher(lambda request: requests.append(request)) as fetcher:
        with pytest.raises(CrawlerNetworkError, match="Only the HTTPS OpenAlex works API"):
            await fetcher.fetch_api(S2_URL, authorization="Bearer test-secret")
    assert requests == []
