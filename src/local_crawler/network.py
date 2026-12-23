"""Bounded public-web HTTP requests with robots policy and DNS pinning.

Requests connect to a validated IP literal, while Host and TLS SNI retain the
original hostname. Keeping redirects manual means every destination receives
the same validation. Each production hop owns its HTTP/1 connection and pool.
Keepalive is disabled so a shared IP cannot reuse another hostname's TLS session.
"""

from __future__ import annotations

import asyncio
import contextvars
import ipaddress
import math
import os
import posixpath
import re
import ssl
import time
import zlib
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from functools import lru_cache
from urllib.parse import parse_qsl, unquote, urljoin, urlsplit, urlunsplit

import httpcore
import httpx
from protego import Protego

from .tls_chain import complete_chain, missing_issuer, verified_context

USER_AGENT = "LocalResearchCrawler/0.3 (+personal-study-use)"
ROBOT_AGENT = "LocalResearchCrawler"
REDIRECT_CODES = {301, 302, 303, 307, 308}
CONTROL_CHARACTER = re.compile(r"[\x00-\x1f\x7f]")
Resolver = Callable[[str, int], Awaitable[Sequence[str]]]
_SEC_HOSTS = {"www.sec.gov", "data.sec.gov"}
# Keyed API routes: (host, path prefix) -> the one request header that may carry the key.
# A fixed table in code, never configuration or tool input.
_KEYED_API_SCOPES = {("api.semanticscholar.org", "/graph/v1/"): "x-api-key"}
_API_KEY_VALUE = re.compile(r"[A-Za-z0-9._~+/=-]{1,1024}")
_API_SECRET_QUERY_NAMES = {"api_key", "apikey", "access_token", "authorization", "token", "key",
                           "x-api-key", "x_api_key"}
_PROXY_ENV_NAMES = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy")


_PROXY_UNSUPPORTED = (
    " A proxy is configured in the environment, but this crawler connects directly "
    "with DNS pinning and does not use HTTP(S) proxies; proxy-only networks are unsupported."
)
_SEC_EMAIL_RE = re.compile(
    r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\.[A-Za-z]{2,63}"
)
_NAT64_WELL_KNOWN = ipaddress.ip_network("64:ff9b::/96")
_NAT64_LOCAL = ipaddress.ip_network("64:ff9b:1::/48")


def _caused_by_certificate_failure(exc: BaseException) -> bool:
    """Whether a certificate verification failure sits a few levels down the chain."""
    for _ in range(6):
        if isinstance(exc, ssl.SSLCertVerificationError):
            return True
        exc = exc.__cause__ or exc.__context__
        if exc is None:
            return False
    return False


def proxy_environment_configured() -> bool:
    """Whether a proxy variable is set. Only presence is reported, never a value."""
    return any(os.environ.get(name, "").strip() for name in _PROXY_ENV_NAMES)


class _ChainCookies:
    """Cookies of one redirect chain, forgotten when it ends.

    Many sites set a cookie and redirect to the same address before showing anything, robots.txt
    included. Values are never stored, logged, or sent outside the host or its own parent domain.
    """

    _LIMIT, _BYTES = 30, 4096

    def __init__(self) -> None:
        self._rows: dict[tuple[str, bool, str], tuple[str, bool]] = {}

    def header(self, url: str) -> str:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        pairs = {name: value for (domain, shared, name), (value, secure) in self._rows.items()
                 if (host == domain or shared and host.endswith("." + domain))
                 and (not secure or parts.scheme == "https")}
        text = "; ".join(f"{name}={value}" for name, value in pairs.items())
        return text if len(text) <= 2 * self._BYTES else ""

    def store(self, url: str, values: Sequence[str]) -> None:
        host = (urlsplit(url).hostname or "").lower()
        for raw in values[:self._LIMIT]:
            pair, *attributes = raw.split(";")
            name, separator, value = pair.strip().partition("=")
            if (not separator or not name or len(pair) > self._BYTES
                    or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name)
                    or not all(32 < ord(char) < 127 and char not in ",;\\" or char == " " for char in value)):
                continue
            options = {key.strip().lower(): item.strip() for key, _, item in (a.partition("=") for a in attributes)}
            domain = options.get("domain", "").lstrip(".").lower()
            shared = bool(domain) and (host == domain or host.endswith("." + domain)) and _own_domain(domain)
            if domain and not shared and domain != host:
                continue
            key = (domain if shared else host, shared, name)
            if options.get("max-age") == "0" or not value:
                self._rows.pop(key, None)
            elif key in self._rows or len(self._rows) < self._LIMIT:
                self._rows[key] = (value, "secure" in options)


def _own_domain(domain: str) -> bool:
    """Refuse shared suffixes such as com, co.kr or go.kr as a cookie's domain."""
    labels = domain.split(".")
    if len(labels) < 2 or not all(labels):
        return False
    return len(labels) > 2 or not (len(labels[-1]) == 2 and len(labels[0]) <= 3)


def _inflate_gzip(data: bytes | bytearray, limit: int, url: str, status_code: int | None) -> bytes:
    """Inflate one complete gzip body without ever holding more than ``limit`` + 1 bytes of output."""
    decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
        output = decoder.decompress(data, limit + 1)
    except zlib.error:
        raise CrawlerNetworkError("Compressed response is damaged.", url=url,
                                  status_code=status_code, code="decode_error") from None
    if len(output) > limit:
        raise CrawlerNetworkError("Response exceeds download size limit.", url=url,
                                  status_code=status_code, code="too_large")
    if not decoder.eof:
        raise CrawlerNetworkError("Compressed response is incomplete.", url=url,
                                  status_code=status_code, code="decode_error")
    return output


def contact_user_agent(contact: str) -> str:
    """Name the operator's chosen contact, as sites such as Wikimedia ask of automated readers.

    Nothing is inferred: without an explicit contact the identity stays as it was.
    """
    if not isinstance(contact, str):
        raise ValueError("CRAWLER_CONTACT must be an email address or an http(s) URL.")
    value = contact.strip()
    if not value:
        return USER_AGENT
    parts = urlsplit(value)
    website = parts.scheme in {"http", "https"} and bool(parts.hostname) and "@" not in parts.netloc
    if (len(value) > 200 or not all(33 <= ord(char) <= 126 and char not in "()<>\"\\;," for char in value)
            or not (website or _SEC_EMAIL_RE.fullmatch(value))):
        raise ValueError("CRAWLER_CONTACT must be an email address or an http(s) URL.")
    return f"{USER_AGENT.split(' ', 1)[0]} (bot; +personal-study-use; {value})"


def sec_user_agent(contact_email: str) -> str:
    """Build a declared SEC bot identity from an operator-supplied contact."""
    if not isinstance(contact_email, str):
        raise CrawlerNetworkError("SEC requests require a valid SEC_CONTACT_EMAIL.")
    email = contact_email.strip()
    if not 3 <= len(email) <= 254 or not _SEC_EMAIL_RE.fullmatch(email):
        raise CrawlerNetworkError("SEC requests require a valid SEC_CONTACT_EMAIL.")
    return f"{USER_AGENT} {email}"


