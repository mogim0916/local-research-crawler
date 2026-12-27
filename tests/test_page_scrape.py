"""The steps of one page read, through the real service with a mock network."""

import asyncio
import threading
import time

import httpx
import pytest

from local_crawler import extraction, html_state, page_source, service as service_module
from local_crawler.bibliography import CitationRegistry
from local_crawler.config import Settings
from local_crawler.crawl_contract import ReadOptions, ReadProblem
from local_crawler.errors import CrawlerError
from local_crawler.network import SafeFetcher
from local_crawler.page_reader import ServicePageReader
from local_crawler._capture_io import run_write
from local_crawler.page_scrape import ScrapeRequest
from local_crawler.render_contract import RenderOptions
from local_crawler.server import create_http_app
from local_crawler.service import CrawlerService

SITE = "https://site.example"
TOKEN = "synthetic-token-" * 3
TEXT = "<p>" + "도서관은 매일 아침 아홉 시에 문을 엽니다. " * 30 + "</p>"
PAGE = f"<html><head><title>안내</title></head><body><main><h1>이용 안내</h1>{TEXT}<a href='/next'>다음</a></main></body></html>"


def refresh(to):
    return f"<html><head><meta http-equiv=refresh content='0;url={to}'></head><body></body></html>"


@pytest.fixture
async def make(tmp_path):
    services = []

    def build(routes):
        def site(request):
            answer = routes.get(request.url.path)
            if request.url.path == "/robots.txt" or answer is None:
                return httpx.Response(404)
            mime, body = answer if isinstance(answer, tuple) else ("text/html; charset=utf-8", answer)
            return httpx.Response(200, headers={"content-type": mime} if mime else {},
                                  stream=httpx.ByteStream(body if isinstance(body, bytes) else body.encode()))

        async def public(host, port):
            return ["93.184.216.34"]

        settings = Settings(db_path=tmp_path / f"{len(services)}.db", document_root=tmp_path, browser_mode="off",
                            bearer_token=TOKEN)
        services.append(CrawlerService(settings, fetcher=SafeFetcher(
            transport=httpx.MockTransport(site), resolver=public, interval=0)))
        return services[-1]

    yield build
    for service in services:
        await service.aclose()


# ---- One parse ----

@pytest.mark.parametrize("read", [
    lambda service: service.scrape_url(SITE + "/a"),
    lambda service: service.scrape_url(SITE + "/a", mode="static"),
    lambda service: service.batch_scrape([SITE + "/a"]),
    lambda service: ServicePageReader(service).read(SITE + "/a", ReadOptions(html=True, raw_html=True)),
], ids=["auto", "static", "batch", "crawl"])
@pytest.mark.parametrize("body", [PAGE, "<title>짧은 글</title><p>오늘은 쉽니다.</p><script>go()</script>"], ids=["long", "short"])
async def test_every_read_parses_its_page_once(make, monkeypatch, read, body):
    parses, parse = [], html_state.parse_page

    def counted(*args, **options):
        parses.append(threading.current_thread() is threading.main_thread())
        return parse(*args, **options)

    for module in (html_state, page_source, extraction):
        monkeypatch.setattr(module, "parse_page", counted)
    await read(make({"/a": body}))
    assert parses == [False]


# ---- Results ----

@pytest.mark.parametrize(("path", "answer", "title"), [
    ("/files/공지 사항.txt", ("text/plain; charset=utf-8", "관람 안내\n월요일은 쉽니다."), "%EA%B3%B5%EC%A7%80%20%EC%82%AC%ED%95%AD.txt"),
    ("/", ("text/plain", "plain words of a site"), SITE + "/"),
])
async def test_plain_text_is_named_like_other_pages_without_a_title(make, path, answer, title):
    page = await make({path: answer}).scrape_url(SITE + path)
    assert page["title"] == title and page["title_provenance"] == "url_filename_fallback"


async def test_an_empty_page_behind_a_refresh_still_gives_its_own_links(make):
    reader = ServicePageReader(make({"/a": refresh("/menu"), "/menu": "<nav><a href='/one'>1</a><a href='/two'>2</a></nav>"}))
    with pytest.raises(ReadProblem) as problem:
        await reader.read(SITE + "/a", ReadOptions())
    assert problem.value.code == "empty" and problem.value.final_url == SITE + "/menu"
    assert problem.value.links == (SITE + "/one", SITE + "/two")


async def test_a_refresh_out_of_the_crawl_is_refused_before_it_is_asked(make):
    class Scope:
        def reason(self, url):
            return "outside" if "/private" in url else None

    service = make({"/a": refresh("/private"), "/private": PAGE})
    with pytest.raises(ReadProblem) as problem:
        await ServicePageReader(service).read(SITE + "/a", ReadOptions(), scope=Scope())
    assert problem.value.code == "out_of_scope" and service.archive.get_stored(SITE + "/a", 10**12) is None


