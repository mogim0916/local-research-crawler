"""Stop discovery after its aggregate response budget is exhausted."""
import pytest
import httpx

from local_crawler import devdocs
from local_crawler.network import CrawlerNetworkError, FetchResult, SafeFetcher


async def test_malformed_redirects_consume_budget_before_further_requests(monkeypatch):
    monkeypatch.setattr(devdocs, 'MAX_DISCOVERY_BYTES', 10)
    requests = []

    async def resolver(host, port):
        return ['93.184.216.34']

    def handler(request):
        if request.url.path == '/robots.txt':
            return httpx.Response(404)
        requests.append(request.url.path)
        return httpx.Response(302, content=b'123456', headers={'Location': 'http://['})

    async with SafeFetcher(transport=httpx.MockTransport(handler), resolver=resolver,
                           interval=0, max_bytes=10) as client:
        budget = devdocs._Budget(client)
        scope = 'https://synthetic.invalid/'
        for name in ('first', 'second', 'third'):
            with pytest.raises(ValueError):
                await budget.fetch(scope + name, scope, discovery=True)
    assert requests == ['/first', '/second']
    assert budget.bytes == 10 and budget.downloaded_bytes == 6 and budget.estimated_bytes == 4


@pytest.mark.parametrize('response_size', [5, 6])
async def test_no_more_downloads_after_exact_or_exceeded_budget(monkeypatch, response_size):
    monkeypatch.setattr(devdocs, 'MAX_DISCOVERY_BYTES', 10)

    class Fetcher:
        calls = 0

        async def fetch(self, url, **kwargs):
            self.calls += 1
            return FetchResult(url, b'x' * response_size, 'application/xml', 200)

    fetcher = Fetcher()
    budget = devdocs._Budget(fetcher)
    scope = 'https://synthetic.invalid/'
    await budget.fetch(scope + 'first.xml', scope, discovery=True)
    if response_size == 6:
        with pytest.raises(ValueError, match='discovery_byte_limit'):
            await budget.fetch(scope + 'second.xml', scope, discovery=True)
    else:
        await budget.fetch(scope + 'second.xml', scope, discovery=True)
    count = fetcher.calls
    with pytest.raises(ValueError, match='discovery_byte_limit'):
        await budget.fetch(scope + 'third.xml', scope, discovery=True)
    assert fetcher.calls == count == 2
    assert budget.discovery_requests == count


async def test_rejected_response_bytes_are_not_free_discovery_downloads(monkeypatch):
    monkeypatch.setattr(devdocs, 'MAX_DISCOVERY_BYTES', 10)

    class Fetcher:
        calls = 0

        async def fetch(self, url, **kwargs):
            self.calls += 1
            return FetchResult(url, b'x' * 10, 'application/xml', 200)

    fetcher = Fetcher()
    budget = devdocs._Budget(fetcher)
    scope = 'https://synthetic.invalid/'
    with pytest.raises(ValueError, match='too_large'):
        await budget.fetch(scope + 'first.xml', scope, discovery=True, limit=5)
    with pytest.raises(ValueError, match='discovery_byte_limit'):
        await budget.fetch(scope + 'second.xml', scope, discovery=True)
    assert budget.bytes == 10 and fetcher.calls == 1


async def test_remaining_bytes_are_forwarded_and_item_limit_narrows_them(monkeypatch):
    monkeypatch.setattr(devdocs, 'MAX_DISCOVERY_BYTES', 10)

    class Fetcher:
        caps = []

        async def fetch(self, url, **kwargs):
            self.caps.append(kwargs.get('max_bytes'))
            return FetchResult(url, b'x' * 4, 'application/xml', 200)

    fetcher = Fetcher()
    budget = devdocs._Budget(fetcher)
    scope = 'https://synthetic.invalid/'
    await budget.fetch(scope + 'first', scope, discovery=True, limit=5)
    await budget.fetch(scope + 'second', scope, discovery=True, limit=20)
    assert fetcher.caps == [5, 6]