class CrawlerNetworkError(ValueError):
    """An unsafe, unavailable, disallowed, or oversized resource."""

    def __init__(self, message: str, *, url: str = "", status_code: int | None = None,
                 code: str | None = None):
        super().__init__(message)
        self.url = url
        self.status_code = status_code
        self.code = code
        # None means an older/injected fetcher did not report body accounting.
        self.downloaded_bytes: int | None = None
        self.download_charge_bytes: int | None = None


class PartialResponseError(CrawlerNetworkError):
    """A range or an incomplete body cannot establish the full representation."""


_NETWORK_CODES = frozenset({
    "dns_error", "non_public_destination", "redirect_error", "redirect_out_of_scope",
    "robots_pacing_limit", "robots_disallowed", "robots_unavailable", "decode_error",
    "timeout", "tls_error", "network_error", "http_error", "partial_response", "too_large", "download_byte_limit",
})


def network_status_code(exc: BaseException) -> int | None:
    status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else getattr(exc, "status_code", None)
    return int(status) if isinstance(status, int) and 100 <= status <= 599 else None


def network_error_code(exc: BaseException) -> str | None:
    """Return only fixed public codes. Older fetchers may have no structured cause."""
    if isinstance(exc, PartialResponseError):
        return "partial_response"
    if isinstance(exc, CrawlerNetworkError):
        code = getattr(exc, "code", None)
        return code if type(code) is str and code in _NETWORK_CODES else None
    if isinstance(exc, httpx.HTTPError):
        if isinstance(exc, httpx.TimeoutException):
            return "timeout"
        if isinstance(exc, httpx.DecodingError):
            return "decode_error"
        if isinstance(exc, httpx.TooManyRedirects):
            return "redirect_error"
        if isinstance(exc, httpx.HTTPStatusError):
            return "http_error"
        return "tls_error" if _caused_by_certificate_failure(exc) else "network_error"
    return None


def _declared_size(length: str, bound: int) -> int | None:
    """An arbitrarily long decimal must still take the normal size rejection path."""
    length = length.strip()
    if not length.isdecimal():
        return None
    digits = length.lstrip("0") or "0"
    return bound + 1 if len(digits) > len(str(bound)) else int(digits)


def require_complete_response(url: str, status: int, headers: Mapping[str, str], size: int | None) -> None:
    """Reject ranges and, when the original byte count is known, length mismatches."""
    if not 200 <= status < 300:
        return
    fields = {name.lower(): value for name, value in headers.items()
              if name.lower() in {"content-length", "content-range"}}
    length = _declared_size(fields.get("content-length", ""), size) if size is not None else None
    if status == 206 or "content-range" in fields or (length is not None and length != size):
        raise PartialResponseError("Incomplete HTTP response.", url=url, status_code=status, code="partial_response")


@dataclass(frozen=True)
class FetchResult:
    url: str
    content: bytes
    content_type: str
    status_code: int
    # Preserve only public representation validators/links/filename, never response cookies
    # or authentication headers. A default keeps existing fake fetchers compatible.
    headers: dict[str, str] = field(default_factory=dict)
    # Public fetch totals include redirect bodies, but exclude robots policy reads.
    downloaded_bytes: int | None = None
    download_charge_bytes: int | None = None


def download_receipt(value, fallback: int = 0, reserve: int = 0) -> tuple[int, int]:
    """Known receipt and conservative charge, including already buffered HTTP errors."""
    if isinstance(value, httpx.HTTPStatusError):
        response = value.response
        try:
            fallback = max(fallback, response.num_bytes_downloaded or len(response.content))
        except httpx.ResponseNotRead:
            pass  # Never start a new read to measure the cost of a failed one.
    received = max(fallback, getattr(value, "downloaded_bytes", None) or 0)
    return received, max(received, getattr(value, "download_charge_bytes", None) or reserve)


def require_complete_result(result: FetchResult, max_bytes: int | None) -> None:
    """Also check injected fetchers, retaining the redirect receipt on rejection."""
    size = len(result.content)
    received, charged = download_receipt(result, size)
    try:
        if not 200 <= result.status_code < 300:
            raise CrawlerNetworkError("Source returned an HTTP error", url=result.url,
                                      status_code=result.status_code, code="http_error")
        if max_bytes is not None and charged > max_bytes:
            raise CrawlerNetworkError("too_large: fetch result exceeded the request cap.",
                                      url=result.url, code="too_large")
        require_complete_response(result.url, result.status_code, getattr(result, "headers", None) or {}, size)
    except CrawlerNetworkError as exc:
        exc.downloaded_bytes = received
        exc.download_charge_bytes = charged
        raise


@dataclass
class _DownloadState:
    # An explicit call cap bounds the whole resource redirect chain. Without one,
    # retain the existing configured per-response cap, while still tracking usage.
    limit: int | None = None
    received: int = 0
    charged: int = 0


@dataclass
class HTTPBudget:
    """Optional aggregate for sequential fetches, including robots and redirects."""

    max_requests: int
    max_body_bytes: int
    requests: int = 0
    received: int = 0
    charged: int = 0
    last_status: tuple[int, str] | None = None

    def stop_reason(self) -> str | None:
        if self.requests >= self.max_requests:
            return "http_request_limit"
        if self.charged >= self.max_body_bytes:
            return "http_body_byte_limit"
        return None

    @contextmanager
    def active(self):
        self.last_status = None
        token = _http_budget.set(self)
        try:
            yield
        finally:
            _http_budget.reset(token)


_http_budget: contextvars.ContextVar[HTTPBudget | None] = contextvars.ContextVar(
    "local_crawler_http_budget", default=None,
)


@dataclass
class _HostState:
    request_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    robots_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    next_request: float = 0.0
    users: int = 0


@dataclass
class _FetchClock:
    """Per-`fetch` state that lets robots pacing waits sit outside the network budget."""
    timeout_cm: asyncio.Timeout
    pacing_left: float


# Set only by `fetch` (public-web path); API routes keep one flat budget.
_fetch_clock: contextvars.ContextVar[_FetchClock | None] = contextvars.ContextVar(
    "local_crawler_fetch_clock", default=None,
)


_redirect_guard: contextvars.ContextVar[Callable[[str], None] | None] = contextvars.ContextVar(
    "local_crawler_redirect_guard", default=None,
)


@contextmanager
def guard_redirects(check: Callable[[str], None]):
    """Apply additional, request-local refusals without mutating shared fetchers.

    The check may raise CrawlerNetworkError. Keeping it in the current task also
    covers callers that wrap fetch() to meter or record the original arguments.
    """
    # A nested reader may narrow the caller's policy, never replace it.
    parent = _redirect_guard.get()

    def combined(url):
        if parent is not None:
            parent(url)
        check(url)

    token = _redirect_guard.set(combined)
    try:
        yield
    finally:
        _redirect_guard.reset(token)


_page_guard: contextvars.ContextVar[Callable[[str], None] | None] = contextvars.ContextVar(
    "local_crawler_page_guard", default=None,
)


@contextmanager
def guard_pages(check: Callable[[str], None]):
    """Refuse page destinations of this task: every hop of `fetch`, and `check_robots`.

    Unlike `guard_redirects` it also sees the first hop and never applies to robots.txt reads.
    `check` raises CrawlerNetworkError. The browser renderer takes `check_robots` when it builds
    its navigation gate, so the returned function keeps the check in the browser's own tasks.
    """
    token = _page_guard.set(check)
    try:
        yield
    finally:
        _page_guard.reset(token)


