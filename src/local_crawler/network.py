"""Bounded public-web HTTP requests with robots policy and DNS pinning.

Requests connect to a validated IP literal, while Host and TLS SNI retain the
original hostname. Keeping redirects manual means every destination receives
the same validation. A kept connection is used again only for the same host name,
port and TLS context, and only if its address is the one chosen now (see host_traffic).
What a caller asks of one request chain is a RequestPolicy; the fetcher keeps none of it.
"""

from __future__ import annotations

import asyncio
import ipaddress
import math
import os
import re
import socket
import ssl
import time
import zlib
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from functools import partial
from typing import Literal
from urllib.parse import parse_qsl, unquote, urljoin, urlsplit

import httpcore
import httpx
from protego import Protego

from . import errors, urls
from .errors import CrawlerNetworkError, PartialResponseError
from .host_traffic import KEEP_SECONDS, Connections, Hosts, HostState
# HTTPBudget and the context adapters are imported from here by callers.
from .request_policy import (HTTPBudget, RequestPolicy, allow_large_documents, caller_policy,  # noqa: F401
                             guard_redirects)
from .tls_chain import complete_chain, missing_issuer, verified_context
from .urls import normalize_url, origin as _origin, url_in_scope

USER_AGENT = "LocalResearchCrawler/0.3 (+personal-study-use)"
ROBOT_AGENT = "LocalResearchCrawler"
REDIRECT_CODES = {301, 302, 303, 307, 308}
PARALLEL = 2      # requests in flight on one host, unless a policy says otherwise
HTTP_CONNECT_SECONDS = 5.0
HTTPS_PROBE_SECONDS = 3.0
LARGE_DOCUMENT_SECONDS = 60.0       # for one that is larger than a page may be, with the wait for room
_SNIFF_BYTES = 4096
Resolver = Callable[[str, int], Awaitable[Sequence[str]]]
_Origin = tuple[str, str, int]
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


