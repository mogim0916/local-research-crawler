"""Optional, unread document leads from the exact static HTML capture."""

import hashlib
from itertools import islice
import re
from urllib.parse import unquote, urljoin, urlsplit

from .html_visibility import _body_visible, _prune_static_html
from .network import normalize_url
from .page_source import ParsedPage
from .site_navigation import NavigationScope

MAX_HTML_BYTES = 2 * 1024 * 1024
_EXTENSION = re.compile(r"\.(pdf|docx|hwpx|epub)$", re.I)
_PRIVATE = re.compile(
    r"(?:^|[\W_])(?:log[-_ ]?in|sign[-_ ]?in|auth|oauth|private|session|token|signature|signed|\ub85c\uadf8\uc778)(?:$|[\W_])",
    re.I,
)


def has_document_link(page):
    return any(isinstance(link, str) and _EXTENSION.search(link) for link in page.get("links") or [])


def _document_url(base, href):
    # Inspect the original href before normalization drops tracking keys and fragments.
    if not _EXTENSION.search(href) or len(href) > 1024 or re.search(r"[?#\\\x00-\x1f]", href):
        return None
    try:
        target = normalize_url(urljoin(base, href))
        parsed = urlsplit(target)
        if parsed.netloc != urlsplit(base).netloc or parsed.scheme != urlsplit(base).scheme:
            return None
        path = unquote(parsed.path, errors="strict")
    except ValueError:
        return None
    if (len(target) > 1024 or not _EXTENSION.search(parsed.path) or _PRIVATE.search(path)
            or re.search(r"[^\w. /()-]", path) or ".." in path.split("/")):
        return None
    return target


def document_links(page, raw, content_type, *, parsed: ParsedPage | None = None):
    """Recheck authored anchors. Resource labels can include unrelated table cells."""
    base = page["final_url"]
    host = urlsplit(base).hostname or ""
    if (not raw or len(raw) > MAX_HTML_BYTES or hashlib.sha256(raw).hexdigest() != page["devdocs"]["raw_sha256"]
            or not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", host)
            or _PRIVATE.search(unquote(urlsplit(base).path)) or host.endswith((".localhost", ".local", ".internal", ".lan", ".home", ".arpa"))):
        return []
    source = parsed or ParsedPage(raw, base, content_type)
    if source.encoding.get("name") != page.get("encoding", {}).get("name"):
        return []
    if source.root is None or source.root.find(".//base[@href]") is not None:
        return []
    tree = source.copy() if parsed else source.root
    _prune_static_html(tree)
    body = tree.find(".//main")
    if body is None:
        body = tree.find(".//article")
    if body is None:
        body = tree.find("body")
    if body is None:
        return []
    nav = NavigationScope()
    extracted = {link for link in page["links"] if isinstance(link, str)}
    found = []
    for anchor in islice(body.iter("a"), 512):
        target = _document_url(base, anchor.get("href", "").strip())
        if not target or target not in extracted:
            continue
        ancestors = list(anchor.iterancestors())
        if (not _body_visible(anchor) or not nav.allows(anchor)
                or any(node.tag in {"header", "aside", "form", "button", "svg", "iframe", "pre", "code"}
                       or any(key.startswith("on") for key in node.attrib)
                       for node in [anchor, *ancestors])):
            continue
        label = nav.label(anchor)
        if not label or len(label) > 160 or _PRIVATE.search(label) or re.search(r"[?@]", label):
            continue
        extracted.remove(target)
        found.append({"url": target, "link_text": label, "format_hint": target.rsplit(".", 1)[1].lower(),
                      "discovery_basis": "static_html_anchor_href", "content_read": False,
                      "notice": "Unread document link. Do not cite its contents before reading it."})
        if len(found) == 12:
            break
    return found
