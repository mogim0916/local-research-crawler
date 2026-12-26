"""URLs as the crawler compares them. Each question about an address is answered here once."""

from __future__ import annotations

import ipaddress
import math
import posixpath
import re
import time
from datetime import timezone
from email.utils import parsedate_to_datetime
from functools import lru_cache
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit

import httpx
import idna

from .errors import CrawlerNetworkError

CONTROL_CHARACTER = re.compile(r"[\x00-\x1f\x7f]")
# A URL that HTTPX would hand back character for character: http(s), a lower-case ASCII host name without port or
# user, and only characters HTTPX never encodes. (The fragment is dropped, so it only has to be printable ASCII.)
_PLAIN_URL = re.compile(r"(https?)://((?:[a-z0-9_-]+\.)*[a-z0-9_-]+)(/[!$-;=@-_a-z|~]*)?(?:\?([!$-;=?-~]*))?(?:#[ -~]*)?")


def _without_tracking(query: str) -> str:
    """Drop known tracking keys; every other item stays as written."""
    kept = []
    for item in query.split("&"):
        key = unquote(item.split("=", 1)[0]).lower()
        if not (key.startswith("utm_") or key in {"fbclid", "gclid"}):
            kept.append(item)
    return "&".join(kept)


@lru_cache(maxsize=8192)       # a crawl asks for the same links again on every page; refusals are not kept
def normalize_url(raw_url: str) -> str:
    """The one spelling of a public http(s) URL: no fragment, no tracking keys, no credentials, encoded as sent."""
    raw_url = raw_url.strip()
    if not raw_url or len(raw_url) > 8192 or CONTROL_CHARACTER.search(raw_url):
        raise CrawlerNetworkError("URL is empty or contains control characters.", code="invalid_public_url")
    plain = _PLAIN_URL.fullmatch(raw_url)
    if plain:
        scheme, host, path, query = plain.groups(default="")
        # Numbers may be an IPv4 address and dot segments are rewritten: both take the full parser.
        if not (host.rpartition(".")[2].isdigit()
                or "/." in path and any(part in (".", "..") for part in path.split("/"))):
            query = _without_tracking(query)
            return f"{scheme}://{host}{path or '/'}" + (f"?{query}" if query else "")
    return _parse_and_normalize(raw_url)


def _parse_and_normalize(raw_url: str) -> str:
    try:
        parsed = urlsplit(raw_url)
        if parsed.scheme.lower() not in {"http", "https"}:
            raise CrawlerNetworkError("Only http and https URLs are permitted.", code="invalid_public_url")
        if parsed.username is not None or parsed.password is not None:
            raise CrawlerNetworkError("Credentials in URLs are not permitted.", code="invalid_public_url")
        host = parsed.hostname
        if not host or "\\" in parsed.netloc or "%" in host:
            raise CrawlerNetworkError("URL must contain a valid hostname.", code="invalid_public_url")
        # HTTPX looks up the default port before it lowercases the scheme.
        # urlsplit already lowercased it, so pass that spelling with the original URL suffix.
        checked = httpx.URL(parsed.scheme + raw_url[len(parsed.scheme):])
        port = checked.port
        if port is not None and not 1 <= port <= 65535:
            raise CrawlerNetworkError("URL port is out of range.", code="invalid_public_url")
        parts = urlsplit(str(checked))
        return urlunsplit((parts.scheme, parts.netloc, parts.path or "/", _without_tracking(parts.query), ""))
    except (ValueError, httpx.InvalidURL) as exc:
        if isinstance(exc, CrawlerNetworkError):
            raise
        raise CrawlerNetworkError("Invalid URL.", code="invalid_public_url") from exc


def absolute_url(raw: str | None, base: str, *, keep_fragment: bool = False) -> str | None:
    """A link as written on the page at ``base``, normalized; None if it is not a public http(s) URL."""
    raw = (raw or "").strip()
    if len(raw) > 8192:
        return None
    try:
        joined = urljoin(base, raw)
        clean = normalize_url(joined)
        fragment = urlsplit(joined).fragment if keep_fragment else ""
    except (ValueError, TypeError):
        return None
    return f"{clean}#{fragment}" if fragment else clean


