"""Pinned asyncio HTTP egress proxy for browser rendering.

Every browser connection (HTTPS/WebSocket via CONNECT, plain HTTP via absolute-form
requests) goes through this localhost-only proxy. Each destination is resolved once,
refused unless every returned address is globally public (`network.connectable_addresses`), and
connected strictly to one of those already-checked addresses (IPv4 preferred, with
fallback only to other addresses from the same resolution). There is no second DNS
lookup between check and connect.

DNS caching policy: `dns_cache_ttl` defaults to `0.0` (matching `SafeFetcher._public_ip`),
so every new TCP tunnel or plain HTTP request resolves fresh and immediately catches a
host whose records gain a private address. Opting into a short positive per-session TTL
pins subsequent requests in that session to the previously verified public IP (safe
against rebinding to a private IP, though it can go stale if a host moves); negative
results are never cached.

Allowed destination ports default to `{80, 443, 8080, 8443}` (standard HTTP/HTTPS and
common alternate web ports; never SMTP, SSH, DNS, SMB, RDP, or database/cache ports).
Callers may override `allowed_ports` explicitly.

Each render receives an isolated session with random high-entropy Basic credentials,
checked in constant time across all active sessions on every request. Closing a session
invalidates its credentials and tears down all of its active tunnels immediately.
"""

from __future__ import annotations

import asyncio
import base64
import hmac
import ipaddress
import math
import re
import secrets
import socket
import unicodedata
from collections import Counter, OrderedDict
from collections.abc import Awaitable, Callable, Collection, Mapping
from contextlib import suppress

from .network import Resolver, _resolve, connectable_addresses
from .urls import _is_public

__all__ = ["DEFAULT_ALLOWED_PORTS", "EgressProxy", "EgressSessionHandle"]

# Standard HTTP/HTTPS plus common alternate web ports; excludes SMTP/SSH/DB/etc.
DEFAULT_ALLOWED_PORTS: frozenset[int] = frozenset({80, 443, 8080, 8443})

Connector = Callable[[str, int], Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]]

_BIND_HOST = "127.0.0.1"
_STREAM_LIMIT = 64 * 1024
_COPY_CHUNK = 64 * 1024
_MAX_CHUNK_LINE_BYTES = 4096
_MAX_1XX_RESPONSES = 5
_CLOSE_TIMEOUT = 2.0
_AUTH_REALM = b'Basic realm="local-crawler"'

_HOP_BY_HOP_HEADERS: frozenset[bytes] = frozenset({
    b"connection",
    b"keep-alive",
    b"proxy-authenticate",
    b"proxy-authorization",
    b"proxy-connection",
    b"te",
    b"trailer",
    b"transfer-encoding",
    b"upgrade",
})
_PROTECTED_FRAMING_HEADERS: frozenset[bytes] = frozenset({
    b"host",
    b"content-length",
    b"transfer-encoding",
})

_TOKEN_RE = re.compile(rb"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_HEX_RE = re.compile(rb"^[0-9A-Fa-f]+$")
_STATUS_RE = re.compile(rb"^([1-5][0-9]{2})(?: (.*))?$")
_BRACKETED_CONNECT_RE = re.compile(r"^\[([^\[\]]+)\]:([0-9]{1,5})$")
_BRACKETED_HOST_RE = re.compile(r"^\[([^\[\]]+)\](?::([0-9]{1,5}))?$")
_LAST_LABEL_NUM_RE = re.compile(r"^(?:[0-9]+|0[xX][0-9a-fA-F]+)$")
_DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_BAD_IDN_DOTS = frozenset({"\u3002", "\uff0e", "\uff61"})

# Constant-time fallback targets when no sessions are active.
_DUMMY_USER = b"lrc-" + b"0" * 32
_DUMMY_PASS = b"0" * 43


class _Refusal(Exception):
    """Internal control-flow error carrying only safe, fixed refusal metadata."""

    def __init__(
        self,
        reason: str,
        status: int,
        phrase: bytes,
        *,
        extra_headers: tuple[tuple[bytes, bytes], ...] = (),
        attribute_session: bool = True,
    ):
        super().__init__(reason)
        self.reason = reason
        self.status = status
        self.phrase = phrase
        self.extra_headers = extra_headers
        self.attribute_session = attribute_session


class _UpstreamClosed(Exception):
    """Upstream ended or violated framing after response headers were already committed."""


def _validate_positive_int(name: str, value: int) -> int:
    if type(value) is not int or value < 1:
        raise ValueError(f"{name} must be a positive integer.")
    return value


def _validate_nonneg_int(name: str, value: int) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} must be a non-negative integer.")
    return value


