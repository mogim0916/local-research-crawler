"""Bounded offline exercise of one shared crawler. Run python scripts/stress_public_reading.py."""

import argparse
import asyncio
import json
import sqlite3
import sys
from collections import Counter
from contextlib import aclosing, closing
from contextvars import ContextVar
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from local_crawler.config import Settings
from local_crawler.fs_paths import path_for_io
from local_crawler.network import SafeFetcher
from local_crawler.service import CrawlerService

SITE = "https://museum.example.test/"
ARTICLE = SITE + "article"
DELAY = SITE + "delay"
CANCEL = "https://cancel.example.test/wait"
GOOD = "https://batch.example.test/good"
QUESTION = "해솔과학관 개장 시간"
edition = ContextVar("edition")


def body(key):
    return (
        f"# {QUESTION}\n\n해솔과학관의 개장 시간은 매일 오전 10시입니다. "
        f"입장 마감 후에는 입장이 불가능합니다. 판본 {key}. 단, 주말은 정기 휴관입니다."
    )


async def resolve(host, port):
    assert host in {"museum.example.test", "cancel.example.test", "batch.example.test"}
    return ["93.184.216.34"]


class Fixture(SafeFetcher):
    def __init__(self):
        super().__init__(
            interval=0, concurrency=4, resolver=resolve, transport=httpx.MockTransport(self.reply)
        )
        self.waiting = asyncio.Event()
        self.release = asyncio.Event()
        self.cancelling = asyncio.Event()
        self.requests = Counter()

    async def fetch(self, url, **options):
        # Hold the second URL outside the fetcher's per-host lock.
        if url == DELAY:
            self.waiting.set()
            await self.release.wait()
        return await super().fetch(url, **options)

    async def reply(self, request):
        path = request.url.path
        self.requests[path] += 1
        if path == "/robots.txt":
            return httpx.Response(404)
        if path == "/wait":
            self.cancelling.set()
            await asyncio.Event().wait()
        if path in ("/left", "/right"):
            return httpx.Response(302, headers={"location": "/shared"})
        assert path in ("/article", "/delay", "/shared", "/good")
        key = edition.get()
        partial = path == "/article" and key.startswith("cut")
        text = ("\ufeff" if path == "/shared" else "") + body(key)
        return httpx.Response(
            206 if partial else 200,
            headers={"content-type": "text/markdown"},
            content=(text.partition(" 단,")[0] if partial else text).encode(),
        )


def verify(service, result, key, url, *, stale=False):
    (page,) = [p for p in result["pages"] if p["url"] == url]
    text = body(key)
    # Redirected originals retain the BOM, unlike the extracted Markdown.
    raw = text.encode("utf-8-sig" if url.endswith(("/left", "/right")) else "utf8")
    digest = sha256(text.encode()).hexdigest()
    raw_digest = sha256(raw).hexdigest()
    assert page["raw_original_stored"] and page["raw_sha256"] == raw_digest
    assert page["content_sha256"] == digest
    if stale:
        assert page["archive_issue"] == "newer_capture_preserved"
        assert not page["archive_saved"] and "read_archive_hint" not in page
        ref = dict(stored=True, sha256=raw_digest, ext="bin", size=len(raw))
    else:
        assert page["archive_saved"]
        assert service.read_archive(**page["read_archive_hint"])["markdown"] == text
        ref = service.archive.get_stored(url, 10**12)["original"]
    assert service.originals.read(ref) == raw
    sections = [s for s in result["sections"] if s["url"] == url]
    assert sections
    for section in sections:
        start, end = section["char_range"]
        assert 0 <= start < end <= len(text)
        assert section["content_sha256"] == digest and section["text"] == text[start:end]
        if stale:
            assert "read_archive_hint" not in section
        else:
            reopened = service.read_archive(**section["read_archive_hint"])
            assert reopened["markdown"][: end - start] == section["text"]
    return page


