"""Shared types between the parts of the site crawler. No I/O here.

    PageReader        page_reader.py      reads one URL through the ordinary safe pipeline
    JobStore          job_store.py        jobs, their URL queue and results in jobs.db; survives a kill
    CrawlEngine       crawl_engine.py     schedules reads per host and feeds discovered links back
    UrlPolicy         crawl_dedupe.py     which spellings are one page, which paths are traps
    plan_revisit()    recrawl.py          skip, conditional or full read for a page seen before
    build_v2_router() api_v2.py           Firecrawl v2 compatible HTTP routes on top of all of these

The parts meet only through these types, so each can be tested with a fake of the others.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol

from .errors import CrawlerError

if TYPE_CHECKING:
    from .page_source import ParsedPage

__all__ = ["ACTIVE", "CrawlManager", "CrawlRequest", "CrawlScope", "JobCounts", "JobKind", "JobRecord", "JobStatus", "JobStore",
           "PageRead", "PageReader", "ReadOptions", "ReadProblem", "ResultPage", "Task", "TaskError",
           "UrlPolicy", "Validators"]

JobKind = Literal["crawl", "batch", "extract"]
# Firecrawl's public words. "paused" is ours: the process stopped and the job waits to be resumed.
JobStatus = Literal["scraping", "paused", "completed", "failed", "cancelled"]
ACTIVE: tuple[JobStatus, ...] = ("scraping", "paused")

MAX_JOB_PAGES = 100_000
MAX_DISCOVERY_DEPTH = 100
MAX_RESULT_BYTES = 8 * 1024 * 1024      # one stored document, before compression
MAX_LINKS_PER_PAGE = 20_000


@dataclass(frozen=True)
class ReadOptions:
    """How to read one page. Defaults suit ordinary crawling."""
    mode: Literal["auto", "static", "dynamic"] = "auto"
    max_age_seconds: int = 0             # accept a saved copy up to this age; 0 reads again
    wait_for_selector: str | None = None
    wait_ms: int = 0
    mobile: bool = False
    screenshot: Literal["viewport", "full"] | None = None
    raw_html: bool = False               # keep the response body as text for the rawHtml format
    html: bool = False                   # keep the cleaned HTML
    timeout_seconds: float = 60.0
    store: bool = True                   # False: leave no page and no original file behind
    pdf_mode: str = "auto"               # auto, fast or ocr
    pdf_seconds: float = 20.0            # for the reading of one PDF, OCR included; the time limit of the page also holds
    pdf_max_pages: int | None = None
    pdf_pages: bool = False              # metadata["pdfPages"]: where the text of each page stands in the Markdown
    pdf_blocks: bool = False             # metadata["pdfBlocks"]: every block with its place on the page
    read_pdf: bool = True                # False: such a file is refused
    read_images: bool = True
    keep_tree: bool = False             # reuse the visible document for extraction during this read
    include_frames: bool = True


@dataclass(frozen=True)
class Validators:
    """What a server said about one version of a page, for a cheap later check."""
    etag: str | None = None
    last_modified: str | None = None
    sitemap_lastmod: str | None = None
    content_sha256: str | None = None
    fetched_at: float | None = None      # epoch seconds


@dataclass(frozen=True)
class PageRead:
    """One successfully read page (or a 304 answer: not_modified=True and no text)."""
    url: str                             # as requested, normalized
    final_url: str                       # after redirects
    status_code: int
    title: str = ""
    markdown: str = ""
    links: tuple[str, ...] = ()          # absolute http(s) links in document order, unfiltered
    images: tuple[str, ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)   # JSON-safe: language, description, og:*, ...
    canonical_url: str | None = None     # declared by the page; a hint, never proof
    robots_directives: frozenset[str] = frozenset()             # lower case: noindex, nofollow, ...
    content_type: str = "text/html"
    rendered: bool = False               # a browser ran the page
    html: str | None = None
    raw_html: str | None = None
    screenshot_png: bytes | None = None
    validators: Validators = Validators()
    not_modified: bool = False
    warnings: tuple[str, ...] = ()
    content_sha256: str = ""             # of the full Markdown, UTF-8
    bytes_downloaded: int = 0
    document: ParsedPage | None = field(default=None, repr=False, compare=False)
    extraction_source_sha256: str = ""   # exact source for jobs that also read outside the main text
    private: bool = False


def is_private(page: PageRead | Mapping) -> bool:
    """Check both the captured page and metadata preserved by readers and imports."""
    def marked(values):
        return isinstance(values, Mapping) and (bool(values.get("private")) or values.get("sign_in") is not None)

    if isinstance(page, PageRead):
        return page.private or marked(page.metadata)
    crawl = page.get("crawl_read")
    return (marked(page) or marked(page.get("metadata")) or marked(crawl)
            or (isinstance(crawl, Mapping) and marked(crawl.get("metadata"))))


# A page problem's codes, in the vocabulary of errors.ERROR_CODES.
_ERROR_CODES = {
    "robots_denied": "robots_disallowed", "not_public": "non_public_destination", "dns": "dns_error",
    "tls": "tls_error", "timeout": "timeout", "network": "network_error", "http_error": "http_error",
    "too_large": "too_large", "login": "login_required", "challenge": "challenge", "empty": "empty",
    "out_of_scope": "redirect_out_of_scope",
}


class ReadProblem(CrawlerError):
    """A page that could not be read. The message is safe to show; codes are stable.

    Codes: robots_denied, not_public, dns, tls, timeout, network, http_error, too_large, unsupported,
    login, challenge, empty, out_of_scope, internal.
    """

    def __init__(self, message: str, *, code: str, status_code: int | None = None,
                 retryable: bool = False, retry_after: float | None = None, links: Sequence[str] = (),
                 final_url: str | None = None, robots_directives: frozenset[str] = frozenset()):
        super().__init__(message)
        # Of an "empty" page: navigation without text still leads a crawl to other pages.
        self.links, self.final_url, self.robots_directives = tuple(links), final_url, robots_directives
        self.code, self.status_code = code, status_code
        self.retryable, self.retry_after = retryable, retry_after

    @property
    def error_code(self) -> str:
        return _ERROR_CODES.get(self.code, "unsupported")


@dataclass(frozen=True)
class CrawlRequest:
    """One validated job request. to_json()/from_json() round-trip exactly, so a job can resume."""
    kind: JobKind
    urls: tuple[str, ...]                       # crawl: exactly one start URL; batch: 1..MAX_JOB_PAGES
    include_paths: tuple[str, ...] = ()         # regular expressions on the path (or full URL)
    exclude_paths: tuple[str, ...] = ()         # exclusions win
    regex_on_full_url: bool = False
    limit: int = 10_000
    max_discovery_depth: int | None = None      # the start page and sitemap pages have depth 0
    crawl_entire_domain: bool = False           # also siblings and parents of the start path
    allow_subdomains: bool = False
    allow_external_links: bool = False          # external pages are read, their links are not followed
    ignore_query_parameters: bool = False
    deduplicate_similar: bool = True
    sitemap: Literal["include", "skip", "only"] = "include"
    delay_seconds: float | None = None          # forces one request at a time per job
    max_concurrency: int | None = None
    incremental: bool = False                   # use validators of earlier jobs to skip unchanged pages
    ttl_seconds: float = 24 * 3600
    read: ReadOptions = ReadOptions()
    extra: Mapping[str, Any] = field(default_factory=dict)      # API data echoed back: formats, webhook, origin

    def to_json(self) -> dict[str, Any]:
        value = {name: getattr(self, name) for name in self.__dataclass_fields__}
        value.update(urls=list(self.urls), include_paths=list(self.include_paths),
                     exclude_paths=list(self.exclude_paths), extra=dict(self.extra),
                     read={name: getattr(self.read, name) for name in self.read.__dataclass_fields__})
        return value

    @classmethod
    def from_json(cls, value: Mapping[str, Any]) -> CrawlRequest:
        known = {name: item for name, item in value.items() if name in cls.__dataclass_fields__}
        for name in ("urls", "include_paths", "exclude_paths"):
            known[name] = tuple(known.get(name, ()))
        known["read"] = ReadOptions(**known.get("read", {}))
        return cls(**known)


class PageReader(Protocol):
    async def read(self, url: str, options: ReadOptions, *, scope: CrawlScope | None = None,
                   validators: Validators | None = None) -> PageRead:
        """Read one page. Every redirect hop must satisfy scope. Raises ReadProblem only."""

    async def crawl_delay(self, url: str) -> float | None:
        """The robots.txt Crawl-delay that applies to us, if any. Raises ReadProblem."""


class CrawlScope(Protocol):
    """Which URLs belong to a job. Implemented in crawl_engine.py from the request options."""

    def reason(self, url: str) -> str | None:
        """None if the URL belongs to the job, otherwise a short stable reason."""


class UrlPolicy(Protocol):
    """Which URLs are the same page. Implemented in crawl_dedupe.py; one instance per job."""

    def key(self, url: str) -> str:
        """Two URLs with one key are read once. Deterministic across processes and versions."""

    def trap(self, url: str, depth: int) -> str | None:
        """A reason to leave a URL out (repeating path, calendar, endless facets), or None."""

    def duplicate_of(self, page: PageRead) -> str | None:
        """URL of an earlier page with the same or nearly the same text, or None. Records the page."""

    def snapshot(self) -> bytes:
        """State for a later process; restore() of the same class accepts it."""

    def restore(self, state: bytes) -> None: ...


@dataclass(frozen=True)
class Task:
    """One leased URL. Whoever holds the lease reports complete, retry or fail before it expires."""
    job_id: str
    seq: int                             # unique within the job, in discovery order
    url: str
    key: str
    host: str
    depth: int
    attempts: int                        # including this one, so the first lease says 1
    lease_token: str
    discovered_from: str | None = None


@dataclass(frozen=True)
class TaskError:
    url: str
    code: str
    message: str
    at: float
    status_code: int | None = None
    attempts: int = 1


@dataclass(frozen=True)
class JobCounts:
    total: int = 0                       # accepted into the job
    queued: int = 0
    leased: int = 0
    completed: int = 0
    failed: int = 0
    skipped: int = 0                     # duplicates and cancelled remainders; reasons are in the job


@dataclass(frozen=True)
class JobRecord:
    id: str                              # UUID text
    kind: JobKind
    status: JobStatus
    request: Mapping[str, Any]           # validated request as JSON, enough to resume the job
    created_at: float
    updated_at: float
    expires_at: float
    counts: JobCounts
    error: str | None = None
    notes: Mapping[str, int] = field(default_factory=dict)      # reason -> count (skips, limits)
    extraction: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ResultPage:
    documents: tuple[Mapping[str, Any], ...]
    next_after: int | None               # pass as `after` for the next page; None at the end


class JobStore(Protocol):
    """Durable jobs. Every method is synchronous, short and safe from several threads."""

    def create(self, kind: JobKind, request: Mapping[str, Any], *, ttl_seconds: float,
               max_pages: int) -> JobRecord: ...

    def get(self, job_id: str) -> JobRecord | None: ...

    def list(self, *, statuses: Sequence[JobStatus] | None = None, limit: int = 100) -> list[JobRecord]: ...

    def add(self, job_id: str, urls: Sequence[tuple[str, str, int]], *, discovered_from: str | None = None) -> int:
        """Queue (url, key, depth). A key already in the job is ignored. Never exceeds max_pages."""

    def lease(self, job_id: str, *, owner: str, limit: int, seconds: float,
              exclude_hosts: Sequence[str] = ()) -> list[Task]:
        """Take ready URLs, lowest depth first, then discovery order. Expired leases are ready again."""

    def renew(self, task: Task, seconds: float) -> bool: ...

    def complete(self, task: Task, document: Mapping[str, Any],
                 discovered: Sequence[tuple[str, str, int]] = (), *, state: bytes | None = None) -> bool:
        """Save the result, queue discovered URLs, store engine state and end the lease in ONE transaction.

        False if the lease is no longer ours; nothing is changed then.
        """

    def retry(self, task: Task, error: TaskError, *, delay_seconds: float) -> bool: ...

    def fail(self, task: Task, error: TaskError) -> bool: ...

    def skip(self, task: Task, reason: str) -> bool: ...

    def note(self, job_id: str, reason: str, count: int = 1) -> None: ...

    def state(self, job_id: str) -> bytes | None: ...

    def save_extraction(self, job_id: str, state: Mapping) -> bool: ...

    def finish(self, job_id: str, status: JobStatus, *, error: str | None = None) -> bool:
        """Move an active job to a final status. A final status never changes again."""

    def results(self, job_id: str, *, after: int = 0, limit: int = 100,
                max_bytes: int = 10 * 1024 * 1024) -> ResultPage: ...

    def errors(self, job_id: str) -> list[TaskError]: ...

    def purge_expired(self, now: float) -> int: ...


class CrawlManager(Protocol):
    """What the HTTP API, MCP tools, CLI and web app use. Implemented in crawl_engine.py."""

    async def start(self, request: CrawlRequest) -> JobRecord:
        """Validate, store and begin a job. Returns at once. ValueError for a bad request."""

    async def status(self, job_id: str) -> JobRecord | None: ...

    async def results(self, job_id: str, *, after: int = 0, limit: int = 100) -> ResultPage: ...

    async def errors(self, job_id: str) -> list[TaskError]: ...

    async def active(self) -> list[JobRecord]: ...

    async def cancel(self, job_id: str) -> JobRecord | None:
        """Stop soon; reads in flight are abandoned. Results so far stay. Idempotent."""

    async def wait(self, job_id: str, timeout_seconds: float) -> JobRecord | None: ...

    async def recent(self, limit: int = 100) -> list[JobRecord]:
        """Kept jobs of any status, newest first."""

    async def purge_expired(self) -> int:
        """Delete jobs whose keeping time has passed. Returns how many."""

    async def resume_interrupted(self, job_id: str | None = None) -> int:
        """Continue jobs (or one) that no living process is running. Returns how many. Safe to repeat."""

    async def discover(self, request: CrawlRequest, *, search: str | None = None) -> tuple[list[dict[str, Any]], list[str]]:
        """Map a site without reading its pages: ([{url, title?, description?, lastmod?}], warnings)."""

    async def aclose(self) -> None:
        """Stop work quickly and leave active jobs resumable (status paused)."""
