"""Documents larger than a page may be: what the first bytes decide, the limits that stay, and how many at once."""

import asyncio
import gzip
import io
import zipfile

import httpx
import pytest

from local_crawler.config import MIB, Settings
from local_crawler.network import CrawlerNetworkError, HTTPBudget, SafeFetcher, allow_large_documents
from local_crawler.request_policy import RequestPolicy
from local_crawler.service import CrawlerService
from pdf_factory import make_text_pdf

URL = "https://files.example/thing"
PAGE, DOCUMENT = 20_000, 60_000


class Body(httpx.AsyncByteStream):
    def __init__(self, content, step=1000):
        self.parts = [content[at:at + step] for at in range(0, len(content), step)]
        self.sent = 0

    async def __aiter__(self):
        for part in self.parts:
            self.sent += len(part)
            yield part


async def public(host, port):
    return ["93.184.216.34"]


def package(first, size):
    """A ZIP file whose first member has this name."""
    made = io.BytesIO()
    with zipfile.ZipFile(made, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr(first, b"a" * size)
    return made.getvalue()


PDF = b"%PDF-1.7\n" + b"1 0 obj\n" * 5000
OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 40_000


async def get(content, headers=None, url=URL, limit=DOCUMENT, policy=None, **options):
    """The answer (or the error), the body as it was sent, and how often room for a document was asked."""
    body, asked = Body(content), []

    async def room():
        asked.append(1)
        return limit

    fetcher = SafeFetcher(transport=httpx.MockTransport(lambda _: httpx.Response(200, headers=headers or {}, stream=body)),
                          resolver=public, interval=0, max_bytes=PAGE)
    async with fetcher:
        with allow_large_documents(room):
            try:
                answer = await fetcher.fetch(url, respect_robots=False, policy=policy, **options)
            except CrawlerNetworkError as exc:
                answer = exc
    return answer, body, len(asked)


@pytest.mark.parametrize("content,headers,url", [
    (PDF, {}, URL),
    (PDF, {"content-type": "text/html"}, URL),                              # what arrives decides, not the header
    (PDF, {"content-length": str(len(PDF)), "content-type": "application/pdf"}, URL),
    (package("[Content_Types].xml", 40_000), {"content-type": "application/octet-stream"}, URL),
    (package("mimetype", 40_000), {}, URL),
    (OLE, {"content-type": "application/msword"}, URL),
    (OLE, {}, URL + ".hwp"),
    ("이름,수량\n".encode() + "사과,3\n".encode() * 4000, {"content-type": "text/csv"}, URL),
], ids=["pdf", "pdf called html", "declared pdf", "office", "epub or odf", "ole by type", "ole by name", "csv"])
async def test_a_document_may_be_larger_than_a_page(content, headers, url):
    answer, _, asked = await get(content, headers, url)
    assert not isinstance(answer, Exception), answer
    assert answer.content == content and asked == 1


@pytest.mark.parametrize("content,headers", [
    (b"<html><body>" + b"text " * 8000, {"content-type": "text/html"}),
    (b"<html><body>" + b"text " * 8000, {"content-type": "application/pdf"}),
    (b"<html><body>" + b"text " * 8000, {"content-type": "text/csv"}),
    (b"plain words " * 4000, {"content-type": "application/pdf"}),
    (b'{"a": "' + b"x" * 40_000 + b'"}', {"content-type": "application/json"}),
    (package("setup.exe", 40_000), {"content-type": "application/zip"}),
    (b"\x7fELF" + b"\0" * 40_000, {"content-type": "application/octet-stream"}),
], ids=["html", "html called pdf", "html called csv", "text called pdf", "json", "zip", "program"])
async def test_everything_else_keeps_the_limit_of_a_page(content, headers):
    answer, body, asked = await get(content, headers)
    assert isinstance(answer, CrawlerNetworkError) and answer.error_code == "too_large"
    assert asked == 0 and body.sent <= PAGE + 1000


async def test_a_declared_size_is_not_believed_but_a_page_stops_early():
    page = b"<html><body>" + b"text " * 8000
    answer, body, _ = await get(page, {"content-type": "text/html", "content-length": str(len(page))})
    assert answer.error_code == "too_large" and body.sent <= 5000     # not even the 20,000 bytes of a page
    small = b"%PDF-1.7 small"
    answer, _, asked = await get(small, {"content-length": "14"})
    assert answer.content == small and asked == 0


async def test_a_document_has_a_limit_too():
    content = b"%PDF-1.7\n" + b"0" * 90_000
    for headers in ({}, {"content-length": str(len(content))}):
        answer, body, asked = await get(content, headers)
        assert answer.error_code == "too_large" and asked == 1
        assert body.sent <= (DOCUMENT + 1000 if not headers else 6000)


async def test_a_compressed_document_is_bounded_by_what_it_unpacks_to():
    packed = gzip.compress(PDF, 0)
    answer, *_ = await get(packed, {"content-encoding": "gzip"})
    assert answer.content == PDF
    bomb = gzip.compress(b"%PDF-1.7\n" + b"0" * 5_000_000)
    answer, *_ = await get(bomb, {"content-encoding": "gzip"})
    assert isinstance(answer, CrawlerNetworkError)


async def test_the_caps_of_a_caller_and_its_budget_stay():
    answer, _, asked = await get(PDF, max_bytes=30_000)
    assert answer.error_code == "too_large" and asked == 0
    answer, body, _ = await get(PDF, policy=RequestPolicy(budget=HTTPBudget(max_requests=5, max_body_bytes=30_000)))
    assert isinstance(answer, CrawlerNetworkError) and body.sent <= 31_000


async def test_without_permission_nothing_grows():
    fetcher = SafeFetcher(transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=Body(PDF))),
                          resolver=public, interval=0, max_bytes=PAGE)
    async with fetcher:
        with pytest.raises(CrawlerNetworkError, match="size limit"):
            await fetcher.fetch(URL, respect_robots=False)


