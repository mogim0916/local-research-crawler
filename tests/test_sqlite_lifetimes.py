"""Closing a server or a version must release the files even without cyclic collection."""
import asyncio
from contextlib import closing
import gc
from pathlib import Path
import sqlite3
import threading
from unittest.mock import AsyncMock

import httpx
import pytest

from local_crawler.archive import Archive
from local_crawler.config import Settings
from local_crawler.crawl_contract import PageRead
from local_crawler.desktop.archive_sync import ArchiveSync
from local_crawler.desktop.host import _backend_app
from local_crawler.desktop.identity import project_fingerprint
from local_crawler.desktop.library import LibraryStore
from local_crawler.model_provider import ModelProvider
from local_crawler.page_tools import pages
from local_crawler.service import CrawlerService
from local_crawler.webhooks import WebhookDispatcher, validate_webhook_config


@pytest.fixture
def connections(monkeypatch):
    opened = []
    connect = sqlite3.connect

    def track(*args, **kwargs):
        db = connect(*args, **kwargs)
        opened.append(db)
        return db

    monkeypatch.setattr(sqlite3, "connect", track)
    enabled = gc.isenabled()
    gc.disable()
    try:
        yield opened
    finally:
        if enabled:
            gc.enable()


def assert_closed(connections):
    assert connections
    for db in connections:
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            _ = db.in_transaction  # Works across threads, including on check_same_thread connections.


@pytest.mark.parametrize("kind", ["empty", "populated", "invalid"])
def test_archive_probe_releases_version(tmp_path, connections, kind):
    configured = tmp_path / "archive.db"
    library = LibraryStore(tmp_path / "state", configured, project_fingerprint(configured))
    _, folder = library.new_version()
    path = folder / "archive.db"
    if kind == "invalid":
        folder.mkdir()
        path.write_bytes(b"bad archive")
    else:
        with closing(Archive(path)) as archive:
            if kind == "populated":
                archive.save(dict(url="https://example.org/", title="기록", markdown="본문", engine="test"), fetched_at=1)
    connections.clear()
    if kind == "invalid":
        with pytest.raises(sqlite3.DatabaseError):
            ArchiveSync._has_data(path)
    else:
        assert ArchiveSync._has_data(path) is (kind == "populated")
    assert_closed(connections)
    folder.rename(folder.with_name("released"))


def test_webhook_releases_each_transaction(tmp_path, connections):
    path = tmp_path / "webhooks.db"
    config = validate_webhook_config({"url": "https://hooks.example.org/done"})
    sender = WebhookDispatcher(outbox_path=path)
    assert_closed(connections)
    assert sender.enqueue(kind="crawl", event="completed", job_id="done", config=config, success=True)
    assert_closed(connections)

    async def resolve(host, port):
        return ["93.184.216.34"]

    async def deliver():
        dispatcher = WebhookDispatcher(
            outbox_path=path, resolver=resolve,
            transport=httpx.MockTransport(lambda request: httpx.Response(200)), retry_delays=(),
        )
        try:
            assert dispatcher.replay_pending() == 1
            assert_closed(connections)
            assert await dispatcher.wait_idle(timeout_seconds=3)
            assert_closed(connections)
            assert dispatcher.replay_pending() == 0
        finally:
            await dispatcher.aclose()

    asyncio.run(deliver())
    assert_closed(connections)


async def test_solo_shutdown_during_background_job_connection(tmp_path, monkeypatch, connections):
    settings = Settings(db_path=tmp_path / "archive.db", app_sharing="off", bearer_token="synthetic-" * 4)
    service = CrawlerService(settings, allow_local_files=False)
    app = _backend_app(settings, service, None)
    connect = sqlite3.connect
    opened = threading.Event()
    released = threading.Event()
    main = threading.current_thread()
    background = []

    def slow_connect(path, *args, **kwargs):
        db = connect(path, *args, **kwargs)
        if Path(path).name == "jobs.db" and threading.current_thread() is not main:
            background.append(db)
            opened.set()
            released.wait(1)
        return db

    monkeypatch.setattr(sqlite3, "connect", slow_connect)
    try:
        async with app.router.lifespan_context(app):
            assert service.agent_runs
            assert await asyncio.to_thread(opened.wait, 5)
        assert_closed(background)
        assert_closed(connections)
    finally:
        released.set()


@pytest.mark.parametrize("operation", ["archive", "pdf", "news", "copies"])
async def test_shutdown_drains_cancelled_reads(tmp_path, monkeypatch, connections, operation):
    service = CrawlerService(Settings(db_path=tmp_path / "archive.db"))
    url = "https://example.org/"
    started, release = threading.Event(), threading.Event()

    def pause(function):
        def paused(*args, **kwargs):
            started.set()
            release.wait(1)
            return function(*args, **kwargs)
        return paused

    if operation == "archive":
        service.archive.save(dict(url=url, title="title", markdown="text", engine="test"))
        monkeypatch.setattr(service.archive, "_archive_text", pause(service.archive._archive_text))
        request = asyncio.to_thread(service.archive.get_stored, url, 3600)
    elif operation == "pdf":
        # The same worker checks the visual table after a miss in the text table.
        looked_up = threading.Event()
        read = service.archive.get_visual_pdf

        def visual(key):
            looked_up.set()
            return read(key)

        monkeypatch.setattr(service.archive, "get_stored", pause(service.archive.get_stored))
        monkeypatch.setattr(service.archive, "get_visual_pdf", visual)
        request = service.read_pdf_page(url, "a" * 64, "b" * 64, 1)
    elif operation == "news":
        connect = sqlite3.connect

        def delayed(*args, **kwargs):
            db = connect(*args, **kwargs)
            started.set()
            release.wait(1)
            return db

        monkeypatch.setattr(sqlite3, "connect", delayed)
        request = asyncio.to_thread(service.list_news_outlets)
    else:
        from local_crawler import page_tracking

        service.reader = AsyncMock()
        service.reader.read.return_value = PageRead(url, url, 200, markdown="Public text")
        monkeypatch.setattr(page_tracking, "compare", pause(page_tracking.compare))
        request = pages(service).call("compare", {"url": url})

    task = asyncio.create_task(request)
    try:
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await service.aclose()
        if operation == "pdf":
            assert looked_up.is_set()
        assert_closed(connections)
    finally:
        release.set()
        await service.aclose()


async def test_second_cancellation_during_model_reservation(tmp_path, monkeypatch, connections):
    settings = Settings(db_path=tmp_path / "archive.db", llm="on", openai_api_key="synthetic-model-test")
    model = ModelProvider(settings, transport=httpx.MockTransport(lambda _: pytest.fail("unexpected model request")))
    connect = sqlite3.connect
    started, release = threading.Event(), threading.Event()

    def slow_connect(*args, **kwargs):
        db = connect(*args, **kwargs)
        if not started.is_set():
            started.set()
            release.wait(1)
        return db

    monkeypatch.setattr(sqlite3, "connect", slow_connect)
    task = asyncio.create_task(model.ask(purpose="test", instructions="", data="x", schema={},
                                         max_output_tokens=1, seconds=10))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await model.aclose()
        assert_closed(connections)
    finally:
        release.set()
        await model.aclose()
