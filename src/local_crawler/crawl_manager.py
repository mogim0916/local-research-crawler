"""Build the crawl engine from its real parts: jobs database, page reader, sitemaps and saved copies."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Callable, Mapping
import errno
import hashlib
import os
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlsplit

from .crawl_contract import Validators
from .crawl_engine import CrawlEngine, _TimedFetch
from .job_store import SQLiteJobStore
from .network import CrawlerNetworkError
from .page_reader import ServicePageReader
from .request_policy import RequestPolicy
from .site_map_reader import read_sitemaps

__all__ = ["JobLocks", "SavedCopies", "SiteMaps", "create_manager"]

MAX_COPY_AGE_SECONDS = 720 * 3600.0
# Sitemap files are small static files a site publishes for programs: several at a time.
_SITEMAP_PACE = RequestPolicy(interval=0.1, parallel=4)
_ONE_AT_A_TIME = RequestPolicy(parallel=1)       # at the ordinary interval, for a host that shows strain
_SLOW_ANSWER_SECONDS = 5.0


class JobLocks:
    """One lock file per running job, so several servers can share one jobs database.

    The system drops the lock with its process, also after a kill, and the job is free again.
    """

    def __init__(self, folder: Path):
        self.folder = folder
        self._held: dict[str, Any] = {}

    def acquire(self, job_id: str) -> bool:
        if job_id in self._held:
            return True
        if not re.fullmatch(r"[0-9a-fA-F-]{1,64}", job_id):
            return False
        self.folder.mkdir(parents=True, exist_ok=True)
        try:
            handle = (self.folder / f"{job_id}.lock").open("a+b")
        except PermissionError:                 # Windows: another process is just deleting it
            return False
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            handle.close()
            if exc.errno in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                return False
            raise
        self._held[job_id] = handle
        return True

    def release(self, job_id: str) -> None:
        # The empty file stays: on POSIX, deleting it would let two processes lock two files of one name.
        handle = self._held.pop(job_id, None)
        if handle is not None:
            handle.close()

    def sweep(self, known: Callable[[], set[str]]) -> None:
        """Remove lock files of jobs that no longer exist."""
        try:
            files = list(self.folder.glob("*.lock"))
        except OSError:
            return
        jobs = known() if files else set()      # asked after the listing: a job started since is safe
        for path in files:
            if path.stem not in jobs and path.stem not in self._held:
                try:
                    path.unlink()
                except OSError:
                    pass


class SavedCopies:
    """Pages of earlier reads in the archive, for incremental crawls."""

    def __init__(self, archive: Any):
        self._archive = archive
        self._urls: OrderedDict[str, str] = OrderedDict()

    def validators(self, url: str) -> Validators | None:
        page = self._archive.get(url, MAX_COPY_AGE_SECONDS)
        facts = page.get("crawl_read") if page else None
        if not isinstance(facts, Mapping):
            return None                         # not read by a crawl: its links are unknown
        sha = self._digest(page)
        self._urls[sha] = url
        self._urls.move_to_end(sha)
        while len(self._urls) > 4096:
            self._urls.popitem(last=False)
        from .recrawl import parse_date
        fetched = parse_date(page.get("fetched_at"))
        text = {name: facts.get(name) if isinstance(facts.get(name), str) else None
                for name in ("etag", "last_modified", "sitemap_lastmod")}
        return Validators(**text, content_sha256=sha, fetched_at=fetched.start if fetched else None)

    def document(self, sha: str) -> dict[str, Any] | None:
        url = self._urls.get(sha)
        page = self._archive.get(url, MAX_COPY_AGE_SECONDS) if url else None
        if not page or self._digest(page) != sha or not isinstance(facts := page.get("crawl_read"), Mapping):
            return None
        metadata = dict(facts.get("metadata") or {})
        metadata.pop("localCrawler", None)
        metadata.update(title=page.get("title") or metadata.get("title") or "",
                        contentType=facts.get("content_type"),
                        localCrawler={"contentSha256": sha, "canonicalUrl": facts.get("canonical_url"),
                                      "robotsDirectives": list(facts.get("robots") or ()),
                                      "rendered": bool(facts.get("rendered"))})
        return {"markdown": page.get("markdown", ""), "links": list(facts.get("links") or ()),
                "images": list(facts.get("images") or ()), "metadata": metadata}

    @staticmethod
    def _digest(page: Mapping[str, Any]) -> str:
        return hashlib.sha256(str(page.get("markdown", "")).encode("utf-8", "replace")).hexdigest()


class SiteMaps(_TimedFetch):
    """The engine's sitemap function: robots.txt names the files, the ordinary fetcher reads them."""

    def __init__(self, fetcher: Any):
        self._fetcher = fetcher

    async def __call__(self, origin: str, *, timeout_seconds: float = 300.0,
                       enough: Callable[[str], bool] | None = None):
        clock = asyncio.get_running_loop().time
        deadline = clock() + timeout_seconds    # a slow robots.txt takes its time from the files
        try:
            delay, declared = await self._fetcher.robots_rules(origin, policy=_SITEMAP_PACE)
        except ValueError:
            delay, declared = None, []          # each file below meets the same robots refusal
        strained: set[str | None] = set()

        async def fetch(url: str):
            host, started = urlsplit(url).hostname, clock()
            try:
                return await self._fetcher.fetch(
                    url, policy=_ONE_AT_A_TIME if host in strained else _SITEMAP_PACE)
            except CrawlerNetworkError as exc:
                if exc.status_code in {429, 503}:
                    strained.add(host)
                raise
            finally:
                if clock() - started > _SLOW_ANSWER_SECONDS:
                    strained.add(host)

        # With a Crawl-delay one request is in flight: more would only wait, each within its own time limit.
        listing = await read_sitemaps(fetch, origin, robots_sitemaps=declared, concurrency=1 if delay else 4,
                                      timeout_seconds=max(1.0, deadline - clock()), enough=enough, delay=delay or 0.0)
        entries = [{key: value for key in ("url", "lastmod", "title", "description") if (value := getattr(entry, key))}
                   for entry in listing.entries]
        return entries, list(listing.warnings)


def create_manager(settings: Any, service: Any) -> CrawlEngine:
    """The engine on the real parts. Needs no event loop; opens (and creates) the jobs database."""
    path = Path(settings.crawl_jobs_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    copies = SavedCopies(service.archive)
    store = SQLiteJobStore(path)
    try:
        return CrawlEngine(
            store, ServicePageReader(service, crawl_interval=settings.crawl_interval_ms / 1000),
            close_store=store.close, model=getattr(service, "extraction_model", None),
            sitemap_fetch=SiteMaps(service.fetcher), validators_lookup=copies.validators,
            document_by_hash=copies.document, locks=JobLocks(path.with_name(path.name + "-locks")),
            max_concurrency=settings.max_concurrency, per_host=settings.per_host_concurrency,
        )
    except BaseException:
        store.close()
        raise