async def test_unknown_size_failure_is_charged_and_stops_next_request(monkeypatch):
    monkeypatch.setattr(devdocs, 'MAX_DISCOVERY_BYTES', 10)

    class Fetcher:
        calls = 0

        async def fetch(self, url, **kwargs):
            self.calls += 1
            raise CrawlerNetworkError('Response exceeds download size limit.', code='too_large')

    fetcher = Fetcher()
    budget = devdocs._Budget(fetcher)
    scope = 'https://synthetic.invalid/'
    with pytest.raises(ValueError, match='size limit'):
        await budget.fetch(scope + 'first', scope, discovery=True)
    with pytest.raises(ValueError, match='discovery_byte_limit'):
        await budget.fetch(scope + 'second', scope, discovery=True)
    assert fetcher.calls == 1 and budget.bytes == 10
    assert budget.downloaded_bytes == 0 and budget.estimated_bytes == 10


async def test_partial_http_error_consumes_actual_received_bytes(monkeypatch):
    monkeypatch.setattr(devdocs, 'MAX_DISCOVERY_BYTES', 4)
    calls = []

    class BrokenStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'1234'
            raise httpx.ReadError('synthetic disconnect')

    async def resolver(host, port):
        return ['93.184.216.34']

    def handler(request):
        if request.url.path == '/robots.txt':
            return httpx.Response(404)
        calls.append(request.url.path)
        return httpx.Response(200, stream=BrokenStream())

    async with SafeFetcher(transport=httpx.MockTransport(handler), resolver=resolver, interval=0) as fetcher:
        budget = devdocs._Budget(fetcher)
        scope = 'https://synthetic.invalid/'
        with pytest.raises(CrawlerNetworkError, match='HTTP request failed'):
            await budget.fetch(scope + 'first', scope, discovery=True)
        with pytest.raises(ValueError, match='discovery_byte_limit'):
            await budget.fetch(scope + 'second', scope, discovery=True)
    assert calls == ['/first'] and budget.bytes == budget.downloaded_bytes == 4
    assert budget.estimated_bytes == 0


async def test_remaining_cap_rejects_declared_size_without_reading_body(monkeypatch):
    monkeypatch.setattr(devdocs, 'MAX_DISCOVERY_BYTES', 10)
    paths = []

    class UnreadStream(httpx.AsyncByteStream):
        read = False
        closed = False

        async def __aiter__(self):
            self.read = True
            yield b'123456'

        async def aclose(self):
            self.closed = True

    stream = UnreadStream()

    async def resolver(host, port):
        return ['93.184.216.34']

    def handler(request):
        if request.url.path == '/robots.txt':
            return httpx.Response(404)
        paths.append(request.url.path)
        if request.url.path == '/first':
            return httpx.Response(200, content=b'1234567')
        return httpx.Response(200, headers={'content-length': '6'}, stream=stream)

    async with SafeFetcher(transport=httpx.MockTransport(handler), resolver=resolver, interval=0) as fetcher:
        budget = devdocs._Budget(fetcher)
        scope = 'https://synthetic.invalid/'
        await budget.fetch(scope + 'first', scope, discovery=True)
        with pytest.raises(CrawlerNetworkError, match='size limit'):
            await budget.fetch(scope + 'second', scope, discovery=True)
        with pytest.raises(ValueError, match='discovery_byte_limit'):
            await budget.fetch(scope + 'third', scope, discovery=True)
    assert paths == ['/first', '/second'] and not stream.read and stream.closed
    assert budget.bytes == 10 and budget.downloaded_bytes == 7 and budget.estimated_bytes == 3


async def test_http_denial_body_consumes_discovery_budget(monkeypatch):
    monkeypatch.setattr(devdocs, 'MAX_DISCOVERY_BYTES', 5)
    paths = []

    async def resolver(host, port):
        return ['93.184.216.34']

    def handler(request):
        if request.url.path == '/robots.txt':
            return httpx.Response(404)
        paths.append(request.url.path)
        return httpx.Response(403, content=b'12345')

    async with SafeFetcher(transport=httpx.MockTransport(handler), resolver=resolver, interval=0) as fetcher:
        budget = devdocs._Budget(fetcher)
        scope = 'https://synthetic.invalid/'
        with pytest.raises(CrawlerNetworkError, match='HTTP 403'):
            await budget.fetch(scope + 'first', scope, discovery=True)
        with pytest.raises(ValueError, match='discovery_byte_limit'):
            await budget.fetch(scope + 'second', scope, discovery=True)
    assert paths == ['/first'] and budget.bytes == budget.downloaded_bytes == 5
