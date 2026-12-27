"""The crawl engine on its real parts: jobs database, locks, saved copies, page reader and test site."""

from __future__ import annotations

import asyncio
import time

import httpx
import pytest
from starlette.testclient import TestClient

from crawl_site.adapter import open_test_hosts
from crawl_site.site import HOSTS, CrawlSite
from local_crawler.config import Settings
from local_crawler.crawl_contract import ACTIVE, CrawlRequest, ReadOptions, ReadProblem
from local_crawler.crawl_dedupe import PageUrlPolicy
from local_crawler.crawl_engine import CrawlEngine
from local_crawler.crawl_manager import JobLocks, SavedCopies, SiteMaps, create_manager
from local_crawler.job_store import JobStoreClosedError, SQLiteJobStore
from local_crawler.network import SafeFetcher
from local_crawler.page_reader import ServicePageReader
from local_crawler.request_policy import CRAWL_PARALLEL, RequestPolicy
from local_crawler.service import CrawlerService
from test_crawl_engine import FakeJobStore, FakePolicy, FakeReader, SimClock, _page

STATIC = ReadOptions(mode="static")


@pytest.fixture(scope="module")
def site():
    with CrawlSite(5, 200, crawl_delay=0.0) as running:
        yield running


def settings_for(folder, **values) -> Settings:
    return Settings(db_path=folder / "archive.db", document_root=folder / "inbox", browser_mode="off",
                    crawl_interval_ms=1, **values)


def service_for(site, folder) -> CrawlerService:
    service = CrawlerService(settings_for(folder), allow_local_files=False)
    open_test_hosts(service, {host: "127.0.0.1" for host in HOSTS}, site.port)
    return service


async def finished(manager, job_id, seconds=60):
    async with asyncio.timeout(seconds):
        while (job := await manager.wait(job_id, 2)).status in ACTIVE:
            pass
    return job


async def documents(manager, job_id):
    found, after = [], 0
    while after is not None:
        page = await manager.results(job_id, after=after, limit=100)
        found += page.documents
        after = page.next_after
    return found


def test_only_one_process_holds_a_job(tmp_path):
    first, second = JobLocks(tmp_path / "locks"), JobLocks(tmp_path / "locks")
    job = "0f0f-01"
    assert first.acquire(job) and first.acquire(job)
    assert not second.acquire(job)
    first.release(job)
    assert second.acquire(job)
    assert not first.acquire("../outside")
    second.release(job)
    first.acquire("abc")
    first.sweep(lambda: {job})
    assert {path.stem for path in (tmp_path / "locks").iterdir()} == {job, "abc"}     # held or known
    first.release("abc")
    first.sweep(lambda: {job})
    assert {path.stem for path in (tmp_path / "locks").iterdir()} == {job}


def test_resume_frees_the_leases_of_a_dead_process(tmp_path):
    clock = [1000.0]
    store = SQLiteJobStore(tmp_path / "jobs.db", clock=lambda: clock[0])
    job = store.create("batch", {}, ttl_seconds=100, max_pages=10)
    store.add(job.id, [("https://a.example/", "a", 0)])
    assert store.lease(job.id, owner="dead", limit=1, seconds=500)[0].attempts == 1
    assert store.lease(job.id, owner="new", limit=1, seconds=500) == []
    assert store.pause(job.id) and store.get(job.id).status == "paused"
    assert store.lease(job.id, owner="new", limit=1, seconds=500) == []
    assert store.resume(job.id)
    (task,) = store.lease(job.id, owner="new", limit=1, seconds=500)
    assert task.attempts == 1           # the interrupted attempt does not count
    clock[0] += 90
    assert store.complete(task, {"markdown": "x", "metadata": {}})
    assert store.finish(job.id, "completed")
    assert not store.resume(job.id) and not store.pause(job.id)
    assert store.get(job.id).expires_at >= clock[0] + 100     # results stay a full TTL after the end


async def test_resume_releases_lock_if_job_expires_between_list_and_lock(tmp_path, monkeypatch):
    clock = SimClock()
    store = FakeJobStore(clock)
    job = store.create("crawl", {}, ttl_seconds=60, max_pages=10)
    locks = JobLocks(tmp_path)
    engine = CrawlEngine(store, FakeReader(clock, None), locks=locks)
    monkeypatch.setattr(store, "get", lambda job_id: None)
    try:
        assert await engine.resume_interrupted() == 0
        other = JobLocks(tmp_path)
        try:
            assert other.acquire(job.id)
        finally:
            other.release(job.id)
    finally:
        await engine.aclose()
        locks.release(job.id)