def origin(url: str) -> tuple[str, str, int]:
    parsed = httpx.URL(url)
    return parsed.scheme, parsed.host, parsed.port or (443 if parsed.scheme == "https" else 80)


def url_in_scope(url: str, prefix: str) -> bool:
    """A scope includes its path and descendants on exactly the same origin."""
    try:
        candidate = normalize_url(url)
        root = normalize_url(prefix)
        if origin(candidate) != origin(root):
            return False
        def scope_path(value: str) -> str:
            path = urlsplit(value).path
            for _ in range(5):
                decoded = unquote(path)
                if decoded == path:
                    return posixpath.normpath(path.replace("\\", "/"))
                path = decoded
            raise CrawlerNetworkError("Path is excessively encoded.", code="invalid_public_url")

        root_path = scope_path(root).rstrip("/")
        path = scope_path(candidate)
        return not root_path or path == root_path or path.startswith(root_path + "/")
    except CrawlerNetworkError:
        return False


def same_document(first: str, second: str) -> bool:
    """True when two URLs differ at most by their fragment (tracking keys count: the browser would navigate)."""
    a, b = urlsplit(first), urlsplit(second)
    return (a.scheme.lower(), a.netloc.lower(), a.path or "/", a.query) == (
        b.scheme.lower(), b.netloc.lower(), b.path or "/", b.query)


def without_credentials(url: str) -> str:
    """The URL as written, minus any user name and password; "" if it cannot be split."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    return urlunsplit(parts._replace(netloc=parts.netloc.rpartition("@")[2]))


# ---- hosts and sites --------------------------------------------------------------------------

@lru_cache(maxsize=4096)       # nearly all links of a site name the same few hosts
def ascii_host(host: str) -> str | None:
    """A host as it is compared and connected to: lower case, no trailing dot, IDNA as HTTPX encodes it."""
    clean = host.rstrip(".").lower()
    try:
        ipaddress.ip_address(clean)
        return clean
    except ValueError:
        pass
    if not clean.isascii():
        try:
            clean = idna.encode(clean).decode("ascii")
        except idna.IDNAError:
            return None
    if len(clean) > 253 or not all(0 < len(label) <= 63 for label in clean.split(".")):
        return None
    return clean


def host_matches(host: str, domain: str) -> bool:
    """True if ``host`` is ``domain`` or lies below it, however either is spelled."""
    host, domain = ascii_host(host), ascii_host(domain)
    return bool(host and domain) and (host == domain or host.endswith("." + domain))


def _is_address(host: str) -> bool:
    return ":" in host or host.rpartition(".")[2].isdigit()


@lru_cache(maxsize=4096)
def bare_host(host: str) -> str:
    """The host without one leading "www.", which names the same site (a dot must remain)."""
    return host[4:] if host.startswith("www.") and "." in host[4:] else host


# Registered names whose subdomains belong to different people: there, one host is one site.
_SHARED_DOMAINS = frozenset("""
    github.io gitlab.io bitbucket.io pages.dev workers.dev vercel.app netlify.app netlify.com web.app firebaseapp.com
    herokuapp.com onrender.com fly.dev render.com surge.sh glitch.me repl.co replit.app now.sh deno.dev azurewebsites.net
    cloudfront.net amazonaws.com appspot.com run.app googleusercontent.com blogspot.com wordpress.com tumblr.com
    tistory.com egloos.com blog.me modoo.at cafe24.com imweb.me weebly.com wixsite.com squarespace.com substack.com
    medium.com hashnode.dev ghost.io notion.site readthedocs.io readthedocs.org gitbook.io github.dev sourceforge.net
    sourceforge.io myshopify.com fandom.com livejournal.com dreamwidth.org neocities.org altervista.org