@pytest.mark.parametrize("fields", [
    {"mode": "fast"}, {"ttl_hours": 721}, {"pages": "1", "chapters": "1"}, {"scope_prefix": SITE + "/other/"},
    {"render_options": {"mobile": True}}, {"render_options": RenderOptions(), "document_only": True},
    {"capture_only_fetcher": object(), "mode": "auto"}, {"capture_only_fetcher": object(), "include_source_images": True},
    {"allow_visual_only": True}, {"mode": "dynamic"},
])
async def test_arguments_that_do_not_go_together_are_refused_without_a_request(make, fields):
    service = make({})
    service.fetcher.fetch = None        # a request would fail in another way
    with pytest.raises(ValueError):
        ScrapeRequest(**{"url": SITE + "/a", "mode": "static", "ttl_hours": 0} | fields).checked_url(service)


# ---- Threads ----

async def test_an_8_mb_page_is_fetched_described_and_saved_beside_other_requests(make, monkeypatch):
    """Everything but the extractor, whose own long C calls hold the interpreter: here it only hands over the text."""
    sentences = "도서관은 매일 아침 아홉 시에 문을 엽니다. 일요일은 쉽니다. " * 500
    paragraphs = [f"{n} {sentences}" for n in range(200)]
    body = "".join(f"<p>{text}</p>" for text in paragraphs).encode()
    assert len(body) > 8_000_000
    monkeypatch.setattr(service_module, "_html_page", lambda raw, url: {
        "title": "목록", "markdown": "\n\n".join(paragraphs), "engine": "synthetic", "links": [], "warnings": []})
    service, worst = make({"/big": body}), []
    transport = httpx.ASGITransport(create_http_app(service.settings, service))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000",
                                 headers={"authorization": f"Bearer {TOKEN}"}) as client:
        await client.get("/health")
        for _ in range(3):      # other programs may hold up one attempt, blocking work on the loop holds up all
            waits, reading = [], asyncio.create_task(service.scrape_url(SITE + "/big", mode="static", ttl_hours=0))
            while not reading.done():
                started = time.perf_counter()
                assert (await client.get("/health")).status_code == 200
                waits.append(time.perf_counter() - started)
                await asyncio.sleep(0.01)
            assert (await reading)["content_chars"] > 3_000_000 and len(waits) > 10
            worst.append(max(waits))
            if worst[-1] < 0.3:
                return
    pytest.fail(f"Another request waited {worst} seconds.")


async def test_a_save_that_has_begun_is_waited_for_when_the_reader_gives_up(make, monkeypatch):
    service = make({"/a": PAGE})
    begun, release, save = threading.Event(), threading.Event(), service._save_capture

    def slow(page, *, fetched_at):
        begun.set()
        assert release.wait(10)
        return save(page, fetched_at=fetched_at)

    monkeypatch.setattr(service, "_save_capture", slow)
    reading = asyncio.create_task(service.scrape_url(SITE + "/a"))
    assert await asyncio.to_thread(begun.wait, 10)
    reading.cancel()
    await asyncio.sleep(0.05)
    assert not reading.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await reading
    assert service.archive.get_stored(SITE + "/a", 10**12)["title"] == "이용 안내"


async def test_a_write_cancelled_before_it_starts_never_runs(monkeypatch):
    queue, ran = [], []

    async def queued(function):
        queue.append(function)
        await asyncio.Event().wait()

    monkeypatch.setattr(asyncio, "to_thread", queued)
    writing = asyncio.create_task(run_write(ran.append, "late"))
    await asyncio.sleep(0.01)
    writing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(writing, 1)
    queue[0]()
    assert ran == []


async def test_a_failed_write_is_the_callers_error():
    def fail():
        raise CrawlerError("disk", code="unsupported")

    with pytest.raises(CrawlerError, match="disk"):
        await run_write(fail)


def test_pages_are_linked_while_searches_add_records():
    registry, failures, done = CitationRegistry(), [], threading.Event()
    rows = [{"title": f"글 {n}", "url": f"{SITE}/{n % 400}", "year": 2000 + n % 2} for n in range(3000)]

    def link():
        try:
            while not done.is_set():
                for n in range(0, 400, 7):
                    registry.link({"url": SITE + "/a", "final_url": f"{SITE}/{n}", "markdown": "x"}, None, "unlinked")
        except Exception as exc:
            failures.append(exc)

    threads = [threading.Thread(target=link) for _ in range(3)]
    for thread in threads:
        thread.start()
    for start in range(0, len(rows), 50):
        registry.remember(rows[start:start + 50])
    done.set()
    for thread in threads:
        thread.join(10)
    assert not failures and len(registry) == 256


async def test_unexpected_signed_render_is_a_non_retryable_login_error(make, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    service = make({})
    url = SITE + "/members"
    rendered = SimpleNamespace(sign_in={"cookies": ["private-marker"]}, html=b"private-marker")
    monkeypatch.setattr(service.browser, "enabled", True)
    monkeypatch.setattr(service.browser, "render", AsyncMock(return_value=rendered))
    with pytest.raises(CrawlerError) as first:
        await service.scrape_url(url, mode="dynamic")
    with pytest.raises(ReadProblem) as second:
        await ServicePageReader(service).read(url, ReadOptions(mode="dynamic"))
    assert first.value.error_code == "login_required"
    assert second.value.code == "login" and not second.value.retryable
    assert "private-marker" not in repr((first.value, second.value))
    assert service.archive.get(url, 1000) is None