_crawl_interval: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "local_crawler_crawl_interval", default=None,
)


@contextmanager
def crawl_pace(interval: float):
    """Requests of this task belong to a site crawl, whose scheduler bounds the requests per host.

    They start at least `interval` seconds apart instead of the fetcher's ordinary interval, and one
    may start while another is still being received. A robots.txt Crawl-delay is kept as always.
    """
    token = _crawl_interval.set(interval)
    try:
        yield
    finally:
        _crawl_interval.reset(token)


class _HostTurn:
    """The host's request lock, which a crawl gives back once its request has its start time."""

    def __init__(self, lock: asyncio.Lock):
        self._lock, self._held = lock, False

    async def __aenter__(self):
        await self._lock.acquire()
        self._held = True
        return self

    def release(self) -> None:
        if self._held:
            self._held = False
            self._lock.release()

    async def __aexit__(self, *_exc) -> None:
        self.release()


class _GuardedMethod:
    """A method that binds the current task's page guard when it is looked up."""

    def __init__(self, function):
        self.function = function

    def __get__(self, instance, owner=None):
        if instance is None:
            return self.function
        method = self.function.__get__(instance, owner)
        check = _page_guard.get()
        if check is None:
            return method

        async def guarded(url: str) -> None:
            check(url)
            await method(url)

        return guarded


@dataclass(frozen=True)
class _RobotsPolicy:
    parser: Protego
    expires: float
    delay: float = 0.0


@lru_cache(maxsize=8192)       # a crawl asks for the same links again on every page; refusals are not kept
def normalize_url(raw_url: str) -> str:
    """Remove known tracking keys without rewriting meaningful query values."""
    raw_url = raw_url.strip()
    if not raw_url or len(raw_url) > 8192 or CONTROL_CHARACTER.search(raw_url):
        raise CrawlerNetworkError("URL is empty or contains control characters.")
    try:
        parsed = urlsplit(raw_url)
        if parsed.scheme.lower() not in {"http", "https"}:
            raise CrawlerNetworkError("Only http and https URLs are permitted.")
        if parsed.username is not None or parsed.password is not None:
            raise CrawlerNetworkError("Credentials in URLs are not permitted.")
        host = parsed.hostname
        if not host or "\\" in parsed.netloc or "%" in host:
            raise CrawlerNetworkError("URL must contain a valid hostname.")
        # HTTPX looks up the default port before it lowercases the scheme.
        # urlsplit already lowercased it, so pass that spelling with the original URL suffix.
        checked = httpx.URL(parsed.scheme + raw_url[len(parsed.scheme):])
        port = checked.port
        if port is not None and not 1 <= port <= 65535:
            raise CrawlerNetworkError("URL port is out of range.")
        parts = urlsplit(str(checked))
        query_parts = []
        for item in parts.query.split("&"):
            key = unquote(item.split("=", 1)[0]).lower()
            if key.startswith("utm_") or key in {"fbclid", "gclid"}:
                continue
            query_parts.append(item)
        return urlunsplit((parts.scheme, parts.netloc, parts.path or "/", "&".join(query_parts), ""))
    except (ValueError, httpx.InvalidURL) as exc:
        if isinstance(exc, CrawlerNetworkError):
            raise
        raise CrawlerNetworkError("Invalid URL.") from exc


def _origin(url: str) -> tuple[str, str, int]:
    parsed = httpx.URL(url)
    return parsed.scheme, parsed.host, parsed.port or (443 if parsed.scheme == "https" else 80)


def url_in_scope(url: str, prefix: str) -> bool:
    """A scope includes its path and descendants on exactly the same origin."""
    try:
        candidate = normalize_url(url)
        root = normalize_url(prefix)
        if _origin(candidate) != _origin(root):
            return False
        def scope_path(value: str) -> str:
            path = urlsplit(value).path
            for _ in range(5):
                decoded = unquote(path)
                if decoded == path:
                    return posixpath.normpath(path.replace("\\", "/"))
                path = decoded
            raise CrawlerNetworkError("Path is excessively encoded.")

        root_path = scope_path(root).rstrip("/")
        path = scope_path(candidate)
        return not root_path or path == root_path or path.startswith(root_path + "/")
    except CrawlerNetworkError:
        return False


def _is_public(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if not ip.is_global or ip.is_multicast:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        # Reject transition addresses rather than trusting embedded IPv4 targets.
        if ip.ipv4_mapped or ip.sixtofour or ip.teredo:
            return False
        if ip in _NAT64_WELL_KNOWN or ip in _NAT64_LOCAL:
            return False
    return True


def connectable_addresses(answer: Sequence[str]) -> list[str]:
    """The addresses of one DNS answer we may connect to: none as soon as one of them is not public.

    A network with DNS64 adds a 64:ff9b::/96 spelling of every IPv4 address (RFC 6052). It says nothing about
    the host, so it does not condemn the answer; it is never connected to, and one that hides an IPv4 address
    that is not public condemns the answer like that address itself.
    """
    own = []
    for address in answer:
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            return []
        if isinstance(ip, ipaddress.IPv6Address) and ip in _NAT64_WELL_KNOWN:
            if not _is_public(str(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))):
                return []
        elif _is_public(address):
            own.append(address)
        else:
            return []
    return own


async def _resolve(host: str, port: int) -> Sequence[str]:
    import socket

    records = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(record[4][0]) for record in records))


async def _tcp_connect(address: str, port: int) -> None:
    """Open and immediately close a plain TCP connection: no TLS, no bytes sent."""
    _, writer = await asyncio.open_connection(address, port)
    writer.close()
    try:
        await writer.wait_closed()
    except OSError:
        pass


def _tls_prober() -> Callable[[str, str, int], Awaitable[None]]:
    # Same context type SafeFetcher uses, so a certificate it rejects fails here too.
    context = verified_context()

    async def probe(host: str, address: str, port: int) -> None:
        _, writer = await asyncio.open_connection(address, port, ssl=context, server_hostname=host)
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass

    return probe


async def diagnose_dns(
    hosts: Sequence[str], resolver: Resolver | None = None, *, timeout: float = 5.0,
    check_connect: bool = False, connector: Callable[[str, int], Awaitable[None]] | None = None,
    tls_probe: Callable[[str, str, int], Awaitable[None]] | None = None,
) -> list[dict]:
    """Resolve each host and classify it, using no HTTP and reporting no addresses.

    With `check_connect`, a host whose DNS status is "ok" also gets a plain TCP
    connection test to its first public address (IPv4 preferred, as `_public_ip`
    does), reported as "tcp": "ok" | "failed". After TCP succeeds, a TLS
    handshake with SNI and the fetcher's certificate verification is reported as
    "tls": "ok" | "untrusted_certificate" | "failed". Each is "skipped" when the
    step before it was not ok. No bytes are sent after the handshake.
    """
    resolve = resolver or _resolve
    connect = connector or _tcp_connect
    probe = tls_probe

    if check_connect and probe is None:
        probe = _tls_prober()

    async def one(host: str) -> dict:
        try:
            async with asyncio.timeout(timeout):
                addresses = list(await resolve(host, 443))
        except (OSError, ValueError, TimeoutError):
            addresses = []
            status = "unresolved"
        else:
            if not addresses:
                status = "unresolved"
            else:
                usable = connectable_addresses(addresses)
                status = "ok" if usable else "non_public"
        report = {"host": host, "status": status, "address_count": len(addresses)}
        if check_connect:
            report["tcp"] = report["tls"] = "skipped"
            if status == "ok":
                address = next((item for item in usable if ":" not in item), usable[0])
                try:
                    async with asyncio.timeout(timeout):
                        await connect(address, 443)
                    report["tcp"] = "ok"
                except (OSError, ValueError, TimeoutError):
                    report["tcp"] = "failed"
            if report["tcp"] == "ok":
                try:
                    async with asyncio.timeout(timeout):
                        await probe(host, address, 443)
                    report["tls"] = "ok"
                except ssl.SSLCertVerificationError:
                    report["tls"] = "untrusted_certificate"
                except (OSError, ValueError, TimeoutError):
                    report["tls"] = "failed"
        return report

    return list(await asyncio.gather(*(one(host) for host in hosts)))


