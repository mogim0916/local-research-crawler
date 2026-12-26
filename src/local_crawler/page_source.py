"""One downloaded HTML page, decoded and parsed once and read by everyone."""

from __future__ import annotations

import copy
import threading
from functools import cached_property
from urllib.parse import urljoin

from lxml import html

from .document_types import document_suffix, reject_unsupported_binary
from .html_encoding import decode_html
from .html_state import parse_page
from .urls import normalize_url


class ParsedPage:
    """Lazy and thread safe. `root` shows the page as its visitor gets it. It is shared and never changed: a reader
    that prunes takes `copy()`."""

    def __init__(self, raw: bytes, url: str, content_type: str = ""):
        self.raw, self.url, self.content_type = raw, url, content_type
        self._lock = threading.RLock()

    @cached_property
    def _decoding(self) -> tuple[str, dict, list[str]]:
        return decode_html(self.raw, self.url, self.content_type)

    def _decoded(self) -> tuple[str, dict, list[str]]:
        with self._lock:
            return self._decoding

    @property
    def text(self) -> str:
        """Raises ValueError for binary or document bytes."""
        return self._decoded()[0]

    @property
    def encoding(self) -> dict:
        return self._decoded()[1]

    @property
    def warnings(self) -> list[str]:
        return self._decoded()[2]

    @cached_property
    def _tree(self) -> html.HtmlElement | None:
        if not isinstance(self.raw, bytes) or not self.raw:
            return None
        try:
            # Refuse on the bytes alone, so that the decoder never sees a binary download. A .pdf-shaped
            # address can still serve an HTML page; recognized documents are left to their parsers.
            reject_unsupported_binary(self.raw, "")
            if document_suffix("", "", self.raw) is not None:
                return None
            return parse_page(self.text, xhtml="xhtml+xml" in self.content_type.lower())
        except (ValueError, TypeError, LookupError):
            return None

    @property
    def root(self) -> html.HtmlElement | None:
        """None for empty, binary or unparsable input."""
        with self._lock:
            return self._tree

    def copy(self) -> html.HtmlElement | None:
        root = self.root
        return None if root is None else copy.deepcopy(root)

    @property
    def base_url(self) -> str:
        """The first <base href> if it is a usable web address, else the page's own address."""
        root = self.root
        href = "" if root is None else next((node.get("href") for node in root.iter("base") if node.get("href")), "")
        href = href.strip()
        if not href or href.startswith("#") or len(href) > 8192:
            return self.url
        try:
            return normalize_url(urljoin(self.url, href))
        except ValueError:
            return self.url


def parse_html_tree(raw: bytes, url: str, *, content_type: str = "") -> html.HtmlElement | None:
    """Decode HTML consistently with extraction; never decompress binary input."""
    return ParsedPage(raw, url, content_type).root


def own_tree(page: ParsedPage | None, raw: bytes, url: str, content_type: str = "") -> html.HtmlElement | None:
    """A tree the caller may change: a copy of the shared page, or else a parse nobody else holds."""
    return page.copy() if page is not None else ParsedPage(raw, url, content_type).root
