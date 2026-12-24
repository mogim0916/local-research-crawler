"""Stop discovery after its aggregate response budget is exhausted."""
import pytest
import httpx

from local_crawler.errors import error_code
from local_crawler.network import CrawlerNetworkError, FetchResult, SafeFetcher
from local_crawler.read_budget import ReadBudget


def discovery_budget(fetcher, max_bytes):
    return ReadBudget(fetcher, max_calls=8, max_bytes=max_bytes, call_limit='discovery_request_limit',
                      byte_limit='discovery_byte_limit')


async def test_malformed_redirects_consume_budget_before_further_requests():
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
        budget = discovery_budget(client, 10)
        scope = 'https://synthetic.invalid/'
        for name in ('first', 'second', 'third'):
            with pytest.raises(ValueError):
                await budget.fetch(scope + name, scope_prefix=scope)
    assert requests == ['/first', '/second']
    assert budget.charged == 10 and budget.received == 6 and budget.charged - budget.received == 4


@pytest.mark.parametrize('response_size', [5, 6])
async def test_no_more_downloads_after_exact_or_exceeded_budget(response_size):

    class Fetcher:
        calls = 0

        async def fetch(self, url, **kwargs):
            self.calls += 1
            return FetchResult(url, b'x' * response_size, 'application/xml', 200)

    fetcher = Fetcher()
    budget = discovery_budget(fetcher, 10)
    scope = 'https://synthetic.invalid/'
    await budget.fetch(scope + 'first.xml', scope_prefix=scope)
    if response_size == 6:
        with pytest.raises(ValueError) as spent:
            await budget.fetch(scope + 'second.xml', scope_prefix=scope)
        assert error_code(spent.value) == 'budget_exhausted' and budget.limits == ['discovery_byte_limit']
    else:
        await budget.fetch(scope + 'second.xml', scope_prefix=scope)
    count = fetcher.calls
    with pytest.raises(ValueError, match='discovery_byte_limit'):
        await budget.fetch(scope + 'third.xml', scope_prefix=scope)
    assert fetcher.calls == count == 2
    assert budget.calls == count


async def test_rejected_response_bytes_are_not_free_discovery_downloads():

    class Fetcher:
        calls = 0

        async def fetch(self, url, **kwargs):
            self.calls += 1
            return FetchResult(url, b'x' * 10, 'application/xml', 200)

    fetcher = Fetcher()
    budget = discovery_budget(fetcher, 10)
    scope = 'https://synthetic.invalid/'
    with pytest.raises(ValueError, match='too_large'):
        await budget.fetch(scope + 'first.xml', scope_prefix=scope, max_bytes=5)
    with pytest.raises(ValueError, match='discovery_byte_limit'):
        await budget.fetch(scope + 'second.xml', scope_prefix=scope)
    assert budget.charged == 10 and fetcher.calls == 1


async def test_remaining_bytes_are_forwarded_and_item_limit_narrows_them():

    class Fetcher:
        caps = []

        async def fetch(self, url, **kwargs):
            self.caps.append(kwargs.get('max_bytes'))
            return FetchResult(url, b'x' * 4, 'application/xml', 200)

    fetcher = Fetcher()
    budget = discovery_budget(fetcher, 10)
    scope = 'https://synthetic.invalid/'
    await budget.fetch(scope + 'first', scope_prefix=scope, max_bytes=5)
    await budget.fetch(scope + 'second', scope_prefix=scope, max_bytes=20)
    assert fetcher.caps == [5, 6]


async def test_unknown_size_failure_is_charged_and_stops_next_request():

    class Fetcher:
        calls = 0

        async def fetch(self, url, **kwargs):
            self.calls += 1
            raise CrawlerNetworkError('Response exceeds download size limit.', code='too_large')

    fetcher = Fetcher()
    budget = discovery_budget(fetcher, 10)
    scope = 'https://synthetic.invalid/'
    with pytest.raises(ValueError, match='size limit'):
        await budget.fetch(scope + 'first', scope_prefix=scope)
    with pytest.raises(ValueError, match='discovery_byte_limit'):
        await budget.fetch(scope + 'second', scope_prefix=scope)
    assert fetcher.calls == 1 and budget.charged == 10
    assert budget.received == 0 and budget.charged - budget.received == 10


async def test_partial_http_error_consumes_actual_received_bytes():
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
        budget = discovery_budget(fetcher, 4)
        scope = 'https://synthetic.invalid/'
        with pytest.raises(CrawlerNetworkError, match='HTTP request failed'):
            await budget.fetch(scope + 'first', scope_prefix=scope)
        with pytest.raises(ValueError, match='discovery_byte_limit'):
            await budget.fetch(scope + 'second', scope_prefix=scope)
    assert calls == ['/first'] and budget.charged == budget.received == 4
    assert budget.charged - budget.received == 0


async def test_remaining_cap_rejects_declared_size_without_reading_body():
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
        budget = discovery_budget(fetcher, 10)
        scope = 'https://synthetic.invalid/'
        await budget.fetch(scope + 'first', scope_prefix=scope)
        with pytest.raises(CrawlerNetworkError, match='size limit'):
            await budget.fetch(scope + 'second', scope_prefix=scope)
        with pytest.raises(ValueError, match='discovery_byte_limit'):
            await budget.fetch(scope + 'third', scope_prefix=scope)
    assert paths == ['/first', '/second'] and not stream.read and stream.closed
    assert budget.charged == 10 and budget.received == 7 and budget.charged - budget.received == 3


async def test_http_denial_body_consumes_discovery_budget():
    paths = []

    async def resolver(host, port):
        return ['93.184.216.34']

    def handler(request):
        if request.url.path == '/robots.txt':
            return httpx.Response(404)
        paths.append(request.url.path)
        return httpx.Response(403, content=b'12345')

    async with SafeFetcher(transport=httpx.MockTransport(handler), resolver=resolver, interval=0) as fetcher:
        budget = discovery_budget(fetcher, 5)
        scope = 'https://synthetic.invalid/'
        with pytest.raises(CrawlerNetworkError, match='HTTP 403'):
            await budget.fetch(scope + 'first', scope_prefix=scope)
        with pytest.raises(ValueError, match='discovery_byte_limit'):
            await budget.fetch(scope + 'second', scope_prefix=scope)
    assert paths == ['/first'] and budget.charged == budget.received == 5