def _validate_positive_finite(name: str, value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a finite positive number.")
    return float(value)


def _validate_nonneg_finite(name: str, value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValueError(f"{name} must be a finite non-negative number.")
    return float(value)


def _validate_allowed_ports(ports: Collection[int]) -> frozenset[int]:
    if isinstance(ports, (str, bytes)):
        raise ValueError("allowed_ports must be a collection of port numbers.")
    checked: set[int] = set()
    for port in ports:
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("allowed_ports entries must be integers in 1..65535.")
        checked.add(port)
    if not checked:
        raise ValueError("allowed_ports must not be empty.")
    return frozenset(checked)


async def _default_connector(
    address: str, port: int,
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    ip = ipaddress.ip_address(address)
    family = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
    # AI_NUMERICHOST guarantees the OS never invokes DNS for the pinned IP literal.
    return await asyncio.open_connection(
        str(ip), port, family=family, flags=socket.AI_NUMERICHOST, limit=_STREAM_LIMIT,
    )


async def _close_writer(writer: asyncio.StreamWriter, *, graceful_eof: bool = False) -> None:
    """Close a StreamWriter without hanging on Windows Proactor or dead peers."""
    transport = writer.transport
    if graceful_eof:
        with suppress(OSError, RuntimeError):
            if writer.can_write_eof():
                writer.write_eof()
    with suppress(OSError, RuntimeError):
        writer.close()
    try:
        await asyncio.wait_for(writer.wait_closed(), _CLOSE_TIMEOUT)
    except (OSError, RuntimeError, TimeoutError):
        with suppress(OSError, RuntimeError):
            if transport is not None:
                transport.abort()
    except asyncio.CancelledError:
        with suppress(OSError, RuntimeError):
            if transport is not None:
                transport.abort()
        raise


def _has_bad_header_value_bytes(raw: bytes) -> bool:
    for byte in raw:
        if byte == 0x7F or (byte < 0x20 and byte != 0x09):
            return True
    return False


def _is_valid_ascii_ip_literal(value: str) -> ipaddress.IPv4Address | None:
    try:
        ip = ipaddress.IPv4Address(value)
    except ValueError:
        return None
    # Reject leading zeros, shorthand quads, hex, or decimal integers.
    return ip if str(ip) == value else None


def _normalize_host(
    raw_host: str, *, bracketed: bool,
) -> tuple[str, ipaddress.IPv4Address | ipaddress.IPv6Address | None]:
    """Validate and canonicalize a host; refuse odd IP spellings and non-public literals."""
    if not raw_host:
        raise _Refusal("invalid_host", 400, b"Bad Request")
    if any(ch in raw_host for ch in "%\\/?#@[]") or any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in raw_host):
        raise _Refusal("invalid_host", 400, b"Bad Request")

    if bracketed:
        try:
            ip = ipaddress.IPv6Address(raw_host)
        except ValueError:
            raise _Refusal("invalid_host", 400, b"Bad Request") from None
        if ip.scope_id is not None:
            raise _Refusal("invalid_host", 400, b"Bad Request")
        canonical = str(ip)
        if not _is_public(canonical):
            raise _Refusal("non_public", 403, b"Forbidden")
        return canonical, ip

    if ":" in raw_host:
        # Unbracketed IPv6 or stray colon.
        raise _Refusal("invalid_host", 400, b"Bad Request")
    if raw_host.startswith(".") or raw_host.endswith("."):
        raise _Refusal("invalid_host", 400, b"Bad Request")

    had_non_ascii = not raw_host.isascii()
    if had_non_ascii:
        for ch in raw_host:
            code = ord(ch)
            if ch in _BAD_IDN_DOTS or 0xFF01 <= code <= 0xFF5E:
                raise _Refusal("invalid_host", 400, b"Bad Request")
            if unicodedata.category(ch)[0] in {"C", "Z"}:
                raise _Refusal("invalid_host", 400, b"Bad Request")
        try:
            ascii_host = raw_host.encode("idna").decode("ascii").lower()
        except UnicodeError:
            raise _Refusal("invalid_host", 400, b"Bad Request") from None
    else:
        ascii_host = raw_host.lower()

    if not ascii_host or len(ascii_host) > 253 or ascii_host.startswith(".") or ascii_host.endswith("."):
        raise _Refusal("invalid_host", 400, b"Bad Request")

    labels = ascii_host.split(".")
    for label in labels:
        if not label or len(label) > 63 or not _DNS_LABEL_RE.fullmatch(label):
            raise _Refusal("invalid_host", 400, b"Bad Request")
        if label.startswith("xn--"):
            try:
                decoded = label.encode("ascii").decode("idna")
                roundtrip = decoded.encode("idna").decode("ascii").lower()
            except UnicodeError:
                raise _Refusal("invalid_host", 400, b"Bad Request") from None
            if roundtrip != label or "." in decoded:
                raise _Refusal("invalid_host", 400, b"Bad Request")

    if _LAST_LABEL_NUM_RE.fullmatch(labels[-1]):
        if had_non_ascii:
            # Never let compatibility digits/characters masquerade as an IPv4 literal.
            raise _Refusal("invalid_host", 400, b"Bad Request")
        ip = _is_valid_ascii_ip_literal(ascii_host)
        if ip is None:
            raise _Refusal("invalid_host", 400, b"Bad Request")
        canonical = str(ip)
        if not _is_public(canonical):
            raise _Refusal("non_public", 403, b"Forbidden")
        return canonical, ip

    if ascii_host == "localhost" or ascii_host.endswith(".localhost"):
        raise _Refusal("non_public", 403, b"Forbidden")
    return ascii_host, None


def _parse_port(port_str: str) -> int:
    if not port_str or len(port_str) > 5 or not port_str.isascii() or not port_str.isdigit():
        raise _Refusal("invalid_host", 400, b"Bad Request")
    if port_str.startswith("0"):
        raise _Refusal("invalid_host", 400, b"Bad Request")
    port = int(port_str)
    if not 1 <= port <= 65535:
        raise _Refusal("invalid_host", 400, b"Bad Request")
    return port


def _parse_authority(
    authority: str, *, default_port: int | None,
) -> tuple[str, int | None, ipaddress.IPv4Address | ipaddress.IPv6Address | None]:
    if not authority or any(ch in authority for ch in "@\\%/?#") or any(
        ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in authority
    ):
        raise _Refusal("invalid_host", 400, b"Bad Request")

    if authority.startswith("["):
        match = _BRACKETED_CONNECT_RE.fullmatch(authority) if default_port is None else _BRACKETED_HOST_RE.fullmatch(
            authority
        )
        if match is None:
            raise _Refusal("invalid_host", 400, b"Bad Request")
        host, port_str = match.group(1), match.group(2)
        canonical, ip = _normalize_host(host, bracketed=True)
        port = _parse_port(port_str) if port_str is not None else default_port
        return canonical, port, ip

    if "[" in authority or "]" in authority:
        raise _Refusal("invalid_host", 400, b"Bad Request")
    if ":" in authority:
        host, sep, port_str = authority.partition(":")
        if not sep or ":" in port_str or not host or not port_str:
            raise _Refusal("invalid_host", 400, b"Bad Request")
        canonical, ip = _normalize_host(host, bracketed=False)
        return canonical, _parse_port(port_str), ip

    if default_port is None:
        raise _Refusal("invalid_host", 400, b"Bad Request")
    canonical, ip = _normalize_host(authority, bracketed=False)
    return canonical, default_port, ip


def _parse_connect_target(
    target_bytes: bytes,
) -> tuple[str, int, ipaddress.IPv4Address | ipaddress.IPv6Address | None]:
    try:
        target = target_bytes.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        raise _Refusal("invalid_host", 400, b"Bad Request") from None
    host, port, ip = _parse_authority(target, default_port=None)
    assert port is not None
    return host, port, ip


def _parse_http_target(
    target_bytes: bytes,
) -> tuple[str, int, ipaddress.IPv4Address | ipaddress.IPv6Address | None, bytes]:
    if not target_bytes or any(byte <= 0x20 or byte == 0x7F for byte in target_bytes):
        raise _Refusal("malformed_request", 400, b"Bad Request")
    if b"#" in target_bytes:
        raise _Refusal("malformed_request", 400, b"Bad Request")
    if target_bytes[:7].lower() != b"http://":
        raise _Refusal("malformed_request", 400, b"Bad Request")
    rest = target_bytes[7:]
    slash = rest.find(b"/")
    qmark = rest.find(b"?")
    if slash == -1 and qmark == -1:
        authority_bytes, path_query = rest, b"/"
    elif slash == -1 or (qmark != -1 and qmark < slash):
        authority_bytes, path_query = rest[:qmark], b"/" + rest[qmark:]
    else:
        authority_bytes, path_query = rest[:slash], rest[slash:]
    try:
        authority = authority_bytes.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        raise _Refusal("invalid_host", 400, b"Bad Request") from None
    host, port, ip = _parse_authority(authority, default_port=80)
    assert port is not None
    return host, port, ip, path_query


def _parse_host_header_value(raw_value: bytes) -> tuple[str, int | None]:
    try:
        value = raw_value.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        raise _Refusal("invalid_host", 400, b"Bad Request") from None
    if not value or any(ch in value for ch in "@\\%/?#") or any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in value):
        raise _Refusal("invalid_host", 400, b"Bad Request")
    if value.startswith("["):
        match = _BRACKETED_HOST_RE.fullmatch(value)
        if match is None:
            raise _Refusal("invalid_host", 400, b"Bad Request")
        canonical, _ = _normalize_host(match.group(1), bracketed=True)
        port = _parse_port(match.group(2)) if match.group(2) is not None else None
        return canonical, port
    if "[" in value or "]" in value:
        raise _Refusal("invalid_host", 400, b"Bad Request")
    if ":" in value:
        host, _, port_str = value.partition(":")
        if ":" in port_str or not host or not port_str:
            raise _Refusal("invalid_host", 400, b"Bad Request")
        canonical, _ = _normalize_host(host, bracketed=False)
        return canonical, _parse_port(port_str)
    canonical, _ = _normalize_host(value, bracketed=False)
    return canonical, None


def _format_host_header(
    ascii_host: str,
    ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address | None,
    port: int,
    default_port: int,
) -> bytes:
    host_part = f"[{ascii_host}]" if (ip_obj is not None and ip_obj.version == 6) else ascii_host
    if port != default_port:
        return f"{host_part}:{port}".encode("ascii")
    return host_part.encode("ascii")


def _parse_basic_auth(headers: list[tuple[bytes, bytes]]) -> tuple[bytes, bytes] | None:
    values = [value for name, value in headers if name.lower() == b"proxy-authorization"]
    if len(values) != 1:
        return None
    raw = values[0]
    if not raw.isascii() or _has_bad_header_value_bytes(raw):
        return None
    scheme, sep, token = raw.partition(b" ")
    if not sep or scheme.lower() != b"basic":
        return None
    token = token.lstrip(b" ")
    if not token or b" " in token or b"\t" in token:
        return None
    try:
        decoded = base64.b64decode(token, validate=True)
    except (ValueError, TypeError):
        return None
    try:
        decoded.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return None
    user, colon, password = decoded.partition(b":")
    if not colon:
        return None
    return user, password


def _parse_connection_tokens(headers: list[tuple[bytes, bytes]], header_name: bytes) -> set[bytes]:
    tokens: set[bytes] = set()
    for name, value in headers:
        if name.lower() == header_name:
            for item in value.split(b","):
                token = item.strip(b" \t").lower()
                if token:
                    tokens.add(token)
    return tokens


def _parse_framing(
    headers: list[tuple[bytes, bytes]],
    version: bytes,
    *,
    is_upstream: bool,
    is_connect: bool = False,
) -> tuple[int | None, bool]:
    """Return `(content_length, is_chunked)` after strict smuggling checks."""
    error_reason = "bad_upstream" if is_upstream else "request_smuggling"
    error_status = 502 if is_upstream else 400
    error_phrase = b"Bad Gateway" if is_upstream else b"Bad Request"

    cl_values = [value for name, value in headers if name.lower() == b"content-length"]
    te_values = [value for name, value in headers if name.lower() == b"transfer-encoding"]

    if is_connect and (cl_values or te_values):
        raise _Refusal(error_reason, error_status, error_phrase)
    if cl_values and te_values:
        raise _Refusal(error_reason, error_status, error_phrase)

    if te_values:
        if version != b"HTTP/1.1":
            raise _Refusal(error_reason, error_status, error_phrase)
        codings: list[bytes] = []
        for raw in te_values:
            for part in raw.split(b","):
                coding = part.strip(b" \t").lower()
                if coding:
                    codings.append(coding)
        if codings != [b"chunked"]:
            raise _Refusal(error_reason, error_status, error_phrase)
        return None, True

    if cl_values:
        if len(cl_values) != 1:
            raise _Refusal(error_reason, error_status, error_phrase)
        raw_cl = cl_values[0]
        if not raw_cl or not raw_cl.isascii() or not raw_cl.isdigit():
            raise _Refusal(error_reason, error_status, error_phrase)
        return int(raw_cl), False

    return None, False


def _filter_headers(
    headers: list[tuple[bytes, bytes]], extra_strip: set[bytes],
) -> list[tuple[bytes, bytes]]:
    blocked = _HOP_BY_HOP_HEADERS | extra_strip
    return [(name, value) for name, value in headers if name.lower() not in blocked]


async def _read_crlf_line(
    reader: asyncio.StreamReader,
    max_bytes: int,
    *,
    too_large_refusal: _Refusal,
    malformed_refusal: _Refusal,
    eof_ok: bool = False,
) -> bytes | None:
    try:
        line = await reader.readuntil(b"\n")
    except asyncio.LimitOverrunError:
        raise too_large_refusal from None
    except asyncio.IncompleteReadError as exc:
        if eof_ok and not exc.partial:
            return None
        raise malformed_refusal from None
    if len(line) > max_bytes:
        raise too_large_refusal
    if not line.endswith(b"\r\n") or b"\r" in line[:-2] or b"\x00" in line:
        raise malformed_refusal
    return line


async def _read_head(
    reader: asyncio.StreamReader,
    *,
    max_head_bytes: int,
    max_header_count: int,
    is_upstream: bool,
) -> tuple[bytes, list[tuple[bytes, bytes]], int] | None:
    """Read an HTTP/1.x start-line and headers strictly, returning None on clean client EOF."""
    too_large = _Refusal(
        "bad_upstream" if is_upstream else "head_too_large",
        502 if is_upstream else 431,
        b"Bad Gateway" if is_upstream else b"Request Header Fields Too Large",
    )
    too_many = _Refusal(
        "bad_upstream" if is_upstream else "too_many_headers",
        502 if is_upstream else 431,
        b"Bad Gateway" if is_upstream else b"Request Header Fields Too Large",
    )
    malformed = _Refusal(
        "bad_upstream" if is_upstream else "malformed_request",
        502 if is_upstream else 400,
        b"Bad Gateway" if is_upstream else b"Bad Request",
    )

    first = await _read_crlf_line(
        reader,
        max_head_bytes,
        too_large_refusal=too_large,
        malformed_refusal=malformed,
        eof_ok=not is_upstream,
    )
    if first is None:
        return None
    total = len(first)
    start_line = first[:-2]
    if any(byte < 0x20 or byte == 0x7F for byte in start_line):
        raise malformed

    headers: list[tuple[bytes, bytes]] = []
    while True:
        remaining = max_head_bytes - total
        if remaining < 2:
            raise too_large
        line = await _read_crlf_line(
            reader,
            remaining,
            too_large_refusal=too_large,
            malformed_refusal=malformed,
            eof_ok=False,
        )
        assert line is not None
        total += len(line)
        if line == b"\r\n":
            break
        if len(headers) >= max_header_count:
            raise too_many
        body = line[:-2]
        if body[0:1] in (b" ", b"\t"):
            # Reject obsolete line folding (obs-fold).
            raise malformed
        name, sep, value = body.partition(b":")
        if not sep or not name or not _TOKEN_RE.fullmatch(name):
            raise malformed
        clean_value = value.strip(b" \t")
        if _has_bad_header_value_bytes(clean_value):
            raise malformed
        headers.append((name, clean_value))
    return start_line, headers, total


def _parse_request_line(start_line: bytes) -> tuple[bytes, bytes, bytes]:
    parts = start_line.split(b" ")
    if len(parts) != 3 or not all(parts):
        raise _Refusal("malformed_request", 400, b"Bad Request")
    method, target, version = parts
    if not _TOKEN_RE.fullmatch(method):
        raise _Refusal("malformed_request", 400, b"Bad Request")
    if version not in (b"HTTP/1.1", b"HTTP/1.0"):
        raise _Refusal("unsupported_version", 505, b"HTTP Version Not Supported")
    return method, target, version


def _parse_status_line(start_line: bytes) -> tuple[bytes, int, bytes]:
    parts = start_line.split(b" ", 1)
    if len(parts) != 2:
        raise _Refusal("bad_upstream", 502, b"Bad Gateway")
    version, rest = parts
    if version not in (b"HTTP/1.1", b"HTTP/1.0"):
        raise _Refusal("bad_upstream", 502, b"Bad Gateway")
    match = _STATUS_RE.fullmatch(rest)
    if match is None:
        raise _Refusal("bad_upstream", 502, b"Bad Gateway")
    status = int(match.group(1))
    reason = match.group(2) if match.group(2) is not None else b""
    return version, status, reason


def _build_error_response(
    status: int,
    phrase: bytes,
    extra_headers: tuple[tuple[bytes, bytes], ...] = (),
) -> bytes:
    lines = [f"HTTP/1.1 {status} ".encode("ascii") + phrase]
    for name, value in extra_headers:
        lines.append(name + b": " + value)
    lines.append(b"Content-Length: 0")
    lines.append(b"Connection: close")
    return b"\r\n".join(lines) + b"\r\n\r\n"


def _build_head_bytes(start_line: bytes, headers: list[tuple[bytes, bytes]]) -> bytes:
    lines = [start_line]
    for name, value in headers:
        lines.append(name + b": " + value)
    return b"\r\n".join(lines) + b"\r\n\r\n"


class EgressSessionHandle:
    """Isolated proxy credentials, byte budget, refusal counts, and active tasks for one render."""

    def __init__(self, proxy: EgressProxy, *, max_total_bytes: int):
        self._proxy = proxy
        self._max_total_bytes = max_total_bytes
        self.username = "lrc-" + secrets.token_hex(16)
        self.password = secrets.token_urlsafe(32)
        self._username_bytes = self.username.encode("ascii")
        self._password_bytes = self.password.encode("ascii")
        self._bytes_received = 0
        self._bytes_sent = 0
        self._budget_exhausted = False
        self._refused: Counter[str] = Counter()
        self._tasks: set[asyncio.Task[None]] = set()
        self._dns_cache: OrderedDict[tuple[str, int], tuple[tuple[str, ...], float]] = OrderedDict()
        self._closed = False

    @property
    def server(self) -> str:
        return self._proxy._server_url

    @property
    def bytes_received(self) -> int:
        return self._bytes_received

    @property
    def bytes_sent(self) -> int:
        return self._bytes_sent

    @property
    def bytes_total(self) -> int:
        return self._bytes_received + self._bytes_sent

    @property
    def refused(self) -> Mapping[str, int]:
        return dict(self._refused)

    @property
    def _remaining_bytes(self) -> int:
        return max(0, self._max_total_bytes - (self._bytes_received + self._bytes_sent))

    def _refuse(self, reason: str) -> None:
        self._refused[reason] += 1

    def _charge(self, count: int, *, received: bool) -> bool:
        """Atomically charge wire bytes across both directions; False if over budget."""
        if (
            count < 0
            or self._budget_exhausted
            or self._bytes_received + self._bytes_sent + count > self._max_total_bytes
        ):
            self._budget_exhausted = True
            self._refuse("total_bytes")
            return False
        if received:
            self._bytes_received += count
        else:
            self._bytes_sent += count
        return True

    def _cached_addresses(self, host: str, port: int, now: float) -> list[str] | None:
        entry = self._dns_cache.get((host, port))
        if entry is None:
            return None
        addresses, expires = entry
        if expires <= now:
            del self._dns_cache[(host, port)]
            return None
        self._dns_cache.move_to_end((host, port))
        return list(addresses)

    def _store_addresses(self, host: str, port: int, addresses: list[str], ttl: float, max_entries: int) -> None:
        if ttl <= 0 or max_entries <= 0:
            return
        now = asyncio.get_running_loop().time()
        key = (host, port)
        self._dns_cache[key] = (tuple(addresses), now + ttl)
        self._dns_cache.move_to_end(key)
        while len(self._dns_cache) > max_entries:
            self._dns_cache.popitem(last=False)

    async def aclose(self) -> None:
        if not self._closed:
            self._closed = True
            self._proxy._remove_session(self)
            self._dns_cache.clear()
        current = asyncio.current_task()
        tasks = [task for task in list(self._tasks) if task is not current]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def __aenter__(self) -> EgressSessionHandle:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    def __repr__(self) -> str:
        return f"EgressSessionHandle(server={self.server!r}, closed={self._closed})"


class EgressProxy:
    """Loopback-only asyncio HTTP/CONNECT egress proxy that pins every connection."""

    def __init__(
        self,
        *,
        resolver: Resolver | None = None,
        connector: Connector | None = None,
        allowed_ports: Collection[int] = DEFAULT_ALLOWED_PORTS,
        max_head_bytes: int = 32 * 1024,
        max_header_count: int = 100,
        max_connections: int = 256,
        max_connections_per_session: int = 64,
        max_request_body_bytes: int = 16 * 1024 * 1024,
        connect_timeout: float = 10.0,
        resolve_timeout: float = 5.0,
        head_timeout: float = 10.0,
        idle_timeout: float = 30.0,
        dns_cache_ttl: float = 0.0,
        max_cache_entries: int = 256,
    ):
        self._resolver = resolver or _resolve
        self._connector = connector or _default_connector
        self._allowed_ports = _validate_allowed_ports(allowed_ports)
        self._max_head_bytes = _validate_positive_int("max_head_bytes", max_head_bytes)
        self._max_header_count = _validate_positive_int("max_header_count", max_header_count)
        self._max_connections = _validate_positive_int("max_connections", max_connections)
        self._max_connections_per_session = _validate_positive_int(
            "max_connections_per_session", max_connections_per_session
        )
        self._max_request_body_bytes = _validate_positive_int("max_request_body_bytes", max_request_body_bytes)
        self._connect_timeout = _validate_positive_finite("connect_timeout", connect_timeout)
        self._resolve_timeout = _validate_positive_finite("resolve_timeout", resolve_timeout)
        self._head_timeout = _validate_positive_finite("head_timeout", head_timeout)
        self._idle_timeout = _validate_positive_finite("idle_timeout", idle_timeout)
        self._dns_cache_ttl = _validate_nonneg_finite("dns_cache_ttl", dns_cache_ttl)
        self._max_cache_entries = _validate_nonneg_int("max_cache_entries", max_cache_entries)

        self._stream_limit = min(_STREAM_LIMIT, max(4096, self._max_head_bytes))
        self._start_lock = asyncio.Lock()
        self._server: asyncio.Server | None = None
        self._server_url = ""
        self._sessions: list[EgressSessionHandle] = []
        self._tasks: set[asyncio.Task[None]] = set()
        self._global_refused: Counter[str] = Counter()
        self._closed = False

    @property
    def server(self) -> str:
        return self._server_url

    @property
    def refused(self) -> Mapping[str, int]:
        """Refusals that could not be attributed to an active session (e.g. auth_failed)."""
        return dict(self._global_refused)

    @property
    def active_connections(self) -> int:
        return len(self._tasks)

    async def _ensure_started(self) -> None:
        if self._server is not None:
            return
        async with self._start_lock:
            if self._closed:
                raise RuntimeError("EgressProxy is closed.")
            if self._server is not None:
                return
            server = await asyncio.start_server(
                self._handle_client,
                host=_BIND_HOST,
                port=0,
                limit=self._stream_limit,
            )
            sockets = server.sockets
            if not sockets:
                server.close()
                await server.wait_closed()
                raise RuntimeError("EgressProxy failed to bind a listening socket.")
            port = sockets[0].getsockname()[1]
            self._server = server
            self._server_url = f"http://{_BIND_HOST}:{port}"

    async def open_session(self, *, max_total_bytes: int) -> EgressSessionHandle:
        _validate_positive_int("max_total_bytes", max_total_bytes)
        if self._closed:
            raise RuntimeError("EgressProxy is closed.")
        await self._ensure_started()
        if self._closed:
            raise RuntimeError("EgressProxy is closed.")
        session = EgressSessionHandle(self, max_total_bytes=max_total_bytes)
        self._sessions.append(session)
        return session

    def _remove_session(self, session: EgressSessionHandle) -> None:
        with suppress(ValueError):
            self._sessions.remove(session)

    def _authenticate(self, headers: list[tuple[bytes, bytes]]) -> EgressSessionHandle:
        parsed = _parse_basic_auth(headers)
        if parsed is None:
            # Always run constant-time work even for malformed/missing headers.
            _ = hmac.compare_digest(_DUMMY_USER, _DUMMY_USER) & hmac.compare_digest(_DUMMY_PASS, _DUMMY_PASS)
            raise _Refusal(
                "auth_failed",
                407,
                b"Proxy Authentication Required",
                extra_headers=((b"Proxy-Authenticate", _AUTH_REALM),),
                attribute_session=False,
            )
        user_bytes, pass_bytes = parsed
        matched: EgressSessionHandle | None = None
        sessions = tuple(self._sessions)
        if not sessions:
            _ = hmac.compare_digest(user_bytes, _DUMMY_USER) & hmac.compare_digest(pass_bytes, _DUMMY_PASS)
        else:
            for session in sessions:
                # Compare both fields without short-circuiting or breaking early.
                user_ok = hmac.compare_digest(user_bytes, session._username_bytes)
                pass_ok = hmac.compare_digest(pass_bytes, session._password_bytes)
                if (user_ok & pass_ok) and not session._closed:
                    matched = session
        if matched is None:
            raise _Refusal(
                "auth_failed",
                407,
                b"Proxy Authentication Required",
                extra_headers=((b"Proxy-Authenticate", _AUTH_REALM),),
                attribute_session=False,
            )
        return matched

    async def _resolve_and_check(
        self,
        session: EgressSessionHandle,
        host: str,
        port: int,
        ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address | None,
    ) -> list[str]:
        if ip_obj is not None:
            return [str(ip_obj)]
        now = asyncio.get_running_loop().time()
        if self._dns_cache_ttl > 0:
            cached = session._cached_addresses(host, port, now)
            if cached is not None:
                return cached
        try:
            raw_addresses = await asyncio.wait_for(self._resolver(host, port), self._resolve_timeout)
        except (OSError, ValueError, TimeoutError):
            raise _Refusal("dns_error", 502, b"Bad Gateway") from None
        if isinstance(raw_addresses, (str, bytes)):
            raise _Refusal("dns_error", 502, b"Bad Gateway")
        try:
            addresses = list(raw_addresses)
        except TypeError:
            raise _Refusal("dns_error", 502, b"Bad Gateway") from None
        if not addresses:
            raise _Refusal("dns_error", 502, b"Bad Gateway")

        checked: list[str] = []
        seen: set[str] = set()
        for entry in addresses:
            if not isinstance(entry, str) or not entry or "%" in entry:
                raise _Refusal("non_public", 403, b"Forbidden")
            try:
                parsed_ip = ipaddress.ip_address(entry)
            except ValueError:
                raise _Refusal("non_public", 403, b"Forbidden") from None
            if isinstance(parsed_ip, ipaddress.IPv6Address) and parsed_ip.scope_id is not None:
                raise _Refusal("non_public", 403, b"Forbidden")
            canonical = str(parsed_ip)
            if canonical not in seen:
                seen.add(canonical)
                checked.append(canonical)
        checked = connectable_addresses(checked)
        if not checked:
            raise _Refusal("non_public", 403, b"Forbidden")

        # Prefer IPv4 as in network.py; fallback uses only other addresses checked above.
        ordered = [addr for addr in checked if ":" not in addr] + [addr for addr in checked if ":" in addr]
        session._store_addresses(host, port, ordered, self._dns_cache_ttl, self._max_cache_entries)
        return ordered

    async def _connect_checked(
        self, addresses: list[str], port: int,
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._connect_timeout
        saw_timeout = False
        saw_oserror = False
        for idx, address in enumerate(addresses):
            remaining = deadline - loop.time()
            if remaining <= 0:
                saw_timeout = True
                break
            left = len(addresses) - idx
            attempt_timeout = remaining if left == 1 else min(remaining, max(0.05, remaining / left))
            try:
                return await asyncio.wait_for(self._connector(address, port), attempt_timeout)
            except TimeoutError:
                saw_timeout = True
            except OSError:
                saw_oserror = True
        if saw_timeout and not saw_oserror:
            raise _Refusal("connect_failed", 504, b"Gateway Timeout")
        raise _Refusal("connect_failed", 502, b"Bad Gateway")

    async def _send_error(self, writer: asyncio.StreamWriter, refusal: _Refusal) -> None:
        with suppress(OSError, RuntimeError, TimeoutError):
            writer.write(_build_error_response(refusal.status, refusal.phrase, refusal.extra_headers))
            await asyncio.wait_for(writer.drain(), _CLOSE_TIMEOUT)

    def _record_refusal(self, session: EgressSessionHandle | None, refusal: _Refusal) -> None:
        if refusal.attribute_session and session is not None:
            session._refuse(refusal.reason)
        else:
            self._global_refused[refusal.reason] += 1

    async def _handle_client(
        self, client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter,
    ) -> None:
        task = asyncio.current_task()
        if self._closed or len(self._tasks) >= self._max_connections:
            if not self._closed:
                self._global_refused["max_connections"] += 1
            await _close_writer(client_writer)
            return
        assert task is not None
        self._tasks.add(task)
        attached_session: EgressSessionHandle | None = None
        graceful_close = False
        try:
            while not self._closed:
                if attached_session is not None and attached_session._closed:
                    break
                try:
                    async with asyncio.timeout(self._head_timeout):
                        head = await _read_head(
                            client_reader,
                            max_head_bytes=self._max_head_bytes,
                            max_header_count=self._max_header_count,
                            is_upstream=False,
                        )
                except TimeoutError:
                    refusal = _Refusal("head_timeout", 408, b"Request Timeout")
                    self._record_refusal(attached_session, refusal)
                    await self._send_error(client_writer, refusal)
                    graceful_close = True
                    break
                except _Refusal as refusal:
                    self._record_refusal(attached_session, refusal)
                    await self._send_error(client_writer, refusal)
                    graceful_close = True
                    break

                if head is None:
                    break
                start_line, headers, _ = head
                try:
                    method, target, version = _parse_request_line(start_line)
                    session = self._authenticate(headers)
                    if attached_session is None:
                        if len(session._tasks) >= self._max_connections_per_session:
                            session._refuse("session_connection_limit")
                            await self._send_error(
                                client_writer,
                                _Refusal("session_connection_limit", 429, b"Too Many Requests"),
                            )
                            graceful_close = True
                            break
                        session._tasks.add(task)
                        attached_session = session
                    elif session is not attached_session:
                        # Prevent cross-session reuse on one keep-alive socket.
                        raise _Refusal(
                            "auth_failed",
                            407,
                            b"Proxy Authentication Required",
                            extra_headers=((b"Proxy-Authenticate", _AUTH_REALM),),
                            attribute_session=False,
                        )
                    if method == b"CONNECT":
                        await self._handle_connect(
                            session, target, version, headers, client_reader, client_writer,
                        )
                        break
                    keep_alive = await self._handle_http(
                        session, method, target, version, headers, client_reader, client_writer,
                    )
                    if not keep_alive:
                        graceful_close = True
                        break
                except _Refusal as refusal:
                    self._record_refusal(attached_session, refusal)
                    await self._send_error(client_writer, refusal)
                    graceful_close = True
                    break
                except (OSError, RuntimeError, _UpstreamClosed):
                    break
        except asyncio.CancelledError:
            raise
        finally:
            if attached_session is not None:
                attached_session._tasks.discard(task)
            self._tasks.discard(task)
            await _close_writer(client_writer, graceful_eof=graceful_close)

    def _validate_request_host_header(
        self,
        headers: list[tuple[bytes, bytes]],
        version: bytes,
        target_host: str,
        target_port: int,
        *,
        is_connect: bool,
    ) -> None:
        host_values = [value for name, value in headers if name.lower() == b"host"]
        if len(host_values) > 1:
            raise _Refusal("host_mismatch", 400, b"Bad Request")
        if not host_values:
            if version == b"HTTP/1.1":
                raise _Refusal("host_mismatch", 400, b"Bad Request")
            return
        hdr_host, hdr_port = _parse_host_header_value(host_values[0])
        if hdr_host != target_host:
            raise _Refusal("host_mismatch", 400, b"Bad Request")
        if hdr_port is not None:
            if hdr_port != target_port:
                raise _Refusal("host_mismatch", 400, b"Bad Request")
        elif not is_connect and target_port != 80:
            raise _Refusal("host_mismatch", 400, b"Bad Request")
        elif is_connect and target_port != 443:
            raise _Refusal("host_mismatch", 400, b"Bad Request")

    def _check_port(self, port: int) -> None:
        if port not in self._allowed_ports:
            raise _Refusal("port_not_allowed", 403, b"Forbidden")

    async def _handle_connect(
        self,
        session: EgressSessionHandle,
        target: bytes,
        version: bytes,
        headers: list[tuple[bytes, bytes]],
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
    ) -> None:
        # Reject any smuggling-style framing headers on CONNECT before resolving.
        _parse_framing(headers, version, is_upstream=False, is_connect=True)
        host, port, ip_obj = _parse_connect_target(target)
        self._validate_request_host_header(headers, version, host, port, is_connect=True)
        self._check_port(port)
        if session._budget_exhausted or session._remaining_bytes <= 0:
            raise _Refusal("total_bytes", 403, b"Forbidden")
        addresses = await self._resolve_and_check(session, host, port, ip_obj)
        upstream_reader, upstream_writer = await self._connect_checked(addresses, port)
        try:
            client_writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await asyncio.wait_for(client_writer.drain(), _CLOSE_TIMEOUT)
            # Tunnel bytes flow untouched; any client TLS SNI cannot change the pinned IP.
            await self._relay_tunnel(session, client_reader, client_writer, upstream_reader, upstream_writer)
        finally:
            await _close_writer(upstream_writer)

    async def _relay_tunnel(
        self,
        session: EgressSessionHandle,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
        upstream_reader: asyncio.StreamReader,
        upstream_writer: asyncio.StreamWriter,
    ) -> None:
        loop = asyncio.get_running_loop()
        last_activity = [loop.time()]
        stop_event = asyncio.Event()
        abort_needed = [False]

        async def pump(
            src: asyncio.StreamReader,
            dst: asyncio.StreamWriter,
            *,
            received: bool,
        ) -> None:
            while True:
                read_size = min(_COPY_CHUNK, session._remaining_bytes + 1)
                data = await src.read(read_size)
                if not data:
                    with suppress(OSError, RuntimeError):
                        if dst.can_write_eof():
                            dst.write_eof()
                    return
                last_activity[0] = loop.time()
                if not session._charge(len(data), received=received):
                    abort_needed[0] = True
                    stop_event.set()
                    return
                dst.write(data)
                await dst.drain()
                last_activity[0] = loop.time()

        async def watchdog() -> None:
            while not stop_event.is_set():
                wait = (last_activity[0] + self._idle_timeout) - loop.time()
                if wait <= 0:
                    session._refuse("idle_timeout")
                    abort_needed[0] = True
                    stop_event.set()
                    return
                try:
                    await asyncio.wait_for(stop_event.wait(), wait)
                except TimeoutError:
                    continue

        c2u = asyncio.create_task(pump(client_reader, upstream_writer, received=False))
        u2c = asyncio.create_task(pump(upstream_reader, client_writer, received=True))
        dog = asyncio.create_task(watchdog())
        waiter = asyncio.create_task(stop_event.wait())
        try:
            pending = {c2u, u2c, waiter}
            while pending:
                done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                if waiter in done or abort_needed[0]:
                    break
                for finished in done:
                    if finished in (c2u, u2c) and finished.exception() is not None:
                        abort_needed[0] = True
                        pending = set()
                        break
                if pending == {waiter}:
                    break
        finally:
            stop_event.set()
            for t in (c2u, u2c, dog, waiter):
                if not t.done():
                    t.cancel()
            await asyncio.gather(c2u, u2c, dog, waiter, return_exceptions=True)

    async def _handle_http(
        self,
        session: EgressSessionHandle,
        method: bytes,
        target: bytes,
        version: bytes,
        headers: list[tuple[bytes, bytes]],
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
    ) -> bool:
        content_length, is_chunked = _parse_framing(headers, version, is_upstream=False)
        conn_tokens = _parse_connection_tokens(headers, b"connection")
        proxy_conn_tokens = _parse_connection_tokens(headers, b"proxy-connection")
        if conn_tokens & _PROTECTED_FRAMING_HEADERS:
            raise _Refusal("request_smuggling", 400, b"Bad Request")

        expect_values = [value for name, value in headers if name.lower() == b"expect"]
        send_continue = False
        if expect_values:
            if version == b"HTTP/1.1":
                if len(expect_values) != 1 or expect_values[0].lower() != b"100-continue":
                    raise _Refusal("unsupported_expectation", 417, b"Expectation Failed")
                send_continue = bool(is_chunked or (content_length is not None and content_length > 0))
            # RFC 9110: ignore Expect on HTTP/1.0; strip before forwarding.

        if content_length is not None and content_length > self._max_request_body_bytes:
            raise _Refusal("request_too_large", 413, b"Content Too Large")

        host, port, ip_obj, path_query = _parse_http_target(target)
        self._validate_request_host_header(headers, version, host, port, is_connect=False)
        self._check_port(port)

        if version == b"HTTP/1.1":
            client_keep_alive = b"close" not in conn_tokens
        else:
            client_keep_alive = b"keep-alive" in conn_tokens or b"keep-alive" in proxy_conn_tokens

        extra_strip = conn_tokens | {b"expect", b"content-length"}
        forwarded_headers = _filter_headers(headers, extra_strip)
        # Canonicalize Host and disable upstream keep-alive so every request pins afresh.
        forwarded_headers = [(name, value) for name, value in forwarded_headers if name.lower() != b"host"]
        forwarded_headers.insert(0, (b"Host", _format_host_header(host, ip_obj, port, 80)))
        if content_length is not None:
            forwarded_headers.append((b"Content-Length", str(content_length).encode("ascii")))
        elif is_chunked:
            forwarded_headers.append((b"Transfer-Encoding", b"chunked"))
        forwarded_headers.append((b"Connection", b"close"))

        req_head_bytes = _build_head_bytes(method + b" " + path_query + b" HTTP/1.1", forwarded_headers)
        needed = len(req_head_bytes) + (content_length or 0)
        if session._budget_exhausted or needed > session._remaining_bytes:
            raise _Refusal("total_bytes", 403, b"Forbidden")

        addresses = await self._resolve_and_check(session, host, port, ip_obj)
        upstream_reader, upstream_writer = await self._connect_checked(addresses, port)
        try:
            if not session._charge(len(req_head_bytes), received=False):
                raise _Refusal("total_bytes", 403, b"Forbidden")
            upstream_writer.write(req_head_bytes)
            await asyncio.wait_for(upstream_writer.drain(), self._idle_timeout)

            if send_continue:
                client_writer.write(b"HTTP/1.1 100 Continue\r\n\r\n")
                await asyncio.wait_for(client_writer.drain(), self._idle_timeout)

            if content_length is not None and content_length > 0:
                ok = await self._forward_fixed_body(
                    session, client_reader, upstream_writer, content_length, received=False,
                )
                if not ok:
                    return False
            elif is_chunked:
                ok = await self._forward_chunked_request_body(session, client_reader, upstream_writer)
                if not ok:
                    return False

            # Read response headers, skipping bounded 1xx informational responses.
            resp_version, status, reason, resp_headers = await self._read_upstream_response_head(
                session, upstream_reader,
            )
            resp_cl, resp_chunked = _parse_framing(resp_headers, resp_version, is_upstream=True)
            resp_conn_tokens = _parse_connection_tokens(resp_headers, b"connection")
            if resp_conn_tokens & _PROTECTED_FRAMING_HEADERS:
                raise _Refusal("bad_upstream", 502, b"Bad Gateway")

            no_body = method == b"HEAD" or status in (204, 304) or (100 <= status < 200)
            out_headers = _filter_headers(resp_headers, resp_conn_tokens)
            # Re-add explicit framing matching how we will emit the body.
            out_headers = [(name, value) for name, value in out_headers if name.lower() != b"content-length"]

            send_chunked = False
            send_eof = False
            if no_body:
                if method == b"HEAD" and resp_cl is not None:
                    out_headers.append((b"Content-Length", str(resp_cl).encode("ascii")))
                elif status == 304 and resp_cl is not None:
                    out_headers.append((b"Content-Length", str(resp_cl).encode("ascii")))
                effective_keep_alive = client_keep_alive
            elif resp_cl is not None:
                out_headers.append((b"Content-Length", str(resp_cl).encode("ascii")))
                effective_keep_alive = client_keep_alive
            elif resp_chunked:
                if version == b"HTTP/1.1":
                    out_headers.append((b"Transfer-Encoding", b"chunked"))
                    send_chunked = True
                    effective_keep_alive = client_keep_alive
                else:
                    # HTTP/1.0 clients cannot parse chunked encoding; decode and close.
                    send_eof = True
                    effective_keep_alive = False
            else:
                send_eof = True
                effective_keep_alive = False

            if effective_keep_alive:
                if version == b"HTTP/1.0":
                    out_headers.append((b"Connection", b"keep-alive"))
            else:
                out_headers.append((b"Connection", b"close"))

            status_prefix = f"HTTP/1.1 {status}".encode("ascii") if version == b"HTTP/1.1" else f"HTTP/1.0 {status}".encode("ascii")
            status_line = status_prefix + (b" " + reason if reason else b"")
            client_writer.write(_build_head_bytes(status_line, out_headers))
            await asyncio.wait_for(client_writer.drain(), self._idle_timeout)

            if no_body:
                return effective_keep_alive
            if resp_cl is not None:
                complete = await self._forward_fixed_body(
                    session, upstream_reader, client_writer, resp_cl, received=True,
                )
                return effective_keep_alive and complete
            if resp_chunked:
                complete = await self._forward_chunked_response_body(
                    session, upstream_reader, client_writer, emit_chunked=send_chunked,
                )
                return effective_keep_alive and complete
            if send_eof:
                await self._forward_eof_body(session, upstream_reader, client_writer)
                return False
            return False
        except TimeoutError:
            session._refuse("idle_timeout")
            raise _UpstreamClosed from None
        finally:
            await _close_writer(upstream_writer)

    async def _read_upstream_response_head(
        self, session: EgressSessionHandle, upstream_reader: asyncio.StreamReader,
    ) -> tuple[bytes, int, bytes, list[tuple[bytes, bytes]]]:
        for _ in range(_MAX_1XX_RESPONSES + 1):
            try:
                async with asyncio.timeout(self._idle_timeout):
                    head = await _read_head(
                        upstream_reader,
                        max_head_bytes=self._max_head_bytes,
                        max_header_count=self._max_header_count,
                        is_upstream=True,
                    )
            except TimeoutError:
                raise _Refusal("idle_timeout", 504, b"Gateway Timeout") from None
            assert head is not None
            start_line, headers, head_bytes = head
            if not session._charge(head_bytes, received=True):
                raise _Refusal("total_bytes", 403, b"Forbidden")
            resp_version, status, reason = _parse_status_line(start_line)
            if 100 <= status < 200 and status != 101:
                continue
            if status == 101:
                raise _Refusal("bad_upstream", 502, b"Bad Gateway")
            return resp_version, status, reason, headers
        raise _Refusal("bad_upstream", 502, b"Bad Gateway")

    async def _forward_fixed_body(
        self,
        session: EgressSessionHandle,
        src: asyncio.StreamReader,
        dst: asyncio.StreamWriter,
        length: int,
        *,
        received: bool,
    ) -> bool:
        left = length
        while left > 0:
            ask = min(_COPY_CHUNK, left, session._remaining_bytes + 1)
            data = await asyncio.wait_for(src.read(ask), self._idle_timeout)
            if not data:
                return False
            if not session._charge(len(data), received=received):
                return False
            dst.write(data)
            await asyncio.wait_for(dst.drain(), self._idle_timeout)
            left -= len(data)
        return True

    async def _read_chunk_size(
        self, session: EgressSessionHandle, reader: asyncio.StreamReader, *, received: bool,
    ) -> int:
        bad = _Refusal("bad_upstream", 502, b"Bad Gateway")
        line = await asyncio.wait_for(
            _read_crlf_line(reader, _MAX_CHUNK_LINE_BYTES, too_large_refusal=bad, malformed_refusal=bad),
            self._idle_timeout,
        )
        assert line is not None
        if not session._charge(len(line), received=received):
            raise _Refusal("total_bytes", 403, b"Forbidden")
        size_part = line[:-2].split(b";", 1)[0]
        if not size_part or not _HEX_RE.fullmatch(size_part):
            raise bad
        return int(size_part, 16)

    async def _drain_chunk_trailers(
        self, session: EgressSessionHandle, reader: asyncio.StreamReader, *, received: bool,
    ) -> None:
        bad = _Refusal("bad_upstream", 502, b"Bad Gateway")
        total = 0
        count = 0
        while True:
            rem = self._max_head_bytes - total
            if rem < 2:
                raise bad
            line = await asyncio.wait_for(
                _read_crlf_line(reader, rem, too_large_refusal=bad, malformed_refusal=bad),
                self._idle_timeout,
            )
            assert line is not None
            total += len(line)
            if not session._charge(len(line), received=received):
                raise _Refusal("total_bytes", 403, b"Forbidden")
            if line == b"\r\n":
                return
            count += 1
            if count > self._max_header_count:
                raise bad
            if line[0:1] in (b" ", b"\t"):
                raise bad

    async def _forward_chunked_request_body(
        self,
        session: EgressSessionHandle,
        client_reader: asyncio.StreamReader,
        upstream_writer: asyncio.StreamWriter,
    ) -> bool:
        total_body = 0
        try:
            while True:
                size = await self._read_chunk_size(session, client_reader, received=False)
                if size == 0:
                    await self._drain_chunk_trailers(session, client_reader, received=False)
                    upstream_writer.write(b"0\r\n\r\n")
                    await asyncio.wait_for(upstream_writer.drain(), self._idle_timeout)
                    return True
                if total_body + size > self._max_request_body_bytes:
                    session._refuse("request_too_large")
                    return False
                upstream_writer.write(f"{size:x}\r\n".encode("ascii"))
                left = size
                while left > 0:
                    ask = min(_COPY_CHUNK, left, session._remaining_bytes + 1)
                    data = await asyncio.wait_for(client_reader.read(ask), self._idle_timeout)
                    if not data:
                        return False
                    if not session._charge(len(data), received=False):
                        return False
                    upstream_writer.write(data)
                    await asyncio.wait_for(upstream_writer.drain(), self._idle_timeout)
                    left -= len(data)
                    total_body += len(data)
                crlf = await asyncio.wait_for(client_reader.readexactly(2), self._idle_timeout)
                if crlf != b"\r\n" or not session._charge(2, received=False):
                    return False
                upstream_writer.write(b"\r\n")
                await asyncio.wait_for(upstream_writer.drain(), self._idle_timeout)
        except _Refusal as refusal:
            if refusal.reason != "total_bytes":
                session._refuse("request_smuggling")
            return False
        except asyncio.IncompleteReadError:
            session._refuse("request_smuggling")
            return False

    async def _forward_chunked_response_body(
        self,
        session: EgressSessionHandle,
        upstream_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
        *,
        emit_chunked: bool,
    ) -> bool:
        try:
            while True:
                size = await self._read_chunk_size(session, upstream_reader, received=True)
                if size == 0:
                    await self._drain_chunk_trailers(session, upstream_reader, received=True)
                    if emit_chunked:
                        client_writer.write(b"0\r\n\r\n")
                        await asyncio.wait_for(client_writer.drain(), self._idle_timeout)
                    return True
                if emit_chunked:
                    client_writer.write(f"{size:x}\r\n".encode("ascii"))
                left = size
                while left > 0:
                    ask = min(_COPY_CHUNK, left, session._remaining_bytes + 1)
                    data = await asyncio.wait_for(upstream_reader.read(ask), self._idle_timeout)
                    if not data:
                        return False
                    if not session._charge(len(data), received=True):
                        return False
                    client_writer.write(data)
                    await asyncio.wait_for(client_writer.drain(), self._idle_timeout)
                    left -= len(data)
                crlf = await asyncio.wait_for(upstream_reader.readexactly(2), self._idle_timeout)
                if crlf != b"\r\n":
                    session._refuse("bad_upstream")
                    return False
                if not session._charge(2, received=True):
                    return False
                if emit_chunked:
                    client_writer.write(b"\r\n")
                    await asyncio.wait_for(client_writer.drain(), self._idle_timeout)
        except _Refusal as refusal:
            if refusal.reason != "total_bytes":
                session._refuse("bad_upstream")
            return False
        except asyncio.IncompleteReadError:
            session._refuse("bad_upstream")
            return False

    async def _forward_eof_body(
        self,
        session: EgressSessionHandle,
        upstream_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
    ) -> None:
        while True:
            ask = min(_COPY_CHUNK, session._remaining_bytes + 1)
            data = await asyncio.wait_for(upstream_reader.read(ask), self._idle_timeout)
            if not data:
                return
            if not session._charge(len(data), received=True):
                return
            client_writer.write(data)
            await asyncio.wait_for(client_writer.drain(), self._idle_timeout)

    async def aclose(self) -> None:
        self._closed = True
        sessions = list(self._sessions)
        self._sessions.clear()
        for session in sessions:
            session._closed = True
            session._dns_cache.clear()
        server, self._server = self._server, None
        if server is not None:
            server.close()
            with suppress(OSError, RuntimeError, TimeoutError):
                await asyncio.wait_for(server.wait_closed(), _CLOSE_TIMEOUT)
        current = asyncio.current_task()
        tasks = [task for task in list(self._tasks) if task is not current]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.sleep(0)

    async def __aenter__(self) -> EgressProxy:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    def __repr__(self) -> str:
        return f"EgressProxy(server={self._server_url!r}, closed={self._closed})"
