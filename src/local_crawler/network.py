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
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, quote, unquote, urljoin, urlsplit, urlunsplit

import httpcore
import httpx
from protego import Protego

USER_AGENT = "LocalResearchCrawler/0.3 (+personal-study-use)"
ROBOT_AGENT = "LocalResearchCrawler"
REDIRECT_CODES = {301, 302, 303, 307, 308}
# DOI content negotiation (https://citation.doi.org/docs.html, checked 2026-12-04: doi.org answers
# 302 to api.crossref.org/v1/works/<doi>/transform for Crossref DOIs). Only these Accept values
# and these registration-agency citation hosts are used; nothing else is configurable.
CITATION_ACCEPT = {
    "bibtex": "application/x-bibtex",
    "ris": "application/x-research-info-systems",
    "csl-json": "application/vnd.citationstyles.csl+json",
    "apa": "text/x-bibliography; style=apa",
}
_CITATION_HOSTS = frozenset({"doi.org", "api.crossref.org", "data.crossref.org", "api.datacite.org",
                             "data.datacite.org", "data.crosscite.org", "citation.doi.org",
                             "data.medra.org", "data.jalc.org"})
_CITATION_MAX_BYTES = 1024 * 1024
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


# Hosts whose published bot policies ask for operator contact information in the User-Agent
# (Wikimedia User-Agent policy and API rate limits; archive.org/developers/bots.html). The
# optional CRAWLER_CONTACT is added only for these hosts and their subdomains.
CONTACT_HOST_SUFFIXES = ("wikipedia.org", "wikisource.org", "wikimedia.org", "wikidata.org", "wiktionary.org",
                         "wikiquote.org", "wikibooks.org", "wikiversity.org", "wikivoyage.org", "wikinews.org",
                         "mediawiki.org", "archive.org")
_CONTACT = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\.[A-Za-z]{2,63}"
                      r"|https://[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?(?::[0-9]{1,5})?(?:/[A-Za-z0-9._~%/-]*)?")


def contact_user_agent(contact: str) -> str:
    """The User-Agent with an operator-supplied contact (an email address or an https URL)."""
    value = contact.strip() if isinstance(contact, str) else ""
    if not 3 <= len(value) <= 200 or not _CONTACT.fullmatch(value):
        raise ValueError("CRAWLER_CONTACT must be an email address or an https URL (at most 200 characters).")
    return f"{USER_AGENT[:-1]}; {value})"


def contact_host(host: str) -> bool:
    host = (host or "").lower().rstrip(".")
    return any(host == suffix or host.endswith("." + suffix) for suffix in CONTACT_HOST_SUFFIXES)


def sec_user_agent(contact_email: str) -> str:
    """Build a declared SEC bot identity from an operator-supplied contact."""
    if not isinstance(contact_email, str):
        raise CrawlerNetworkError("SEC requests require a valid SEC_CONTACT_EMAIL.")
    email = contact_email.strip()
    if (not 3 <= len(email) <= 254 or not re.fullmatch(
        r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\.[A-Za-z]{2,63}", email,
    )):
        raise CrawlerNetworkError("SEC requests require a valid SEC_CONTACT_EMAIL.")
    return f"{USER_AGENT} {email}"


class CrawlerNetworkError(ValueError):
    """An unsafe, unavailable, disallowed, or oversized resource."""

    def __init__(self, message: str, *, url: str = "", status_code: int | None = None):
        super().__init__(message)
        self.url = url
        self.status_code = status_code


@dataclass(frozen=True)
class FetchResult:
    url: str
    content: bytes
    content_type: str
    status_code: int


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
    # Set once a response is recognized as a PDF and the deadline was extended for it.
    pdf_extended: bool = False


_PDF_TYPES = frozenset({"application/pdf", "application/x-pdf"})
_UNLABELED_TYPES = frozenset({"", "application/octet-stream", "binary/octet-stream",
                              "application/download", "application/force-download"})


def _size_message(limit: int, pdf_limit: int | None, pdf: bool) -> str:
    mib = limit / (1024 * 1024)
    if pdf:
        return f"PDF exceeds the {mib:g} MiB PDF download limit (CRAWLER_MAX_PDF_DOWNLOAD_MB)."
    if pdf_limit:
        return (f"Response exceeds the {mib:g} MiB download limit (CRAWLER_MAX_DOWNLOAD_MB); "
                "the larger PDF limit applies only to responses recognized as PDF.")
    return "Response exceeds download size limit."


# Set only by `fetch` (public-web path); API routes keep one flat budget.
_fetch_clock: contextvars.ContextVar[_FetchClock | None] = contextvars.ContextVar(
    "local_crawler_fetch_clock", default=None,
)