async def test_bad_extraction_options_do_not_leave_an_active_job():
    clock = SimClock()
    store = FakeJobStore(clock)
    engine = CrawlEngine(store, FakeReader(clock, None), policy_factory=FakePolicy)
    try:
        with pytest.raises(ValueError):
            await engine.start(CrawlRequest("batch", ("https://example.com/",), read=ReadOptions(keep_tree=True)))
        assert await engine.active() == []
        from local_crawler.api_v2 import _V2APIError

        with pytest.raises(_V2APIError):
            await engine.start(CrawlRequest(
                "batch", ("https://example.com/",), read=ReadOptions(keep_tree=True),
                extra={"scrapeOptions": {"formats": [{"type": "no_such_format"}]}},
            ))
        assert await engine.active() == []
    finally:
        await engine.aclose()


async def test_factory_manager_releases_only_its_own_store_on_shutdown(tmp_path):
    service = CrawlerService(settings_for(tmp_path), allow_local_files=False)
    try:
        manager = create_manager(service.settings, service)
        assert await manager.recent(1) == []
        await manager.aclose()
        await manager.aclose()
        with pytest.raises(JobStoreClosedError):
            manager._store.list()
        # A caller-supplied store may be shared by another manager or handed on after shutdown.
        with SQLiteJobStore(service.settings.crawl_jobs_path) as borrowed:
            engine = CrawlEngine(borrowed, ServicePageReader(service))
            await engine.aclose()
            assert borrowed.list() == []
    finally:
        await service.aclose()


async def test_two_servers_share_jobs_and_the_second_takes_over(site, tmp_path):
    request = CrawlRequest("crawl", (site.url("/ko/"),), limit=40, read=STATIC)
    one, two = service_for(site, tmp_path), service_for(site, tmp_path)
    first, second = create_manager(one.settings, one), create_manager(two.settings, two)
    try:
        job = await first.start(request)
        assert await second.resume_interrupted() == 0       # the first server is running it
        assert [each.id for each in await second.recent(10)] == [job.id]
        async with asyncio.timeout(30):
            while not (await first.status(job.id)).counts.completed:
                await asyncio.sleep(0.01)
        await first.aclose()
        assert await second.resume_interrupted(job.id) == 1
        assert (await finished(second, job.id)).status == "completed"
        urls = [doc["metadata"]["sourceURL"] for doc in await documents(second, job.id)]
        assert len(urls) == len(set(urls)) >= 38
    finally:
        await first.aclose()
        await second.aclose()
        await one.aclose()
        await two.aclose()


async def test_crawl_from_silent_http_origin_discovers_relative_https_links(tmp_path):
    sent = []

    async def resolve(host, port):
        return ["93.184.216.34"]

    def reply(request):
        sent.append((request.url.scheme, request.url.path))
        if request.url.scheme == "http":
            raise httpx.ConnectError("refused")
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /docs/private")
        body = ("<p>이 자료에서는 지구의 자전과 공전을 설명합니다.</p>" * 10 +
                "<a href='moon'>달</a><a href='private'>비공개</a>" if request.url.path == "/docs/"
                else "<p>달의 위상은 태양과 달과 지구가 이루는 각에 따라 달라집니다.</p>" * 10)
        return httpx.Response(200, text=f"<article>{body}</article>", headers={"Content-Type": "text/html"})

    fetcher = SafeFetcher(interval=0, transport=httpx.MockTransport(reply), resolver=resolve)
    service = CrawlerService(settings_for(tmp_path), fetcher=fetcher)
    manager = create_manager(service.settings, service)
    try:
        start = "http://library.example/docs/"
        job = await manager.start(CrawlRequest("crawl", (start,), limit=4, sitemap="skip", read=STATIC))
        assert (await finished(manager, job.id, 10)).status == "completed"
        docs = await documents(manager, job.id)
        assert {doc["metadata"]["url"] for doc in docs} == {
            "https://library.example/docs/", "https://library.example/docs/moon"}
        assert sent == [("http", "/robots.txt"), ("https", "/robots.txt"),
                        ("https", "/docs/"), ("https", "/docs/moon")]
    finally:
        await manager.aclose()
        await service.aclose()


