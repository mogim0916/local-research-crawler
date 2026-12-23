"""Safe, non-blocking Firecrawl v2 webhook validation and delivery.

Every delivery re-resolves the destination host, rejects any non-public address,
connects to a pinned IP literal with the original Host and TLS SNI, and refuses
redirects. Secret headers, signing keys and payloads are never logged.

Persistence: when ``outbox_path`` is supplied, terminal events (``completed``
and ``failed``) for webhooks *without* custom headers are persisted in SQLite so
``replay_pending()`` can retry them after a restart. In-memory mode (no
``outbox_path``) does not survive restarts, and webhooks carrying custom headers
are intentionally kept memory-only so bearer tokens or cookies are not written
to disk in plaintext.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import math
import re
import sqlite3
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx

from .crawl_contract import JobKind
from .network import CrawlerNetworkError, REDIRECT_CODES, USER_AGENT, Resolver, _origin, _resolve, connectable_addresses, normalize_url
from .tls_chain import verified_context

logger = logging.getLogger(__name__)

WebhookEventName = Literal["started", "page", "completed", "failed"]
ALL_WEBHOOK_EVENTS: tuple[WebhookEventName, ...] = ("started", "page", "completed", "failed")
TERMINAL_EVENTS: frozenset[str] = frozenset({"completed", "failed"})

MAX_WEBHOOK_URL_CHARS = 4096
MAX_WEBHOOK_HEADERS = 32
MAX_HEADER_NAME_CHARS = 128
MAX_HEADER_VALUE_CHARS = 4096
MAX_METADATA_BYTES = 64 * 1024
MAX_METADATA_DEPTH = 12
MAX_PAYLOAD_BYTES = 2 * 1024 * 1024
DEFAULT_MAX_QUEUE = 1024
DEFAULT_TERMINAL_RESERVE = 128
DEFAULT_TIMEOUT_SECONDS = 10.0
DEFAULT_MAX_RETRIES = 3
DEFAULT_RETRY_DELAYS: tuple[float, ...] = (1.0, 3.0, 9.0)
DEFAULT_MAX_RETRY_AFTER = 30.0
DEFAULT_MAX_CONCURRENCY = 4
DEFAULT_OUTBOX_MAX_ROWS = 1000
DEFAULT_OUTBOX_TTL_SECONDS = 7 * 24 * 3600

# RFC 9110 field-name token characters.
_HEADER_NAME_RE = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
_HOP_BY_HOP_HEADERS = frozenset({
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "trailers",
    "transfer-encoding",
    "upgrade",
})
_FORBIDDEN_HEADERS = _HOP_BY_HOP_HEADERS | frozenset({
    "host",
    "content-length",
    "content-type",
    "user-agent",
    "x-firecrawl-event",
    "x-firecrawl-signature",
})
_RETRYABLE_STATUSES = frozenset({408, 429})
_ALLOWED_WEBHOOK_KEYS = frozenset({"url", "headers", "metadata", "events"})


@dataclass(frozen=True)
class WebhookConfig:
    """Validated webhook subscription for a crawl or batch_scrape job."""

    url: str
    headers: tuple[tuple[str, str], ...] = ()
    metadata: Mapping[str, Any] | None = None
    events: frozenset[WebhookEventName] = frozenset(ALL_WEBHOOK_EVENTS)

    def safe_summary(self) -> dict[str, Any]:
        """Serializable representation for JobRecord.extra (omits custom header values)."""
        summary: dict[str, Any] = {"url": self.url, "events": sorted(self.events)}
        if self.metadata is not None:
            summary["metadata"] = self.metadata
        if self.headers:
            summary["headerNames"] = [name for name, _ in self.headers]
        return summary

    def accepts(self, event: WebhookEventName) -> bool:
        return event in self.events


@dataclass(frozen=True)
class DeliveryAttempt:
    event_id: str
    job_id: str
    event_type: str
    attempts: int
    status: Literal["delivered", "failed", "dropped"]
    status_code: int | None = None
    error_code: str | None = None


@dataclass(frozen=True)
class _QueuedEvent:
    event_id: str
    job_id: str
    kind: JobKind
    event: WebhookEventName
    event_type: str
    config: WebhookConfig
    body: bytes
    persisted: bool = False
    created_at: float = field(default_factory=time.time)


def _check_json_depth(value: Any, depth: int = 0) -> None:
    if depth > MAX_METADATA_DEPTH:
        raise ValueError("webhook.metadata nesting exceeds maximum depth.")
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("webhook.metadata keys must be strings.")
            _check_json_depth(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _check_json_depth(item, depth + 1)
    elif isinstance(value, float) and not math.isfinite(value):
        raise ValueError("webhook.metadata must not contain NaN or Infinity.")


def _validate_header_pair(name: Any, value: Any) -> tuple[str, str]:
    if not isinstance(name, str) or not isinstance(value, str):
        raise ValueError("webhook.headers names and values must be strings.")
    clean_name = name.strip()
    if not clean_name or len(clean_name) > MAX_HEADER_NAME_CHARS or not _HEADER_NAME_RE.fullmatch(clean_name):
        raise ValueError("webhook.headers contains an invalid header name.")
    lower = clean_name.lower()
    if lower in _FORBIDDEN_HEADERS:
        raise ValueError(f"webhook.headers does not allow '{clean_name}'.")
    if len(value) > MAX_HEADER_VALUE_CHARS:
        raise ValueError(f"webhook.headers value for '{clean_name}' exceeds {MAX_HEADER_VALUE_CHARS} characters.")
    if any(ord(ch) < 32 and ch != "\t" or ord(ch) == 127 for ch in value):
        raise ValueError(f"webhook.headers value for '{clean_name}' contains control characters.")
    try:
        value.encode("latin-1")
    except UnicodeEncodeError as exc:
        raise ValueError(f"webhook.headers value for '{clean_name}' must be valid HTTP header text.") from exc
    return clean_name, value


def validate_webhook_config(raw: Any) -> WebhookConfig:
    """Validate a Firecrawl v2 webhook object without performing DNS I/O."""
    if not isinstance(raw, Mapping):
        raise ValueError("webhook must be an object.")
    unknown = sorted(set(raw.keys()) - _ALLOWED_WEBHOOK_KEYS)
    if unknown:
        raise ValueError(f"Unknown webhook field(s): {', '.join(unknown)}.")
    raw_url = raw.get("url")
    if not isinstance(raw_url, str) or not raw_url.strip():
        raise ValueError("webhook.url must be a non-empty http(s) URL string.")
    if len(raw_url) > MAX_WEBHOOK_URL_CHARS:
        raise ValueError(f"webhook.url exceeds {MAX_WEBHOOK_URL_CHARS} characters.")
    try:
        clean_url = normalize_url(raw_url)
    except CrawlerNetworkError as exc:
        raise ValueError(f"webhook.url is invalid: {exc}") from None
    parts = urlsplit(clean_url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ValueError("webhook.url must use http or https with a valid hostname.")

    headers_list: list[tuple[str, str]] = []
    seen_header_names: set[str] = set()
    raw_headers = raw.get("headers")
    if raw_headers is not None:
        if not isinstance(raw_headers, Mapping):
            raise ValueError("webhook.headers must be an object.")
        if len(raw_headers) > MAX_WEBHOOK_HEADERS:
            raise ValueError(f"webhook.headers supports at most {MAX_WEBHOOK_HEADERS} headers.")
        for name, value in raw_headers.items():
            clean_name, clean_value = _validate_header_pair(name, value)
            lower = clean_name.lower()
            if lower in seen_header_names:
                raise ValueError(f"webhook.headers contains duplicate header '{clean_name}'.")
            seen_header_names.add(lower)
            headers_list.append((clean_name, clean_value))

    metadata: Mapping[str, Any] | None = None
    raw_metadata = raw.get("metadata")
    if raw_metadata is not None:
        if not isinstance(raw_metadata, Mapping):
            raise ValueError("webhook.metadata must be an object.")
        _check_json_depth(raw_metadata)
        try:
            encoded = json.dumps(raw_metadata, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise ValueError("webhook.metadata must be JSON-serializable.") from exc
        if len(encoded) > MAX_METADATA_BYTES:
            raise ValueError(f"webhook.metadata exceeds {MAX_METADATA_BYTES} bytes.")
        metadata = json.loads(encoded.decode("utf-8"))

    events: frozenset[WebhookEventName] = frozenset(ALL_WEBHOOK_EVENTS)
    raw_events = raw.get("events")
    if raw_events is not None:
        if not isinstance(raw_events, list) or not raw_events:
            raise ValueError("webhook.events must be a non-empty array.")
        chosen: set[WebhookEventName] = set()
        for item in raw_events:
            if not isinstance(item, str) or item not in ALL_WEBHOOK_EVENTS:
                raise ValueError(f"webhook.events contains unsupported event {item!r}.")
            chosen.add(item)  # type: ignore[arg-type]
        events = frozenset(chosen)

    return WebhookConfig(
        url=clean_url,
        headers=tuple(headers_list),
        metadata=metadata,
        events=events,
    )


def _ascii_sni_host(host: str) -> str:
    if host.isascii():
        return host
    return host.encode("idna").decode("ascii")


async def resolve_public_webhook_ip(url: str, *, resolver: Resolver | None = None) -> str:
    """Resolve ``url`` and return one public IP literal, or fail closed if any address is non-public."""
    clean = normalize_url(url)
    _, host, port = _origin(clean)
    lookup_host = _ascii_sni_host(host)
    lookup = resolver or _resolve
    try:
        addresses = list(await lookup(lookup_host, port))
    except (OSError, ValueError) as exc:
        raise CrawlerNetworkError("Webhook hostname could not be resolved.", url=clean, code="dns_error") from exc
    usable = connectable_addresses(addresses)
    if not usable:
        code = "non_public_destination" if addresses else "dns_error"
        raise CrawlerNetworkError("Blocked non-public webhook destination.", url=clean, code=code)
    return next((addr for addr in usable if ":" not in addr), usable[0])


async def validate_webhook_destination(url: str, *, resolver: Resolver | None = None,
                                       timeout_seconds: float = 5.0) -> str:
    """Public-address check for webhook registration (rejects private hosts up front)."""
    try:
        async with asyncio.timeout(timeout_seconds):
            return await resolve_public_webhook_ip(url, resolver=resolver)
    except TimeoutError as exc:
        raise CrawlerNetworkError("Webhook hostname resolution timed out.", url=url, code="timeout") from exc


def sign_payload(body: bytes, secret: str) -> str:
    """Return Firecrawl's HMAC-SHA256 webhook signature header value."""
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def build_webhook_payload(
    *,
    kind: JobKind,
    event: WebhookEventName,
    job_id: str,
    success: bool,
    data: Sequence[Mapping[str, Any]] = (),
    metadata: Mapping[str, Any] | None = None,
    error: str | None = None,
    max_bytes: int = MAX_PAYLOAD_BYTES,
) -> tuple[str, bytes]:
    """Serialize a webhook payload in Firecrawl v2 shape within ``max_bytes``."""
    prefix = "crawl" if kind == "crawl" else "batch_scrape"
    event_type = f"{prefix}.{event}"
    payload: dict[str, Any] = {
        "success": bool(success),
        "type": event_type,
        "id": job_id,
        "data": list(data),
    }
    if metadata is not None:
        payload["metadata"] = dict(metadata)
    if error is not None:
        payload["error"] = str(error)[:4096]
    body = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    if len(body) > max_bytes:
        # Never drop the event silently on an oversized page; send a bounded notice instead.
        payload["data"] = []
        payload["truncated"] = True
        payload["warning"] = "Webhook payload exceeded the size limit; fetch the full result via the job status API."
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    return event_type, body


