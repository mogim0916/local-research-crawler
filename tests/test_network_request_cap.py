"""Per-call download caps with synthetic streams and no remote connections."""

import asyncio

import httpx
import pytest

from local_crawler.network import CrawlerNetworkError, SafeFetcher


class Stream(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks
        self.read = 0
        self.closed = False

    async def __aiter__(self):
        for chunk in self.chunks:
            self.read += 1
            yield chunk

    async def aclose(self):
        self.closed = True


async def resolver(host, port):
    return ["93.184.216.34"]


def fetcher(handler, **kwargs):
    return SafeFetcher(transport=httpx.MockTransport(handler), resolver=resolver,
                       interval=0, max_bytes=10, **kwargs)


async def test_call_cap_cuts_stream_and_reports_received_bytes():
    stream = Stream([b"123", b"456", b"never-read"])
    async with fetcher(lambda request: httpx.Response(200, stream=stream)) as client:
        with pytest.raises(CrawlerNetworkError, match="size limit") as caught:
            await client.fetch("https://synthetic.invalid/large", respect_robots=False, max_bytes=4)
        assert client.max_bytes == 10
    assert stream.closed and stream.read == 2
    assert caught.value.downloaded_bytes == caught.value.download_charge_bytes == 6


async def test_concurrent_call_cap_does_not_mutate_default_or_raise_global_cap():
    started, release = asyncio.Event(), asyncio.Event()

    async def handler(request):
        if request.url.path == "/small":
            started.set()
            await release.wait()
        return httpx.Response(200, content=b"12345678")

    async with fetcher(handler) as client:
        small = asyncio.create_task(client.fetch("https://one.invalid/small", respect_robots=False, max_bytes=4))
        await started.wait()
        try:
            normal = await client.fetch("https://two.invalid/default", respect_robots=False)
            assert normal.content == b"12345678" and client.max_bytes == 10
        finally:
            release.set()
        with pytest.raises(CrawlerNetworkError, match="size limit"):
            await small
        assert (await client.fetch("https://two.invalid/high", respect_robots=False, max_bytes=100)).content
        assert client.max_bytes == 10

    async with fetcher(lambda request: httpx.Response(200, content=b"x" * 11)) as client:
        with pytest.raises(CrawlerNetworkError, match="size limit"):
            await client.fetch("https://synthetic.invalid/high", respect_robots=False, max_bytes=100)


async def test_call_cap_includes_redirect_bodies():
    paths = []

    def handler(request):
        paths.append(request.url.path)
        if request.url.path == "/first":
            return httpx.Response(302, content=b"1234", headers={"location": "/next"})
        return httpx.Response(200, content=b"5678")

    async with fetcher(handler) as client:
        with pytest.raises(CrawlerNetworkError, match="size limit") as caught:
            await client.fetch("https://synthetic.invalid/first", respect_robots=False, max_bytes=6)
    assert paths == ["/first", "/next"]
    assert caught.value.downloaded_bytes == 4
    assert caught.value.download_charge_bytes == 6


async def test_exact_redirect_cap_stops_before_next_request_and_default_stays_per_hop():
    paths = []

    def handler(request):
        paths.append(request.url.path)
        if request.url.path == "/first":
            return httpx.Response(302, content=b"1234567890", headers={"location": "/next"})
        return httpx.Response(200, content=b"1234567890")

    async with fetcher(handler) as client:
        with pytest.raises(CrawlerNetworkError, match="size limit") as caught:
            await client.fetch("https://synthetic.invalid/first", respect_robots=False, max_bytes=10)
        assert paths == ["/first"]
        assert caught.value.downloaded_bytes == caught.value.download_charge_bytes == 10
        paths.clear()
        result = await client.fetch("https://synthetic.invalid/first", respect_robots=False)
        assert paths == ["/first", "/next"]
        assert result.content == b"1234567890" and result.downloaded_bytes == 20


async def test_small_call_cap_keeps_robots_policy_and_address_checks():
    paths = []

    def handler(request):
        paths.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /blocked\n")
        return httpx.Response(200, content=b"ok")

    async with fetcher(handler) as client:
        result = await client.fetch("https://synthetic.invalid/allowed", max_bytes=2)
        assert result.content == b"ok" and result.downloaded_bytes == 2
        with pytest.raises(CrawlerNetworkError, match="disallows"):
            await client.fetch("https://synthetic.invalid/blocked", max_bytes=2)
        with pytest.raises(CrawlerNetworkError, match="scope"):
            await client.fetch("https://synthetic.invalid/outside", scope_prefix="https://synthetic.invalid/docs/",
                               max_bytes=2)
    assert paths == ["/robots.txt", "/allowed"]

    async def private_resolver(host, port):
        return ["127.0.0.1"]

    async with SafeFetcher(transport=httpx.MockTransport(handler), resolver=private_resolver) as client:
        with pytest.raises(CrawlerNetworkError, match="non-public"):
            await client.fetch("https://synthetic.invalid/allowed", max_bytes=2)
    assert paths == ["/robots.txt", "/allowed"]


async def test_partial_timeout_keeps_received_bytes():
    class SlowStream(Stream):
        async def __aiter__(self):
            yield b"123"
            await asyncio.sleep(10)

    stream = SlowStream([])
    async with fetcher(lambda request: httpx.Response(200, stream=stream), timeout=0.03) as client:
        with pytest.raises(CrawlerNetworkError, match="time limit") as caught:
            await client.fetch("https://synthetic.invalid/slow", respect_robots=False, max_bytes=4)
    assert stream.closed
    assert caught.value.downloaded_bytes == caught.value.download_charge_bytes == 3


@pytest.mark.parametrize("cap", [0, -1, True, 1.5, "5"])
async def test_invalid_call_cap_is_rejected_before_transport(cap):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200)

    async with fetcher(handler) as client:
        with pytest.raises(ValueError, match="download limit"):
            await client.fetch("https://synthetic.invalid/", max_bytes=cap)
    assert not calls


async def test_malformed_location_keeps_already_received_redirect_body():
    async with fetcher(lambda request: httpx.Response(
            302, content=b"123456", headers={"Location": "http://["})) as client:
        with pytest.raises(CrawlerNetworkError) as caught:
            await client.fetch("https://synthetic.invalid/first", respect_robots=False, max_bytes=10)
    assert caught.value.downloaded_bytes == caught.value.download_charge_bytes == 6
    assert "http://[" not in str(caught.value)