async def test_incremental_crawl_reuses_pages_saved_by_the_last_one(site, tmp_path):
    service = service_for(site, tmp_path)
    manager = create_manager(service.settings, service)
    try:
        request = CrawlRequest("crawl", (site.url("/ko/"),), limit=15, sitemap="skip", read=STATIC)
        first = await manager.start(request)
        await finished(manager, first.id)
        saved = SavedCopies(service.archive)
        url = site.url("/ko/")
        facts = saved.validators(url)
        assert facts is not None and facts.fetched_at and time.time() - facts.fetched_at < 120
        copy = saved.document(facts.content_sha256)
        assert copy["links"] and copy["markdown"] and saved.document("0" * 64) is None
        assert saved.validators(site.url("/never-read")) is None
        again = await manager.start(CrawlRequest("crawl", (url,), limit=15, sitemap="skip", read=STATIC,
                                                 incremental=True))
        assert (await finished(manager, again.id)).status == "completed"
        states = {doc.get("changeStatus") for doc in await documents(manager, again.id)}
        assert states <= {"same", "new"} and "same" in states
    finally:
        await manager.aclose()
        await service.aclose()


async def test_links_of_a_page_without_text_are_followed():
    clock = SimClock()
    store = FakeJobStore(clock)

    def handler(url, options, scope, validators):
        if url.endswith("/menu"):
            raise ReadProblem("no text", code="empty", links=("https://example.com/inner",), final_url=url)
        if url.endswith("/closed"):
            raise ReadProblem("no text", code="empty", links=("https://example.com/hidden",), final_url=url,
                              robots_directives=frozenset({"nofollow"}))
        return _page(url, markdown=f"Text {url}", links=("https://example.com/menu", "https://example.com/closed"))

    reader = FakeReader(clock, handler)
    engine = CrawlEngine(store, reader, policy_factory=FakePolicy, clock=clock, sleep=clock.sleep)
    job = await engine.start(CrawlRequest("crawl", ("https://example.com/",), sitemap="skip"))
    await clock.run_until(lambda: store.get(job.id).status not in ACTIVE)
    assert reader.calls_by_url["https://example.com/inner"] == 1
    assert reader.calls_by_url["https://example.com/hidden"] == 0
    assert {error.code for error in store.errors(job.id)} == {"empty"}
    await engine.aclose()


async def test_a_sitemap_cut_short_is_read_again_and_a_finished_one_is_not():
    clock = SimClock()
    store = FakeJobStore(clock)
    calls = []

    async def endless(origin):
        calls.append("cut")
        await clock.sleep(1e6)

    async def quick(origin):
        calls.append("done")
        return [{"url": "https://example.com/listed"}], []

    def engine(sitemap):
        return CrawlEngine(store, FakeReader(clock, lambda u, o, s, v: _page(u, markdown=u)),
                           policy_factory=FakePolicy, sitemap_fetch=sitemap, clock=clock, sleep=clock.sleep)

    first = engine(endless)
    job = await first.start(CrawlRequest("crawl", ("https://example.com/",)))
    await clock.settle()
    await first.aclose()
    second = engine(quick)
    assert await second.resume_interrupted() == 1
    await clock.run_until(lambda: store.get(job.id).status not in ACTIVE)
    assert calls == ["cut", "done"]
    assert "https://example.com/listed" in {d["metadata"]["sourceURL"] for d in store.results(job.id).documents}
    await second.aclose()