@dataclass(frozen=True)
class _RobotsPolicy:
    parser: Protego
    expires: float
    delay: float = 0.0


def normalize_url(raw_url: str) -> str:
    """Remove known tracking keys without rewriting meaningful query values."""
    raw_url = raw_url.strip()
    if not raw_url or len(raw_url) > 8192 or any(ord(char) < 32 or ord(char) == 127 for char in raw_url):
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
        # HTTPX performs IDNA validation as well as path/hostname canonicalization.
        checked = httpx.URL(raw_url)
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
        if ip in ipaddress.ip_network("64:ff9b::/96") or ip in ipaddress.ip_network("64:ff9b:1::/48"):
            return False
    return True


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
    context = httpx.create_ssl_context(trust_env=False)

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
                status = "ok" if all(_is_public(address) for address in addresses) else "non_public"
        report = {"host": host, "status": status, "address_count": len(addresses)}
        if check_connect:
            report["tcp"] = report["tls"] = "skipped"
            if status == "ok":
                address = next((item for item in addresses if ":" not in item), addresses[0])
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
        operator_contact: str = "",
        max_pacing_wait: float = 30.0,
        pdf_max_bytes: int | None = None,
        pdf_timeout: float = 150.0,
    ):
        if max_bytes < 1 or not 1 <= concurrency <= 64 or max_redirects < 0:
            raise ValueError("Invalid network resource limit.")
        if pdf_max_bytes is not None and pdf_max_bytes < 1:
            raise ValueError("Invalid network resource limit.")
        if not all(math.isfinite(value) for value in (interval, timeout, robots_ttl, max_pacing_wait, pdf_timeout)):
            raise ValueError("Network timing limits must be finite.")
        if interval < 0 or timeout <= 0 or robots_ttl <= 0 or max_pacing_wait < 0 or pdf_timeout <= 0:
            raise ValueError("Invalid network timing limit.")
        self.max_bytes = max_bytes
        # Public-web fetches may download a recognized PDF up to this larger limit, with
        # up to pdf_timeout seconds from recognition to finish. Other content keeps max_bytes.
        self.pdf_max_bytes = pdf_max_bytes if pdf_max_bytes and pdf_max_bytes > max_bytes else None
        self.pdf_timeout = pdf_timeout
        self.interval = interval
        self.timeout = timeout
        self.max_pacing_wait = max_pacing_wait
        self.robots_ttl = robots_ttl
        self.max_redirects = max_redirects
        self._sec_user_agent = sec_user_agent(sec_contact_email) if sec_contact_email else None
        self._contact_user_agent = contact_user_agent(operator_contact) if operator_contact else None
        self._resolver = resolver or _resolve
        self._transport = transport
        self._ssl_context = httpx.create_ssl_context(trust_env=False) if transport is None else None
        self._semaphore = asyncio.Semaphore(concurrency)
        self._hosts: OrderedDict[str, _HostState] = OrderedDict()
        self._robots: OrderedDict[tuple[str, str, int], _RobotsPolicy] = OrderedDict()
        self._closed = False
        self._owned_hops = 0
        self._owned_idle = asyncio.Event()
        self._owned_idle.set()

    def _new_transport(self) -> httpx.AsyncHTTPTransport:
        return httpx.AsyncHTTPTransport(
            verify=self._ssl_context,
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
        owned = self._new_transport()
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
            raise CrawlerNetworkError(message, url=url) from exc
        if not addresses or any(not _is_public(address) for address in addresses):
            raise CrawlerNetworkError("Blocked non-public destination.", url=url)
        # Prefer IPv4 because some Windows hosts advertise IPv6 without connectivity.
        return next((address for address in addresses if ":" not in address), addresses[0])

    async def _request_once(
        self, url: str, max_bytes: int, *, authorization: str | None = None,
        user_agent: str | None = None, extra_headers: Mapping[str, str] | None = None,
        pdf_max_bytes: int | None = None,
    ) -> tuple[FetchResult, str | None]:
        original = httpx.URL(url)
        declared_agent = USER_AGENT
        if original.host in _SEC_HOSTS:
            if original.scheme != "https" or original.port not in {None, 443}:
                raise CrawlerNetworkError("SEC requests require the standard HTTPS origin.")
            declared_agent = user_agent or self._sec_user_agent
            if not declared_agent:
                raise CrawlerNetworkError("SEC requests require SEC_CONTACT_EMAIL.")
        elif self._contact_user_agent and contact_host(original.host):
            declared_agent = self._contact_user_agent
        address = await self._public_ip(url)
        state = self._host_state(original.host)
        state.users += 1
        authenticated_failure = None
        try:
            async with state.request_lock:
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
                            url=url,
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
                        url=url,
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
                    delay = max(self.interval, policy.delay if policy else 0.0)
                    state.next_request = time.monotonic() + delay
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
                            **(extra_headers or {}),
                        },
                        extensions={
                            "sni_hostname": original.host,
                            "timeout": {name: self.timeout for name in ("connect", "read", "write", "pool")},
                        },
                    )
                    async with self._hop_transport(request) as transport:
                        response = await transport.handle_async_request(request)
                        try:
                            response.request = request
                            # Even an unsolicited compressed response is rejected before decoding.
                            encoding = response.headers.get("content-encoding", "identity").strip().lower()
                            if encoding not in {"", "identity"}:
                                raise CrawlerNetworkError("Server ignored identity encoding; compressed response rejected.", url=url)
                            mime = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                            pdf_limit = pdf_max_bytes if pdf_max_bytes and pdf_max_bytes > max_bytes else None
                            declared_pdf = pdf_limit is not None and mime in _PDF_TYPES
                            # An unlabeled body may still be a PDF; its first 1 KiB decides.
                            sniff = pdf_limit is not None and not declared_pdf and mime in _UNLABELED_TYPES
                            limit = pdf_limit if declared_pdf else max_bytes
                            if declared_pdf:
                                self._extend_for_pdf()
                            length = response.headers.get("content-length")
                            if length and length.isdecimal() and int(length) > (pdf_limit if sniff else limit):
                                raise CrawlerNetworkError(_size_message(limit, pdf_limit, declared_pdf), url=url)
                            content = bytearray()
                            async for chunk in response.aiter_bytes():
                                if sniff and len(content) < 1024:
                                    head = (bytes(content) + chunk[:1024])[:1024]
                                    if b"%PDF-" in head:
                                        limit, sniff, declared_pdf = pdf_limit, False, True
                                        self._extend_for_pdf()
                                    elif len(head) >= 1024:
                                        sniff = False
                                if len(content) + len(chunk) > limit:
                                    raise CrawlerNetworkError(_size_message(limit, pdf_limit, declared_pdf), url=url)
                                content.extend(chunk)
                            result = FetchResult(url, bytes(content), response.headers.get("content-type", ""), response.status_code)
                            return result, response.headers.get("location")
                        finally:
                            await response.aclose()
        except httpx.HTTPError as exc:
            message = f"HTTP request failed ({type(exc).__name__})."
            if _caused_by_certificate_failure(exc):
                message = (
                    "HTTP request failed (TLS certificate verification failed; a TLS-intercepting "
                    "proxy or security software may be on this network)."
                )
                if proxy_environment_configured():
                    message += _PROXY_UNSUPPORTED
            elif isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)) and proxy_environment_configured():
                # Direct TCP is often blocked on proxy-only networks; say why this can't work.
                message += _PROXY_UNSUPPORTED
            if authorization or extra_headers or declared_agent != USER_AGENT:
                # An upstream exception may retain the request, including headers.
                # Raise outside this except block to avoid retaining it as context.
                authenticated_failure = message
            else:
                raise CrawlerNetworkError(message, url=url) from exc
        finally:
            state.users -= 1
        raise CrawlerNetworkError(authenticated_failure, url=url)

    def _extend_for_pdf(self) -> None:
        """Give a recognized PDF body up to pdf_timeout seconds; at most once per fetch."""
        clock = _fetch_clock.get()
        if clock is None or clock.pdf_extended:
            return
        clock.pdf_extended = True
        deadline = asyncio.get_running_loop().time() + self.pdf_timeout
        current = clock.timeout_cm.when()
        if current is not None and deadline > current:
            clock.timeout_cm.reschedule(deadline)

    async def _chain(
        self, url: str, *, respect_robots: bool, max_bytes: int,
        scope_prefix: str | None = None, pdf_max_bytes: int | None = None,
    ) -> FetchResult:
        seen: set[str] = set()
        current = normalize_url(url)
        scope = normalize_url(scope_prefix) if scope_prefix is not None else None
        for hop in range(self.max_redirects + 1):
            if scope is not None and not url_in_scope(current, scope):
                raise CrawlerNetworkError("URL or redirect left the requested crawl scope.", url=current)
            if current in seen:
                raise CrawlerNetworkError("Redirect loop detected.", url=current)
            seen.add(current)
            if respect_robots:
                await self._check_robots(current)
            result, location = await self._request_once(current, max_bytes, pdf_max_bytes=pdf_max_bytes)
            if result.status_code not in REDIRECT_CODES:
                return result
            if not location:
                raise CrawlerNetworkError("Redirect has no Location header.", url=current)
            if hop == self.max_redirects:
                raise CrawlerNetworkError("Too many redirects.", url=current)
            current = normalize_url(urljoin(current, location))
        raise AssertionError("Unreachable redirect state")

    async def _check_robots(self, url: str) -> None:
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
                    result = await self._chain(str(origin_url), respect_robots=False, max_bytes=512 * 1024)
                    if result.status_code in {404, 410}:
                        parser = Protego.parse("")
                    elif 200 <= result.status_code < 300:
                        parser = Protego.parse(result.content.decode("utf-8", errors="replace"))
                    else:
                        raise CrawlerNetworkError(
                            f"robots.txt unavailable (HTTP {result.status_code}); request stopped.",
                            url=url,
                            status_code=result.status_code,
                        )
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
                if not policy.parser.can_fetch(url, ROBOT_AGENT):
                    raise CrawlerNetworkError("robots.txt disallows this URL.", url=url)
        finally:
            state.users -= 1

    async def fetch(
        self, url: str, *, respect_robots: bool = True,
        scope_prefix: str | None = None,
    ) -> FetchResult:
        if self._closed:
            raise CrawlerNetworkError("Fetcher is closed.")
        try:
            async with asyncio.timeout(self.timeout) as timeout_cm:
                token = _fetch_clock.set(_FetchClock(timeout_cm, self.max_pacing_wait))
                try:
                    result = await self._chain(
                        url, respect_robots=respect_robots, max_bytes=self.max_bytes,
                        scope_prefix=scope_prefix, pdf_max_bytes=self.pdf_max_bytes,
                    )
                finally:
                    _fetch_clock.reset(token)
                if not 200 <= result.status_code < 300:
                    raise CrawlerNetworkError(
                        f"HTTP {result.status_code} while fetching resource.",
                        url=result.url,
                        status_code=result.status_code,
                    )
                return result
        except TimeoutError as exc:
            raise CrawlerNetworkError("Request exceeded its total time limit.", url=url) from exc

    async def assert_public_host(self, url: str) -> None:
        """Raise CrawlerNetworkError unless every address of the URL's host is public.

        Public form of the check `fetch` applies before each hop, for callers that
        cannot route their traffic through `fetch` (the optional browser renderer).
        """
        if self._closed:
            raise CrawlerNetworkError("Fetcher is closed.")
        await self._public_ip(url)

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

    async def fetch_doi_citation(self, doi: str, accept: str) -> FetchResult:
        """Formatted citation for one DOI through DOI content negotiation.

        Starts at https://doi.org/<doi> with one of the fixed ``CITATION_ACCEPT`` values and follows
        at most four redirects, each to HTTPS on the standard port of a registration-agency citation
        host. Public-address checks and per-host pacing apply as for every request; no credentials
        or other headers are sent. A non-2xx answer raises with its status code.
        """
        if self._closed:
            raise CrawlerNetworkError("Fetcher is closed.")
        if accept not in CITATION_ACCEPT.values():
            raise CrawlerNetworkError("Unsupported citation format.")
        if (not isinstance(doi, str) or not re.fullmatch(r"10\.[0-9]{4,9}/[^\s]{1,1000}", doi)
                or any(ord(char) < 32 or ord(char) == 127 for char in doi)):
            raise CrawlerNetworkError("Invalid DOI.")
        url = "https://doi.org/" + quote(doi, safe="/:;()[]-._~")
        seen: set[str] = set()
        try:
            async with asyncio.timeout(self.timeout):
                for hop in range(5):
                    clean, parts = self._checked_api_url(url)
                    if (parts.scheme != "https" or parts.port not in (None, 443) or parts.username
                            or parts.password or (parts.hostname or "").lower() not in _CITATION_HOSTS):
                        raise CrawlerNetworkError("Citation redirect left the registration-agency hosts.",
                                                  url=clean)
                    if clean in seen:
                        raise CrawlerNetworkError("Redirect loop detected.", url=clean)
                    seen.add(clean)
                    result, location = await self._request_once(
                        clean, min(self.max_bytes, _CITATION_MAX_BYTES), extra_headers={"Accept": accept})
                    if result.status_code in REDIRECT_CODES:
                        if not location or hop == 4:
                            raise CrawlerNetworkError("Citation redirect is missing or too long.", url=clean)
                        url = urljoin(clean, location)
                        continue
                    if not 200 <= result.status_code < 300:
                        raise CrawlerNetworkError(f"HTTP {result.status_code} while fetching citation.",
                                                  url=clean, status_code=result.status_code)
                    return result
        except TimeoutError:
            pass
        raise CrawlerNetworkError("Citation request exceeded its total time limit.", url=url)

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