""".split())


@lru_cache(maxsize=4096)
def registered_domain(host: str) -> str:
    """The registered domain of a host name (tech.example.co.kr: example.co.kr); the host itself when unsure."""
    from courlan import extract_domain      # loaded with trafilatura anyway, but not needed to start a server

    if _is_address(host):
        return host
    try:
        domain = extract_domain("https://" + host) or host
    except Exception:
        return host
    return domain if domain not in _SHARED_DOMAINS and (host == domain or host.endswith("." + domain)) else host


def site_port(scheme: str, port: int | None) -> int | None:
    """The port that tells sites apart: None for the default one, so http and https of a host are one site."""
    return None if port == (443 if scheme == "https" else 80) else port


def host_relation(host: str, start: str) -> str:
    """Does ``host`` belong to the site of ``start`` (both from ascii_host)? "same", "subdomain" or "external".

    "subdomain" is any other host of the same registered domain, a parent or sibling included. A site is this
    together with equal site_port values.
    """
    if bare_host(host) == bare_host(start):
        return "same"
    site = registered_domain(start)      # not of bare_host: "www.co.kr" without "www." is a whole suffix
    if "." in site and not _is_address(site) and (host == site or host.endswith("." + site)):
        return "subdomain"
    return "external"


# ---- names that never leave this machine or network ---------------------------------------------

_HEX_RE = re.compile(r"^0[xX][0-9a-fA-F]+$")
_OCT_RE = re.compile(r"^0[0-7]+$")
_DEC_RE = re.compile(r"^[0-9]+$")


def _parse_noncanonical_ipv4(host: str) -> ipaddress.IPv4Address | None:
    """Parse shorthand, decimal, hex, or octal IPv4 literals (e.g. 127.1, 0x7f000001)."""
    parts = host.split(".")
    if not 1 <= len(parts) <= 4:
        return None
    values: list[int] = []
    for part in parts:
        if _HEX_RE.fullmatch(part):
            values.append(int(part, 16))
        elif _OCT_RE.fullmatch(part):
            values.append(int(part, 8))
        elif _DEC_RE.fullmatch(part) and len(part) <= 20:
            values.append(int(part, 10))
        else:
            return None
    last_bits = 8 * (5 - len(values))
    if any(value > 255 for value in values[:-1]) or values[-1] >= (1 << last_bits):
        return None
    address = 0
    for value in values[:-1]:
        address = (address << 8) | value
    return ipaddress.IPv4Address((address << last_bits) | values[-1])


_NAT64_WELL_KNOWN = ipaddress.ip_network("64:ff9b::/96")
_NAT64_LOCAL = ipaddress.ip_network("64:ff9b:1::/48")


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


@lru_cache(maxsize=2048)
def is_internal_host(host: str) -> bool:
    """True for localhost names and non-public IP literals, obfuscated spellings included (no DNS lookup)."""
    clean = host.rstrip(".").lower()
    if not clean or clean == "localhost" or clean.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(clean)
    except ValueError:
        address = _parse_noncanonical_ipv4(clean)
    return address is not None and not _is_public(str(address))


# ---- Retry-After ------------------------------------------------------------------------------

_SECONDS = re.compile(r"[0-9]+(?:\.[0-9]+)?")


def retry_after_seconds(value: object, *, now: float | None = None, cap: float = 3600.0) -> float | None:
    """Seconds to wait, from a number or either Retry-After form (seconds, HTTP date), between 0 and ``cap``.

    None if the value says neither (negative, not a number, garbage). A date in the past is 0; a date without a
    zone is UTC, as HTTP dates are.
    """
    if type(value) in (int, float):
        seconds = value
    elif isinstance(value, str) and 0 < len(text := value.strip()) <= 100:
        if _SECONDS.fullmatch(text):
            seconds = float(text)
        else:
            try:
                when = parsedate_to_datetime(text)
                if when.tzinfo is None:
                    when = when.replace(tzinfo=timezone.utc)
                seconds = max(0.0, when.timestamp() - (time.time() if now is None else now))
            except (ValueError, TypeError, OverflowError, IndexError):
                return None
    else:
        return None
    return float(min(seconds, cap)) if 0 <= seconds < math.inf else None