def _is_document_start(start: bytes, url: str, headers: Mapping[str, str], compressed: bool) -> bool:
    """Whether a body that begins like this is a document that can be opened here.

    A ZIP or OLE file names its kind far from its start: there the type, the name or the first member has to do.
    A table of plain text has no mark at all, only its type or name. Everything else shows itself.
    """
    # Load the document registry only when inspecting a download.
    from .document_types import document_suffix

    if compressed:
        try:
            start = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(start, _SNIFF_BYTES)
        except zlib.error:
            return False
    start, content_type = bytes(start[:_SNIFF_BYTES]), headers.get("content-type", "")
    container = start.startswith((b"PK\x03\x04", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"))
    if container and start[30:].startswith((b"[Content_Types].xml", b"mimetype", b"_rels/.rels")):
        return True
    if container:
        return document_suffix(url, content_type, b"", headers) is not None
    return document_suffix("", "", start) is not None or (
        not start.lstrip().startswith(b"<") and document_suffix(url, content_type, start, headers) in {".csv", ".tsv"})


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
        raise CrawlerNetworkError("SEC requests require a valid SEC_CONTACT_EMAIL.", code="network_error")
    email = contact_email.strip()
    if not 3 <= len(email) <= 254 or not _SEC_EMAIL_RE.fullmatch(email):
        raise CrawlerNetworkError("SEC requests require a valid SEC_CONTACT_EMAIL.", code="network_error")
    return f"{USER_AGENT} {email}"


def network_status_code(exc: BaseException) -> int | None:
    status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else getattr(exc, "status_code", None)
    return int(status) if isinstance(status, int) and 100 <= status <= 599 else None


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
class _Call:
    """One public call: what the caller asks, and the pacing allowance of its deadline."""

    policy: RequestPolicy
    # None on the API routes, whose one flat limit includes pacing waits.
    deadline: asyncio.Timeout | None = None
    pacing_left: float = 0.0
    search_dispatch: Callable[[], None] | None = None
    first_error: CrawlerNetworkError | None = None


class _NoResponse(CrawlerNetworkError):
    """A transport failure before the server answered, distinct from a broken body."""

    retry_http = False


def _observe_http(stream: httpcore.AsyncNetworkStream, received: asyncio.Event) -> None:
    """HTTPX has no response object for a status line followed by truncated headers."""
    read = stream.read

    async def observed_read(max_bytes, timeout=None):
        data = await read(max_bytes, timeout=timeout)
        if data:
            received.set()
        return data

    stream.read = observed_read


async def _search_trace(event, info):
    # httpcore may log response headers (including reflected secrets) and exception details at DEBUG.
    if event.endswith("receive_response_headers.complete") or event.endswith(".failed"):
        info.clear()


@dataclass(frozen=True)
class _RobotsPolicy:
    parser: Protego
    expires: float
    delay: float = 0.0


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
        if isinstance(ip, ipaddress.IPv6Address) and ip in urls._NAT64_WELL_KNOWN:
            if not urls._is_public(str(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))):
                return []
        elif urls._is_public(address):
            own.append(address)
        else:
            return []
    return own


async def _resolve(host: str, port: int) -> Sequence[str]:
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


class SafeFetcher:
    """A reusable, loop-bound fetcher. Use one per crawler service instance.

    Starts on one host are `interval` seconds (or its robots.txt Crawl-delay) apart and PARALLEL may be
    in flight, one with a Crawl-delay; requests start first come, first served.
    `timeout` bounds a public-web `fetch` redirect chain, including robots
    checks and time spent queued behind other requests of a host, but not the
    pacing sleeps: those extend the deadline, bounded in total by
    `max_pacing_wait` per call. Worst-case `fetch` latency is therefore about
    `timeout + max_pacing_wait`. API routes keep one flat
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
        self._hosts = Hosts(concurrency)
        self._connections = Connections()
        self._robots: OrderedDict[_Origin, _RobotsPolicy] = OrderedDict()
        # None while the first HTTPS request is pending, then the expiry of its robots policy.
        self._https_only: OrderedDict[str, float | None] = OrderedDict()
        self._closed = False

    def _new_transport(self, context: ssl.SSLContext | None = None) -> httpx.AsyncHTTPTransport:
        return httpx.AsyncHTTPTransport(
            verify=context or self._ssl_context,
            trust_env=False,
            http2=False,
            limits=httpx.Limits(max_connections=1, max_keepalive_connections=1, keepalive_expiry=KEEP_SECONDS),
            retries=0,
        )

    @asynccontextmanager
    async def _hop_transport(self, request: httpx.Request) -> AsyncIterator[httpx.AsyncBaseTransport]:
        """The transport for one hop; its connection is kept only if the block ends normally."""
        if self._closed:
            raise CrawlerNetworkError("Fetcher is closed.", code="network_error")
        if self._transport is not None:
            yield self._transport
            return
        sni = request.extensions.get("sni_hostname", "")
        completed = self._chains.get(sni)
        key = (request.url.scheme, sni, request.url.port, request.url.host, completed or self._ssl_context)
        bootstrap_stream = None
        previous_trace = request.extensions.get("trace")
        had_trace = "trace" in request.extensions
        track_tls = request.url.scheme == "https"
        track_http = not track_tls and request.url.port is None

        async def trace(event, info):
            nonlocal bootstrap_stream
            if event in {"connection.connect_tcp.complete", "connection.start_tls.complete"}:
                stream = info.get("return_value")
                if isinstance(stream, httpcore.AsyncNetworkStream):
                    if track_http:
                        _observe_http(stream, received)
                    else:
                        bootstrap_stream = stream
            if previous_trace is not None:
                await previous_trace(event, info)
            if event == "connection.start_tls.complete":
                # The existing callback has finished. The pool takes ownership
                # after this event, before its next I/O cancellation point.
                bootstrap_stream = None

        def create():
            return self._new_transport(completed) if completed else self._new_transport()

        async with self._connections.lease(key, create, lambda: bootstrap_stream) as (transport, used):
            request.extensions["reused_connection"] = used
            if track_http:
                # One lease at a time. Keep only the byte marker across reuses, never a previous request.
                if not used:
                    transport.http_received = asyncio.Event()
                received = transport.http_received
                received.clear()
            if track_tls or track_http:
                # HTTPX's public trace exposes the TCP stream before TLS finishes.
                # A cancelled handshake can leave it outside the pool's ownership.
                request.extensions["trace"] = trace
            try:
                yield transport
            finally:
                if track_http:
                    request.extensions["answered"] = received.is_set()
                if track_tls or track_http:
                    if had_trace:
                        request.extensions["trace"] = previous_trace
                    else:
                        request.extensions.pop("trace", None)

    def _host_state(self, host: str) -> HostState:
        return self._hosts.state(host)

    def _pace(self, url: str, policy: RequestPolicy) -> tuple[float, int]:
        """(Seconds between starts, requests in flight) on the host of `url`, by what is known now."""
        rules = self._robots.get(_origin(url))
        delay = rules.delay if rules else 0.0
        # A policy may shorten the fetcher's own interval, never what robots.txt asks for.
        interval = self.interval if policy.interval is None else min(self.interval, policy.interval)
        return max(interval, delay), 1 if delay else policy.parallel or PARALLEL

    def _allow_wait(self, url: str, host: str, call: _Call, wait: float) -> None:
        """Take a pacing wait out of the network budget, or refuse it. The host keeps its pacing slot."""
        if call.deadline is None:
            # API routes have no pacing allowance: a wait at or above the
            # total limit would only sleep into a generic timeout.
            if wait >= self.timeout:
                raise CrawlerNetworkError(
                    f"robots.txt for {host} asks for a {wait:.0f}s wait before this "
                    f"request, longer than the {self.timeout:g}s request limit. "
                    "Retry after that delay; the request was not sent.",
                    url=url, code="robots_pacing_limit", retry_after=wait,
                )
            return
        if wait > call.pacing_left:
            # Fail fast rather than sleep past the allowance.
            raise CrawlerNetworkError(
                f"robots.txt for {host} asks for a {wait:.0f}s wait before this "
                f"request, beyond the {max(call.pacing_left, 0.0):.0f}s left of this "
                f"request's {self.max_pacing_wait:g}s pacing allowance. "
                "Retry after that delay; the request was not sent.",
                url=url, code="robots_pacing_limit", retry_after=wait,
            )
        call.pacing_left -= wait
        call.deadline.reschedule(call.deadline.when() + wait)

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
        self, url: str, max_bytes: int, call: _Call, **options,
    ) -> tuple[FetchResult, str | None]:
        plain = url.startswith("http://") and urlsplit(url).port is None
        try:
            return await self._request_attempt(url, max_bytes, call, short_connect=plain, **options)
        except CrawlerNetworkError as exc:
            if isinstance(exc, _NoResponse) and exc.retry_http:
                call.first_error = exc
            elif exc.code == "tls_error" and self._transport is None and missing_issuer(exc):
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
            else:
                raise
        result = await self._request_attempt(url, max_bytes, call, **options)
        if plain:
            call.first_error = None
        return result

    async def _request_attempt(
        self, url: str, max_bytes: int, call: _Call, *, authorization: str | None = None,
        user_agent: str | None = None, extra_headers: Mapping[str, str] | None = None,
        download_state: _DownloadState | None = None, cookies: _ChainCookies | None = None,
        short_connect: bool = False,
    ) -> tuple[FetchResult, str | None]:
        cookie = cookies.header(url) if cookies is not None else ""
        budget = call.policy.budget
        if budget is not None and (reason := budget.stop_reason()):
            raise CrawlerNetworkError(reason, url=url, code="budget_exhausted")
        original = httpx.URL(url)
        declared_agent = self.user_agent
        if original.host in _SEC_HOSTS:
            if original.scheme != "https" or original.port not in {None, 443}:
                raise CrawlerNetworkError("SEC requests require the standard HTTPS origin.", code="network_error")
            declared_agent = user_agent or self._sec_user_agent
            if not declared_agent:
                raise CrawlerNetworkError("SEC requests require SEC_CONTACT_EMAIL.", code="network_error")
        address = await self._public_ip(url)
        retry_http = False
        response = None
        failure_status = None
        try:
            async with self._hosts.slot(original.host, partial(self._pace, url, call.policy),
                                        partial(self._allow_wait, url, original.host, call)):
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
                        **({"trace": _search_trace} if call.search_dispatch is not None else {}),
                    },
                )
                known = self._robots.get(_origin(url)) if short_connect else None
                if short_connect and (known is None or known.expires <= time.monotonic()):
                    request.extensions["timeout"]["connect"] = min(HTTP_CONNECT_SECONDS, self.timeout / 4)
                retried = False
                while True:
                    # Again after the wait: another request of the same budget may have used it up meanwhile.
                    if budget is not None and (reason := budget.stop_reason()):
                        raise CrawlerNetworkError(reason, url=url, code="budget_exhausted")
                    response = None
                    try:
                        async with self._hop_transport(request) as transport:
                            # Account before dispatch and as chunks arrive. A caller's
                            # cancellation may preempt the logical fetch receipt.
                            if budget is not None:
                                budget.requests += 1
                                max_bytes = min(max_bytes, budget.max_body_bytes - budget.charged)
                            if call.search_dispatch is not None:
                                call.search_dispatch()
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
                                large = length is not None and length > max_bytes and response.status_code != 304
                                # Only the page itself, without a cap of its caller, may turn out a large document.
                                may_grow = (call.policy.large_document if response.status_code == 200
                                            and download_state is not None and download_state.limit is None else None)
                                if large and may_grow is None:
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
                                    size = len(content) + len(chunk)
                                    if may_grow and (size > max_bytes or large and size >= _SNIFF_BYTES):
                                        # What has arrived decides, not what the header promised.
                                        room, may_grow = may_grow, None
                                        start = bytes(content[:_SNIFF_BYTES]) + chunk[:_SNIFF_BYTES]
                                        if _is_document_start(start, url, response.headers, compressed):
                                            if call.deadline is not None:
                                                call.deadline.reschedule(
                                                    asyncio.get_running_loop().time() + LARGE_DOCUMENT_SECONDS)
                                            max_bytes = max(max_bytes, await room())
                                            if budget is not None:
                                                left = budget.max_body_bytes - budget.charged
                                                max_bytes = min(max_bytes, size + max(left, 0))
                                            large = (length := _declared_size(
                                                response.headers.get("content-length", ""), max_bytes)
                                            ) is not None and length > max_bytes
                                        if large:
                                            raise CrawlerNetworkError("Response exceeds download size limit.", url=url,
                                                                      status_code=failure_status, code="too_large")
                                    if size > max_bytes:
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
                                    from .document_types import safe_attachment_header  # attachments only
                                    if safe_attachment_header(disposition):
                                        kept_headers["content-disposition"] = disposition
                                result = FetchResult(url, bytes(content), response.headers.get("content-type", ""),
                                                     response.status_code, kept_headers)
                                return result, response.headers.get("location")
                            finally:
                                await response.aclose()
                    except httpx.ConnectTimeout:
                        # Probe the pinned IP within the same slot. No HTTP bytes are sent by the probe.
                        if short_connect and response is None and not (budget and budget.stop_reason()):
                            try:
                                async with asyncio.timeout(min(HTTPS_PROBE_SECONDS, self.timeout / 4)):
                                    await _tcp_connect(address, 443)
                            except OSError:
                                retry_http = True  # give slow HTTP the remainder of this call's deadline
                        raise
                    except (httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError):
                        # The server closed a kept connection before it answered: once more, on a new one.
                        # An authenticated search may already be billable. Only discovery can retry
                        # it, within its two-attempt limit and with another visible receipt.
                        if (retried or response is not None or request.extensions.get("answered")
                                or not request.extensions.get("reused_connection")
                                or call.search_dispatch is not None):
                            raise
                        retried = True
        except httpx.HTTPError as exc:
            message = f"HTTP request failed ({type(exc).__name__})."
            code = errors.network_error_code(exc)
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
            if call.first_error is not None:
                unanswered = isinstance(exc, (httpx.NetworkError, httpx.TimeoutException, httpx.RemoteProtocolError))
            else:
                unanswered = short_connect and isinstance(exc, (
                    httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadError,
                    httpx.RemoteProtocolError, httpx.WriteError, httpx.ReadTimeout,
                ))
            if unanswered and response is None and failure_status is None and not request.extensions.get("answered"):
                failure = _NoResponse(message, url=url, code=code)
                failure.retry_http = retry_http
            else:
                failure = CrawlerNetworkError(message, url=url, status_code=failure_status, code=code)
            if not (authorization or extra_headers or cookie or declared_agent != USER_AGENT):
                raise failure from exc
        # An upstream exception may retain the request, including headers.
        raise failure

    def _known_https(self, url: str) -> bool:
        if not url.startswith("http://"):
            return False
        _, host, port = _origin(url)
        expires = self._https_only.get(host, 0)
        return port == 80 and (expires is None or expires > time.monotonic())

    def _prefer_https(self, host: str, expires: float | None) -> None:
        self._https_only[host] = expires
        self._https_only.move_to_end(host)
        if len(self._https_only) > 256:
            self._https_only.popitem(last=False)

    async def _chain(
        self, url: str, call: _Call, *, kind: Literal["page", "robots", "check"],
        respect_robots: bool = True, max_bytes: int = 0,
        scope_prefix: str | None = None,
        download_state: _DownloadState | None = None,
        conditional: Mapping[str, str] | None = None,
    ) -> tuple[FetchResult, list[_Origin]] | tuple[str, _RobotsPolicy]:
        """Return a download and the origins whose robots.txt it read, or just the checked URL and its rules."""
        seen: set[tuple[str, str]] = set()
        origins: list[_Origin] = []
        cookies = _ChainCookies()
        current = normalize_url(url)
        scope = normalize_url(scope_prefix) if scope_prefix is not None else None
        # A rules lookup for sitemaps asks for no page access. A browser preflight does.
        check_page = kind == "page" or (kind == "check" and respect_robots)
        read_rules = kind == "check" or (kind == "page" and respect_robots)
        upgraded_host = None

        async def request(target: str, hop: int) -> tuple[FetchResult, str | None]:
            remaining = max_bytes
            if download_state is not None and download_state.limit is not None:
                remaining = min(remaining, download_state.limit - download_state.charged)
                if remaining <= 0:
                    raise CrawlerNetworkError("Response exceeds download size limit.", url=target, code="too_large")
            # A date says nothing about another resource, so it stays on the address that was asked.
            headers = {name: value for name, value in (conditional or {}).items()
                       if not hop or name != "If-Modified-Since"}
            return await self._request_once(
                target, remaining, call, download_state=download_state, cookies=cookies, extra_headers=headers)

        for hop in range(self.max_redirects + 1):
            if scope is not None and not url_in_scope(current, scope):
                raise CrawlerNetworkError("URL or redirect left the requested crawl scope.",
                                          url=current, code="redirect_out_of_scope")
            visit = current, cookies.header(current)
            if visit in seen:
                raise CrawlerNetworkError("Redirect loop detected.", url=current, code="redirect_error")
            if hop and (check := call.policy.check_redirect) is not None:
                try:
                    check(current)
                except CrawlerNetworkError:
                    if kind != "robots":
                        raise
                    # The policy URL redirected, not the requested page. It
                    # cannot establish that the page duplicates an earlier one.
                    raise CrawlerNetworkError("robots.txt redirect denied by policy.",
                                              url=url, code="robots_unavailable") from None
            if check_page and call.policy.check_page is not None:
                call.policy.check_page(current)     # after the redirect: a caller may have admitted its target there
            seen.add(visit)
            location = None
            upgrade = self._known_https(current)
            try:
                if read_rules and not upgrade:
                    rules = await self._robots_policy(current, call)
                    if rules is None:      # another request discovered the closed port while we waited
                        upgrade = True
                    else:
                        if upgraded_host:
                            self._prefer_https(upgraded_host, rules.expires)
                        if respect_robots and not rules.parser.can_fetch(current, ROBOT_AGENT):
                            raise CrawlerNetworkError("robots.txt disallows this URL.",
                                                      url=current, code="robots_disallowed")
                        if kind == "check":
                            return current, rules
                if not upgrade:
                    result, location = await request(current, hop)
                    # A skipped HTTP hop and a redirect to a different path or query establish no policy there.
                    if kind == "robots" and httpx.URL(current).raw_path == b"/robots.txt":
                        origins.append(_origin(current))
                    if upgraded_host:
                        if not read_rules:
                            self._prefer_https(upgraded_host, time.monotonic() + self.robots_ttl)
                        call.first_error = None
                        upgraded_host = None
                    if result.status_code not in REDIRECT_CODES:
                        return result, origins
                    if not location:
                        raise CrawlerNetworkError("Redirect has no Location header.", url=current, code="redirect_error")
            except _NoResponse as exc:
                # On an unreachable robots port redirect the page, so scope is checked before any HTTPS GET.
                if call.first_error or (kind == "robots" and not hop) or _origin(exc.url) != _origin(current):
                    raise
                exc.url = current
                call.first_error = exc
                upgraded_host = _origin(current)[1]
                self._prefer_https(upgraded_host, None)
            if hop == self.max_redirects:
                raise CrawlerNetworkError("Too many redirects.", url=current, code="redirect_error")
            try:
                target = urljoin(current, location) if location else current.replace("http:", "https:", 1)
                current = normalize_url(target)
            except ValueError:
                # urljoin itself can reject malformed IPv6/authority syntax.
                # Route the error through fetch's accounting and never echo an
                # untrusted Location value into user-visible error text.
                raise CrawlerNetworkError("Redirect URL is invalid.", url=current, code="redirect_error") from None
        raise AssertionError("Unreachable redirect state")

    async def _robots_policy(self, url: str, call: _Call) -> _RobotsPolicy | None:
        key = _origin(url)
        # Validate before looking at the policy so cached robots never bypass DNS checks.
        await self._public_ip(url)
        state = self._host_state(key[1])
        state.users += 1
        try:
            async with state.robots_lock:
                if self._known_https(url):
                    return None
                policy = self._robots.get(key)
                if policy is None or policy.expires <= time.monotonic():
                    origin_url = httpx.URL(url).copy_with(path="/robots.txt", query=None, fragment=None)
                    try:
                        result, origins = await self._chain(str(origin_url), call, kind="robots", max_bytes=512 * 1024)
                    except CrawlerNetworkError as exc:
                        if isinstance(exc, _NoResponse) or (call.first_error and exc.code == "dns_error"):
                            raise
                        budget = call.policy.budget
                        if budget is None and errors.network_error_code(exc) not in {"partial_response", "too_large"}:
                            raise
                        # Policy transfers are metered separately. A rejected policy
                        # must not reserve a full document's logical download allowance.
                        limit = budget.stop_reason() if budget is not None else None
                        raise CrawlerNetworkError(limit or "robots.txt unavailable.", url=url,
                                                  status_code=exc.status_code,
                                                  code="budget_exhausted" if limit else "robots_unavailable") from None
                    if result.status_code in {404, 410}:
                        parser = Protego.parse("")
                    elif 200 <= result.status_code < 300:
                        parser = Protego.parse(result.content.decode("utf-8", errors="replace"))
                    else:
                        raise CrawlerNetworkError(
                            f"robots.txt unavailable (HTTP {result.status_code}); request stopped.",
                            url=url, status_code=result.status_code, code="robots_unavailable",
                            retry_after=result.headers.get("retry-after"),
                        )
                    policy = self._store_robots(key, origins, parser)
                self._robots.move_to_end(key)
                while len(self._robots) > 256:
                    self._robots.popitem(last=False)
                return policy
        finally:
            state.users -= 1

    def _store_robots(self, key: _Origin, origins: list[_Origin], parser: Protego) -> _RobotsPolicy:
        """Publish the completed policy without awaiting or taking a second host's lock."""
        crawl_delay = parser.crawl_delay(ROBOT_AGENT) or 0
        rate = parser.request_rate(ROBOT_AGENT)
        delay = max(float(crawl_delay), rate.seconds / rate.requests if rate and rate.requests else 0.0)
        now = time.monotonic()
        policy = _RobotsPolicy(parser, now + self.robots_ttl, delay)
        # A redirect cannot change another origin's unexpired rules or pacing.
        updates = [origin for origin in origins
                   if origin == key or origin not in self._robots or self._robots[origin].expires <= now]
        if delay:
            for host in {origin[1] for origin in updates}:
                state = self._host_state(host)
                state.next_request = max(state.next_request, now + delay)
        for origin in updates:
            self._robots[origin] = policy
            self._robots.move_to_end(origin)
        return policy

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

    @asynccontextmanager
    async def _timed(self, url: str, policy: RequestPolicy) -> AsyncIterator[_Call]:
        """The total time limit of one public call, extended by its pacing waits."""
        call = _Call(policy, pacing_left=self.max_pacing_wait)
        try:
            async with asyncio.timeout(self.timeout) as deadline:
                call.deadline = deadline
                yield call
        except (TimeoutError, CrawlerNetworkError) as exc:
            if call.first_error and (isinstance(exc, (TimeoutError, _NoResponse)) or exc.code == "dns_error"):
                raise call.first_error from None
            if isinstance(exc, TimeoutError):
                raise CrawlerNetworkError("Request exceeded its total time limit.", url=url, code="timeout") from exc
            raise
        finally:
            if call.first_error is not None:
                host = _origin(call.first_error.url)[1]
                if self._https_only.get(host) is None:
                    self._https_only.pop(host, None)

    async def robots_rules(
        self, url: str, *, policy: RequestPolicy | None = None,
    ) -> tuple[float | None, list[str]]:
        """(Crawl-delay or request-rate in seconds, Sitemap lines) of the URL's origin.

        Uses the policy cache of `fetch`, and reads robots.txt only when it has expired.
        Sitemap lines are hints as written: the caller checks scope, robots and address.
        """
        if self._closed:
            raise CrawlerNetworkError("Fetcher is closed.", code="network_error")
        clean = normalize_url(url)
        async with self._timed(clean, caller_policy().combine(policy)) as call:
            _, rules = await self._chain(clean, call, kind="check", respect_robots=False)
        sitemaps: list[str] = []
        for raw in rules.parser.sitemaps:
            if len(sitemaps) >= 50:
                break
            try:
                target = normalize_url(raw)
            except ValueError:
                continue
            if target not in sitemaps:
                sitemaps.append(target)
        return (rules.delay if rules.delay > 0 else None), sitemaps

    async def fetch(
        self, url: str, *, respect_robots: bool = True,
        scope_prefix: str | None = None, max_bytes: int | None = None,
        validators: Mapping[str, str] | None = None, policy: RequestPolicy | None = None,
    ) -> FetchResult:
        """Fetch a public resource; a call cap may only narrow the configured cap.

        An explicit cap covers all resource redirect bodies. Robots policy reads
        retain their independent policy limit. Accounting reports actual received
        chunks separately from conservative charges for Content-Length rejection.
        """
        if self._closed:
            raise CrawlerNetworkError("Fetcher is closed.", code="network_error")
        conditional = {}
        for name, header in (("etag", "If-None-Match"), ("last_modified", "If-Modified-Since")):
            value = (validators or {}).get(name)
            if value and len(value) <= 1024 and all(32 <= ord(char) < 127 for char in value):
                conditional[header] = value
        if max_bytes is not None and (type(max_bytes) is not int or max_bytes < 1):
            raise CrawlerNetworkError("Per-call download limit must be a positive integer.", code="too_large")
        effective_limit = self.max_bytes if max_bytes is None else min(self.max_bytes, max_bytes)
        downloaded = _DownloadState(limit=effective_limit if max_bytes is not None else None)
        try:
            async with self._timed(url, caller_policy().combine(policy)) as call:
                result, _ = await self._chain(
                    url, call, kind="page", respect_robots=respect_robots, max_bytes=effective_limit,
                    scope_prefix=scope_prefix, download_state=downloaded, conditional=conditional,
                )
                # 304 is an answer only to a question this call asked.
                if not (200 <= result.status_code < 300 or (result.status_code == 304 and conditional)):
                    raise CrawlerNetworkError(
                        f"HTTP {result.status_code} while fetching resource.",
                        url=result.url, status_code=result.status_code, code="http_error",
                        retry_after=result.headers.get("retry-after"),
                    )
                return FetchResult(result.url, result.content, result.content_type, result.status_code,
                                   result.headers, downloaded.received, downloaded.charged)
        except CrawlerNetworkError as exc:
            exc.downloaded_bytes = downloaded.received
            exc.download_charge_bytes = downloaded.charged
            raise

    async def assert_public_host(self, url: str) -> None:
        """Raise CrawlerNetworkError unless every address of the URL's host is public.

        Public form of the check `fetch` applies before each hop, for callers that
        cannot route their traffic through `fetch` (the optional browser renderer).
        """
        if self._closed:
            raise CrawlerNetworkError("Fetcher is closed.", code="network_error")
        await self._public_ip(url)

    async def check_robots(self, url: str, *, policy: RequestPolicy | None = None) -> str:
        """Return the checked navigation URL, or raise unless the host is public and robots.txt allows it.

        Same policy, cache and pacing allowance as the first hop of `fetch`, but no page
        is requested. The optional browser renderer calls it before it navigates.
        """
        if self._closed:
            raise CrawlerNetworkError("Fetcher is closed.", code="network_error")
        clean = normalize_url(url)
        async with self._timed(clean, caller_policy().combine(policy)) as call:
            checked, _ = await self._chain(clean, call, kind="check")
            return checked

    async def _api(
        self, url: str, *, route: str = "API", http_error: str = "HTTP {} while fetching API resource.", **options,
    ) -> FetchResult:
        """The one request of an API route: no robots check, no redirect, one flat time limit.

        `options` carries the credential. The timeout is raised outside its handler, so that no exception
        chain keeps the cancelled request and its headers.
        """
        try:
            async with asyncio.timeout(self.timeout):
                result, _ = await self._request_once(url, self.max_bytes, _Call(caller_policy()), **options)
                if result.status_code in REDIRECT_CODES:
                    raise CrawlerNetworkError(f"{route} redirects are disabled.", url=url,
                                              status_code=result.status_code, code="http_error")
                if not 200 <= result.status_code < 300:
                    raise CrawlerNetworkError(http_error.format(result.status_code), url=url,
                                              status_code=result.status_code, code="http_error")
                return result
        except TimeoutError:
            pass
        raise CrawlerNetworkError(f"{route} request exceeded its total time limit.", url=url, code="timeout")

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
            raise CrawlerNetworkError("API path is excessively encoded.", code="network_error")
        if ("\\" in path or any(ord(char) < 32 or ord(char) == 127 for char in path)
                or any(part in {".", ".."} for part in path.split("/"))):
            raise CrawlerNetworkError("API path contains an invalid segment.", code="network_error")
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
                raise CrawlerNetworkError(message, code="network_error")

    async def fetch_api(self, url: str, *, authorization: str | None = None) -> FetchResult:
        """Read the fixed OpenAlex works API, optionally with a bearer header.

        Official API authentication: https://help.openalex.org/api/authentication/
        This is an internal provider interface, not a general header/robots
        override exposed to tool callers. No redirect is followed, including
        same-origin redirects. Public-web ``fetch`` never sends credentials.
        """
        if self._closed:
            raise CrawlerNetworkError("Fetcher is closed.", code="network_error")
        if authorization is not None and (
            not isinstance(authorization, str)
            or len(authorization) > 4096
            or not re.fullmatch(r"Bearer [A-Za-z0-9._~+/-]+=*", authorization)
        ):
            raise CrawlerNetworkError("API authorization must be a valid bearer header.", code="network_error")

        try:
            clean, parts = self._checked_api_url(url)
            if (_origin(clean) != ("https", "api.openalex.org", 443)
                    or not (parts.path == "/works" or parts.path.startswith("/works/")
                            and len(parts.path) > len("/works/"))):
                raise CrawlerNetworkError("Only the HTTPS OpenAlex works API is permitted.", code="network_error")
            self._reject_secret_query(parts, {"api_key", "apikey", "access_token", "authorization", "token"},
                                      "API credentials must be sent in the bearer header.")
        except (ValueError, TypeError) as exc:
            if isinstance(exc, CrawlerNetworkError):
                raise
            raise CrawlerNetworkError("Invalid API URL.", code="network_error") from None

        return await self._api(clean, authorization=authorization)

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
            raise CrawlerNetworkError("Fetcher is closed.", code="network_error")
        try:
            if not isinstance(header_name, str) or not isinstance(scope_prefix, str):
                raise CrawlerNetworkError("Keyed API request is not permitted.", code="network_error")
            prefix = urlsplit(scope_prefix)
            expected = (prefix.hostname, prefix.path) if (
                prefix.scheme == "https" and prefix.port in {None, 443} and not prefix.query
                and not prefix.fragment and prefix.username is None and prefix.password is None
            ) else None
            allowed_header = _KEYED_API_SCOPES.get(expected) if expected else None
            if allowed_header is None:
                raise CrawlerNetworkError("Keyed API requests are permitted only for fixed official API scopes.", code="redirect_out_of_scope")
            if header_name != allowed_header:
                raise CrawlerNetworkError("This API does not accept the requested key header.", code="network_error")
            if not isinstance(header_value, str) or not _API_KEY_VALUE.fullmatch(header_value):
                raise CrawlerNetworkError("API key must be a plain ASCII token.", code="network_error")
            clean, parts = self._checked_api_url(url)
            if (parts.scheme != "https" or parts.hostname != expected[0] or parts.port not in {None, 443}
                    or parts.username is not None or parts.password is not None
                    or not parts.path.startswith(expected[1])
                    or len(parts.path) == len(expected[1])):
                raise CrawlerNetworkError("URL is outside the permitted keyed API scope.", code="redirect_out_of_scope")
            self._reject_secret_query(parts, _API_SECRET_QUERY_NAMES,
                                      "API credentials must be sent in the key header.")
        except (ValueError, TypeError) as exc:
            if isinstance(exc, CrawlerNetworkError):
                raise
            raise CrawlerNetworkError("Invalid API URL.", code="network_error") from None

        return await self._api(clean, extra_headers={allowed_header: header_value})

    async def fetch_search_api(
        self, name: str, query: str, limit: int, *, credentials: dict[str, str], on_dispatch: Callable[[], None],
        language: str | None = None,
    ) -> bytes:
        """One request to one exact search endpoint. No cookies, redirects or certificate downloads, and no robots
        check, as for every API route: Naver forbids crawlers its whole API host and gives keys for this very use."""
        from .search_providers import SEARCH_BODY_LIMIT, search_request

        if self._closed or not callable(on_dispatch):
            raise CrawlerNetworkError("외부 검색 요청을 시작할 수 없습니다.", code="network_error")
        url, headers = search_request(name, query, limit, credentials, self.user_agent, language)
        call = _Call(caller_policy(), search_dispatch=on_dispatch)
        try:
            async with asyncio.timeout(self.timeout):
                if call.policy.check_page is not None:
                    call.policy.check_page(url)
                result, _ = await self._request_attempt(
                    url, min(self.max_bytes, SEARCH_BODY_LIMIT), call, extra_headers=headers,
                )
                status = result.status_code
                if status != 200:
                    raise CrawlerNetworkError(
                        "외부 검색 요청이 거절되었습니다.", status_code=status, code="http_error",
                        retry_after=result.headers.get("retry-after"),
                    )
                if result.content_type.partition(";")[0].strip().lower() != "application/json":
                    raise CrawlerNetworkError("검색 응답이 JSON 형식이 아닙니다.", code="decode_error")
                return result.content
        except asyncio.CancelledError:
            failure = asyncio.CancelledError()
        except TimeoutError:
            failure = CrawlerNetworkError("외부 검색 시간이 초과되었습니다.", code="timeout")
        except CrawlerNetworkError as exc:
            failure = CrawlerNetworkError(
                "외부 검색 요청을 완료할 수 없습니다.", code=exc.error_code, status_code=network_status_code(exc),
                retry_after=urls.retry_after_seconds(exc.retry_after, cap=300),
            )
        except Exception:
            failure = CrawlerNetworkError("외부 검색 연결에 실패했습니다.", code="network_error")
        # An exception from a transport can hold the authenticated request, even as its context.
        raise failure

    async def fetch_sec_api(self, url: str, *, contact_email: str = "") -> FetchResult:
        """Read only SEC's official company index and submissions JSON files.

        The operator supplies the declared contact; it is sent only in the
        User-Agent header. This API route never follows redirects. SEC archive
        documents use ordinary ``fetch`` with robots checks and the constructor's
        ``sec_contact_email`` setting.
        """
        if self._closed:
            raise CrawlerNetworkError("Fetcher is closed.", code="network_error")
        agent = sec_user_agent(contact_email) if contact_email else self._sec_user_agent
        if not agent:
            raise CrawlerNetworkError("SEC requests require SEC_CONTACT_EMAIL.", code="network_error")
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
                raise CrawlerNetworkError("Only official SEC company and submissions JSON endpoints are permitted.", code="network_error")
            clean = normalize_url(url)
        except (ValueError, TypeError) as exc:
            if isinstance(exc, CrawlerNetworkError):
                raise
            raise CrawlerNetworkError("Invalid SEC API URL.", code="network_error") from None
        return await self._api(clean, user_agent=agent, route="SEC API",
                               http_error="SEC API returned HTTP {}.")

    async def aclose(self) -> None:
        self._closed = True
        await self._connections.aclose()

    async def __aenter__(self) -> SafeFetcher:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()