async def _dispose_owned_transport(
    transport: httpx.AsyncBaseTransport, bootstrap_stream: httpcore.AsyncNetworkStream | None,
) -> None:
    try:
        await transport.aclose()
    finally:
        if bootstrap_stream is not None:
            await bootstrap_stream.aclose()


async def _close_owned_transport(
    transport: httpx.AsyncBaseTransport, bootstrap_stream: httpcore.AsyncNetworkStream | None,
) -> None:
    """Join transport teardown even when the request task is cancelled again."""
    cleanup = asyncio.create_task(_dispose_owned_transport(transport, bootstrap_stream))
    cancelled = None
    while True:
        try:
            await asyncio.shield(cleanup)
            break
        except asyncio.CancelledError as exc:
            if cleanup.cancelled():
                raise
            cancelled = exc
        except Exception:
            if cancelled is None:
                raise
            break
    if cancelled is not None:
        raise cancelled


class SafeFetcher:
    """A reusable, loop-bound fetcher. Use one per crawler service instance.

    `timeout` bounds a public-web `fetch` redirect chain, including robots
    checks and time spent queued for a host's request lock, but not the
    robots-mandated pacing sleeps: those extend the deadline, bounded in total by
    `max_pacing_wait` per call. Worst-case `fetch` latency is therefore about
    `timeout + max_pacing_wait` plus host-lock queueing. API routes keep one flat
    `timeout` that includes their pacing waits. The injected resolver and
    transport are for tests; callers cannot choose them through MCP or REST
    parameters. An injected transport remains shared and is closed by its caller.
    """

    def __init__(
        self,
        max_bytes: int = 10 * 1024 * 1024,
        concurrency: int = 6,
        interval: float = 1.0,
        timeout: float = 20.0,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        resolver: Resolver | None = None,
        robots_ttl: float = 3600.0,
        max_redirects: int = 5,
        sec_contact_email: str = "",
        max_pacing_wait: float = 30.0,
        contact: str = "",
    ):
        if max_bytes < 1 or not 1 <= concurrency <= 64 or max_redirects < 0:
            raise ValueError("Invalid network resource limit.")
        if not all(math.isfinite(value) for value in (interval, timeout, robots_ttl, max_pacing_wait)):
            raise ValueError("Network timing limits must be finite.")
        if interval < 0 or timeout <= 0 or robots_ttl <= 0 or max_pacing_wait < 0:
            raise ValueError("Invalid network timing limit.")
        self.max_bytes = max_bytes
        self.interval = interval
        self.timeout = timeout
        self.max_pacing_wait = max_pacing_wait
        self.robots_ttl = robots_ttl
        self.max_redirects = max_redirects
        self.user_agent = contact_user_agent(contact)
        self._sec_user_agent = sec_user_agent(sec_contact_email) if sec_contact_email else None
        self._resolver = resolver or _resolve
        self._transport = transport
        self._ssl_context = verified_context() if transport is None else None
        # Hosts that omit an intermediate certificate, with the completed (still verified) context.
        self._chains: OrderedDict[str, ssl.SSLContext | None] = OrderedDict()
        self._semaphore = asyncio.Semaphore(concurrency)
        self._hosts: OrderedDict[str, _HostState] = OrderedDict()
        self._robots: OrderedDict[tuple[str, str, int], _RobotsPolicy] = OrderedDict()
        self._closed = False
        self._owned_hops = 0
        self._owned_idle = asyncio.Event()
        self._owned_idle.set()

    def _new_transport(self, context: ssl.SSLContext | None = None) -> httpx.AsyncHTTPTransport:
        return httpx.AsyncHTTPTransport(
            verify=context or self._ssl_context,
            trust_env=False,
            http2=False,
            limits=httpx.Limits(max_connections=1, max_keepalive_connections=0),
            retries=0,
        )

    @asynccontextmanager
    async def _hop_transport(self, request: httpx.Request) -> AsyncIterator[httpx.AsyncBaseTransport]:
        if self._closed:
            raise CrawlerNetworkError("Fetcher is closed.")
        if self._transport is not None:
            yield self._transport
            return
        completed = self._chains.get(request.extensions.get("sni_hostname", ""))
        owned = self._new_transport(completed) if completed else self._new_transport()
        self._owned_hops += 1
        self._owned_idle.clear()
        bootstrap_stream = None
        previous_trace = request.extensions.get("trace")
        had_trace = "trace" in request.extensions
        track_tls = request.url.scheme == "https"

        async def trace(event, info):
            nonlocal bootstrap_stream
            if event in {"connection.connect_tcp.complete", "connection.start_tls.complete"}:
                stream = info.get("return_value")
                if isinstance(stream, httpcore.AsyncNetworkStream):
                    bootstrap_stream = stream
            if previous_trace is not None:
                await previous_trace(event, info)
            if event == "connection.start_tls.complete":
                # The existing callback has finished. The pool takes ownership
                # after this event, before its next I/O cancellation point.
                bootstrap_stream = None

        if track_tls:
            # HTTPX's public trace exposes the TCP stream before TLS finishes.
            # A cancelled handshake can leave it outside the pool's ownership.
            request.extensions["trace"] = trace
        try:
            yield owned
        finally:
            try:
                if track_tls:
                    if had_trace:
                        request.extensions["trace"] = previous_trace
                    else:
                        request.extensions.pop("trace", None)
                await _close_owned_transport(owned, bootstrap_stream)
            finally:
                self._owned_hops -= 1
                if not self._owned_hops:
                    self._owned_idle.set()

    def _host_state(self, host: str) -> _HostState:
        if host in self._hosts:
            self._hosts.move_to_end(host)
            return self._hosts[host]
        if len(self._hosts) >= 512:
            now = time.monotonic()
            for key, state in list(self._hosts.items()):
                if not state.users and state.next_request <= now:
                    del self._hosts[key]
                    break
            else:
                raise CrawlerNetworkError("Too many active destination hosts; try again later.")
        state = _HostState()
        self._hosts[host] = state
        return state

    async def _public_ip(self, url: str) -> str:
        _, host, port = _origin(url)
        try:
            addresses = await self._resolver(host, port)
        except (OSError, ValueError) as exc:
            message = "Hostname could not be resolved."
            if proxy_environment_configured():
                message += _PROXY_UNSUPPORTED
            raise CrawlerNetworkError(message, url=url, code="dns_error") from exc
        usable = connectable_addresses(addresses)
        if not usable:
            raise CrawlerNetworkError("Blocked non-public destination.", url=url,
                                      code="non_public_destination" if addresses else "dns_error")
        # Prefer IPv4 because some Windows hosts advertise IPv6 without connectivity.
        return next((address for address in usable if ":" not in address), usable[0])

    async def _request_once(
        self, url: str, max_bytes: int, **options,
    ) -> tuple[FetchResult, str | None]:
        try:
            return await self._request_attempt(url, max_bytes, **options)
        except CrawlerNetworkError as exc:
            if exc.code != "tls_error" or self._transport is not None or not missing_issuer(exc):
                raise
            _, host, port = _origin(url)
            if host in self._chains:
                raise
            if len(self._chains) >= 256:
                self._chains.popitem(last=False)
            self._chains[host] = None
            address = await self._public_ip(url)
            self._chains[host] = await complete_chain(host, address, port, self._public_ip, self.user_agent)
            if self._chains[host] is None:
                raise
        return await self._request_attempt(url, max_bytes, **options)

    async def _request_attempt(
        self, url: str, max_bytes: int, *, authorization: str | None = None,
        user_agent: str | None = None, extra_headers: Mapping[str, str] | None = None,
        download_state: _DownloadState | None = None, cookies: _ChainCookies | None = None,
    ) -> tuple[FetchResult, str | None]:
        cookie = cookies.header(url) if cookies is not None else ""
        budget = _http_budget.get()
        if budget is not None and (reason := budget.stop_reason()):
            raise CrawlerNetworkError(reason, url=url)
        original = httpx.URL(url)
        declared_agent = self.user_agent
        if original.host in _SEC_HOSTS:
            if original.scheme != "https" or original.port not in {None, 443}:
                raise CrawlerNetworkError("SEC requests require the standard HTTPS origin.")
            declared_agent = user_agent or self._sec_user_agent
            if not declared_agent:
                raise CrawlerNetworkError("SEC requests require SEC_CONTACT_EMAIL.")
        address = await self._public_ip(url)
        state = self._host_state(original.host)
        state.users += 1
        authenticated_failure = None
        failure_status = None
        try:
            async with _HostTurn(state.request_lock) as turn:
                # Time queued on the lock above still counts against the network
                # budget, so latency stays bounded; only the pacing sleep is excluded.
                wait = max(0.0, state.next_request - time.monotonic())
                clock = _fetch_clock.get()
                if clock is not None:
                    if wait > clock.pacing_left:
                        # Fail fast rather than sleep past the allowance. Keep the
                        # host's pacing slot so a later retry still honours it.
                        raise CrawlerNetworkError(
                            f"robots.txt for {original.host} asks for a {wait:.0f}s wait before this "
                            f"request, beyond the {max(clock.pacing_left, 0.0):.0f}s left of this "
                            f"request's {self.max_pacing_wait:g}s pacing allowance. "
                            "Retry after that delay; the request was not sent.",
                            url=url, code="robots_pacing_limit",
                        )
                    if wait:
                        clock.pacing_left -= wait
                        clock.timeout_cm.reschedule(clock.timeout_cm.when() + wait)
                elif wait >= self.timeout:
                    # API routes have no pacing allowance: a wait at or above the
                    # total limit would only sleep into a generic timeout.
                    raise CrawlerNetworkError(
                        f"robots.txt for {original.host} asks for a {wait:.0f}s wait before this "
                        f"request, longer than the {self.timeout:g}s request limit. "
                        "Retry after that delay; the request was not sent.",
                        url=url, code="robots_pacing_limit",
                    )
                # asyncio.sleep can wake before time.monotonic() reaches the target (the
                # Windows loop clock resolution is ~15.6 ms), which would shorten the
                # host's interval or Crawl-delay. Sleep until the target is really reached.
                target = state.next_request
                if wait:
                    while (remaining := target - time.monotonic()) > 0:
                        await asyncio.sleep(remaining)
                else:
                    await asyncio.sleep(0)
                async with self._semaphore:
                    policy = self._robots.get(_origin(url))
                    crawl_interval = _crawl_interval.get()
                    interval = self.interval if crawl_interval is None else min(self.interval, crawl_interval)
                    delay = max(interval, policy.delay if policy else 0.0)
                    state.next_request = time.monotonic() + delay
                    if crawl_interval is not None:
                        turn.release()
                    request = httpx.Request(
                        "GET",
                        original.copy_with(host=address),
                        headers={
                            "Host": original.netloc.decode("ascii"),
                            "User-Agent": declared_agent,
                            # Avoid unbounded decoder allocations for compressed bombs.
                            "Accept-Encoding": "identity",
                            "Accept": "text/html,application/pdf,application/xml,text/plain,*/*;q=0.8",
                            **({"Authorization": authorization} if authorization else {}),
                            **({"Cookie": cookie} if cookie else {}),
                            **(extra_headers or {}),
                        },
                        extensions={
                            "sni_hostname": original.host,
                            "timeout": {name: self.timeout for name in ("connect", "read", "write", "pool")},
                        },
                    )
                    async with self._hop_transport(request) as transport:
                        # Account before dispatch and as chunks arrive. A caller's
                        # cancellation may preempt the logical fetch receipt.
                        if budget is not None:
                            budget.requests += 1
                            max_bytes = min(max_bytes, budget.max_body_bytes - budget.charged)
                        response = await transport.handle_async_request(request)
                        try:
                            # A denial must still stop the host if its body cannot be read.
                            if response.status_code >= 400:
                                failure_status = response.status_code
                            if budget is not None:
                                # A refusal still applies if its body is oversized or unreadable.
                                budget.last_status = response.status_code, url
                            response.request = request
                            if cookies is not None and response.status_code in REDIRECT_CODES:
                                cookies.store(url, response.headers.get_list("set-cookie"))
                            # Some servers compress whatever the request says. Only gzip is accepted,
                            # and it is inflated below under the same size limit as a plain body.
                            encoding = response.headers.get("content-encoding", "identity").strip().lower()
                            compressed = encoding in {"gzip", "x-gzip"}
                            if not compressed and encoding not in {"", "identity"}:
                                raise CrawlerNetworkError(
                                    "Server ignored identity encoding; compressed response rejected.",
                                    url=url, status_code=failure_status, code="decode_error")
                            length = _declared_size(response.headers.get("content-length", ""), max_bytes)
                            if length is not None and length > max_bytes and response.status_code != 304:
                                if download_state is not None:
                                    # No body was read. Reserve the allowed size
                                    # conservatively rather than treating a rejected
                                    # download as free; keep actual receipt separate.
                                    download_state.charged += max_bytes
                                if budget is not None:
                                    budget.charged += max_bytes
                                raise CrawlerNetworkError("Response exceeds download size limit.", url=url,
                                                          status_code=failure_status, code="too_large")
                            content = bytearray()
                            # Never let httpx inflate: its output per chunk is not bounded.
                            async for chunk in (response.aiter_raw() if compressed else response.aiter_bytes()):
                                if download_state is not None:
                                    # Count even the chunk that triggers rejection.
                                    download_state.received += len(chunk)
                                    download_state.charged += len(chunk)
                                if budget is not None:
                                    budget.received += len(chunk)
                                    budget.charged += len(chunk)
                                if len(content) + len(chunk) > max_bytes:
                                    raise CrawlerNetworkError("Response exceeds download size limit.", url=url,
                                                              status_code=failure_status, code="too_large")
                                content.extend(chunk)
                            # Check every GET before discarding range and length headers.
                            # These are the bytes on the wire, so the declared length is comparable.
                            require_complete_response(url, response.status_code, response.headers, len(content))
                            if compressed and content:
                                content = _inflate_gzip(content, max_bytes, url, failure_status)
                            kept_headers = {name: response.headers[name] for name in
                                            ("etag", "last-modified", "content-language", "link")
                                            if name in response.headers}
                            if "x-robots-tag" in response.headers:
                                kept_headers["x-robots-tag"] = response.headers["x-robots-tag"][:2000]
                            if response.status_code >= 300 and "retry-after" in response.headers:
                                kept_headers["retry-after"] = response.headers["retry-after"][:100]
                            disposition = response.headers.get("content-disposition")
                            if disposition is not None:
                                from .document_types import safe_attachment_header
                                if safe_attachment_header(disposition):
                                    kept_headers["content-disposition"] = disposition
                            result = FetchResult(url, bytes(content), response.headers.get("content-type", ""),
                                                 response.status_code, kept_headers)
                            return result, response.headers.get("location")
                        finally:
                            await response.aclose()
        except httpx.HTTPError as exc:
            message = f"HTTP request failed ({type(exc).__name__})."
            code = network_error_code(exc)
            failure_status = failure_status or network_status_code(exc)
            if code == "tls_error":
                message = (
                    "HTTP request failed (TLS certificate verification failed; a TLS-intercepting "
                    "proxy or security software may be on this network)."
                )
                if proxy_environment_configured():
                    message += _PROXY_UNSUPPORTED
            elif isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)) and proxy_environment_configured():
                # Direct TCP is often blocked on proxy-only networks; say why this can't work.
                message += _PROXY_UNSUPPORTED
            if authorization or extra_headers or cookie or declared_agent != USER_AGENT:
                # An upstream exception may retain the request, including headers.
                # Raise outside this except block to avoid retaining it as context.
                authenticated_failure = CrawlerNetworkError(message, url=url, status_code=failure_status, code=code)
            else:
                raise CrawlerNetworkError(message, url=url, status_code=failure_status, code=code) from exc
        finally:
            state.users -= 1
        raise authenticated_failure

    async def _chain(
        self, url: str, *, respect_robots: bool, max_bytes: int,
        scope_prefix: str | None = None,
        download_state: _DownloadState | None = None,
        conditional: Mapping[str, str] | None = None,
    ) -> FetchResult:
        seen: set[tuple[str, str]] = set()
        cookies = _ChainCookies()
        current = normalize_url(url)
        scope = normalize_url(scope_prefix) if scope_prefix is not None else None
        for hop in range(self.max_redirects + 1):
            if scope is not None and not url_in_scope(current, scope):
                raise CrawlerNetworkError("URL or redirect left the requested crawl scope.",
                                          url=current, code="redirect_out_of_scope")
            if download_state is not None and (page_check := _page_guard.get()) is not None:
                page_check(current)
            visit = current, cookies.header(current)
            if visit in seen:
                raise CrawlerNetworkError("Redirect loop detected.", url=current, code="redirect_error")
            if hop and (check := _redirect_guard.get()) is not None:
                try:
                    check(current)
                except CrawlerNetworkError:
                    if download_state is not None:
                        raise
                    # The policy URL redirected, not the requested page. It
                    # cannot establish that the page duplicates an earlier one.
                    raise CrawlerNetworkError("robots.txt redirect denied by policy.",
                                              url=url, code="robots_unavailable") from None
            seen.add(visit)
            if respect_robots:
                await self._check_robots(current)
            remaining = max_bytes
            if download_state is not None and download_state.limit is not None:
                remaining = min(remaining, download_state.limit - download_state.charged)
                if remaining <= 0:
                    raise CrawlerNetworkError("Response exceeds download size limit.", url=current, code="too_large")
            options = {}
            if conditional:
                # A date says nothing about another resource, so it stays on the address that was asked.
                headers = {name: value for name, value in conditional.items()
                           if not hop or name != "If-Modified-Since"}
                if headers:
                    options["extra_headers"] = headers
            result, location = await self._request_once(
                current, remaining, download_state=download_state, cookies=cookies, **options)
            if result.status_code not in REDIRECT_CODES:
                return result
            if not location:
                raise CrawlerNetworkError("Redirect has no Location header.", url=current, code="redirect_error")
            if hop == self.max_redirects:
                raise CrawlerNetworkError("Too many redirects.", url=current, code="redirect_error")
            try:
                current = normalize_url(urljoin(current, location))
            except ValueError:
                # urljoin itself can reject malformed IPv6/authority syntax.
                # Route the error through fetch's accounting and never echo an
                # untrusted Location value into user-visible error text.
                raise CrawlerNetworkError("Redirect URL is invalid.", url=current, code="redirect_error") from None
        raise AssertionError("Unreachable redirect state")

    async def _check_robots(self, url: str) -> None:
        policy = await self._robots_policy(url)
        if not policy.parser.can_fetch(url, ROBOT_AGENT):
            raise CrawlerNetworkError("robots.txt disallows this URL.", url=url, code="robots_disallowed")

    async def _robots_policy(self, url: str) -> _RobotsPolicy:
        key = _origin(url)
        # Validate before looking at the policy so cached robots never bypass DNS checks.
        await self._public_ip(url)
        state = self._host_state(key[1])
        state.users += 1
        try:
            async with state.robots_lock:
                policy = self._robots.get(key)
                if policy is None or policy.expires <= time.monotonic():
                    origin_url = httpx.URL(url).copy_with(path="/robots.txt", query=None, fragment=None)
                    try:
                        result = await self._chain(str(origin_url), respect_robots=False, max_bytes=512 * 1024)
                    except CrawlerNetworkError as exc:
                        budget = _http_budget.get()
                        if budget is None and network_error_code(exc) not in {"partial_response", "too_large"}:
                            raise
                        # Policy transfers are metered separately. A rejected policy
                        # must not reserve a full document's logical download allowance.
                        limit = budget.stop_reason() if budget is not None else None
                        raise CrawlerNetworkError(limit or "robots.txt unavailable.", url=url,
                                                  status_code=exc.status_code,
                                                  code=None if limit else "robots_unavailable") from None
                    if result.status_code in {404, 410}:
                        parser = Protego.parse("")
                    elif 200 <= result.status_code < 300:
                        parser = Protego.parse(result.content.decode("utf-8", errors="replace"))
                    else:
                        failure = CrawlerNetworkError(
                            f"robots.txt unavailable (HTTP {result.status_code}); request stopped.",
                            url=url,
                            status_code=result.status_code, code="robots_unavailable",
                        )
                        failure.retry_after = result.headers.get("retry-after")
                        raise failure
                    crawl_delay = parser.crawl_delay(ROBOT_AGENT) or 0
                    rate = parser.request_rate(ROBOT_AGENT)
                    delay = max(float(crawl_delay), rate.seconds / rate.requests if rate and rate.requests else 0.0)
                    policy = _RobotsPolicy(parser, time.monotonic() + self.robots_ttl, delay)
                    self._robots[key] = policy
                    # Include a newly discovered Crawl-delay before the first page fetch.
                    state.next_request = max(state.next_request, time.monotonic() + delay)
                    while len(self._robots) > 256:
                        self._robots.popitem(last=False)
                self._robots.move_to_end(key)
                return policy
        finally:
            state.users -= 1

    def cached_sitemaps(self, url: str) -> list[str]:
        """Return same-origin hints from an unexpired robots cache, without I/O.

        A hint grants no access: the caller still checks scope, robots and size.
        """
        clean = normalize_url(url)
        policy = self._robots.get(_origin(clean))
        if policy is None or policy.expires <= time.monotonic():
            return []
        result = []
        for raw in policy.parser.sitemaps:
            if len(result) >= 5:
                break
            try:
                target = normalize_url(raw)
            except ValueError:
                continue
            if len(target) <= 4096 and _origin(target) == _origin(clean) and target not in result:
                result.append(target)
        return result

    async def robots_rules(self, url: str) -> tuple[float | None, list[str]]:
        """(Crawl-delay or request-rate in seconds, Sitemap lines) of the URL's origin.

        Uses the policy cache of `fetch`, and reads robots.txt only when it has expired.
        Sitemap lines are hints as written: the caller checks scope, robots and address.
        """
        if self._closed:
            raise CrawlerNetworkError("Fetcher is closed.")
        clean = normalize_url(url)
        try:
            async with asyncio.timeout(self.timeout) as timeout_cm:
                token = _fetch_clock.set(_FetchClock(timeout_cm, self.max_pacing_wait))
                try:
                    policy = await self._robots_policy(clean)
                finally:
                    _fetch_clock.reset(token)
        except TimeoutError as exc:
            raise CrawlerNetworkError("Request exceeded its total time limit.", url=clean, code="timeout") from exc
        sitemaps: list[str] = []
        for raw in policy.parser.sitemaps:
            if len(sitemaps) >= 50:
                break
            try:
                target = normalize_url(raw)
            except ValueError:
                continue
            if target not in sitemaps:
                sitemaps.append(target)
        return (policy.delay if policy.delay > 0 else None), sitemaps

    async def fetch(
        self, url: str, *, respect_robots: bool = True,
        scope_prefix: str | None = None, max_bytes: int | None = None,
        validators: Mapping[str, str] | None = None,
    ) -> FetchResult:
        """Fetch a public resource; a call cap may only narrow the configured cap.

        An explicit cap covers all resource redirect bodies. Robots policy reads
        retain their independent policy limit. Accounting reports actual received
        chunks separately from conservative charges for Content-Length rejection.
        """
        if self._closed:
            raise CrawlerNetworkError("Fetcher is closed.")
        conditional = {}
        for name, header in (("etag", "If-None-Match"), ("last_modified", "If-Modified-Since")):
            value = (validators or {}).get(name)
            if value and len(value) <= 1024 and all(32 <= ord(char) < 127 for char in value):
                conditional[header] = value
        if max_bytes is not None and (type(max_bytes) is not int or max_bytes < 1):
            raise CrawlerNetworkError("Per-call download limit must be a positive integer.")
        effective_limit = self.max_bytes if max_bytes is None else min(self.max_bytes, max_bytes)
        downloaded = _DownloadState(limit=effective_limit if max_bytes is not None else None)
        try:
            async with asyncio.timeout(self.timeout) as timeout_cm:
                token = _fetch_clock.set(_FetchClock(timeout_cm, self.max_pacing_wait))
                try:
                    result = await self._chain(
                        url, respect_robots=respect_robots, max_bytes=effective_limit,
                        scope_prefix=scope_prefix, download_state=downloaded, conditional=conditional,
                    )
                finally:
                    _fetch_clock.reset(token)
                # 304 is an answer only to a question this call asked.
                if not (200 <= result.status_code < 300 or (result.status_code == 304 and conditional)):
                    failure = CrawlerNetworkError(
                        f"HTTP {result.status_code} while fetching resource.",
                        url=result.url,
                        status_code=result.status_code, code="http_error",
                    )
                    failure.retry_after = result.headers.get("retry-after")
                    raise failure
                return FetchResult(result.url, result.content, result.content_type, result.status_code,
                                   result.headers, downloaded.received, downloaded.charged)
        except CrawlerNetworkError as exc:
            exc.downloaded_bytes = downloaded.received
            exc.download_charge_bytes = downloaded.charged
            raise
        except TimeoutError as exc:
            failure = CrawlerNetworkError("Request exceeded its total time limit.", url=url, code="timeout")
            failure.downloaded_bytes = downloaded.received
            failure.download_charge_bytes = downloaded.charged
            raise failure from exc

    async def assert_public_host(self, url: str) -> None:
        """Raise CrawlerNetworkError unless every address of the URL's host is public.

        Public form of the check `fetch` applies before each hop, for callers that
        cannot route their traffic through `fetch` (the optional browser renderer).
        """
        if self._closed:
            raise CrawlerNetworkError("Fetcher is closed.")
        await self._public_ip(url)

    @_GuardedMethod
    async def check_robots(self, url: str) -> None:
        """Raise CrawlerNetworkError unless the host is public and robots.txt allows the URL.

        Same policy, cache and pacing allowance as the first hop of `fetch`, but no page
        is requested. The optional browser renderer calls it before it navigates.
        """
        if self._closed:
            raise CrawlerNetworkError("Fetcher is closed.")
        clean = normalize_url(url)
        try:
            async with asyncio.timeout(self.timeout) as timeout_cm:
                token = _fetch_clock.set(_FetchClock(timeout_cm, self.max_pacing_wait))
                try:
                    await self._check_robots(clean)
                finally:
                    _fetch_clock.reset(token)
        except TimeoutError as exc:
            raise CrawlerNetworkError("Request exceeded its total time limit.", url=clean) from exc

    @staticmethod
    def _checked_api_url(url: str):
        """Normalize an API URL after rejecting traversal and ambiguous encodings.

        Checks the original spelling before HTTPX can normalize dot segments and
        decodes repeatedly to catch encoded traversal without accepting an
        unbounded or ambiguous encoding chain. Returns (clean URL, split parts).
        """
        path = urlsplit(url).path
        for _ in range(5):
            decoded = unquote(path)
            if decoded == path:
                break
            path = decoded
        else:
            raise CrawlerNetworkError("API path is excessively encoded.")
        if ("\\" in path or any(ord(char) < 32 or ord(char) == 127 for char in path)
                or any(part in {".", ".."} for part in path.split("/"))):
            raise CrawlerNetworkError("API path contains an invalid segment.")
        clean = normalize_url(url)
        return clean, urlsplit(clean)

    @staticmethod
    def _reject_secret_query(parts, names: set[str], message: str) -> None:
        for key, _ in parse_qsl(parts.query, keep_blank_values=True):
            for _ in range(5):
                decoded = unquote(key)
                if decoded == key:
                    break
                key = decoded
            if key.lower() in names:
                raise CrawlerNetworkError(message)

    async def fetch_api(self, url: str, *, authorization: str | None = None) -> FetchResult:
        """Read the fixed OpenAlex works API, optionally with a bearer header.

        Official API authentication: https://help.openalex.org/api/authentication/
        This is an internal provider interface, not a general header/robots
        override exposed to tool callers. No redirect is followed, including
        same-origin redirects. Public-web ``fetch`` never sends credentials.
        """
        if self._closed:
            raise CrawlerNetworkError("Fetcher is closed.")
        if authorization is not None and (
            not isinstance(authorization, str)
            or len(authorization) > 4096
            or not re.fullmatch(r"Bearer [A-Za-z0-9._~+/-]+=*", authorization)
        ):
            raise CrawlerNetworkError("API authorization must be a valid bearer header.")

        try:
            clean, parts = self._checked_api_url(url)
            if (_origin(clean) != ("https", "api.openalex.org", 443)
                    or not (parts.path == "/works" or parts.path.startswith("/works/")
                            and len(parts.path) > len("/works/"))):
                raise CrawlerNetworkError("Only the HTTPS OpenAlex works API is permitted.")
            self._reject_secret_query(parts, {"api_key", "apikey", "access_token", "authorization", "token"},
                                      "API credentials must be sent in the bearer header.")
        except (ValueError, TypeError) as exc:
            if isinstance(exc, CrawlerNetworkError):
                raise
            raise CrawlerNetworkError("Invalid API URL.") from None

        try:
            async with asyncio.timeout(self.timeout):
                result, _ = await self._request_once(
                    clean, self.max_bytes, authorization=authorization,
                )
                if result.status_code in REDIRECT_CODES:
                    raise CrawlerNetworkError(
                        "API redirects are disabled.", url=clean, status_code=result.status_code,
                    )
                if not 200 <= result.status_code < 300:
                    raise CrawlerNetworkError(
                        f"HTTP {result.status_code} while fetching API resource.",
                        url=clean, status_code=result.status_code,
                    )
                return result
        except TimeoutError:
            pass
        # As for authenticated HTTP errors, avoid retaining the cancelled
        # request's exception chain on the error returned to a provider.
        raise CrawlerNetworkError("API request exceeded its total time limit.", url=clean)

    async def fetch_api_keyed(
        self, url: str, *, header_name: str, header_value: str, scope_prefix: str,
    ) -> FetchResult:
        """Read one allow-listed keyed API, sending the key in its documented header only.

        Only an https origin and path prefix from a fixed in-code table are accepted
        (currently Semantic Scholar's Graph API with ``x-api-key``); ``scope_prefix``
        must name that entry and ``url`` must lie inside it. Any other header name,
        a value that is not a plain ASCII token, a key-like query parameter, or a
        redirect is refused. No robots check (API route, as ``fetch_api``). The key
        never appears in an error or in the retained exception chain.
        """
        if self._closed:
            raise CrawlerNetworkError("Fetcher is closed.")
        try:
            if not isinstance(header_name, str) or not isinstance(scope_prefix, str):
                raise CrawlerNetworkError("Keyed API request is not permitted.")
            prefix = urlsplit(scope_prefix)
            expected = (prefix.hostname, prefix.path) if (
                prefix.scheme == "https" and prefix.port in {None, 443} and not prefix.query
                and not prefix.fragment and prefix.username is None and prefix.password is None
            ) else None
            allowed_header = _KEYED_API_SCOPES.get(expected) if expected else None
            if allowed_header is None:
                raise CrawlerNetworkError("Keyed API requests are permitted only for fixed official API scopes.")
            if header_name != allowed_header:
                raise CrawlerNetworkError("This API does not accept the requested key header.")
            if not isinstance(header_value, str) or not _API_KEY_VALUE.fullmatch(header_value):
                raise CrawlerNetworkError("API key must be a plain ASCII token.")
            clean, parts = self._checked_api_url(url)
            if (parts.scheme != "https" or parts.hostname != expected[0] or parts.port not in {None, 443}
                    or parts.username is not None or parts.password is not None
                    or not parts.path.startswith(expected[1])
                    or len(parts.path) == len(expected[1])):
                raise CrawlerNetworkError("URL is outside the permitted keyed API scope.")
            self._reject_secret_query(parts, _API_SECRET_QUERY_NAMES,
                                      "API credentials must be sent in the key header.")
        except (ValueError, TypeError) as exc:
            if isinstance(exc, CrawlerNetworkError):
                raise
            raise CrawlerNetworkError("Invalid API URL.") from None

        try:
            async with asyncio.timeout(self.timeout):
                result, _ = await self._request_once(
                    clean, self.max_bytes, extra_headers={allowed_header: header_value},
                )
                if result.status_code in REDIRECT_CODES:
                    raise CrawlerNetworkError(
                        "API redirects are disabled.", url=clean, status_code=result.status_code,
                    )
                if not 200 <= result.status_code < 300:
                    raise CrawlerNetworkError(
                        f"HTTP {result.status_code} while fetching API resource.",
                        url=clean, status_code=result.status_code,
                    )
                return result
        except TimeoutError:
            pass
        raise CrawlerNetworkError("API request exceeded its total time limit.", url=clean)

    async def fetch_sec_api(self, url: str, *, contact_email: str = "") -> FetchResult:
        """Read only SEC's official company index and submissions JSON files.

        The operator supplies the declared contact; it is sent only in the
        User-Agent header. This API route never follows redirects. SEC archive
        documents use ordinary ``fetch`` with robots checks and the constructor's
        ``sec_contact_email`` setting.
        """
        if self._closed:
            raise CrawlerNetworkError("Fetcher is closed.")
        agent = sec_user_agent(contact_email) if contact_email else self._sec_user_agent
        if not agent:
            raise CrawlerNetworkError("SEC requests require SEC_CONTACT_EMAIL.")
        try:
            parts = urlsplit(url)
            allowed_path = (
                parts.hostname == "www.sec.gov" and parts.path == "/files/company_tickers.json"
                or parts.hostname == "data.sec.gov" and re.fullmatch(
                    r"/submissions/CIK[0-9]{10}(?:-submissions-[0-9]{3})?\.json", parts.path,
                )
            )
            if (parts.scheme != "https" or parts.port not in {None, 443}
                    or parts.username is not None or parts.password is not None
                    or parts.query or parts.fragment or not allowed_path):
                raise CrawlerNetworkError("Only official SEC company and submissions JSON endpoints are permitted.")
            clean = normalize_url(url)
        except (ValueError, TypeError) as exc:
            if isinstance(exc, CrawlerNetworkError):
                raise
            raise CrawlerNetworkError("Invalid SEC API URL.") from None
        try:
            async with asyncio.timeout(self.timeout):
                result, _ = await self._request_once(clean, self.max_bytes, user_agent=agent)
                if result.status_code in REDIRECT_CODES:
                    raise CrawlerNetworkError("SEC API redirects are disabled.", url=clean,
                                              status_code=result.status_code)
                if not 200 <= result.status_code < 300:
                    raise CrawlerNetworkError(f"SEC API returned HTTP {result.status_code}.",
                                              url=clean, status_code=result.status_code)
                return result
        except TimeoutError:
            pass
        raise CrawlerNetworkError("SEC API request exceeded its total time limit.", url=clean)

    async def aclose(self) -> None:
        self._closed = True
        await self._owned_idle.wait()

    async def __aenter__(self) -> SafeFetcher:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()
