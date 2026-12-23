"""Strict, lossless Markdown representations; no MDX execution or HTML repair."""

from __future__ import annotations

import re
from urllib.parse import urljoin

from .site_navigation import navigation_tree
from .errors import CrawlerError
from .network import normalize_url, url_in_scope

MARKDOWN_MIMES = frozenset({"text/markdown", "text/x-markdown", "text/plain"})


def parse_markdown_source(content: bytes, content_type: str, url: str) -> dict:
    """Decode strict UTF-8, removing only an optional BOM; retain every other character.

    ``text/plain`` is accepted only after a caller has established an alternate
    Markdown signal. This function alone is not a document-type classifier.
    """
    if content_type.split(";", 1)[0].strip().lower() not in MARKDOWN_MIMES:
        raise CrawlerError("markdown_unsupported_mime", code="unsupported")
    try:
        text = content.decode("utf-8-sig", errors="strict")
    except UnicodeError:
        raise CrawlerError("markdown_invalid_utf8", code="decode_error") from None
    if not text.strip() or "\x00" in text:
        raise CrawlerError("markdown_empty_or_binary", code="unsupported")
    if re.search(r"(?is)^\s*(?:<!doctype\s+html|<html\b|<head\b|<body\b)", text):
        raise CrawlerError("markdown_is_html", code="unsupported")
    # A heading quoted only inside a code block is not a document heading.
    heading_text, fence = [], None
    match_fence = re.compile(r"^ {0,3}(`{3,}|~{3,})").match
    for line in text.splitlines(keepends=True):
        marker = match_fence(line)
        if fence:
            if marker and marker.group(1)[0] == fence[0] and len(marker.group(1)) >= len(fence):
                fence = None
            heading_text.append("\n")
        elif marker:
            fence = marker.group(1)
            heading_text.append("\n")
        else:
            heading_text.append(line)
    heading_text = "".join(heading_text)
    title = re.search(r"(?m)^ {0,3}#{1,6}\s+(.+?)\s*#*\s*$", heading_text)
    if title is None:
        title = re.search(r"(?m)^([^\r\n]+)\r?\n {0,3}(?:={3,}|-{3,})\s*$", heading_text)
    if title is None:
        raise CrawlerError("markdown_heading_missing", code="unsupported")
    warnings = []
    if re.search(r"(?m)^\s*</?[A-Z][A-Za-z0-9.]*\b", text):
        warnings.append("MDX component tags retained literally; components were not executed.")
    return {"url": url, "title": title.group(1), "markdown": text,
            "engine": "markdown-source", "authors": [], "published_at": None,
            "links": [], "warnings": warnings, "representation": "markdown-source"}


def markdown_alternates(url: str, scopes: list[str], *, headers=None, content_type: str = "",
                        html_content: bytes | None = None, rule: str | None = None) -> list[str]:
    """Return signalled same-scope alternates, never guess an unverified suffix."""
    candidates = []
    link = (headers or {}).get("link", "")
    for match in re.finditer(r'<([^>]+)>\s*;([^<>]+)', link):
        attrs = match.group(2)
        if (re.search(r'\brel\s*=\s*[\"\']?alternate\b', attrs, re.I)
                and re.search(r'\btype\s*=\s*[\"\']?text/(?:x-)?markdown\b', attrs, re.I)):
            candidates.append(urljoin(url, match.group(1)))
    if html_content and (root := navigation_tree(html_content, url, content_type=content_type)) is not None:
        try:
            candidates.extend(urljoin(url, node.get("href")) for node in root.xpath("//link[@href]")
                              if "alternate" in node.get("rel", "").lower().split()
                              and node.get("type", "").lower() in MARKDOWN_MIMES - {"text/plain"})
        except (ValueError, TypeError):
            pass
    if rule == "append_md" and not url.split("?", 1)[0].endswith(".md"):
        from urllib.parse import urlsplit, urlunsplit
        parts = urlsplit(url)
        candidates.append(urlunsplit(parts._replace(path=parts.path.rstrip("/") + ".md")))
    result = []
    for value in candidates:
        try:
            clean = normalize_url(value)
        except ValueError:
            continue
        if any(url_in_scope(clean, scope) for scope in scopes) and clean not in result:
            result.append(clean)
    return result
