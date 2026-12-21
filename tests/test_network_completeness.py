from contextlib import aclosing

import httpx
import pytest

from local_crawler.config import Settings
from local_crawler.network import CrawlerNetworkError, PartialResponseError, SafeFetcher
from local_crawler.service import CrawlerService


URL = "https://example.test/article"
QUESTION = "해솔과학관의 개장 시간은 언제인가요?"
PREFIX = (
    "# 해솔과학관 개장 시간\n\n해솔과학관의 개장 시간은 매일 오전 9시입니다. "
    "입장 마감 후에는 입장이 불가능합니다. 어린이도 마찬가지입니다."
)
ARTICLE = PREFIX + " 단, 주말은 정기 휴관입니다."


async def resolve(host, port):
    assert host == "example.test"
    return ["93.184.216.34"]


@pytest.mark.parametrize("mode", ["research", "scrape"])
@pytest.mark.parametrize("code,headers", [
    (206, {}),
    (200, {"Content-Range": f"bytes 0-{len(PREFIX.encode()) - 1}/{len(ARTICLE.encode())}"}),
    (200, {"Content-Length": str(len(ARTICLE.encode()))}),
])
async def test_partial_refresh_preserves_weekend_exception(tmp_path, mode, code, headers):
    calls = []

    def respond(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        calls.append(request.url.path)
        if len(calls) == 1:
            return httpx.Response(200, headers={"content-type": "text/markdown"}, content=ARTICLE.encode())
        return httpx.Response(code, headers={"content-type": "text/markdown", **headers}, content=PREFIX.encode())

    settings = Settings(db_path=tmp_path / "archive.db", document_root=tmp_path / "inbox",
                        decisions_api="off", ddgs_search="off")
    fetcher = SafeFetcher(interval=0, resolver=resolve, transport=httpx.MockTransport(respond))
    async with aclosing(CrawlerService(settings, fetcher=fetcher, allow_local_files=False)) as service:
        await service.research_web(QUESTION, urls=[URL], ttl_hours=0)
        assert service.read_archive(URL)["markdown"] == ARTICLE
        if mode == "research":
            result = await service.research_web(QUESTION, urls=[URL], ttl_hours=0)
            assert not result["pages"] and not result["sections"]
        else:
            with pytest.raises(PartialResponseError) as error:
                await service.scrape_url(URL, ttl_hours=0)
            assert error.value.downloaded_bytes == error.value.download_charge_bytes == len(PREFIX.encode())
        assert calls == ["/article", "/article"]
        assert service.read_archive(URL)["markdown"] == ARTICLE


async def test_http_failure_with_range_keeps_status_and_redirect_accounting():
    def respond(request):
        if request.url.path == "/article":
            return httpx.Response(302, headers={"Location": "/next"}, content=b"move")
        return httpx.Response(416, headers={"Content-Range": "bytes */100"}, content=b"failed")

    async with SafeFetcher(interval=0, resolver=resolve, transport=httpx.MockTransport(respond)) as fetcher:
        with pytest.raises(CrawlerNetworkError, match="HTTP 416") as error:
            await fetcher.fetch(URL, respect_robots=False)
        assert error.value.status_code == 416
        assert error.value.downloaded_bytes == error.value.download_charge_bytes == len(b"movefailed")