# ---- Through the service ----

BIG = make_text_pdf(2, lambda n: f"도서관 Large document page {n}".encode("ascii", "ignore").decode())
BIG = BIG[:9] + b"%" + b" " * (2 * MIB) + b"\n" + BIG[9:]         # a comment; the reader repairs the offsets


@pytest.fixture
async def service(tmp_path):
    def site(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, headers={"content-type": "application/pdf"}, stream=Body(BIG, 200_000))

    made = CrawlerService(Settings(db_path=tmp_path / "a.db", document_root=tmp_path, max_download_bytes=MIB),
                          fetcher=SafeFetcher(transport=httpx.MockTransport(site), resolver=public, interval=0,
                                              max_bytes=MIB))
    yield made
    await made.aclose()


async def test_the_service_reads_a_large_document_and_gives_its_place_back(service):
    answer = await service.parse_document("https://files.example/large.pdf")
    assert "Large document page 2" in answer["markdown"]
    assert service._large_sem._running == 0


async def test_large_documents_wait_for_each_other_and_a_cancelled_one_frees_its_place(service):
    await service._large_sem.acquire()
    await service._large_sem.acquire()
    waiting = asyncio.create_task(service.parse_document("https://files.example/large.pdf"))
    await asyncio.sleep(0.3)
    assert not waiting.done()
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    service._large_sem.release()
    assert "page 1" in (await service.parse_document("https://files.example/large.pdf"))["markdown"]
    service._large_sem.release()
    assert service._large_sem._running == 0


def test_the_document_limit_is_a_setting_never_below_that_of_a_page(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for name in ("CRAWLER_MAX_DOWNLOAD_MB", "CRAWLER_MAX_DOCUMENT_MB"):
        monkeypatch.delenv(name, raising=False)
    assert Settings.from_env().max_document_bytes == 50 * MIB
    monkeypatch.setenv("CRAWLER_MAX_DOCUMENT_MB", "20")
    assert Settings.from_env().max_document_bytes == 20 * MIB
    monkeypatch.setenv("CRAWLER_MAX_DOWNLOAD_MB", "30")
    assert Settings.from_env().max_document_bytes == 30 * MIB
    monkeypatch.setenv("CRAWLER_MAX_DOCUMENT_MB", "65")
    with pytest.raises(ValueError, match="CRAWLER_MAX_DOCUMENT_MB must be an integer from 1 to 64"):
        Settings.from_env()
