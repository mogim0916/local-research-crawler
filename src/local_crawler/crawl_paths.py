"""Literal path restrictions for one crawl_docs call. Never widen the URL scope."""

from __future__ import annotations

from collections import Counter
from typing import Annotated
from unicodedata import normalize
from urllib.parse import unquote, urlsplit

from pydantic import Field

from .network import CrawlerNetworkError, normalize_url, url_in_scope

_MAX_PATHS = 16
_MAX_LENGTH = 512
PathPrefixes = Annotated[
    list[Annotated[str, Field(strict=True, min_length=1, max_length=_MAX_LENGTH)]],
    Field(strict=True, min_length=1, max_length=_MAX_PATHS),
]


def _path(value: str) -> str:
    """One UTF-8 decode for comparison only. Refuse ambiguous routing syntax."""
    decoded = unquote(value, errors="strict")
    if (not decoded.startswith("/") or "//" in decoded or decoded.count("/") != value.count("/")
            or not decoded.isprintable() or any(c in decoded for c in "\\%?#;")
            or normalize("NFKC", decoded) != normalize("NFC", decoded)
            or any(part in {".", ".."} or part != part.strip() for part in decoded.split("/"))):
        raise ValueError("Expected an unambiguous absolute path such as /docs/api.")
    # The empty string represents the root. The slash in _under is always a boundary.
    return normalize("NFC", decoded).rstrip("/")


def _patterns(values: PathPrefixes | None, name: str) -> tuple[str, ...]:
    if values is None:
        return ()
    if not isinstance(values, list) or not 1 <= len(values) <= _MAX_PATHS:
        raise ValueError(f"{name} must contain 1..{_MAX_PATHS} literal paths.")
    result = []
    for value in values:
        if not isinstance(value, str) or not 1 <= len(value) <= _MAX_LENGTH:
            raise ValueError(f"Each {name} path must be a string of 1..{_MAX_LENGTH} characters.")
        path = _path(value)
        if any(c in path for c in "*[]{}|^$()"):
            raise ValueError(f"{name} accepts literal path prefixes, without patterns.")
        result.append(path)
    return tuple(dict.fromkeys(result))


def _under(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


class CrawlPaths:
    """Check requests and cached acquisition URLs using the same literal prefixes."""

    def __init__(self, start_url: str, url_prefix: str, include_paths: PathPrefixes | None,
                 exclude_paths: PathPrefixes | None):
        self.include = _patterns(include_paths, "include_paths")
        self.exclude = _patterns(exclude_paths, "exclude_paths")
        for raw in (start_url, url_prefix or start_url):
            # Check the original spelling before HTTPX can collapse dot segments.
            if raw != raw.strip() or not raw.isprintable():
                raise ValueError("Invalid crawl URL.")
            _path(urlsplit(raw).path or "/")
        self.prefix = normalize_url(url_prefix or start_url)
        self.base = _path(urlsplit(self.prefix).path)
        self.omitted = Counter()
        self.omitted_maps = Counter()

    def _excluded(self, path: str) -> bool:
        return any(_under(path, prefix) for prefix in self.exclude)

    def discoverable(self) -> bool:
        """No metadata request for a wholly excluded subtree or an excluded sitemap."""
        return (not self._excluded("/sitemap.xml") and any(
            (_under(self.base, item) and not self._excluded(self.base))
            or (_under(item, self.base) and not self._excluded(item))
            for item in self.include or (self.base,)
        ))

    def _reason(self, url: str) -> str | None:
        if not isinstance(url, str) or not url_in_scope(url, self.prefix):
            return "outside_prefix"
        try:
            path = _path(urlsplit(url).path or "/")
        except ValueError:
            return "ambiguous_path"
        if self._excluded(path):
            return "excluded"
        if self.include and not any(_under(path, prefix) for prefix in self.include):
            return "not_included"
        return None

    def accept(self, url: str, *, sitemap: bool = False) -> bool:
        """Count candidate occurrences, keeping child maps separate from pages."""
        if reason := self._reason(url):
            counter = self.omitted_maps if sitemap else self.omitted
            counter[reason] += 1
            return False
        return True

    def require(self, url: str) -> None:
        if self._reason(url):
            raise CrawlerNetworkError("Destination outside the requested crawl path scope.",
                                      code="redirect_out_of_scope")

    def check_cache(self, page: dict) -> None:
        self.require(page.get("url"))
        self.require(page.get("final_url"))
        if "response_url" in (source := page.get("devdocs") or {}):
            self.require(source["response_url"])
        # An old capture may have refreshed through an excluded intermediate page.
        for step in page.get("navigation", []):
            self.require(step.get("from"))
            self.require(step.get("to"))
