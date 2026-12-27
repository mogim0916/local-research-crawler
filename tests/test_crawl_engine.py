"""Comprehensive tests for CompiledScope and CrawlEngine using fakes and a simulated clock."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import heapq
import json
import math
import random
import subprocess
import sys
import time
import uuid
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import pytest

from local_crawler.crawl_contract import (
    ACTIVE,
    MAX_RESULT_BYTES,
    CrawlRequest,
    JobCounts,
    JobKind,
    JobRecord,
    JobStatus,
    PageRead,
    ReadOptions,
    ReadProblem,
    ResultPage,
    Task,
    TaskError,
    Validators,
)
from local_crawler.crawl_engine import CompiledScope, CrawlEngine


# ---------------------------------------------------------------------------
# Deterministic simulated clock
# ---------------------------------------------------------------------------


class SimClock:
    """Virtual monotonic clock driving asyncio coroutines without real sleeps."""

    def __init__(self, start: float = 0.0) -> None:
        self.now = start
        self._seq = 0
        self._heap: list[tuple[float, int, asyncio.Future[None]]] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, delay: float) -> None:
        if delay <= 0:
            await asyncio.sleep(0)
            return
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[None] = loop.create_future()
        self._seq += 1
        heapq.heappush(self._heap, (self.now + delay, self._seq, fut))
        await fut

    def _drop_cancelled(self) -> None:
        while self._heap and self._heap[0][2].done():
            heapq.heappop(self._heap)

    def advance_once(self) -> bool:
        self._drop_cancelled()
        if not self._heap:
            return False
        wake_at = self._heap[0][0]
        if wake_at > self.now:
            self.now = wake_at
        while self._heap and self._heap[0][0] <= self.now:
            _, _, fut = heapq.heappop(self._heap)
            if not fut.done():
                fut.set_result(None)
        return True

    async def settle(self, ticks: int = 16) -> None:
        loop = asyncio.get_running_loop()
        idle_rounds = 0
        for _ in range(max(ticks * 10, 200)):
            await asyncio.sleep(0)
            ready = getattr(loop, "_ready", None)
            if ready:
                idle_rounds = 0
            else:
                idle_rounds += 1
                if idle_rounds >= 3:
                    return

    async def run_until(
        self,
        predicate: Any,
        *,
        max_advances: int = 200_000,
        settle_ticks: int = 16,
    ) -> None:
        for _ in range(max_advances):
            await self.settle(settle_ticks)
            if predicate():
                return
            if not self.advance_once():
                # Give newly woken tasks a generous settle pass before declaring a stall.
                await self.settle(40)
                if predicate():
                    return
                if not self.advance_once():
                    raise AssertionError(
                        f"SimClock stalled at t={self.now:.3f} with no pending timers."
                    )
        raise AssertionError(f"SimClock exceeded max_advances={max_advances} at t={self.now:.3f}.")


# ---------------------------------------------------------------------------
# Minimal contract fakes
# ---------------------------------------------------------------------------


@dataclass
class _Entry:
    seq: int
    url: str
    key: str
    host: str
    depth: int
    discovered_from: str | None
    status: str = "queued"  # queued | leased | completed | failed | skipped
    attempts: int = 0
    ready_at: float = 0.0
    lease_owner: str | None = None
    lease_token: str | None = None
    lease_expires: float = 0.0
    document: dict[str, Any] | None = None
    skip_reason: str | None = None


@dataclass
class _JobRow:
    id: str
    kind: JobKind
    status: JobStatus
    request: dict[str, Any]
    created_at: float
    updated_at: float
    expires_at: float
    max_pages: int
    error: str | None = None
    notes: Counter[str] = field(default_factory=Counter)
    entries: dict[str, _Entry] = field(default_factory=dict)  # key -> _Entry
    by_seq: list[_Entry] = field(default_factory=list)
    errors_list: list[TaskError] = field(default_factory=list)
    state_bytes: bytes | None = None
    next_seq: int = 1


class FakeJobStore:
    """In-memory durable JobStore implementation respecting lease and transaction rules."""

    def __init__(
        self,
        clock: Any = time.monotonic,
        *,
        support_pause: bool = False,
        validators_map: dict[str, Validators] | None = None,
        docs_by_hash: dict[str, Mapping[str, Any]] | None = None,
    ) -> None:
        self._clock = clock
        self._jobs: dict[str, _JobRow] = {}
        self._support_pause = support_pause
        self._validators_map = validators_map
        self._docs_by_hash = docs_by_hash
        self.state_saves: dict[str, int] = defaultdict(int)
        self.completed_by_key: dict[str, Counter[str]] = defaultdict(Counter)
        self.pause_calls: list[str] = []
        self.finish_calls: list[tuple[str, JobStatus]] = []
        self.lease_calls: list[tuple[str, list[str]]] = []

    def _to_record(self, row: _JobRow) -> JobRecord:
        now = self._clock()
        queued = leased = completed = failed = skipped = 0
        for entry in row.by_seq:
            if entry.status == "queued":
                queued += 1
            elif entry.status == "leased":
                if entry.lease_expires <= now:
                    queued += 1
                else:
                    leased += 1
            elif entry.status == "completed":
                completed += 1
            elif entry.status == "failed":
                failed += 1
            elif entry.status == "skipped":
                skipped += 1
        return JobRecord(
            id=row.id,
            kind=row.kind,
            status=row.status,
            request=dict(row.request),
            created_at=row.created_at,
            updated_at=row.updated_at,
            expires_at=row.expires_at,
            counts=JobCounts(
                total=len(row.by_seq),
                queued=queued,
                leased=leased,
                completed=completed,
                failed=failed,
                skipped=skipped,
            ),
            error=row.error,
            notes=dict(row.notes),
        )

    def create(
        self, kind: JobKind, request: Mapping[str, Any], *, ttl_seconds: float, max_pages: int
    ) -> JobRecord:
        now = self._clock()
        job_id = str(uuid.uuid4())
        row = _JobRow(
            id=job_id,
            kind=kind,
            status="scraping",
            request=dict(request),
            created_at=now,
            updated_at=now,
            expires_at=now + ttl_seconds,
            max_pages=max_pages,
        )
        self._jobs[job_id] = row
        return self._to_record(row)

    def get(self, job_id: str) -> JobRecord | None:
        row = self._jobs.get(job_id)
        return self._to_record(row) if row is not None else None

    def list(
        self, *, statuses: Sequence[JobStatus] | None = None, limit: int = 100
    ) -> list[JobRecord]:
        out: list[JobRecord] = []
        allowed = set(statuses) if statuses is not None else None
        for row in self._jobs.values():
            if allowed is None or row.status in allowed:
                out.append(self._to_record(row))
                if len(out) >= limit:
                    break
        return out

    def add(
        self,
        job_id: str,
        urls: Sequence[tuple[str, str, int]],
        *,
        discovered_from: str | None = None,
    ) -> int:
        row = self._jobs[job_id]
        added = 0
        for url, key, depth in urls:
            if key in row.entries:
                continue
            if len(row.by_seq) >= row.max_pages:
                break
            host = (urlsplit(url).hostname or "").lower().rstrip(".")
            entry = _Entry(
                seq=row.next_seq,
                url=url,
                key=key,
                host=host,
                depth=depth,
                discovered_from=discovered_from,
            )
            row.next_seq += 1
            row.entries[key] = entry
            row.by_seq.append(entry)
            added += 1
        row.updated_at = self._clock()
        return added

    def lease(
        self,
        job_id: str,
        *,
        owner: str,
        limit: int,
        seconds: float,
        exclude_hosts: Sequence[str] = (),
    ) -> list[Task]:
        row = self._jobs.get(job_id)
        if row is None or row.status not in ACTIVE:
            return []
        self.lease_calls.append((job_id, list(exclude_hosts)))
        now = self._clock()
        excluded = {h.lower().rstrip(".") for h in exclude_hosts}
        candidates: list[_Entry] = []
        for entry in row.by_seq:
            if entry.status == "leased" and entry.lease_expires <= now:
                entry.status = "queued"
                entry.lease_owner = None
                entry.lease_token = None
            if entry.status != "queued":
                continue
            if entry.ready_at > now:
                continue
            if entry.host in excluded:
                continue
            candidates.append(entry)
        candidates.sort(key=lambda e: (e.depth, e.seq))
        leased: list[Task] = []
        for entry in candidates[:limit]:
            entry.status = "leased"
            entry.attempts += 1
            entry.lease_owner = owner
            entry.lease_token = uuid.uuid4().hex
            entry.lease_expires = now + seconds
            leased.append(
                Task(
                    job_id=job_id,
                    seq=entry.seq,
                    url=entry.url,
                    key=entry.key,
                    host=entry.host,
                    depth=entry.depth,
                    attempts=entry.attempts,
                    lease_token=entry.lease_token,
                    discovered_from=entry.discovered_from,
                )
            )
        return leased

    def _owned(self, task: Task) -> _Entry | None:
        row = self._jobs.get(task.job_id)
        if row is None or row.status not in ACTIVE:
            return None
        entry = row.entries.get(task.key)
        if entry is None or entry.status != "leased":
            return None
        if entry.lease_token != task.lease_token:
            return None
        if entry.lease_expires <= self._clock():
            return None
        return entry

    def renew(self, task: Task, seconds: float) -> bool:
        entry = self._owned(task)
        if entry is None:
            return False
        entry.lease_expires = self._clock() + seconds
        return True

    def expire_lease(self, job_id: str, key: str) -> None:
        entry = self._jobs[job_id].entries[key]
        entry.lease_token = "stolen"
        entry.lease_expires = self._clock() - 1.0

    def complete(
        self,
        task: Task,
        document: Mapping[str, Any],
        discovered: Sequence[tuple[str, str, int]] = (),
        *,
        state: bytes | None = None,
    ) -> bool:
        entry = self._owned(task)
        if entry is None:
            return False
        row = self._jobs[task.job_id]
        entry.status = "completed"
        entry.document = dict(document)
        entry.lease_token = None
        entry.lease_owner = None
        self.completed_by_key[task.job_id][task.key] += 1
        if discovered:
            self.add(task.job_id, discovered, discovered_from=task.url)
        if state is not None:
            row.state_bytes = state
            self.state_saves[task.job_id] += 1
        row.updated_at = self._clock()
        return True

    def retry(self, task: Task, error: TaskError, *, delay_seconds: float) -> bool:
        entry = self._owned(task)
        if entry is None:
            return False
        entry.status = "queued"
        entry.ready_at = self._clock() + max(0.0, delay_seconds)
        entry.lease_token = None
        entry.lease_owner = None
        self._jobs[task.job_id].updated_at = self._clock()
        return True

    def fail(self, task: Task, error: TaskError) -> bool:
        entry = self._owned(task)
        if entry is None:
            return False
        row = self._jobs[task.job_id]
        entry.status = "failed"
        entry.lease_token = None
        entry.lease_owner = None
        row.errors_list.append(error)
        row.updated_at = self._clock()
        return True

    def skip(self, task: Task, reason: str) -> bool:
        entry = self._owned(task)
        if entry is None:
            return False
        row = self._jobs[task.job_id]
        entry.status = "skipped"
        entry.skip_reason = reason
        entry.lease_token = None
        entry.lease_owner = None
        row.notes[reason] += 1
        row.updated_at = self._clock()
        return True

    def note(self, job_id: str, reason: str, count: int = 1) -> None:
        row = self._jobs[job_id]
        row.notes[reason] += count
        row.updated_at = self._clock()

    def state(self, job_id: str) -> bytes | None:
        row = self._jobs.get(job_id)
        return row.state_bytes if row is not None else None

    def set_state_raw(self, job_id: str, data: bytes | None) -> None:
        self._jobs[job_id].state_bytes = data

    def finish(self, job_id: str, status: JobStatus, *, error: str | None = None) -> bool:
        row = self._jobs.get(job_id)
        if row is None or row.status not in ACTIVE:
            return False
        row.status = status
        row.error = error
        row.updated_at = self._clock()
        self.finish_calls.append((job_id, status))
        return True

    def results(
        self,
        job_id: str,
        *,
        after: int = 0,
        limit: int = 100,
        max_bytes: int = 10 * 1024 * 1024,
    ) -> ResultPage:
        row = self._jobs[job_id]
        docs: list[Mapping[str, Any]] = []
        used = 0
        next_after: int | None = None
        for entry in row.by_seq:
            if entry.seq <= after or entry.status != "completed" or entry.document is None:
                continue
            size = len(json.dumps(entry.document, ensure_ascii=False).encode("utf-8"))
            if docs and used + size > max_bytes:
                break
            docs.append(entry.document)
            used += size
            next_after = entry.seq
            if len(docs) >= limit:
                has_more = any(
                    e.seq > entry.seq and e.status == "completed" for e in row.by_seq
                )
                return ResultPage(tuple(docs), next_after if has_more else None)
        return ResultPage(tuple(docs), None)

    def errors(self, job_id: str) -> list[TaskError]:
        return list(self._jobs[job_id].errors_list)

    def purge_expired(self, now: float) -> int:
        dead = [jid for jid, row in self._jobs.items() if row.expires_at <= now]
        for jid in dead:
            del self._jobs[jid]
        return len(dead)

    # Optional helpers exercised conditionally by CrawlEngine
    def pause(self, job_id: str) -> None:
        if not self._support_pause:
            raise AttributeError("pause disabled")
        row = self._jobs.get(job_id)
        if row is not None and row.status in ACTIVE:
            row.status = "paused"
            self.pause_calls.append(job_id)

    def get_validators(self, url: str) -> Validators | None:
        if self._validators_map is None:
            return None
        return self._validators_map.get(url)

    def document_by_hash(self, content_sha256: str) -> Mapping[str, Any] | None:
        if self._docs_by_hash is None:
            return None
        return self._docs_by_hash.get(content_sha256)


class FakePolicy:
    """Deterministic UrlPolicy with trap detection, near-duplicate hashing, and snapshot."""

    def __init__(
        self,
        request: CrawlRequest,
        *,
        fail_snapshot: bool = False,
        oversize_snapshot: bool = False,
    ) -> None:
        self.ignore_query = request.ignore_query_parameters
        self.seen_hashes: dict[str, str] = {}
        self.fail_snapshot = fail_snapshot
        self.oversize_snapshot = oversize_snapshot
        self.restore_calls = 0

    def key(self, url: str) -> str:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower().rstrip(".")
        if host.startswith("www.") and "." in host[4:]:
            host = host[4:]
        path = (parts.path or "/").rstrip("/") or "/"
        query = "" if self.ignore_query else parts.query
        return f"{host}{path}?{query}" if query else f"{host}{path}"

    def trap(self, url: str, depth: int) -> str | None:
        if "/calendar/" in url:
            return "calendar_trap"
        if "/repeat/repeat/repeat" in url:
            return "repeating_path"
        return None

    def duplicate_of(self, page: PageRead) -> str | None:
        if not page.markdown:
            return None
        digest = page.content_sha256 or hashlib.sha256(page.markdown.encode("utf-8")).hexdigest()
        existing = self.seen_hashes.get(digest)
        if existing is not None:
            return existing
        self.seen_hashes[digest] = page.final_url
        return None

    def snapshot(self) -> bytes:
        if self.fail_snapshot:
            raise RuntimeError("snapshot exploded")
        if self.oversize_snapshot:
            return b"x" * (17 * 1024 * 1024)
        return json.dumps(self.seen_hashes).encode("utf-8")

    def restore(self, state: bytes) -> None:
        self.restore_calls += 1
        data = json.loads(state.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("corrupt state")
        self.seen_hashes = {str(k): str(v) for k, v in data.items()}


class FakeReader:
    """Scripted PageReader that records timing and concurrency for politeness checks."""

    def __init__(self, clock: SimClock, handler: Any, *, crawl_delay_fn: Any = None) -> None:
        self._clock = clock
        self._handler = handler
        self._crawl_delay_fn = crawl_delay_fn
        self.events: list[tuple[float, float, str, str]] = []
        self.starts_by_host: dict[str, list[float]] = defaultdict(list)
        self.calls_by_url: Counter[str] = Counter()
        self.validators_seen: list[tuple[str, Validators | None]] = []
        self.global_in_flight = 0
        self.max_global_in_flight = 0
        self.host_in_flight: Counter[str] = Counter()
        self.max_host_in_flight: Counter[str] = Counter()
        self.crawl_delay_calls: list[str] = []

    async def crawl_delay(self, url: str) -> float | None:
        self.crawl_delay_calls.append(url)
        if self._crawl_delay_fn is None:
            return None
        res = self._crawl_delay_fn(url)
        if asyncio.iscoroutine(res):
            return await res
        return res

    async def read(
        self,
        url: str,
        options: ReadOptions,
        *,
        scope: Any = None,
        validators: Validators | None = None,
    ) -> PageRead:
        host = (urlsplit(url).hostname or "").lower().rstrip(".")
        start = self._clock.now
        self.starts_by_host[host].append(start)
        self.calls_by_url[url] += 1
        self.validators_seen.append((url, validators))
        self.global_in_flight += 1
        self.max_global_in_flight = max(self.max_global_in_flight, self.global_in_flight)
        self.host_in_flight[host] += 1
        self.max_host_in_flight[host] = max(self.max_host_in_flight[host], self.host_in_flight[host])
        try:
            result = self._handler(url, options, scope, validators)
            if asyncio.iscoroutine(result):
                page = await result
            else:
                page = result
            if scope is not None and isinstance(page, PageRead):
                if (reason := scope.reason(page.final_url)) is not None:
                    raise ReadProblem(f"out_of_scope: {reason}", code="out_of_scope")
            return page
        finally:
            self.events.append((start, self._clock.now, url, host))
            self.global_in_flight -= 1
            self.host_in_flight[host] -= 1


def _page(
    url: str,
    *,
    final_url: str | None = None,
    title: str = "Title",
    markdown: str | None = None,
    links: Sequence[str] = (),
    images: Sequence[str] = (),
    robots: Sequence[str] = (),
    metadata: Mapping[str, Any] | None = None,
    status_code: int = 200,
    not_modified: bool = False,
    validators: Validators | None = None,
    warnings: Sequence[str] = (),
    html: str | None = None,
    raw_html: str | None = None,
    screenshot_png: bytes | None = None,
) -> PageRead:
    text = f"Content of {url}" if markdown is None else markdown
    sha = hashlib.sha256(text.encode("utf-8")).hexdigest() if not not_modified else ""
    return PageRead(
        url=url,
        final_url=final_url or url,
        status_code=status_code,
        title=title,
        markdown=text,
        links=tuple(links),
        images=tuple(images),
        metadata=dict(metadata or {}),
        robots_directives=frozenset(robots),
        html=html,
        raw_html=raw_html,
        screenshot_png=screenshot_png,
        validators=validators or Validators(content_sha256=sha or None),
        not_modified=not_modified,
        warnings=tuple(warnings),
        content_sha256=sha,
    )


def _assert_accounting(store: FakeJobStore, job_id: str) -> JobRecord:
    rec = store.get(job_id)
    assert rec is not None
    c = rec.counts
    assert c.total == c.completed + c.failed + c.skipped + c.queued + c.leased
    assert c.queued == 0 and c.leased == 0
    page_docs: list[Mapping[str, Any]] = []
    after = 0
    while True:
        res = store.results(job_id, after=after, limit=200)
        page_docs.extend(res.documents)
        if res.next_after is None:
            break
        after = res.next_after
    assert len(page_docs) == c.completed
    assert len(store.errors(job_id)) == c.failed
    return rec


def _make_scope(start_url: str, **kwargs: Any) -> CompiledScope:
    return CompiledScope(CrawlRequest(kind="crawl", urls=(start_url,), **kwargs))


# ---------------------------------------------------------------------------
# 1. Scope table: 110+ cases covering Firecrawl v2 rules & safety edges
# ---------------------------------------------------------------------------


_SCOPE_CASES: list[tuple[str, dict[str, Any], str, bool]] = [
    # Default host + path prefix (20 cases)
    ("https://example.com/docs", {}, "https://example.com/docs", True),
    ("https://example.com/docs", {}, "https://example.com/docs/", True),
    ("https://example.com/docs", {}, "https://example.com/docs/intro", True),
    ("https://example.com/docs", {}, "https://example.com/docs/a/b/c", True),
    ("https://example.com/docs", {}, "https://example.com/docs2", False),
    ("https://example.com/docs", {}, "https://example.com/docs-api", False),
    ("https://example.com/docs", {}, "https://example.com/", False),
    ("https://example.com/docs", {}, "https://example.com/about", False),
    ("https://example.com/docs/", {}, "https://example.com/docs", True),
    ("https://example.com/docs/", {}, "https://example.com/docs/page", True),
    ("https://example.com/docs/v1/guide", {}, "https://example.com/docs/v1/guide/start", True),
    ("https://example.com/docs/v1/guide", {}, "https://example.com/docs/v1", False),
    ("https://example.com/docs/v1/guide", {}, "https://example.com/docs/v1/other", False),
    ("https://example.com/", {}, "https://example.com/anything/here", True),
    ("https://example.com", {}, "https://example.com/a/b", True),
    ("https://example.com/docs", {}, "https://example.com/docs?tab=1", True),
    ("https://example.com/docs", {}, "https://example.com/docs#section", True),
    ("https://example.com/docs", {}, "https://example.com/docs/../admin", False),
    ("https://example.com/docs", {}, "https://example.com/docs/%2e%2e/admin", False),
    ("https://example.com/docs", {}, "https://example.com/docs/%252e%252e/admin", False),
    # crawl_entire_domain (8 cases)
    ("https://example.com/docs/v1", {"crawl_entire_domain": True}, "https://example.com/", True),
    ("https://example.com/docs/v1", {"crawl_entire_domain": True}, "https://example.com/docs", True),
    ("https://example.com/docs/v1", {"crawl_entire_domain": True}, "https://example.com/blog/post", True),
    ("https://example.com/docs/v1", {"crawl_entire_domain": True}, "https://www.example.com/pricing", True),
    ("https://example.com/docs/v1", {"crawl_entire_domain": True}, "https://sub.example.com/a", False),
    ("https://example.com/docs/v1", {"crawl_entire_domain": True}, "https://other.com/", False),
    ("https://example.com/docs/v1", {"crawl_entire_domain": True}, "http://example.com/pricing", True),
    ("http://example.com/docs/v1", {"crawl_entire_domain": True}, "https://example.com/pricing", True),
    # www / apex equivalence (12 cases)
    ("https://example.com/", {}, "https://www.example.com/", True),
    ("https://example.com/", {}, "https://www.example.com/page", True),
    ("https://www.example.com/", {}, "https://example.com/", True),
    ("https://www.example.com/docs", {}, "https://example.com/docs/a", True),
    ("https://www.example.com/docs", {}, "https://example.com/other", False),
    ("https://example.com/", {}, "https://www.www.example.com/", False),
    ("https://example.com/", {}, "https://WWW.EXAMPLE.COM/page", True),
    ("https://example.com/", {}, "https://example.com./page", True),
    ("https://www.example.co.kr/", {}, "https://example.co.kr/news", True),
    ("https://example.co.kr/", {}, "https://www.example.co.kr/news", True),
    ("https://www.docs.example.com/", {}, "https://docs.example.com/a", True),
    ("https://docs.example.com/", {}, "https://www.docs.example.com/a", True),
    # Subdomains (10 cases)
    ("https://example.com/", {"allow_subdomains": False}, "https://blog.example.com/", False),
    ("https://example.com/", {"allow_subdomains": True}, "https://blog.example.com/", True),
    ("https://example.com/", {"allow_subdomains": True}, "https://a.b.example.com/x", True),
    ("https://www.example.com/", {"allow_subdomains": True}, "https://api.example.com/v1", True),
    ("https://example.com/", {"allow_subdomains": True}, "https://notexample.com/", False),
    ("https://example.com/", {"allow_subdomains": True}, "https://example.com.evil.com/", False),
    ("https://user1.github.io/", {"allow_subdomains": True}, "https://user2.github.io/", False),
    ("https://user1.github.io/", {"allow_subdomains": True}, "https://sub.user1.github.io/", True),
    ("https://example.com/docs", {"allow_subdomains": True}, "https://blog.example.com/post", True),
    ("https://example.com/", {"allow_subdomains": True}, "http://blog.example.com/", True),
    # A sibling host belongs to the same registered domain, unless that domain is shared by strangers (8 cases)
    ("https://tech.example.co.kr/", {"allow_subdomains": True}, "https://developers.example.co.kr/a", True),
    ("https://tech.example.co.kr/", {"allow_subdomains": True}, "https://www.example.co.kr/", True),
    ("https://tech.example.co.kr/", {"allow_subdomains": True}, "https://example.co.kr/a", True),
    ("https://tech.example.co.kr/", {}, "https://developers.example.co.kr/a", False),
    ("https://tech.example.co.kr/", {"allow_subdomains": True}, "https://other.co.kr/", False),
    ("https://one.tistory.com/", {"allow_subdomains": True}, "https://two.tistory.com/1", False),
    ("https://one.tistory.com/", {"allow_subdomains": True}, "https://www.tistory.com/", False),
    ("https://93.184.216.34/", {"allow_subdomains": True}, "https://94.184.216.34/", False),
    # External links (6 cases)
    ("https://example.com/", {"allow_external_links": False}, "https://other.org/a", False),
    ("https://example.com/", {"allow_external_links": True}, "https://other.org/a", True),
    ("https://example.com/", {"allow_external_links": True}, "http://other.org/a", True),
    ("https://example.com/", {"allow_external_links": True}, "https://sub.example.com/a", True),
    ("https://example.com/", {"allow_external_links": True}, "http://127.0.0.1/secret", False),
    ("https://example.com/", {"allow_external_links": True}, "https://user:pw@other.org/a", False),
    # http and https of one host are one site; another port is not (12 cases)
    ("http://example.com/", {}, "https://example.com/", True),
    ("http://example.com/", {}, "https://www.example.com/a", True),
    ("http://example.com/docs", {}, "https://example.com/docs/a", True),
    ("http://example.com/", {}, "http://example.com/a", True),
    ("https://example.com/", {}, "http://example.com/a", True),
    ("https://example.com/", {}, "http://www.example.com/a", True),
    ("http://example.com:80/", {}, "https://example.com:443/a", True),
    ("http://example.com:8080/", {}, "http://example.com:8080/a", True),
    ("http://example.com:8080/", {}, "http://example.com:9090/a", False),
    ("http://example.com:8080/", {}, "https://example.com:8443/a", False),
    ("https://example.com:8443/", {}, "https://example.com/a", False),
    ("https://example.com/", {}, "https://example.com:8443/a", False),
    # include_paths / exclude_paths & regex_on_full_url (20 cases)
    ("https://example.com/", {"include_paths": (r"^/docs/",)}, "https://example.com/docs/a", True),
    ("https://example.com/", {"include_paths": (r"^/docs/",)}, "https://example.com/blog/a", False),
    ("https://example.com/", {"include_paths": (r"^/docs/",)}, "https://example.com/", True),  # start URL override
    ("https://example.com/", {"exclude_paths": (r"^/admin",)}, "https://example.com/admin", False),
    ("https://example.com/", {"exclude_paths": (r"^/admin",)}, "https://example.com/admin/users", False),
    ("https://example.com/", {"exclude_paths": (r"^/admin",)}, "https://example.com/%61dmin", False),
    ("https://example.com/", {"exclude_paths": (r"^/admin",)}, "https://example.com/ok/../admin", False),
    ("https://example.com/", {"exclude_paths": (r"^/admin",)}, "https://example.com/docs", True),
    ("https://example.com/", {"include_paths": (r"^/docs",), "exclude_paths": (r"/secret",)}, "https://example.com/docs/secret", False),
    ("https://example.com/", {"include_paths": (r"^/docs",), "exclude_paths": (r"/secret",)}, "https://example.com/docs/public", True),
    ("https://example.com/secret", {"exclude_paths": (r"^/secret$",)}, "https://example.com/secret", True),  # start override
    ("https://example.com/secret", {"exclude_paths": (r"^/secret",)}, "https://example.com/secret/sub", False),
    ("https://example.com/", {"exclude_paths": (r"(?i)\.pdf$",)}, "https://example.com/files/doc.PDF", False),
    ("https://example.com/", {"exclude_paths": (r"(?i)\.pdf$",)}, "https://example.com/files/doc.html", True),
    ("https://example.com/", {"include_paths": (r"lang=ko",), "regex_on_full_url": False}, "https://example.com/page?lang=ko", False),
    ("https://example.com/", {"include_paths": (r"lang=ko",), "regex_on_full_url": True}, "https://example.com/page?lang=ko", True),
    ("https://example.com/", {"exclude_paths": (r"\?logout=1",), "regex_on_full_url": True}, "https://example.com/a?logout=1", False),
    ("https://example.com/", {"include_paths": (r"^/blog/\d{4}/\d{2}/[a-z0-9-]+/?$",)}, "https://example.com/blog/2026/12/hello-world/", True),
    ("https://example.com/", {"include_paths": (r"^/[^/]+/[^/]+/[^/]+/[^/]+$",)}, "https://example.com/a/b/c/d", True),
    ("https://example.com/", {"include_paths": (r"^/(?:en|ko)/docs/.*",)}, "https://example.com/ko/docs/start", True),
    # Korean / Unicode / IDN (8 cases)
    ("https://example.kr/입학", {}, "https://example.kr/입학/안내", True),
    ("https://example.kr/입학", {}, "https://example.kr/%EC%9E%85%ED%95%99/%EC%95%88%EB%82%B4", True),
    ("https://example.kr/", {"include_paths": (r"^/입학/",)}, "https://example.kr/%EC%9E%85%ED%95%99/공지", True),
    ("https://example.kr/", {"exclude_paths": (r"^/관리자",)}, "https://example.kr/%EA%B4%80%EB%A6%AC%EC%9E%90/login", False),
    ("https://한국.kr/", {}, "https://한국.kr/소개", True),
    ("https://한국.kr/", {}, "https://xn--3e0b707e.kr/소개", True),
    ("https://xn--3e0b707e.kr/", {}, "https://한국.kr/소개", True),
    ("https://example.kr/", {"include_paths": (r"(?:foo|bar)+",)}, "https://example.kr/foobar", True),
    # Security rejections on candidate URLs (24 cases)
    ("https://example.com/", {"allow_external_links": True}, "ftp://example.com/file", False),
    ("https://example.com/", {"allow_external_links": True}, "file:///etc/passwd", False),
    ("https://example.com/", {"allow_external_links": True}, "javascript:alert(1)", False),
    ("https://example.com/", {"allow_external_links": True}, "data:text/html,hi", False),
    ("https://example.com/", {"allow_external_links": True}, "mailto:a@example.com", False),
    ("https://example.com/", {"allow_external_links": True}, "https://user:pass@example.com/", False),
    ("https://example.com/", {"allow_external_links": True}, "https://user@example.com/", False),
    ("https://example.com/", {"allow_external_links": True}, "https://@example.com/", False),
    ("https://example.com/", {"allow_external_links": True}, "http://127.0.0.1/", False),
    ("https://example.com/", {"allow_external_links": True}, "http://10.0.0.5/", False),
    ("https://example.com/", {"allow_external_links": True}, "http://172.16.0.1/", False),
    ("https://example.com/", {"allow_external_links": True}, "http://192.168.1.1/", False),
    ("https://example.com/", {"allow_external_links": True}, "http://169.254.169.254/latest/meta-data/", False),
    ("https://example.com/", {"allow_external_links": True}, "http://0.0.0.0/", False),
    ("https://example.com/", {"allow_external_links": True}, "http://100.64.0.1/", False),
    ("https://example.com/", {"allow_external_links": True}, "http://[::1]/", False),
    ("https://example.com/", {"allow_external_links": True}, "http://[fc00::1]/", False),
    ("https://example.com/", {"allow_external_links": True}, "http://[fe80::1]/", False),
    ("https://example.com/", {"allow_external_links": True}, "http://[::ffff:127.0.0.1]/", False),
    ("https://example.com/", {"allow_external_links": True}, "http://[64:ff9b::7f00:1]/", False),
    ("https://example.com/", {"allow_external_links": True}, "http://2130706433/", False),
    ("https://example.com/", {"allow_external_links": True}, "http://0x7f000001/", False),
    ("https://example.com/", {"allow_external_links": True}, "http://0177.0.0.1/", False),
    ("https://example.com/", {"allow_external_links": True}, "http://127.1/", False),
    ("https://example.com/", {"allow_external_links": True}, "http://localhost/", False),
    ("https://example.com/", {"allow_external_links": True}, "http://api.localhost/", False),
    ("https://example.com/", {"allow_external_links": True}, "https://evil.com\\@example.com/", False),
    ("https://example.com/", {"allow_external_links": True}, "https://example.com/\nfoo", False),
    ("https://example.com/", {"allow_external_links": True}, "http://93.184.216.34/", True),
    ("https://example.com/", {"allow_external_links": True}, "http://[2606:2800:220:1:248:1893:25c8:1946]/", True),
]


def test_scope_table_size() -> None:
    assert len(_SCOPE_CASES) >= 110


@pytest.mark.parametrize("start_url,kwargs,candidate,expected", _SCOPE_CASES)
def test_compiled_scope_table(
    start_url: str, kwargs: dict[str, Any], candidate: str, expected: bool
) -> None:
    scope = _make_scope(start_url, **kwargs)
    reason = scope.reason(candidate)
    if expected:
        assert reason is None, f"Expected allow for {candidate!r} under {start_url!r} {kwargs}, got {reason!r}"
    else:
        assert reason is not None, f"Expected deny for {candidate!r} under {start_url!r} {kwargs}"


@pytest.mark.parametrize(
    "bad_start",
    [
        "ftp://example.com/",
        "file:///tmp/a",
        "javascript:void(0)",
        "https://user:pass@example.com/",
        "https://@example.com/",
        "http://127.0.0.1/",
        "http://10.1.2.3/",
        "http://192.168.0.1/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://2130706433/",
        "http://0x7f000001/",
        "http://0177.0.0.1/",
        "http://127.1/",
        "http://localhost/",
        "https://example.com:99999/",
        "https://example.com/a\rb",
        "",
    ],
)
def test_compiled_scope_rejects_unsafe_start_urls(bad_start: str) -> None:
    with pytest.raises(ValueError):
        _make_scope(bad_start)


def test_start_url_pattern_override_note() -> None:
    scope_excl = _make_scope("https://example.com/start", exclude_paths=(r"^/start",))
    assert scope_excl.start_url_overrode_patterns is True
    assert "start_url_pattern_override" in scope_excl.notes
    assert scope_excl.reason("https://example.com/start") is None
    assert scope_excl.reason("https://example.com/start/child") == "excluded"

    scope_incl = _make_scope(
        "https://example.com/home", crawl_entire_domain=True, include_paths=(r"^/docs/",)
    )
    assert scope_incl.start_url_overrode_patterns is True
    assert scope_incl.reason("https://example.com/home") is None
    assert scope_incl.reason("https://example.com/docs/a") is None
    assert scope_incl.reason("https://example.com/home/other") == "not_included"


def test_scope_batch_allows_public_redirects_and_blocks_unsafe() -> None:
    scope = CompiledScope(
        CrawlRequest(kind="batch", urls=("https://a.example/1", "https://b.example/2"))
    )
    assert scope.reason("https://c.example/redirected") is None
    assert scope.reason("http://127.0.0.1/") == "non_public"
    assert scope.reason("ftp://c.example/") == "unsupported_scheme"
    assert scope.reason("https://u:p@c.example/") == "credentials_not_allowed"


def test_scope_regex_safety_and_limits() -> None:
    hostile_patterns = [
        r"(a+)+$",
        r"([a-zA-Z]+)*$",
        r"(a*)*",
        r"(a+)*",
        r"(a?)+",
        r"(a{1,5})+",
        r"(a+){2,}",
        r"(a+){2}",
        r"((a+))+",
        r"(a|aa)+",
        r"(a|a?)+",
        r"(?:a|ab)+",
        r"(?:ab|a)+",
        r"(?:foo|fo)+",
        r"(?:\w\w|\d\d)+",
        r"(?:\w|\d\w)+",
        r"(?:.+|a)+",
        r"(?:[a-z]|[a-z]a)+",
        r"(.*a){20}",
        r"^(.*)\1+$",
        r"(?=(a+)+)",
        r"a*a*a*a*b",
        r"a*b?a*",
        r".*.*.*x",
        r"^/a/.*/b/.*/c/.*$",
        r"a{100000}",
        r"(?:a{50}){50}",
        r"[unclosed",
    ]
    t0 = time.monotonic()
    for pat in hostile_patterns:
        with pytest.raises(ValueError) as exc_info:
            _make_scope("https://example.com/", exclude_paths=(pat,))
        assert pat in str(exc_info.value)
    assert time.monotonic() - t0 < 2.0

    # Also verify Python sre_parse-simplified linear patterns compile cleanly.
    benign = _make_scope(
        "https://example.com/",
        include_paths=(
            r"(?:foo|far)+",
            r"(?:\w|\d)+",
            r"(?i)\.(?:png|jpg|pdf)$",
            r"^/문서/.*",
            r"^/docs/[^/]+/[^/]+/[^/]+/[^/]+$",
        ),
    )
    assert benign.reason("https://example.com/foobar") is None
    assert benign.reason("https://example.com/문서/안내") is None

    # Pattern count and length bounds
    with pytest.raises(ValueError):
        _make_scope("https://example.com/", include_paths=tuple(f"/p{i}" for i in range(1001)))
    with pytest.raises(ValueError):
        _make_scope("https://example.com/", exclude_paths=("a" * 2001,))

    # Exact boundary: 1000 patterns of length 2000 accepted
    many = tuple("a" * 2000 for _ in range(1000))
    scope = _make_scope("https://example.com/", include_paths=many)
    assert scope.reason("https://example.com/x") == "not_included"

    # Overlong candidate path fails closed when regex patterns are set
    long_url = "https://example.com/" + ("x" * 4500)
    assert scope.reason(long_url) == "url_too_long"


def test_lazy_imports_only() -> None:
    code = ("import sys, local_crawler.crawl_engine; print([m for m in "
            "('local_crawler.job_store', 'local_crawler.crawl_dedupe', 'local_crawler.recrawl') if m in sys.modules])")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert done.stdout.strip() == "[]", done.stderr


# ---------------------------------------------------------------------------
# 2. Large fake web (2,000+ pages) with politeness & exact accounting
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_large_fake_web_politeness_and_accounting() -> None:
    clock = SimClock()
    store = FakeJobStore(clock)
    pages_per_host = 210  # 2,100 unique pages total across 10 subdomains
    hosts = [f"h{i}.site.example" for i in range(10)]
    delays = {h: 0.4 + 0.2 * (i % 4) for i, h in enumerate(hosts)}
    latencies = {h: 0.1 + 0.08 * (i % 3) for i, h in enumerate(hosts)}

    start_url = "https://site.example/root"
    delays["site.example"] = 0.5
    latencies["site.example"] = 0.1

    graph: dict[str, tuple[list[str], str, frozenset[str]]] = {}
    graph[start_url] = (
        [f"https://{h}/p0" for h in hosts]
        + ["https://site.example/root/calendar/2026/01/01", "https://external.invalid/out"],
        "Root page",
        frozenset(),
    )
    for h in hosts:
        for i in range(pages_per_host):
            url = f"https://{h}/p{i}"
            links: list[str] = []
            # Binary/branching tree keeps depth <= 10 (well inside MAX_DISCOVERY_DEPTH=100).
            if i == 0:
                links.extend(f"https://{h}/p{k}" for k in range(1, 22))
            elif 1 <= i <= 21:
                base = 22 + (i - 1) * 9
                for k in range(base, min(base + 9, pages_per_host)):
                    links.append(f"https://{h}/p{k}")
            if i % 10 == 0 and i + 2 < pages_per_host:
                links.append(f"https://{h}/p{i + 2}")
            robots: frozenset[str] = frozenset()
            if i == 50:
                robots = frozenset({"noindex"})
            if i == 60:
                # nofollow still returns page, but its links must not be followed
                links.append(f"https://{h}/should_not_follow")
                robots = frozenset({"nofollow"})
            md = f"Unique body {h} page {i}"
            if i == 70:
                md = f"Unique body {h} page 69"  # near-duplicate of p69
            graph[url] = (links, md, robots)

    async def handler(url: str, options: ReadOptions, scope: Any, validators: Any) -> PageRead:
        host = (urlsplit(url).hostname or "").lower()
        await clock.sleep(latencies[host])
        links, md, robots = graph[url]
        return _page(url, title=f"Page {url}", markdown=md, links=links, robots=robots)

    reader = FakeReader(clock, handler, crawl_delay_fn=lambda url: delays[(urlsplit(url).hostname or "").lower()])
    engine = CrawlEngine(
        store,
        reader,
        policy_factory=FakePolicy,
        clock=clock,
        sleep=clock.sleep,
        rng=random.Random(42),
        max_concurrency=6,
        per_host=2,
        max_active_jobs=4,
    )

    job = await engine.start(
        CrawlRequest(
            kind="crawl",
            urls=(start_url,),
            allow_subdomains=True,
            limit=5000,
        )
    )
    await clock.run_until(lambda: store.get(job.id).status not in ACTIVE, max_advances=100_000)

    rec = _assert_accounting(store, job.id)
    assert rec.status == "completed"
    # 1 root + 10 * 210 = 2101 total; 10 duplicates skipped -> 2091 completed
    assert rec.counts.total == 2101
    assert rec.counts.skipped == 10
    assert rec.counts.completed == 2091
    assert rec.counts.failed == 0
    assert rec.notes["calendar_trap"] == 1
    assert rec.notes["external_host"] == 1
    assert rec.notes["nofollow"] == 20
    assert rec.notes["noindex"] == 10

    # Strict concurrency and politeness invariants
    assert reader.max_global_in_flight <= 6
    for h, max_h in reader.max_host_in_flight.items():
        assert max_h <= 2, f"{h} exceeded per_host: {max_h}"
    for h, starts in reader.starts_by_host.items():
        starts_sorted = sorted(starts)
        min_gap = delays[h]
        for a, b in zip(starts_sorted, starts_sorted[1:]):
            assert b - a >= min_gap - 1e-9, f"Politeness violated on {h}: {b - a:.6f} < {min_gap}"
    for h in hosts:
        assert f"https://{h}/should_not_follow" not in reader.calls_by_url

    await engine.aclose()


# ---------------------------------------------------------------------------
# 3. Scheduling: Retry-After, backoff, recovery, delay_seconds, robots cap
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_retry_after_and_adaptive_backoff_and_recovery() -> None:
    clock = SimClock()
    store = FakeJobStore(clock)
    attempts: Counter[str] = Counter()

    async def handler(url: str, options: ReadOptions, scope: Any, validators: Any) -> PageRead:
        attempts[url] += 1
        if url.endswith("/p0") and attempts[url] == 1:
            raise ReadProblem(
                "Too Many Requests",
                code="http_error",
                status_code=429,
                retryable=True,
                retry_after=15.0,
            )
        if url.endswith("/p1") and attempts[url] == 1:
            # Huge Retry-After must be capped
            raise ReadProblem(
                "Service Unavailable",
                code="http_error",
                status_code=503,
                retryable=True,
                retry_after=99999.0,
            )
        if url.endswith("/p2") and attempts[url] <= 2:
            # Without Retry-After: exponential backoff with jitter
            raise ReadProblem(
                "Rate limited", code="http_error", status_code=429, retryable=True
            )
        if url.endswith("/nonretry"):
            raise ReadProblem(
                "Forbidden 429 non-retryable",
                code="http_error",
                status_code=429,
                retryable=False,
                retry_after=5.0,
            )
        return _page(url, markdown=f"Body {url}")

    reader = FakeReader(clock, handler)
    engine = CrawlEngine(
        store,
        reader,
        policy_factory=FakePolicy,
        clock=clock,
        sleep=clock.sleep,
        rng=random.Random(7),
        max_concurrency=4,
        per_host=3,
        max_retry_after=60.0,
    )
    urls = (
        "https://example.com/p0",
        "https://example.com/p1",
        "https://example.com/p2",
        "https://example.com/nonretry",
    ) + tuple(f"https://example.com/ok{i}" for i in range(12))

    job = await engine.start(CrawlRequest(kind="batch", urls=urls))
    await clock.run_until(lambda: store.get(job.id).status not in ACTIVE)

    rec = _assert_accounting(store, job.id)
    assert rec.status == "completed"
    assert rec.counts.failed == 1  # /nonretry was never retried
    assert attempts["https://example.com/nonretry"] == 1
    assert attempts["https://example.com/p0"] == 2
    assert attempts["https://example.com/p1"] == 2
    assert attempts["https://example.com/p2"] == 3
    assert rec.notes["retry_after_capped"] == 1

    # Verify the Retry-After=15.0 pause actually delayed subsequent host requests by >= 15s
    host_starts = sorted(reader.starts_by_host["example.com"])
    assert any(b - a >= 15.0 - 1e-9 for a, b in zip(host_starts, host_starts[1:]))
    # Verify capped Retry-After paused >= 60s
    assert any(b - a >= 60.0 - 1e-9 for a, b in zip(host_starts, host_starts[1:]))
    # After 429/503 reduced host limit to 1, sustained successes allow recovery above 1
    host_state = engine._hosts["example.com"]
    assert host_state.limit >= 2
    await engine.aclose()


@pytest.mark.asyncio
async def test_delay_seconds_forces_serial_and_caps_huge_robots_delay() -> None:
    clock = SimClock()
    store = FakeJobStore(clock)

    async def handler(url: str, options: ReadOptions, scope: Any, validators: Any) -> PageRead:
        await clock.sleep(0.2)
        return _page(url, markdown=f"Doc {url}")

    def robots_delay(url: str) -> float | None:
        if "huge.example" in url:
            return 3600.0
        if "inf.example" in url:
            return math.inf
        if "bad.example" in url:
            return -5.0
        return 1.0

    reader = FakeReader(clock, handler, crawl_delay_fn=robots_delay)
    engine = CrawlEngine(
        store,
        reader,
        policy_factory=FakePolicy,
        clock=clock,
        sleep=clock.sleep,
        max_concurrency=8,
        per_host=4,
        max_robots_delay=30.0,
    )
    job = await engine.start(
        CrawlRequest(
            kind="batch",
            urls=(
                "https://huge.example/1",
                "https://huge.example/2",
                "https://inf.example/1",
                "https://bad.example/1",
                "https://a.example/1",
                "https://b.example/1",
            ),
            delay_seconds=2.5,
            max_concurrency=8,
        )
    )
    await clock.run_until(lambda: store.get(job.id).status not in ACTIVE)
    rec = _assert_accounting(store, job.id)
    assert rec.status == "completed"
    assert rec.counts.completed == 6
    assert rec.notes["robots_crawl_delay_capped"] == 2
    # delay_seconds forces one request at a time across the entire job
    assert reader.max_global_in_flight == 1
    all_starts = sorted(t for ts in reader.starts_by_host.values() for t in ts)
    for a, b in zip(all_starts, all_starts[1:]):
        assert b - a >= 2.5 - 1e-9
    # huge.example gap must be capped at max_robots_delay (30.0), not 3600.0
    huge_starts = sorted(reader.starts_by_host["huge.example"])
    assert 30.0 - 1e-9 <= huge_starts[1] - huge_starts[0] < 100.0
    await engine.aclose()


@pytest.mark.asyncio
async def test_dead_host_circuit_breaker_does_not_stall_live_host() -> None:
    clock = SimClock()
    store = FakeJobStore(clock)
    dead_attempts = 0
    live_done_at: float | None = None

    async def handler(url: str, options: ReadOptions, scope: Any, validators: Any) -> PageRead:
        nonlocal dead_attempts, live_done_at
        if "dead.example" in url:
            dead_attempts += 1
            await clock.sleep(0.1)
            raise ReadProblem("Connection refused", code="network", retryable=True)
        await clock.sleep(0.05)
        if url.endswith("/live19"):
            live_done_at = clock.now
        return _page(url, markdown=f"Live {url}")

    reader = FakeReader(clock, handler)
    engine = CrawlEngine(
        store,
        reader,
        policy_factory=FakePolicy,
        clock=clock,
        sleep=clock.sleep,
        rng=random.Random(1),
        max_concurrency=6,
        per_host=2,
        circuit_threshold=3,
        circuit_base_cooldown=20.0,
        circuit_max_opens=2,
    )
    urls = tuple(f"https://dead.example/d{i}" for i in range(15)) + tuple(
        f"https://live.example/live{i}" for i in range(20)
    )
    job = await engine.start(CrawlRequest(kind="batch", urls=urls))
    await clock.run_until(lambda: store.get(job.id).status not in ACTIVE)

    rec = _assert_accounting(store, job.id)
    assert rec.status == "completed"
    assert rec.counts.completed == 20
    assert rec.counts.failed == 15
    assert rec.notes["host_circuit_opened"] == 1
    assert rec.notes["host_circuit_aborted"] >= 1
    # All live pages finished well before the dead host cooldown expired!
    assert live_done_at is not None and live_done_at < 5.0
    # Dead host was NOT hammered for all 15 * 3 = 45 attempts.
    assert dead_attempts <= 6
    await engine.aclose()


@pytest.mark.asyncio
async def test_circuit_breaker_recovers_when_flaky_host_returns() -> None:
    clock = SimClock()
    store = FakeJobStore(clock)
    down_until = 25.0

    async def handler(url: str, options: ReadOptions, scope: Any, validators: Any) -> PageRead:
        if clock.now < down_until:
            raise ReadProblem("Temporary outage", code="timeout", retryable=True)
        return _page(url, markdown=f"Recovered {url}")

    reader = FakeReader(clock, handler)
    engine = CrawlEngine(
        store,
        reader,
        policy_factory=FakePolicy,
        clock=clock,
        sleep=clock.sleep,
        rng=random.Random(2),
        circuit_threshold=2,
        circuit_base_cooldown=30.0,
        circuit_max_opens=3,
    )
    job = await engine.start(
        CrawlRequest(kind="batch", urls=tuple(f"https://flaky.example/p{i}" for i in range(4)))
    )
    await clock.run_until(lambda: store.get(job.id).status not in ACTIVE)

    rec = _assert_accounting(store, job.id)
    assert rec.status == "completed"
    assert rec.counts.completed == 4
    assert rec.counts.failed == 0
    assert rec.notes["host_circuit_opened"] == 1
    await engine.aclose()


@pytest.mark.asyncio
async def test_slow_host_does_not_stall_fast_and_lease_renews() -> None:
    clock = SimClock()
    store = FakeJobStore(clock)
    fast_finished_at: float | None = None

    async def handler(url: str, options: ReadOptions, scope: Any, validators: Any) -> PageRead:
        nonlocal fast_finished_at
        if "slow.example" in url:
            await clock.sleep(10.0)  # longer than lease_seconds=2.0
            return _page(url, markdown="Slow page")
        await clock.sleep(0.1)
        fast_finished_at = clock.now
        return _page(url, markdown=f"Fast {url}")

    reader = FakeReader(clock, handler)
    engine = CrawlEngine(
        store,
        reader,
        policy_factory=FakePolicy,
        clock=clock,
        sleep=clock.sleep,
        max_concurrency=4,
        per_host=1,
        lease_seconds=2.0,
    )
    job = await engine.start(
        CrawlRequest(
            kind="batch",
            urls=(
                "https://slow.example/s1",
                "https://fast.example/f1",
                "https://fast.example/f2",
                "https://fast.example/f3",
            ),
        )
    )
    await clock.run_until(lambda: store.get(job.id).status not in ACTIVE)
    rec = _assert_accounting(store, job.id)
    assert rec.status == "completed"
    assert rec.counts.completed == 4
    assert fast_finished_at is not None and fast_finished_at < 1.0
    # Slow page was read exactly once because lease renewal kept it alive.
    assert reader.calls_by_url["https://slow.example/s1"] == 1
    await engine.aclose()


@pytest.mark.asyncio
async def test_lost_lease_cancels_inflight_read() -> None:
    clock = SimClock()
    store = FakeJobStore(clock)
    started = asyncio.Event()
    cancelled = False

    async def handler(url: str, options: ReadOptions, scope: Any, validators: Any) -> PageRead:
        nonlocal cancelled
        started.set()
        try:
            await clock.sleep(10.0)
        except asyncio.CancelledError:
            cancelled = True
            raise
        return _page(url)

    reader = FakeReader(clock, handler)
    engine = CrawlEngine(
        store,
        reader,
        policy_factory=FakePolicy,
        clock=clock,
        sleep=clock.sleep,
        lease_seconds=0.9,
    )
    job = await engine.start(CrawlRequest(kind="batch", urls=("https://example.com/slow",)))
    await clock.run_until(started.is_set)
    # Steal the lease out from under the running worker.
    store.expire_lease(job.id, "example.com/slow")
    # Advance past the renew interval (0.3s); renew returns False and cancels worker.
    await clock.run_until(lambda: cancelled)
    await engine.aclose()


@pytest.mark.asyncio
async def test_fairness_and_max_active_jobs() -> None:
    clock = SimClock()
    store = FakeJobStore(clock)
    dispatch_order: list[str] = []

    async def handler(url: str, options: ReadOptions, scope: Any, validators: Any) -> PageRead:
        dispatch_order.append((urlsplit(url).hostname or ""))
        await clock.sleep(0.1)
        return _page(url, markdown=f"Doc {url}")

    reader = FakeReader(clock, handler)
    engine = CrawlEngine(
        store,
        reader,
        policy_factory=FakePolicy,
        clock=clock,
        sleep=clock.sleep,
        max_concurrency=2,
        per_host=2,
        max_active_jobs=2,
    )
    big = await engine.start(
        CrawlRequest(kind="batch", urls=tuple(f"https://big.example/p{i}" for i in range(12)))
    )
    small = await engine.start(
        CrawlRequest(kind="batch", urls=tuple(f"https://small.example/p{i}" for i in range(4)))
    )
    third = await engine.start(
        CrawlRequest(kind="batch", urls=tuple(f"https://third.example/p{i}" for i in range(2)))
    )
    await clock.run_until(
        lambda: all(store.get(j.id).status not in ACTIVE for j in (big, small, third))
    )
    for j in (big, small, third):
        assert _assert_accounting(store, j.id).status == "completed"

    # Small job interleaved with big job right away rather than waiting for all 12 big pages.
    first_eight = dispatch_order[:8]
    assert first_eight.count("small.example") >= 3
    # Third job waited until one of the first two max_active_jobs slots opened.
    first_third_idx = dispatch_order.index("third.example")
    assert first_third_idx >= 4
    await engine.aclose()


# ---------------------------------------------------------------------------
# 4. Random kills, snapshot recovery, aclose pause, and exact accounting
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_random_kills_and_resume_exact_accounting() -> None:
    rng = random.Random(2026)
    clock = SimClock()
    store = FakeJobStore(clock)

    total_pages = 300
    hosts = [f"k{i}.crawl.example" for i in range(6)]
    start_url = "https://crawl.example/start"
    all_urls = [start_url]
    graph: dict[str, list[str]] = {start_url: [f"https://{h}/p0" for h in hosts]}
    for h in hosts:
        for i in range(total_pages // len(hosts)):
            u = f"https://{h}/p{i}"
            all_urls.append(u)
            nxt = [f"https://{h}/p{i + 1}"] if i + 1 < (total_pages // len(hosts)) else []
            graph[u] = nxt

    def make_reader() -> FakeReader:
        async def handler(url: str, options: ReadOptions, scope: Any, validators: Any) -> PageRead:
            await clock.sleep(0.05 + rng.random() * 0.2)
            return _page(url, markdown=f"Unique {url}", links=graph[url])

        return FakeReader(clock, handler)

    def kill_engine(eng: CrawlEngine) -> set[str]:
        """Abruptly drop the engine without calling aclose(); return keys in flight."""
        in_flight_keys: set[str] = set()
        row = next(iter(store._jobs.values()))
        now = clock.now
        for entry in row.by_seq:
            if entry.status == "leased" and entry.lease_expires > now:
                in_flight_keys.add(entry.key)
        tasks = []
        if eng._scheduler_task is not None:
            tasks.append(eng._scheduler_task)
        for j in eng._jobs.values():
            tasks.extend(j.workers)
            if j.sitemap_task is not None:
                tasks.append(j.sitemap_task)
        for t in tasks:
            t.cancel()
        return in_flight_keys

    allowed_extra_reads: set[str] = set()
    read_counts: Counter[str] = Counter()
    policy_obj = FakePolicy(CrawlRequest(kind="crawl", urls=(start_url,)))

    reader1 = make_reader()
    eng = CrawlEngine(
        store,
        reader1,
        policy_factory=FakePolicy,
        clock=clock,
        sleep=clock.sleep,
        max_concurrency=8,
        per_host=2,
        lease_seconds=2.0,
        snapshot_every=15,
        snapshot_interval=5.0,
    )
    job = await eng.start(
        CrawlRequest(kind="crawl", urls=(start_url,), allow_subdomains=True, limit=1000)
    )

    # Kill and resume 5 times at random points, sometimes wiping or corrupting the snapshot!
    for kill_round in range(5):
        target_done = 35 * (kill_round + 1)
        await clock.run_until(
            lambda td=target_done: store.get(job.id).counts.completed >= td
            or store.get(job.id).status not in ACTIVE
        )
        if store.get(job.id).status not in ACTIVE:
            break
        in_flight = kill_engine(eng)
        allowed_extra_reads |= in_flight
        for u, cnt in reader1.calls_by_url.items():
            read_counts[policy_obj.key(u)] += cnt
        # Let cancelled tasks unwind in event loop without running aclose().
        await clock.settle(10)

        if kill_round == 1:
            # Simulate missing snapshot after crash
            store.set_state_raw(job.id, None)
        elif kill_round == 2:
            # Simulate corrupt snapshot bytes
            store.set_state_raw(job.id, b"{not valid json")

        reader1 = make_reader()
        eng = CrawlEngine(
            store,
            reader1,
            policy_factory=FakePolicy,
            clock=clock,
            sleep=clock.sleep,
            max_concurrency=8,
            per_host=2,
            lease_seconds=2.0,
            snapshot_every=15,
            snapshot_interval=5.0,
        )
        resumed = await eng.resume_interrupted()
        assert resumed == 1

    await clock.run_until(lambda: store.get(job.id).status not in ACTIVE, max_advances=50_000)
    for u, cnt in reader1.calls_by_url.items():
        read_counts[policy_obj.key(u)] += cnt

    rec = _assert_accounting(store, job.id)
    assert rec.status == "completed"
    assert rec.counts.total == len(all_urls)
    assert rec.counts.completed == len(all_urls)
    # Snapshot was persisted at a bounded rate (far fewer than total pages).
    assert 1 <= store.state_saves[job.id] < len(all_urls) // 5
    assert rec.notes["policy_restore_failed"] == 1

    # No URL lost, and no URL read twice beyond leases that were in flight at kill time.
    for u in all_urls:
        k = policy_obj.key(u)
        assert read_counts[k] >= 1, f"Lost URL: {u}"
        if read_counts[k] > 1:
            assert k in allowed_extra_reads, f"Unexpected repeat read of {u}: {read_counts[k]}"

    await eng.aclose()


@pytest.mark.asyncio
async def test_snapshot_failure_and_oversize_are_tolerated() -> None:
    clock = SimClock()
    store = FakeJobStore(clock)

    reader = FakeReader(clock, lambda u, o, s, v: _page(u, markdown=f"Doc {u}"))
    eng = CrawlEngine(
        store,
        reader,
        policy_factory=lambda req: FakePolicy(req, fail_snapshot=True),
        clock=clock,
        sleep=clock.sleep,
    )
    j1 = await eng.start(CrawlRequest(kind="batch", urls=("https://a.example/1",)))
    await clock.run_until(lambda: store.get(j1.id).status not in ACTIVE)
    rec1 = _assert_accounting(store, j1.id)
    assert rec1.status == "completed"
    assert rec1.notes["policy_snapshot_failed"] == 1

    eng2 = CrawlEngine(
        store,
        reader,
        policy_factory=lambda req: FakePolicy(req, oversize_snapshot=True),
        clock=clock,
        sleep=clock.sleep,
    )
    j2 = await eng2.start(CrawlRequest(kind="batch", urls=("https://b.example/1",)))
    await clock.run_until(lambda: store.get(j2.id).status not in ACTIVE)
    rec2 = _assert_accounting(store, j2.id)
    assert rec2.status == "completed"
    assert rec2.notes["policy_snapshot_too_large"] == 1
    await eng.aclose()
    await eng2.aclose()


@pytest.mark.asyncio
async def test_aclose_stops_quickly_and_leaves_jobs_resumable() -> None:
    # Case A: store without pause() keeps job active ("scraping"), never final "paused".
    store_plain = FakeJobStore(support_pause=False)
    started = asyncio.Event()

    async def slow_handler(url: str, options: ReadOptions, scope: Any, validators: Any) -> PageRead:
        started.set()
        await asyncio.sleep(30.0)
        return _page(url)

    reader = FakeReader(SimClock(), slow_handler)
    eng = CrawlEngine(store_plain, reader, policy_factory=FakePolicy, close_timeout=1.0)
    job = await eng.start(
        CrawlRequest(kind="batch", urls=("https://a.example/1", "https://a.example/2"))
    )
    await asyncio.wait_for(started.wait(), timeout=2.0)
    t0 = time.monotonic()
    await eng.aclose()
    assert time.monotonic() - t0 < 5.0
    assert store_plain.get(job.id).status == "scraping"
    assert store_plain.finish_calls == []

    # Case B: store with pause() transitions job to "paused", resumable by new engine.
    clock = SimClock()
    store_pause = FakeJobStore(clock, support_pause=True)
    started2 = asyncio.Event()

    async def handler2(url: str, options: ReadOptions, scope: Any, validators: Any) -> PageRead:
        started2.set()
        await asyncio.sleep(30.0)
        return _page(url)

    eng2 = CrawlEngine(store_pause, FakeReader(clock, handler2), policy_factory=FakePolicy, close_timeout=1.0)
    job2 = await eng2.start(CrawlRequest(kind="batch", urls=("https://b.example/1",)))
    await asyncio.wait_for(started2.wait(), timeout=2.0)
    await eng2.aclose()
    assert store_pause.get(job2.id).status == "paused"
    assert store_pause.pause_calls == [job2.id]

    eng3 = CrawlEngine(
        store_pause,
        FakeReader(clock, lambda u, o, s, v: _page(u, markdown="done")),
        policy_factory=FakePolicy,
        clock=clock,
        sleep=clock.sleep,
        lease_seconds=1.0,
    )
    assert await eng3.resume_interrupted() == 1
    assert await eng3.resume_interrupted() == 0  # idempotent
    await clock.run_until(lambda: store_pause.get(job2.id).status not in ACTIVE)
    assert _assert_accounting(store_pause, job2.id).status == "completed"
    await eng3.aclose()


@pytest.mark.asyncio
async def test_resume_after_kill_before_seed() -> None:
    clock = SimClock()
    store = FakeJobStore(clock)
    req = CrawlRequest(kind="crawl", urls=("https://example.com/",))
    orphan = store.create("crawl", req.to_json(), ttl_seconds=3600, max_pages=10)
    # No URLs added yet — simulate crash between create() and add().
    eng = CrawlEngine(
        store,
        FakeReader(clock, lambda u, o, s, v: _page(u, markdown="seeded")),
        policy_factory=FakePolicy,
        clock=clock,
        sleep=clock.sleep,
    )
    assert await eng.resume_interrupted() == 1
    await clock.run_until(lambda: store.get(orphan.id).status not in ACTIVE)
    rec = _assert_accounting(store, orphan.id)
    assert rec.status == "completed"
    assert rec.counts.completed == 1
    await eng.aclose()


@pytest.mark.asyncio
async def test_cancel_at_random_times_and_idempotence() -> None:
    rng = random.Random(99)
    for trial in range(8):
        clock = SimClock()
        store = FakeJobStore(clock)
        cancel_after = rng.randint(0, 12)

        async def handler(url: str, options: ReadOptions, scope: Any, validators: Any) -> PageRead:
            await clock.sleep(0.1)
            return _page(url, markdown=f"Doc {url}")

        eng = CrawlEngine(
            store,
            FakeReader(clock, handler),
            policy_factory=FakePolicy,
            clock=clock,
            sleep=clock.sleep,
            max_concurrency=4,
            per_host=2,
        )
        job = await eng.start(
            CrawlRequest(
                kind="batch",
                urls=tuple(f"https://h{i % 3}.example/p{i}" for i in range(25)),
            )
        )
        if cancel_after > 0:
            await clock.run_until(
                lambda c=cancel_after: store.get(job.id).counts.completed >= c
                or store.get(job.id).status not in ACTIVE
            )
        before_completed = store.get(job.id).counts.completed
        cancelled = await eng.cancel(job.id)
        assert cancelled is not None and cancelled.status == "cancelled"
        # Idempotent second cancel
        cancelled_again = await eng.cancel(job.id)
        assert cancelled_again is not None and cancelled_again.status == "cancelled"
        # Results so far are preserved
        assert cancelled_again.counts.completed >= before_completed
        assert await eng.cancel("nonexistent-job-id") is None
        await eng.aclose()


# ---------------------------------------------------------------------------
# 5. Fault isolation, end statuses, start non-blocking, wait, depth, external
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_reader_bug_redirect_out_of_scope_and_end_statuses() -> None:
    clock = SimClock()
    store = FakeJobStore(clock)

    async def handler(url: str, options: ReadOptions, scope: Any, validators: Any) -> PageRead:
        if url.endswith("/bug"):
            raise KeyError("secret/internal/path")
        if url.endswith("/redir"):
            # Simulate a buggy reader that did not check scope on redirect
            return _page(url, final_url="https://evil.example/escaped")
        if url.endswith("/ok"):
            return _page(url, markdown="Good page")
        raise ReadProblem("Not found", code="http_error", status_code=404, retryable=False)

    # Bypass FakeReader's scope check to exercise CrawlEngine's own defense-in-depth check.
    class UncheckedReader:
        async def crawl_delay(self, url: str) -> float | None:
            return None

        async def read(self, url: str, options: ReadOptions, *, scope: Any = None, validators: Any = None) -> PageRead:
            return await handler(url, options, scope, validators)

    eng = CrawlEngine(
        store, UncheckedReader(), policy_factory=FakePolicy, clock=clock, sleep=clock.sleep
    )
    mixed = await eng.start(
        CrawlRequest(
            kind="crawl",
            urls=("https://example.com/start",),
        )
    )
    # Better: use batch or links from /start
    await eng.cancel(mixed.id)

    batch_mixed = await eng.start(
        CrawlRequest(
            kind="batch",
            urls=(
                "https://example.com/bug",
                "https://example.com/ok",
                "https://example.com/missing",
            ),
        )
    )
    await clock.run_until(lambda: store.get(batch_mixed.id).status not in ACTIVE)
    rec = _assert_accounting(store, batch_mixed.id)
    assert rec.status == "completed"  # completed even if some pages failed
    assert rec.counts.completed == 1
    assert rec.counts.failed == 2
    errs = {e.url: e for e in store.errors(batch_mixed.id)}
    assert errs["https://example.com/bug"].code == "internal"
    assert "secret/internal/path" not in errs["https://example.com/bug"].message
    assert errs["https://example.com/missing"].code == "http_error"

    # Out-of-scope redirect in crawl mode fails that URL without crashing the job.
    crawl_redir = await eng.start(CrawlRequest(kind="crawl", urls=("https://example.com/redir",)))
    await clock.run_until(lambda: store.get(crawl_redir.id).status not in ACTIVE)
    rec_r = _assert_accounting(store, crawl_redir.id)
    assert rec_r.status == "failed"  # nothing could be read
    assert rec_r.notes["redirect_out_of_scope"] == 1
    assert store.errors(crawl_redir.id)[0].code == "out_of_scope"
    await eng.aclose()


@pytest.mark.asyncio
async def test_start_returns_at_once_and_wait_works() -> None:
    store = FakeJobStore()
    read_started = asyncio.Event()
    release = asyncio.Event()

    async def slow_sitemap(origin: str) -> tuple[list[dict[str, Any]], list[str]]:
        await asyncio.sleep(5.0)
        return [], []

    async def handler(url: str, options: ReadOptions, scope: Any, validators: Any) -> PageRead:
        read_started.set()
        await release.wait()
        return _page(url, markdown="Released!")

    eng = CrawlEngine(
        store,
        FakeReader(SimClock(), handler),
        policy_factory=FakePolicy,
        sitemap_fetch=slow_sitemap,
    )
    t0 = time.monotonic()
    job = await eng.start(CrawlRequest(kind="crawl", urls=("https://example.com/",)))
    assert time.monotonic() - t0 < 0.2

    await asyncio.wait_for(read_started.wait(), timeout=2.0)
    # wait() timeout returns current active record instead of raising
    still = await eng.wait(job.id, timeout_seconds=0.05)
    assert still is not None and still.status == "scraping"
    assert len(await eng.active()) == 1

    await eng.cancel(job.id)
    done = await eng.wait(job.id, timeout_seconds=1.0)
    assert done is not None and done.status == "cancelled"
    assert await eng.wait("missing", timeout_seconds=0.1) is None
    await eng.aclose()


@pytest.mark.asyncio
async def test_external_links_one_hop_depth_and_limit_notes() -> None:
    clock = SimClock()
    store = FakeJobStore(clock)

    pages = {
        "https://example.com/": ["https://external.org/ext", "https://example.com/a"],
        "https://external.org/ext": ["https://external.org/deep", "https://third.org/x"],
        "https://example.com/a": ["https://example.com/b"],
        "https://example.com/b": ["https://example.com/c"],
        "https://example.com/c": [],
    }
    reader = FakeReader(
        clock,
        lambda u, o, s, v: _page(u, markdown=f"M {u}", links=pages[u]),
    )
    eng = CrawlEngine(store, reader, policy_factory=FakePolicy, clock=clock, sleep=clock.sleep)

    job = await eng.start(
        CrawlRequest(
            kind="crawl",
            urls=("https://example.com/",),
            allow_external_links=True,
            max_discovery_depth=1,
        )
    )
    await clock.run_until(lambda: store.get(job.id).status not in ACTIVE)
    rec = _assert_accounting(store, job.id)
    assert rec.status == "completed"
    assert "https://external.org/ext" in reader.calls_by_url
    assert "https://external.org/deep" not in reader.calls_by_url
    assert "https://third.org/x" not in reader.calls_by_url
    assert "https://example.com/a" in reader.calls_by_url
    assert "https://example.com/b" not in reader.calls_by_url
    assert rec.notes["external_links_not_followed"] == 2
    assert rec.notes["max_depth"] == 1

    # Limit reached note
    job2 = await eng.start(
        CrawlRequest(kind="crawl", urls=("https://example.com/",), limit=2)
    )
    await clock.run_until(lambda: store.get(job2.id).status not in ACTIVE)
    rec2 = _assert_accounting(store, job2.id)
    assert rec2.counts.total == 2
    assert rec2.notes["limit_reached"] >= 1
    await eng.aclose()


# ---------------------------------------------------------------------------
# 6. Sitemap, incremental revisit, document format, size caps & discover()
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sitemap_only_include_skip_and_failures() -> None:
    clock = SimClock()
    store = FakeJobStore(clock)

    async def sitemap_fn(origin: str) -> tuple[list[dict[str, Any]], list[str]]:
        return (
            [
                {"url": "https://example.com/s1", "lastmod": "2026-12-01"},
                {"url": "https://other.invalid/skip", "lastmod": "2026-12-01"},
                {"url": "https://example.com/calendar/2026/12/01"},
            ],
            ["Minor sitemap warning"],
        )

    reader = FakeReader(
        clock,
        lambda u, o, s, v: _page(
            u, markdown=f"Body {u}", links=["https://example.com/linked"]
        ),
    )
    eng = CrawlEngine(
        store,
        reader,
        policy_factory=FakePolicy,
        sitemap_fetch=sitemap_fn,
        clock=clock,
        sleep=clock.sleep,
    )

    # sitemap="only" follows sitemap entries only, never page links.
    j_only = await eng.start(
        CrawlRequest(kind="crawl", urls=("https://example.com/",), sitemap="only")
    )
    await clock.run_until(lambda: store.get(j_only.id).status not in ACTIVE)
    rec = _assert_accounting(store, j_only.id)
    assert rec.status == "completed"
    assert rec.counts.completed == 1
    assert "https://example.com/linked" not in reader.calls_by_url
    assert rec.notes["sitemap_warning"] == 1
    assert rec.notes["external_host"] == 1
    assert rec.notes["calendar_trap"] == 1
    doc = store.results(j_only.id).documents[0]
    assert doc["metadata"]["localCrawler"]["validators"]["sitemap_lastmod"] == "2026-12-01"

    # Empty sitemap with sitemap="only" fails honestly.
    eng_empty = CrawlEngine(
        store,
        reader,
        policy_factory=FakePolicy,
        sitemap_fetch=lambda origin: ([], []),
        clock=clock,
        sleep=clock.sleep,
    )
    j_empty = await eng_empty.start(
        CrawlRequest(kind="crawl", urls=("https://example.com/",), sitemap="only")
    )
    await clock.run_until(lambda: store.get(j_empty.id).status not in ACTIVE)
    rec_e = _assert_accounting(store, j_empty.id)
    assert rec_e.status == "failed"
    assert rec_e.notes["sitemap_empty"] == 1

    # Broken sitemap with sitemap="include" fails soft and still crawls from start URL.
    async def broken_sm(origin: str) -> Any:
        raise RuntimeError("boom")

    eng_bad = CrawlEngine(
        store,
        FakeReader(clock, lambda u, o, s, v: _page(u, markdown="ok")),
        policy_factory=FakePolicy,
        sitemap_fetch=broken_sm,
        clock=clock,
        sleep=clock.sleep,
    )
    j_bad = await eng_bad.start(
        CrawlRequest(kind="crawl", urls=("https://example.com/",), sitemap="include")
    )
    await clock.run_until(lambda: store.get(j_bad.id).status not in ACTIVE)
    rec_b = _assert_accounting(store, j_bad.id)
    assert rec_b.status == "completed"
    assert rec_b.notes["sitemap_fetch_failed"] == 1

    await eng.aclose()
    await eng_empty.aclose()
    await eng_bad.aclose()


@pytest.mark.asyncio
async def test_incremental_revisit_skip_304_reuse_and_304_miss_fallback() -> None:
    clock = SimClock()
    old_md = "Cached Korean document 한국어 문서 내용"
    old_sha = hashlib.sha256(old_md.encode("utf-8")).hexdigest()
    validators_map = {
        "https://example.com/skip": Validators(etag='"s"', content_sha256="skip_sha", fetched_at=10.0),
        "https://example.com/reuse": Validators(etag='"r"', content_sha256=old_sha, fetched_at=10.0),
        "https://example.com/miss": Validators(etag='"m"', content_sha256="missing_sha", fetched_at=10.0),
        "https://example.com/changed": Validators(etag='"c"', content_sha256="old_sha", fetched_at=10.0),
    }
    docs_by_hash = {
        "skip_sha": {"markdown": "Kept", "links": [], "metadata": {}},
        old_sha: {
            "markdown": old_md,
            "links": ["https://example.com/from_reused"],
            "images": [],
            "metadata": {
                "title": "Cached Title",
                "description": "Cached Desc",
                "language": "ko",
                "contentType": "text/html",
                "localCrawler": {"robotsDirectives": []},
            },
        }
    }
    store = FakeJobStore(clock, validators_map=validators_map, docs_by_hash=docs_by_hash)

    def revisit(url: str, v: Validators | None, *, now: float, listed_lastmod: str | None) -> str:
        if url.endswith("/skip"):
            return "skip"
        if url.endswith(("/reuse", "/miss", "/changed")):
            return "conditional"
        return "full"

    async def handler(url: str, options: ReadOptions, scope: Any, validators: Any) -> PageRead:
        if url.endswith("/reuse") and validators is not None:
            return _page(url, status_code=304, not_modified=True, markdown="")
        if url.endswith("/miss") and validators is not None:
            return _page(url, status_code=304, not_modified=True, markdown="")
        if url.endswith("/changed"):
            return _page(url, markdown="Brand new text")
        return _page(url, markdown=f"Full read of {url}")

    reader = FakeReader(clock, handler)
    eng = CrawlEngine(
        store,
        reader,
        policy_factory=FakePolicy,
        revisit=revisit,
        clock=clock,
        sleep=clock.sleep,
    )
    job = await eng.start(
        CrawlRequest(
            kind="crawl",
            urls=("https://example.com/",),
            incremental=True,
            sitemap="only",  # use batch or test below
        )
    )
    await eng.cancel(job.id)

    # Test batch for all 4 incremental outcomes + fresh URL.
    j_inc = await eng.start(
        CrawlRequest(
            kind="batch",
            urls=(
                "https://example.com/skip",
                "https://example.com/reuse",
                "https://example.com/miss",
                "https://example.com/changed",
                "https://example.com/new",
            ),
            incremental=True,
        )
    )
    await clock.run_until(lambda: store.get(j_inc.id).status not in ACTIVE)
    rec = _assert_accounting(store, j_inc.id)
    assert rec.status == "completed"
    assert rec.counts.skipped == 1
    assert rec.counts.completed == 4
    assert reader.calls_by_url["https://example.com/skip"] == 0
    assert reader.calls_by_url["https://example.com/reuse"] == 1
    # /miss got 304 without stored text, so it fell back to a second full read (validators=None).
    assert reader.calls_by_url["https://example.com/miss"] == 2
    miss_calls = [v for u, v in reader.validators_seen if u.endswith("/miss")]
    assert miss_calls[0] is not None and miss_calls[1] is None

    by_src = {d["metadata"]["sourceURL"]: d for d in store.results(j_inc.id).documents}
    assert by_src["https://example.com/reuse"]["markdown"] == old_md
    assert by_src["https://example.com/reuse"]["changeStatus"] == "same"
    assert by_src["https://example.com/reuse"]["metadata"]["localCrawler"]["reusedFromHash"] is True
    assert by_src["https://example.com/miss"]["changeStatus"] == "changed"
    assert by_src["https://example.com/changed"]["changeStatus"] == "changed"
    assert by_src["https://example.com/new"]["changeStatus"] == "new"
    await eng.aclose()


@pytest.mark.asyncio
async def test_document_schema_spoof_strip_and_size_bounds() -> None:
    clock = SimClock()
    store = FakeJobStore(clock)
    png = b"\x89PNG\r\n\x1a\nfake"
    big_png = b"0" * (MAX_RESULT_BYTES + 100)

    def handler(url: str, options: ReadOptions, scope: Any, validators: Any) -> PageRead:
        if url.endswith("/rich"):
            return _page(
                url,
                title="Rich 페이지",
                markdown="본문 한국어",
                html="<p>본문</p>",
                raw_html="<html><p>본문</p></html>",
                links=["https://example.com/a"],
                images=["https://example.com/i.png"],
                screenshot_png=png,
                robots=["noindex"],
                metadata={
                    "description": "설명",
                    "language": "ko",
                    "localCrawler": {"spoofed": True},
                    "nonJson": object(),
                },
                warnings=["Minor warning"],
            )
        return _page(url, markdown="한글" * 100, screenshot_png=big_png, raw_html="x" * 1000)

    eng = CrawlEngine(
        store,
        FakeReader(clock, handler),
        policy_factory=FakePolicy,
        clock=clock,
        sleep=clock.sleep,
    )
    job = await eng.start(
        CrawlRequest(kind="batch", urls=("https://example.com/rich", "https://example.com/huge"))
    )
    await clock.run_until(lambda: store.get(job.id).status not in ACTIVE)
    rec = _assert_accounting(store, job.id)
    assert rec.status == "completed"
    docs = {d["metadata"]["sourceURL"]: d for d in store.results(job.id).documents}

    rich = docs["https://example.com/rich"]
    assert rich["markdown"] == "본문 한국어"
    assert rich["html"] == "<p>본문</p>"
    assert rich["rawHtml"] == "<html><p>본문</p></html>"
    assert rich["links"] == ["https://example.com/a"]
    assert rich["images"] == ["https://example.com/i.png"]
    assert rich["screenshot"] == f"data:image/png;base64,{base64.b64encode(png).decode('ascii')}"
    assert rich["warning"] == "Minor warning"
    meta = rich["metadata"]
    assert meta["title"] == "Rich 페이지"
    assert meta["description"] == "설명"
    assert meta["language"] == "ko"
    assert meta["sourceURL"] == "https://example.com/rich"
    assert meta["url"] == "https://example.com/rich"
    assert meta["statusCode"] == 200
    assert meta["contentType"] == "text/html"
    assert meta["noindex"] is True
    assert "nonJson" in meta and meta["nonJson"] is None
    assert "spoofed" not in meta["localCrawler"]
    # Plain JSON round-trip succeeds.
    json.dumps(rich, ensure_ascii=False)

    huge = docs["https://example.com/huge"]
    assert "screenshot" not in huge
    assert "screenshot_dropped_size_limit" in huge["warning"]
    assert huge["metadata"]["localCrawler"]["truncated"] is True
    assert len(json.dumps(huge, ensure_ascii=False).encode("utf-8")) <= MAX_RESULT_BYTES
    await eng.aclose()


@pytest.mark.asyncio
async def test_discover_dedupe_limit_and_korean_search() -> None:
    store = FakeJobStore()

    async def sitemap_fn(origin: str) -> tuple[list[dict[str, Any]], list[str]]:
        return (
            [
                {"url": "https://example.kr/guide", "title": "General Guide", "lastmod": "2026-10-01"},
                {"url": "https://example.kr/%EC%9E%85%ED%95%99/%EC%95%88%EB%82%B4", "title": "2027 입학안내"},
                {"url": "https://example.kr/scholarship", "title": "장학금 제도 소개", "description": "입학 성적 우수 장학금"},
                {"url": "https://example.kr/guide/?utm_ignored=no", "title": "Dup Guide"},
                {"url": "https://example.kr/calendar/2026/05/01", "title": "Trap"},
                {"url": "https://other.invalid/ext", "title": "External 입학"},
                {"url": "https://example.kr/unrelated", "title": "점심 메뉴"},
            ],
            ["Sitemap partial"],
        )

    reader = FakeReader(
        SimClock(),
        lambda u, o, s, v: _page(
            u,
            title="홈페이지",
            metadata={"description": "대학 포털"},
            links=[
                "https://example.kr/guide/",
                "https://example.kr/입학/수시",
                "https://example.kr/unrelated2",
            ],
        ),
    )
    eng = CrawlEngine(store, reader, policy_factory=FakePolicy, sitemap_fetch=sitemap_fn)

    all_items, warnings = await eng.discover(
        CrawlRequest(kind="crawl", urls=("https://example.kr/",), ignore_query_parameters=True)
    )
    assert "Sitemap partial" in warnings
    urls = [item["url"] for item in all_items]
    assert "https://other.invalid/ext" not in urls
    assert "https://example.kr/calendar/2026/05/01" not in urls
    # Deduplicated guide across sitemap and start page
    assert sum("example.kr/guide" in u for u in urls) == 1
    assert "https://example.kr/입학/수시" in urls

    # Korean search matches decoded percent-encoded URLs, titles, descriptions, drops non-matches,
    # and applies limit AFTER filtering/ranking!
    hits, hit_warnings = await eng.discover(
        CrawlRequest(
            kind="crawl",
            urls=("https://example.kr/",),
            ignore_query_parameters=True,
            limit=2,
        ),
        search="입학",
    )
    assert len(hits) == 2
    assert all("unrelated" not in h["url"] and "guide" not in h["url"] for h in hits)
    assert any("limit(2)" in w for w in hit_warnings)
    # Encoded /%EC%9E%85%ED%95%99/%EC%95%88%EB%82%B4 (both title AND path match) ranks first.
    assert hits[0]["url"] == "https://example.kr/%EC%9E%85%ED%95%99/%EC%95%88%EB%82%B4"

    # nofollow start page contributes no links
    nf_reader = FakeReader(
        SimClock(),
        lambda u, o, s, v: _page(u, links=["https://example.kr/secret"], robots=["nofollow"]),
    )
    eng_nf = CrawlEngine(store, nf_reader, policy_factory=FakePolicy)
    nf_items, nf_warnings = await eng_nf.discover(
        CrawlRequest(kind="crawl", urls=("https://example.kr/",), sitemap="skip")
    )
    assert [i["url"] for i in nf_items] == ["https://example.kr/"]
    assert any("nofollow" in w for w in nf_warnings)

    await eng.aclose()
    await eng_nf.aclose()


# ---------------------------------------------------------------------------
# 7. Additional edge cases: validation, fault isolation, incremental, UTF-8
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_request_and_engine_validation_bounds() -> None:
    store = FakeJobStore()
    reader = FakeReader(SimClock(), lambda u, o, s, v: _page(u))

    with pytest.raises(ValueError):
        CrawlEngine(store, reader, policy_factory=FakePolicy, max_concurrency=0)
    with pytest.raises(ValueError):
        CrawlEngine(store, reader, policy_factory=FakePolicy, per_host=0)
    with pytest.raises(ValueError):
        CrawlEngine(store, reader, policy_factory=FakePolicy, lease_seconds=math.nan)

    eng = CrawlEngine(store, reader, policy_factory=FakePolicy)
    bad_requests = [
        CrawlRequest(kind="crawl", urls=()),
        CrawlRequest(kind="crawl", urls=("https://a.example/", "https://b.example/")),
        CrawlRequest(kind="batch", urls=()),
        CrawlRequest(kind="crawl", urls=("https://a.example/",), limit=0),
        CrawlRequest(kind="crawl", urls=("https://a.example/",), max_discovery_depth=-1),
        CrawlRequest(kind="crawl", urls=("https://a.example/",), delay_seconds=-1.0),
        CrawlRequest(kind="crawl", urls=("https://a.example/",), delay_seconds=math.inf),
        CrawlRequest(kind="crawl", urls=("https://a.example/",), delay_seconds=math.nan),
        CrawlRequest(kind="crawl", urls=("https://a.example/",), max_concurrency=0),
        CrawlRequest(kind="crawl", urls=("https://a.example/",), ttl_seconds=0),
        CrawlRequest(kind="crawl", urls=("https://a.example/",), sitemap="bogus"),  # type: ignore[arg-type]
        CrawlRequest(
            kind="crawl",
            urls=("https://a.example/",),
            read=ReadOptions(timeout_seconds=0),
        ),
    ]
    for req in bad_requests:
        with pytest.raises(ValueError):
            await eng.start(req)

    with pytest.raises(ValueError):
        await eng.wait("x", -1.0)
    with pytest.raises(ValueError):
        await eng.results("x", after=-1)
    with pytest.raises(ValueError):
        await eng.results("x", limit=0)

    await eng.aclose()
    with pytest.raises(RuntimeError):
        await eng.start(CrawlRequest(kind="crawl", urls=("https://a.example/",)))
    with pytest.raises(RuntimeError):
        await eng.resume_interrupted()
    await eng.aclose()  # idempotent


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_request", [
    {"kind": "crawl", "urls": ["http://127.0.0.1/"]},
    CrawlRequest("crawl", ("https://bad.example/",), read=ReadOptions(keep_tree=True)).to_json(),
    CrawlRequest("extract", ("https://bad.example/",), limit=1, extra={"roots": []}).to_json(),
    CrawlRequest("batch", ("https://bad.example/",), read=ReadOptions(keep_tree=True),
                 extra={"scrapeOptions": {"formats": [{"type": "no_such_format"}]}}).to_json(),
])
async def test_corrupt_stored_job_request_does_not_block_healthy_resume(bad_request) -> None:
    clock = SimClock()
    store = FakeJobStore(clock)
    bad = store.create(bad_request["kind"], bad_request, ttl_seconds=60, max_pages=10)
    good_req = CrawlRequest(kind="batch", urls=("https://good.example/1",))
    good = store.create("batch", good_req.to_json(), ttl_seconds=60, max_pages=10)
    store.add(good.id, [("https://good.example/1", "good.example/1", 0)])

    eng = CrawlEngine(
        store,
        FakeReader(clock, lambda u, o, s, v: _page(u, markdown="ok")),
        policy_factory=FakePolicy,
        clock=clock,
        sleep=clock.sleep,
    )
    resumed = await eng.resume_interrupted()
    assert resumed == 1
    assert store.get(bad.id).status == "failed"
    await clock.run_until(lambda: store.get(good.id).status not in ACTIVE)
    assert _assert_accounting(store, good.id).status == "completed"
    await eng.aclose()


@pytest.mark.asyncio
async def test_incremental_edge_cases_and_reused_link_discovery() -> None:
    clock = SimClock()
    old_md = "Existing root content"
    old_sha = hashlib.sha256(old_md.encode("utf-8")).hexdigest()
    validators_map = {
        "https://example.com/": Validators(etag='"root"', content_sha256=old_sha, fetched_at=5.0),
        "https://example.com/u1": Validators(etag='"u"', content_sha256="u1_sha", fetched_at=5.0),
    }
    docs_by_hash = {
        "u1_sha": {"markdown": "Kept", "links": [], "metadata": {}},
        old_sha: {
            "markdown": old_md,
            "links": ["https://example.com/child"],
            "images": [],
            "metadata": {
                "title": "Root",
                "description": "",
                "language": "en",
                "contentType": "text/html",
                "localCrawler": {"robotsDirectives": []},
            },
        }
    }
    store = FakeJobStore(clock, validators_map=validators_map, docs_by_hash=docs_by_hash)
    seen_revisit_validators: list[tuple[str, str | None]] = []

    def revisit(url: str, v: Validators | None, *, now: float, listed_lastmod: str | None) -> str:
        seen_revisit_validators.append((url, listed_lastmod))
        if url.endswith("/"):
            return "conditional"
        if url.endswith("/child"):
            raise RuntimeError("revisit bug")
        return "bogus_decision"

    async def sitemap_fn(origin: str) -> tuple[list[dict[str, Any]], list[str]]:
        return ([{"url": "https://example.com/", "lastmod": "2026-12-20"}], [])

    async def handler(url: str, options: ReadOptions, scope: Any, validators: Any) -> PageRead:
        if url.endswith("/") and validators is not None:
            return _page(url, status_code=304, not_modified=True, markdown="")
        return _page(url, markdown=f"Fresh {url}")

    eng = CrawlEngine(
        store,
        FakeReader(clock, handler),
        policy_factory=FakePolicy,
        revisit=revisit,
        sitemap_fetch=sitemap_fn,
        clock=clock,
        sleep=clock.sleep,
    )
    job = await eng.start(
        CrawlRequest(kind="crawl", urls=("https://example.com/",), incremental=True)
    )
    await clock.run_until(lambda: store.get(job.id).status not in ACTIVE)
    rec = _assert_accounting(store, job.id)
    assert rec.status == "completed"
    assert rec.counts.completed == 2
    assert rec.notes["revisit_error"] == 1
    assert dict(seen_revisit_validators)["https://example.com/"] == "2026-12-20"
    await eng.aclose()

    # All-skipped-unchanged incremental job still completes with status="completed".
    eng_skip = CrawlEngine(
        store,
        FakeReader(clock, lambda u, o, s, v: _page(u)),
        policy_factory=FakePolicy,
        revisit=lambda u, v, **_: "skip",
        clock=clock,
        sleep=clock.sleep,
    )
    j_skip = await eng_skip.start(
        CrawlRequest(kind="batch", urls=("https://example.com/u1",), incremental=True)
    )
    await clock.run_until(lambda: store.get(j_skip.id).status not in ACTIVE)
    rec_s = _assert_accounting(store, j_skip.id)
    assert rec_s.status == "completed"
    assert rec_s.counts.skipped == 1
    await eng_skip.aclose()

    # Incremental with revisit=None and missing recrawl module notes incremental_unavailable.
    eng_none = CrawlEngine(
        store,
        FakeReader(clock, lambda u, o, s, v: _page(u, markdown="ok")),
        policy_factory=FakePolicy,
        revisit=None,
        clock=clock,
        sleep=clock.sleep,
    )
    j_none = await eng_none.start(
        CrawlRequest(kind="batch", urls=("https://example.com/u2",), incremental=True)
    )
    eng_none._revisit, eng_none._revisit_resolved = None, True      # as if recrawl were missing
    await clock.run_until(lambda: store.get(j_none.id).status not in ACTIVE)
    rec_n = _assert_accounting(store, j_none.id)
    assert rec_n.status == "completed"
    assert rec_n.notes["incremental_unavailable"] == 1
    await eng_none.aclose()


@pytest.mark.asyncio
async def test_max_attempts_4xx_closes_circuit_and_sitemap_skip() -> None:
    clock = SimClock()
    store = FakeJobStore(clock)
    sm_called = False
    attempts: Counter[str] = Counter()

    async def sm(origin: str) -> Any:
        nonlocal sm_called
        sm_called = True
        return [], []

    def handler(url: str, options: ReadOptions, scope: Any, validators: Any) -> PageRead:
        attempts[url] += 1
        if "always-timeout" in url:
            raise ReadProblem("Timed out", code="timeout", retryable=True)
        if "probe-404" in url:
            if attempts[url] <= 2:
                raise ReadProblem("Refused", code="network", retryable=True)
            raise ReadProblem("Missing", code="http_error", status_code=404, retryable=False)
        return _page(url, markdown="ok")

    eng = CrawlEngine(
        store,
        FakeReader(
            clock,
            handler,
            crawl_delay_fn=lambda u: (_ for _ in ()).throw(
                ReadProblem("robots error", code="network")
            ),
        ),
        policy_factory=FakePolicy,
        sitemap_fetch=sm,
        clock=clock,
        sleep=clock.sleep,
        max_attempts=3,
        circuit_threshold=2,
        circuit_base_cooldown=10.0,
    )
    # sitemap="skip" never calls sitemap_fetch
    j1 = await eng.start(
        CrawlRequest(kind="crawl", urls=("https://example.com/",), sitemap="skip")
    )
    await clock.run_until(lambda: store.get(j1.id).status not in ACTIVE)
    assert sm_called is False
    assert _assert_accounting(store, j1.id).status == "completed"

    # Retries stop at max_attempts=3
    j2 = await eng.start(
        CrawlRequest(kind="batch", urls=("https://always-timeout.example/x",))
    )
    await clock.run_until(lambda: store.get(j2.id).status not in ACTIVE)
    assert attempts["https://always-timeout.example/x"] == 3
    assert _assert_accounting(store, j2.id).status == "failed"

    # Half-open probe returning 404 proves the host is reachable and closes the circuit
    j3 = await eng.start(
        CrawlRequest(
            kind="batch",
            urls=("https://probe-404.example/a", "https://probe-404.example/b"),
        )
    )
    await clock.run_until(lambda: store.get(j3.id).status not in ACTIVE)
    assert eng._hosts["probe-404.example"].circuit_open_until == 0.0
    assert eng._hosts["probe-404.example"].connect_failures == 0

    # sitemap="only" without sitemap_fetch fails honestly
    eng_no_sm = CrawlEngine(
        store,
        FakeReader(clock, lambda u, o, s, v: _page(u)),
        policy_factory=FakePolicy,
        clock=clock,
        sleep=clock.sleep,
    )
    j4 = await eng_no_sm.start(
        CrawlRequest(kind="crawl", urls=("https://example.com/",), sitemap="only")
    )
    await clock.run_until(lambda: store.get(j4.id).status not in ACTIVE)
    rec4 = _assert_accounting(store, j4.id)
    assert rec4.status == "failed"
    assert rec4.notes["sitemap_unavailable"] == 1
    await eng.aclose()
    await eng_no_sm.aclose()


@pytest.mark.asyncio
async def test_huge_korean_markdown_truncates_utf8_safely() -> None:
    clock = SimClock()
    store = FakeJobStore(clock)
    huge_md = "가나다라마바사아자차" * 400_000  # ~12 MB UTF-8
    reader = FakeReader(clock, lambda u, o, s, v: _page(u, markdown=huge_md))
    eng = CrawlEngine(store, reader, policy_factory=FakePolicy, clock=clock, sleep=clock.sleep)
    job = await eng.start(CrawlRequest(kind="batch", urls=("https://example.kr/big",)))
    await clock.run_until(lambda: store.get(job.id).status not in ACTIVE)
    rec = _assert_accounting(store, job.id)
    assert rec.status == "completed"
    doc = store.results(job.id).documents[0]
    assert "markdown_truncated_size_limit" in doc["warning"]
    assert doc["metadata"]["localCrawler"]["truncated"] is True
    encoded = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    assert len(encoded) <= MAX_RESULT_BYTES
    # Valid UTF-8 with no replacement characters
    assert "\ufffd" not in doc["markdown"]
    await eng.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("empty", [False, True])
async def test_discover_puts_the_start_page_before_a_large_sitemap(empty) -> None:
    async def sm(origin: str) -> tuple[list[dict[str, Any]], list[str]]:
        rows = [{"url": f"https://example.com/old/{i}"} for i in range(50)]
        return [*rows, {"url": "https://example.com/news", "lastmod": "2026-12-01"}], []

    def read(url: str, o: ReadOptions, s: Any, v: Any) -> PageRead:
        links = ("https://example.com/news", "https://example.com/about")
        if empty:       # a page of menus only has no text, but its links still lead on
            raise ReadProblem("empty", code="empty", links=links)
        return _page(url, title="Home", links=links)

    eng = CrawlEngine(FakeJobStore(), FakeReader(SimClock(), read), policy_factory=FakePolicy, sitemap_fetch=sm)
    items, warnings = await eng.discover(CrawlRequest(kind="crawl", urls=("https://example.com/",), limit=4))
    assert [item["url"] for item in items] == [
        "https://example.com/", "https://example.com/news", "https://example.com/about", "https://example.com/old/0"]
    assert items[1]["lastmod"] == "2026-12-01"
    assert any("empty" in w for w in warnings) is empty
    await eng.aclose()


@pytest.mark.asyncio
async def test_discover_edge_cases() -> None:
    store = FakeJobStore()

    async def broken_sm(origin: str) -> Any:
        raise RuntimeError("sm down")

    def broken_read(url: str, o: ReadOptions, s: Any, v: Any) -> PageRead:
        raise ReadProblem("blocked", code="challenge")

    eng = CrawlEngine(
        store,
        FakeReader(SimClock(), broken_read),
        policy_factory=FakePolicy,
        sitemap_fetch=broken_sm,
    )
    with pytest.raises(ValueError):
        await eng.discover(CrawlRequest(kind="batch", urls=("https://example.com/",)))

    items, warnings = await eng.discover(CrawlRequest(kind="crawl", urls=("https://example.com/",)))
    assert items == []
    assert any("사이트맵" in w for w in warnings)
    assert any("challenge" in w for w in warnings)

    # Whitespace search returns all; unmatched search drops everything; multi-token ranks combined hit first
    async def sm(origin: str) -> tuple[list[dict[str, Any]], list[str]]:
        return (
            [
                {"url": "https://example.kr/a", "title": "서울대학교 소개"},
                {"url": "https://example.kr/b", "title": "서울대학교 입학처 안내"},
                {"url": "https://example.kr/c", "title": "카페 메뉴"},
            ],
            [],
        )

    eng2 = CrawlEngine(
        store,
        FakeReader(SimClock(), lambda u, o, s, v: _page(u, title="홈")),
        policy_factory=FakePolicy,
        sitemap_fetch=sm,
    )
    all_ws, _ = await eng2.discover(
        CrawlRequest(kind="crawl", urls=("https://example.kr/",)), search="   "
    )
    assert len(all_ws) == 4
    none_hit, _ = await eng2.discover(
        CrawlRequest(kind="crawl", urls=("https://example.kr/",)), search="존재하지않는단어"
    )
    assert none_hit == []
    multi, _ = await eng2.discover(
        CrawlRequest(kind="crawl", urls=("https://example.kr/",)), search="서울대학교 입학"
    )
    assert [m["url"] for m in multi] == ["https://example.kr/b", "https://example.kr/a"]
    await eng.aclose()
    await eng2.aclose()


async def test_a_huge_sitemap_neither_blocks_other_work_nor_is_read_beyond_the_limit() -> None:
    checked: list[str] = []

    class SlowPolicy(FakePolicy):
        def trap(self, url: str, depth: int) -> str | None:
            checked.append(url)
            time.sleep(0.001)
            return super().trap(url, depth)

    async def sitemap_fn(origin: str) -> tuple[list[dict[str, Any]], list[str]]:
        return [{"url": f"https://example.com/page-{i}"} for i in range(400)], []

    engine = CrawlEngine(FakeJobStore(), FakeReader(SimClock(), lambda u, o, s, v: _page(u, title="T")),
                         policy_factory=SlowPolicy, sitemap_fetch=sitemap_fn)
    request = CrawlRequest(kind="crawl", urls=("https://example.com/",), limit=10)
    items, warnings = await engine.discover(request)
    assert len(items) == 10 and len(checked) <= 12 and any("limit(10)" in warning for warning in warnings)

    ticks = 0
    search = asyncio.create_task(engine.discover(request, search="page"))
    while not search.done():
        await asyncio.sleep(0.01)
        ticks += 1
    assert len((await search)[0]) == 10 and ticks >= 10     # all 400 were compared, beside other work

    checked.clear()
    search = asyncio.create_task(engine.discover(request, search="page"))
    while len(checked) < 5:
        await asyncio.sleep(0)
    search.cancel()
    with pytest.raises(asyncio.CancelledError):
        await search
    seen = len(checked)
    await asyncio.sleep(0.05)
    assert len(checked) <= seen + 2
    await engine.aclose()


@pytest.mark.asyncio
async def test_discovery_discards_titles_and_links_from_a_private_reader() -> None:
    clock = SimClock()
    start = "https://example.org/"
    signed = PageRead(start, start, 200, title="private-marker", links=(start + "private-marker",), private=True)
    reader = FakeReader(clock, lambda *_: signed)
    engine = CrawlEngine(FakeJobStore(clock), reader, policy_factory=FakePolicy)
    try:
        items, warnings = await engine.discover(CrawlRequest(kind="crawl", urls=(start,), sitemap="skip"))
        assert not items and any("login" in w for w in warnings)
        assert "private-marker" not in str(warnings)
    finally:
        await engine.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["private", "private_304", "private_retry", "stored_private"])
async def test_jobs_never_follow_or_reuse_marked_pages(scenario) -> None:
    clock = SimClock()
    start = "https://example.org/"
    hidden = start + "private-marker"
    saved = {"markdown": "private-marker", "links": [hidden], "metadata": {"private": True}}
    digest = hashlib.sha256(b"private-marker").hexdigest()
    store = FakeJobStore(clock, validators_map={start: Validators(etag='"v1"', content_sha256=digest)},
                         docs_by_hash={digest: saved} if scenario == "stored_private" else {})

    def read(url, options, scope, validators):
        if validators is not None and scenario != "private":
            return PageRead(url, url, 304, not_modified=True, private=scenario == "private_304")
        if scenario == "stored_private":
            return _page(url, markdown="public data")
        return PageRead(url, url, 200, markdown="private-marker", links=(hidden,), metadata={"sign_in": {}})

    reader = FakeReader(clock, read)
    engine = CrawlEngine(store, reader, policy_factory=FakePolicy, clock=clock, sleep=clock.sleep,
                         revisit=lambda *a, **kw: "conditional")
    try:
        job = await engine.start(CrawlRequest(kind="crawl", urls=(start,), incremental=True, sitemap="skip"))
        await clock.run_until(lambda: store.get(job.id).status not in ACTIVE)
        record = _assert_accounting(store, job.id)
        docs = store.results(job.id).documents
        errors = store.errors(job.id)
        assert reader.calls_by_url == {start: 2 if scenario in ("private_retry", "stored_private") else 1}
        assert "private-marker" not in repr((record, docs, errors))
        if scenario == "stored_private":
            assert not errors and docs[0]["markdown"] == "public data"
        else:
            assert not docs and len(errors) == 1 and errors[0].code == "login"
    finally:
        await engine.aclose()
