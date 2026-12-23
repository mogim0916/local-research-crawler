"""URLs as the crawler compares them. Each question about an address is answered here once."""

from __future__ import annotations

import posixpath
import re
from functools import lru_cache
from urllib.parse import unquote, urlsplit, urlunsplit

import httpx

from .errors import CrawlerNetworkError

CONTROL_CHARACTER = re.compile(r"[\x00-\x1f\x7f]")


@lru_cache(maxsize=8192)       # a crawl asks for the same links again on every page; refusals are not kept
def normalize_url(raw_url: str) -> str:
    """Remove known tracking keys without rewriting meaningful query values."""
    raw_url = raw_url.strip()
    if not raw_url or len(raw_url) > 8192 or CONTROL_CHARACTER.search(raw_url):
        raise CrawlerNetworkError("URL is empty or contains control characters.", code="network_error")
    try:
        parsed = urlsplit(raw_url)
        if parsed.scheme.lower() not in {"http", "https"}:
            raise CrawlerNetworkError("Only http and https URLs are permitted.", code="network_error")
        if parsed.username is not None or parsed.password is not None:
            raise CrawlerNetworkError("Credentials in URLs are not permitted.", code="network_error")
        host = parsed.hostname
        if not host or "\\" in parsed.netloc or "%" in host:
            raise CrawlerNetworkError("URL must contain a valid hostname.", code="network_error")
        # HTTPX looks up the default port before it lowercases the scheme.
        # urlsplit already lowercased it, so pass that spelling with the original URL suffix.
        checked = httpx.URL(parsed.scheme + raw_url[len(parsed.scheme):])
        port = checked.port
        if port is not None and not 1 <= port <= 65535:
            raise CrawlerNetworkError("URL port is out of range.", code="network_error")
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
        raise CrawlerNetworkError("Invalid URL.", code="network_error") from exc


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
            raise CrawlerNetworkError("Path is excessively encoded.", code="network_error")

        root_path = scope_path(root).rstrip("/")
        path = scope_path(candidate)
        return not root_path or path == root_path or path.startswith(root_path + "/")
    except CrawlerNetworkError:
        return False