async def test_pages_stored_after_the_last_snapshot_are_still_known(tmp_path):
    """A kill between two snapshots must not let the same text be stored twice."""
    text = "The same long paragraph about crawling a site and never keeping it twice. " * 5
    request = CrawlRequest("crawl", ("https://example.com/",), sitemap="skip")
    store = SQLiteJobStore(tmp_path / "jobs.db")
    job = store.create("crawl", request.to_json(), ttl_seconds=3600, max_pages=100)
    store.add(job.id, [("https://example.com/", "https://example.com/", 0),
                       ("https://example.com/copy", "https://example.com/copy", 1)])
    (task,) = store.lease(job.id, owner="dead", limit=1, seconds=900)
    store.complete(task, {"markdown": text, "links": ["https://example.com/copy"],
                          "metadata": {"sourceURL": task.url, "url": task.url, "statusCode": 200, "title": "T"}})
    reader = FakeReader(SimClock(), lambda u, o, s, v: _page(u, markdown=text, title="T"))
    engine = CrawlEngine(store, reader, policy_factory=lambda _: PageUrlPolicy())
    try:
        assert await engine.resume_interrupted() == 1
        record = await finished(engine, job.id, 20)
        assert (record.counts.completed, record.counts.skipped) == (1, 1)
    finally:
        await engine.aclose()


async def test_crawl_pace_overlaps_requests_but_keeps_crawl_delay():
    starts, running, peak = [], 0, 0

    async def handler(request):
        nonlocal running, peak
        if request.url.path == "/robots.txt":
            slow = request.headers["host"] == "slow.example"
            return httpx.Response(200, text="User-agent: *\nCrawl-delay: 0.2\n" if slow else "")
        starts.append((request.headers["host"], time.monotonic()))
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.15)
        running -= 1
        return httpx.Response(200, headers={"content-type": "text/plain"}, text="ok")

    async def resolver(host, port):
        return ["93.184.216.34"]

    async def read_three(host, policy=None):
        starts.clear()
        await asyncio.gather(*(fetcher.fetch(f"https://{host}/{i}", policy=policy) for i in range(3)))
        times = [at for _, at in starts]
        return min(b - a for a, b in zip(times, times[1:]))

    fetcher = SafeFetcher(interval=0.3, resolver=resolver, transport=httpx.MockTransport(handler))
    async with fetcher:
        assert await read_three("plain.example") >= 0.29 and peak == 1
        crawl = RequestPolicy(interval=0.05, parallel=CRAWL_PARALLEL)       # the Windows clock counts in steps of about 16 ms
        assert 0.03 <= await read_three("plain.example", crawl) < 0.14 and peak > 1
        assert await read_three("slow.example", crawl) >= 0.19
        peak = 0
        assert await read_three("plain.example") >= 0.29 and peak == 1


async def test_a_slow_robots_file_takes_its_time_from_the_sitemaps():
    class Fetcher:
        async def robots_rules(self, origin, *, policy=None):
            await asyncio.sleep(0.5)
            return None, ["https://example.com/a.xml"]

        async def fetch(self, url, *, policy=None):
            await asyncio.sleep(30)

    started = time.monotonic()
    entries, warnings = await SiteMaps(Fetcher())("https://example.com/", timeout_seconds=1.6)
    assert entries == [] and warnings and time.monotonic() - started < 1.9


def test_v2_needs_the_same_token_and_takes_long_url_lists(tmp_path):
    from local_crawler.server import create_http_app

    settings = settings_for(tmp_path, bearer_token="t" * 40)
    service = CrawlerService(settings, allow_local_files=False)
    manager = create_manager(settings, service)
    many = {"urls": [f"https://example.com/{'x' * 60}/{i}" for i in range(1500)]}
    with TestClient(create_http_app(settings, service, manager=manager), base_url="http://127.0.0.1") as client:
        auth = {"Authorization": "Bearer " + "t" * 40}
        assert client.get("/v2/crawl/active").status_code == 401
        assert client.get("/v2/crawl/active", headers=auth).json()["success"] is True
        assert client.post("/v2/scrape", json={"url": "http://127.0.0.1/"}, headers=auth).status_code != 200
        assert client.post("/v2/batch/scrape", json=many).status_code == 401
        assert client.post("/api/search", json=many, headers=auth).status_code == 413
        started = client.post("/v2/batch/scrape", json=many, headers=auth)
        assert started.status_code == 200, started.text[:300]
        assert client.delete(f"/v2/batch/scrape/{started.json()['id']}", headers=auth).status_code == 200


async def test_reader_marks_a_response_without_a_body_as_empty(site, tmp_path):
    service = service_for(site, tmp_path)
    try:
        with pytest.raises(ReadProblem) as caught:
            await ServicePageReader(service).read(site.url("/empty"), STATIC)
        assert caught.value.code == "empty"
    finally:
        await service.aclose()