async def exercise(service, wire, i):
    async def research(key, *urls):
        edition.set(key)
        return await service.research_web(QUESTION, urls=list(urls), ttl_hours=0)

    async def mixed():
        edition.set(f"cut{i}")
        return await service.batch_scrape([ARTICLE, GOOD])

    wire.waiting.clear()
    wire.cancelling.clear()
    wire.release.clear()
    early, latest = f"early{i}", f"latest{i}"
    async with asyncio.TaskGroup() as group:
        delayed = group.create_task(research(early, ARTICLE, DELAY))
        cancelled = group.create_task(service.scrape_url(CANCEL, mode="static", ttl_hours=0))
        await wire.waiting.wait()
        await wire.cancelling.wait()
        aliases = {
            name: group.create_task(research(f"{name}{i}", SITE + name))
            for name in ("left", "right")
        }
        newest = await research(latest, ARTICLE)
        batch = group.create_task(mixed())
        cancelled.cancel()
        wire.release.set()

    assert cancelled.cancelled()
    assert delayed.result()["status"] == "partial"
    old = verify(service, delayed.result(), early, ARTICLE, stale=True)
    verify(service, delayed.result(), early, DELAY)
    new = verify(service, newest, latest, ARTICLE)
    assert old["retrieved_at"] == new["retrieved_at"]
    for name, task in aliases.items():
        page = verify(service, task.result(), f"{name}{i}", SITE + name)
        assert page["final_url"] == SITE + "shared"

    failed, good = batch.result()["pages"]
    assert batch.result()["status"] == "partial"
    assert failed["reason"] == "partial_response" and not failed["archive_saved"]
    assert good["archive_saved"] and service.read_archive(GOOD)["markdown"] == body(f"cut{i}")
    assert [hit["url"] for hit in service.search_archive(early)] == [DELAY]
    assert [hit["url"] for hit in service.search_archive(latest)] == [ARTICLE]


async def run(root, rounds):
    db = root / "archive.db"
    settings = Settings(
        db_path=db,
        document_root=root / "inbox",
        decisions_api="off",
        ddgs_search="off",
        app_mcp="off",
    )
    wire = Fixture()
    async with (
        asyncio.timeout(30 * rounds + 10),
        aclosing(CrawlerService(settings, fetcher=wire, allow_local_files=False)) as service,
    ):
        assert service.originals.root.resolve().is_relative_to(root.resolve())
        for i in range(rounds):
            stamp = f"2026-01-01T00:00:{i:02d}+00:00"
            with patch("local_crawler.devdocs._now", return_value=stamp):
                async with asyncio.timeout(30):
                    await exercise(service, wire, i)
    assert wire.requests["/wait"] == rounds and wire.requests["/article"] == 3 * rounds
    assert wire._closed and wire._owned_idle.is_set()
    assert not asyncio.all_tasks() - {asyncio.current_task()}
    # The destination is shared, but each original belongs to its requested alias.
    expected = {
        (SITE + alias, sha256(body(f"{alias}{i}").encode("utf-8-sig")).hexdigest())
        for i in range(rounds)
        for alias in ("left", "right")
    }
    for path in path_for_io(service.originals.root).glob("*/*.capture-*.json"):
        receipt = json.loads(path.read_text("utf8"))
        if receipt["final_url"] == SITE + "shared":
            expected.remove((receipt["url"], receipt["sha256"]))
    assert not expected, expected
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("pragma integrity_check").fetchall() == [("ok",)]
        assert not conn.execute("pragma foreign_key_check").fetchall()
        conn.execute("INSERT INTO archive_fts(archive_fts) VALUES('integrity-check')")
        rows = conn.execute("select url,title,markdown from archive_pages order by url").fetchall()
        assert len(rows) == 5
        assert (
            rows
            == conn.execute("select url,title,markdown from archive_fts order by url").fetchall()
        )
    return {"rounds": rounds, "requests": wire.requests, "rows": len(rows), "sqlite": "ok"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, choices=range(1, 13), default=3)
    parser.add_argument(
        "--keep-dir", type=Path, help="New directory for synthetic archive and report"
    )
    args = parser.parse_args()
    if not __debug__:
        parser.error("Checks require assertions. Run without -O.")
    if args.keep_dir:
        try:
            args.keep_dir.mkdir()
        except OSError as exc:
            parser.error(str(exc))

    attempts = []

    def guard(event, args):
        if event in {
            "socket.connect",
            "socket.getaddrinfo",
            "socket.sendto",
            "socket.gethostbyname",
        }:
            attempts.append(event)
            raise RuntimeError(event)

    start = monotonic()
    # Windows constructs an internal socket pair while initializing the event loop.
    with TemporaryDirectory() as tmp, asyncio.Runner() as runner:
        sys.addaudithook(guard)
        report = runner.run(run(args.keep_dir or Path(tmp), args.rounds))
    assert not attempts, attempts
    report.update(network_attempts=len(attempts), seconds=round(monotonic() - start, 3))
    output = json.dumps(report, indent=2)
    if args.keep_dir:
        with (args.keep_dir / "report.json").open("x", encoding="utf8") as stream:
            print(output, file=stream)
    print(output)


if __name__ == "__main__":
    main()
