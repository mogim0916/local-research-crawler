import httpx
import pytest

from local_crawler.network import SafeFetcher


async def public_resolver(host, port):
    return ["93.184.216.34"]


@pytest.mark.parametrize("value, kept", [
    (b'attachment; filename="guide.pdf"', True),
    (b'attachment; filename="' + "모집요강.pdf".encode("cp949") + b'"', True),
    (b"x" * 1024, True),
    (b"x" * 1025, False),
    (b"attachment; filename=bad\x00name.pdf", False),
    (b"attachment; filename=bad\x7fname.pdf", False),
    (b"attachment; filename=bad\r\nname.pdf", False),
])
async def test_fetch_preserves_only_safe_attachment_header_and_no_credentials(value, kept):
    def handler(request):
        return httpx.Response(200, content=b"body", headers=[
            (b"content-disposition", value), (b"etag", b"representation"),
            (b"set-cookie", b"secret=value"), (b"authorization", b"secret"),
            (b"www-authenticate", b"secret"),
        ])

    async with SafeFetcher(transport=httpx.MockTransport(handler), resolver=public_resolver,
                           interval=0) as fetcher:
        result = await fetcher.fetch("https://example.org/download", respect_robots=False)
    expected = {"etag": "representation"}
    if kept:
        # httpx applies a single selected header encoding, which is latin-1 for
        # these legacy CP949 bytes. Preserve it; filename decoding is separate.
        expected["content-disposition"] = value.decode("latin-1")
    assert result.headers == expected