def _parse_retry_after(value: str | None, cap: float) -> float | None:
    if not value:
        return None
    stripped = value.strip()
    if stripped.isascii() and stripped.isdecimal():
        return min(float(int(stripped)), cap)
    return None


class _WebhookOutbox:
    """Small SQLite queue for terminal events without custom secret headers."""

    def __init__(self, path: Path, *, max_rows: int = DEFAULT_OUTBOX_MAX_ROWS,
                 ttl_seconds: float = DEFAULT_OUTBOX_TTL_SECONDS):
        self.path = Path(path).expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.max_rows = max_rows
        self.ttl_seconds = ttl_seconds
        with sqlite3.connect(self.path, timeout=10.0) as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS webhook_outbox (
                    event_id TEXT PRIMARY KEY NOT NULL,
                    job_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    event TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    url TEXT NOT NULL,
                    body BLOB NOT NULL,
                    created_at REAL NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_webhook_outbox_created ON webhook_outbox (created_at)")

    def put(self, item: _QueuedEvent) -> bool:
        now = time.time()
        with sqlite3.connect(self.path, timeout=10.0) as conn:
            conn.execute("DELETE FROM webhook_outbox WHERE created_at < ?", (now - self.ttl_seconds,))
            count = conn.execute("SELECT COUNT(*) FROM webhook_outbox").fetchone()[0]
            if count >= self.max_rows:
                return False
            conn.execute(
                """
                INSERT OR REPLACE INTO webhook_outbox
                    (event_id, job_id, kind, event, event_type, url, body, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (item.event_id, item.job_id, item.kind, item.event, item.event_type,
                 item.config.url, item.body, item.created_at),
            )
        return True

    def delete(self, event_id: str) -> None:
        with sqlite3.connect(self.path, timeout=10.0) as conn:
            conn.execute("DELETE FROM webhook_outbox WHERE event_id = ?", (event_id,))

    def load_pending(self, limit: int = 200) -> list[_QueuedEvent]:
        now = time.time()
        with sqlite3.connect(self.path, timeout=10.0) as conn:
            conn.execute("DELETE FROM webhook_outbox WHERE created_at < ?", (now - self.ttl_seconds,))
            rows = conn.execute(
                """
                SELECT event_id, job_id, kind, event, event_type, url, body, created_at
                FROM webhook_outbox ORDER BY created_at ASC LIMIT ?
                """,
                (limit,),
            ).fetchall()
        items: list[_QueuedEvent] = []
        for event_id, job_id, kind, event, event_type, url, body, created_at in rows:
            if kind not in {"crawl", "batch"} or event not in ALL_WEBHOOK_EVENTS:
                self.delete(event_id)
                continue
            try:
                config = validate_webhook_config({"url": url})
            except ValueError:
                self.delete(event_id)
                continue
            items.append(
                _QueuedEvent(
                    event_id=event_id,
                    job_id=job_id,
                    kind=kind,
                    event=event,
                    event_type=event_type,
                    config=config,
                    body=bytes(body),
                    persisted=True,
                    created_at=float(created_at),
                )
            )
        return items


class WebhookDispatcher:
    """Asynchronous, bounded, per-job FIFO webhook sender with DNS pinning."""

    def __init__(
        self,
        *,
        secret: str = "",
        resolver: Resolver | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_MAX_RETRIES,
        retry_delays: Sequence[float] = DEFAULT_RETRY_DELAYS,
        max_retry_after: float = DEFAULT_MAX_RETRY_AFTER,
        max_queue: int = DEFAULT_MAX_QUEUE,
        terminal_reserve: int = DEFAULT_TERMINAL_RESERVE,
        max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
        max_payload_bytes: int = MAX_PAYLOAD_BYTES,
        outbox_path: Path | None = None,
        user_agent: str = USER_AGENT,
        on_result: Callable[[DeliveryAttempt], None] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ):
        if max_queue < 2 or not 1 <= max_concurrency <= 32 or max_retries < 0:
            raise ValueError("Invalid webhook dispatcher bounds.")
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("Webhook timeout must be positive and finite.")
        if terminal_reserve < 0 or terminal_reserve >= max_queue:
            raise ValueError("terminal_reserve must be in [0, max_queue).")
        self._secret = secret
        self._resolver = resolver or _resolve
        self._transport = transport
        self._ssl_context = verified_context() if transport is None else None
        self._timeout = timeout_seconds
        self._max_retries = max_retries
        self._retry_delays = tuple(max(0.0, float(d)) for d in retry_delays)
        self._max_retry_after = max(0.0, float(max_retry_after))
        self._max_queue = max_queue
        self._terminal_reserve = terminal_reserve
        self._max_concurrency = max_concurrency
        self._max_payload_bytes = max_payload_bytes
        self._user_agent = user_agent
        self._on_result = on_result
        self._sleep = sleep
        self._outbox = _WebhookOutbox(outbox_path) if outbox_path is not None else None

        # Per-job FIFO keeps started -> page* -> completed/failed strictly ordered per job,
        # while active jobs are dispatched fairly across a bounded worker pool.
        self._queues: dict[str, deque[_QueuedEvent]] = {}
        self._ready_jobs: deque[str] = deque()
        self._in_flight_jobs: set[str] = set()
        self._queued_count = 0
        self._dropped_count = 0
        self._history: deque[DeliveryAttempt] = deque(maxlen=500)
        self._wake = asyncio.Event()
        self._workers: list[asyncio.Task[None]] = []
        self._closed = False

    @property
    def persistent_terminal_events(self) -> bool:
        """True when terminal events without custom headers are saved to SQLite."""
        return self._outbox is not None

    @property
    def dropped_count(self) -> int:
        return self._dropped_count

    @property
    def queued_count(self) -> int:
        return self._queued_count

    @property
    def recent_attempts(self) -> tuple[DeliveryAttempt, ...]:
        return tuple(self._history)

    def _record(self, attempt: DeliveryAttempt) -> None:
        self._history.append(attempt)
        if self._on_result is not None:
            try:
                self._on_result(attempt)
            except Exception:
                logger.warning("Webhook result callback raised for job=%s event=%s", attempt.job_id, attempt.event_type)

    def start(self) -> None:
        if self._closed or self._workers:
            return
        for idx in range(self._max_concurrency):
            self._workers.append(asyncio.create_task(self._worker(idx), name=f"webhook-worker-{idx}"))

    def replay_pending(self) -> int:
        """Re-enqueue persisted terminal events saved before a restart."""
        if self._closed or self._outbox is None:
            return 0
        pending = self._outbox.load_pending()
        replayed = 0
        for item in pending:
            if self._enqueue_item(item, already_persisted=True):
                replayed += 1
        return replayed

    def enqueue(
        self,
        *,
        kind: JobKind,
        event: WebhookEventName,
        job_id: str,
        config: WebhookConfig,
        success: bool,
        data: Sequence[Mapping[str, Any]] = (),
        error: str | None = None,
    ) -> bool:
        """Queue a webhook event without blocking. Returns False if filtered, closed, or full."""
        if self._closed or not config.accepts(event):
            return False
        event_type, body = build_webhook_payload(
            kind=kind,
            event=event,
            job_id=job_id,
            success=success,
            data=data,
            metadata=config.metadata,
            error=error,
            max_bytes=self._max_payload_bytes,
        )
        item = _QueuedEvent(
            event_id=str(uuid.uuid4()),
            job_id=job_id,
            kind=kind,
            event=event,
            event_type=event_type,
            config=config,
            body=body,
        )
        return self._enqueue_item(item, already_persisted=False)

    def _enqueue_item(self, item: _QueuedEvent, *, already_persisted: bool) -> bool:
        is_terminal = item.event in TERMINAL_EVENTS
        limit = self._max_queue if is_terminal else self._max_queue - self._terminal_reserve
        if self._queued_count >= limit:
            self._dropped_count += 1
            self._record(DeliveryAttempt(item.event_id, item.job_id, item.event_type, 0, "dropped", error_code="queue_full"))
            logger.warning("Webhook queue full; dropped job=%s event=%s", item.job_id, item.event_type)
            return False

        persisted = already_persisted
        if not persisted and is_terminal and self._outbox is not None and not item.config.headers:
            try:
                persisted = self._outbox.put(item)
            except sqlite3.Error:
                logger.warning("Failed to persist terminal webhook job=%s event=%s", item.job_id, item.event_type)
        elif not persisted and is_terminal and self._outbox is not None and item.config.headers:
            logger.info("Skipping outbox persistence for job=%s event=%s because custom headers are present",
                        item.job_id, item.event_type)

        stored = _QueuedEvent(
            event_id=item.event_id,
            job_id=item.job_id,
            kind=item.kind,
            event=item.event,
            event_type=item.event_type,
            config=item.config,
            body=item.body,
            persisted=persisted,
            created_at=item.created_at,
        )
        queue = self._queues.get(item.job_id)
        if queue is None:
            queue = deque()
            self._queues[item.job_id] = queue
        queue.append(stored)
        self._queued_count += 1
        if item.job_id not in self._in_flight_jobs and item.job_id not in self._ready_jobs:
            self._ready_jobs.append(item.job_id)
        self._ensure_started()
        self._wake.set()
        return True

    def _ensure_started(self) -> None:
        if not self._workers and not self._closed:
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                return
            self.start()

    async def _worker(self, _index: int) -> None:
        try:
            while True:
                item = self._pop_next()
                if item is None:
                    if self._closed:
                        return
                    self._wake.clear()
                    # Re-check after clearing to avoid missing a concurrent enqueue.
                    if not self._ready_jobs and not self._closed:
                        await self._wake.wait()
                    continue
                try:
                    attempt = await self._deliver_with_retries(item)
                finally:
                    self._finish_job_slot(item.job_id)
                if item.persisted and self._outbox is not None:
                    try:
                        self._outbox.delete(item.event_id)
                    except sqlite3.Error:
                        logger.warning("Failed to remove delivered webhook from outbox job=%s", item.job_id)
                self._record(attempt)
        except asyncio.CancelledError:
            raise

    def _pop_next(self) -> _QueuedEvent | None:
        while self._ready_jobs:
            job_id = self._ready_jobs.popleft()
            queue = self._queues.get(job_id)
            if not queue:
                self._queues.pop(job_id, None)
                continue
            item = queue.popleft()
            self._queued_count -= 1
            self._in_flight_jobs.add(job_id)
            return item
        return None

    def _finish_job_slot(self, job_id: str) -> None:
        self._in_flight_jobs.discard(job_id)
        queue = self._queues.get(job_id)
        if queue:
            self._ready_jobs.append(job_id)
            self._wake.set()
        else:
            self._queues.pop(job_id, None)

    def _retry_delay(self, attempt_index: int, retry_after: float | None) -> float:
        if retry_after is not None:
            return min(retry_after, self._max_retry_after)
        if not self._retry_delays:
            return 0.0
        return self._retry_delays[min(attempt_index, len(self._retry_delays) - 1)]

    async def _deliver_with_retries(self, item: _QueuedEvent) -> DeliveryAttempt:
        last_status: int | None = None
        last_code: str | None = None
        for attempt_idx in range(self._max_retries + 1):
            attempt_no = attempt_idx + 1
            ok, retryable, status_code, error_code, retry_after = await self._send_once(item)
            if ok:
                logger.info("Webhook delivered job=%s event=%s status=%s attempt=%d",
                            item.job_id, item.event_type, status_code, attempt_no)
                return DeliveryAttempt(item.event_id, item.job_id, item.event_type, attempt_no,
                                       "delivered", status_code=status_code)
            last_status, last_code = status_code, error_code
            if not retryable or attempt_idx >= self._max_retries:
                break
            delay = self._retry_delay(attempt_idx, retry_after)
            logger.warning("Webhook retry scheduled job=%s event=%s code=%s status=%s attempt=%d delay=%.2fs",
                           item.job_id, item.event_type, error_code, status_code, attempt_no, delay)
            if delay > 0:
                await self._sleep(delay)
        logger.warning("Webhook failed job=%s event=%s code=%s status=%s attempts=%d",
                       item.job_id, item.event_type, last_code, last_status, attempt_idx + 1)
        return DeliveryAttempt(item.event_id, item.job_id, item.event_type, attempt_idx + 1,
                               "failed", status_code=last_status, error_code=last_code)

    async def _send_once(self, item: _QueuedEvent) -> tuple[bool, bool, int | None, str | None, float | None]:
        """Attempt one DNS-pinned POST. Returns (ok, retryable, status_code, error_code, retry_after)."""
        url = item.config.url
        try:
            async with asyncio.timeout(self._timeout):
                # Re-resolve every attempt so DNS rebinding cannot pivot to a private IP.
                address = await resolve_public_webhook_ip(url, resolver=self._resolver)
                original = httpx.URL(url)
                headers: dict[str, str] = {
                    "Host": original.netloc.decode("ascii"),
                    "User-Agent": self._user_agent,
                    "Content-Type": "application/json",
                    "Accept": "application/json, */*;q=0.1",
                    "X-Firecrawl-Event": item.event_type,
                }
                for name, value in item.config.headers:
                    headers[name] = value
                if self._secret:
                    headers["X-Firecrawl-Signature"] = sign_payload(item.body, self._secret)
                request = httpx.Request(
                    "POST",
                    original.copy_with(host=address),
                    headers=headers,
                    content=item.body,
                    extensions={
                        "sni_hostname": _ascii_sni_host(original.host),
                        "timeout": {name: self._timeout for name in ("connect", "read", "write", "pool")},
                    },
                )
                if self._transport is not None:
                    response = await self._transport.handle_async_request(request)
                    try:
                        status = response.status_code
                        retry_after = _parse_retry_after(response.headers.get("retry-after"), self._max_retry_after)
                    finally:
                        await response.aclose()
                else:
                    owned = httpx.AsyncHTTPTransport(
                        verify=self._ssl_context,
                        trust_env=False,
                        http2=False,
                        limits=httpx.Limits(max_connections=1, max_keepalive_connections=0),
                        retries=0,
                    )
                    try:
                        response = await owned.handle_async_request(request)
                        try:
                            status = response.status_code
                            retry_after = _parse_retry_after(response.headers.get("retry-after"), self._max_retry_after)
                        finally:
                            await response.aclose()
                    finally:
                        await owned.aclose()
        except CrawlerNetworkError as exc:
            # Policy refusals (non-public destination) never retry; transient DNS errors may.
            retryable = exc.code in {"dns_error", "timeout"}
            return False, retryable, None, exc.code or "network_error", None
        except (TimeoutError, httpx.TimeoutException):
            return False, True, None, "timeout", None
        except httpx.HTTPError:
            return False, True, None, "network_error", None
        except ValueError:
            return False, False, None, "invalid_url", None

        if 200 <= status < 300:
            return True, False, status, None, None
        if status in REDIRECT_CODES:
            # Redirects are never followed for safety against SSRF pivots.
            return False, False, status, "redirect_blocked", None
        if status in _RETRYABLE_STATUSES or 500 <= status <= 599:
            return False, True, status, "http_error", retry_after
        return False, False, status, "http_error", None

    async def wait_idle(self, *, timeout_seconds: float = 5.0) -> bool:
        """Wait until all currently queued and in-flight events finish (useful in tests and shutdown)."""
        deadline = time.monotonic() + timeout_seconds
        while self._queued_count > 0 or self._in_flight_jobs:
            if time.monotonic() >= deadline:
                return False
            await asyncio.sleep(0.01)
        return True

    async def aclose(self, *, drain_seconds: float = 2.0) -> None:
        """Stop accepting new events, briefly drain queued work, and cancel lingering workers."""
        self._closed = True
        self._wake.set()
        if self._workers and drain_seconds > 0:
            await self.wait_idle(timeout_seconds=drain_seconds)
        workers = list(self._workers)
        self._workers.clear()
        for task in workers:
            task.cancel()
        if workers:
            await asyncio.gather(*workers, return_exceptions=True)
