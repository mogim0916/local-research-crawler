"""Compatibility with Yahoo's section-based organic results in DDGS 9.x."""

from __future__ import annotations

import re
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import islice
from urllib.parse import unquote, urlsplit

from lxml.etree import LxmlError

from .network import normalize_url

_REDIRECT = re.compile(
    r"https://rd?\.search\.yahoo\.com/(?!\.{1,2}/)[A-Za-z0-9_.~=;-]+"
    r"/RV=2/RE=[0-9]+/RO=[0-9]+/RU="
    r"(https?%3[Aa]%2[Ff]%2[Ff](?:[A-Za-z0-9_.~!*'()-]|%[0-9A-Fa-f]{2})+)"
    r"/RK=[0-9]+/RS=[A-Za-z0-9_.=-]+"
)


@dataclass
class _Result:
    # DDGS TextResult unquotes on *every* href assignment, including after
    # Yahoo.post_extract_results. Keep the single-decoded URL byte-for-byte.
    title: str
    href: str
    body: str


def _target(href: str) -> str | None:
    match = _REDIRECT.fullmatch(href) if len(href) <= 3 * 8192 + 2048 else None
    if not match:
        return None
    try:
        url = unquote(match[1], errors="strict")
        # Yahoo would interpret another literal /RU= as a second redirect.
        if "/RU=" in url or re.search(r"[\s\\]|%(?![0-9a-fA-F]{2})", url):
            return None
        parsed = urlsplit(normalize_url(url))
    except ValueError:
        return None
    host = (parsed.hostname or "").rstrip(".")
    if host in {"r.search.yahoo.com", "rd.search.yahoo.com"}:
        return None
    if host in {"bing.com", "www.bing.com"} and parsed.path.lower() == "/aclick":
        return None
    return url


def _classes(node):
    return set(node.get("class", "").split())


def _excluded(node):
    return (
        node.tag in {"aside", "template", "noscript", "form"}
        or "hidden" in node.attrib
        or node.get("aria-hidden", "").lower() == "true"
        or "sponsored" in node.get("rel", "").lower().split()
        or bool(_classes(node) & {"ad", "ads", "sponsored", "s-ad", "s-ads"})
    )


def _cards(parent, *, in_card=False, in_block=False):
    for item in parent.iterchildren("section", "div"):
        classes = _classes(item)
        if _excluded(item):
            continue
        if item.tag == "section" and {"dd", "algo", "s-algo"} <= classes:
            yield item
            yield from _cards(item, in_card=True)
        elif (in_card and item.tag == "div" and "grp" in classes
              and classes & {"grp-talgo-ext", "grp-thumbnail-section"}):
            # A following organic section can sit beside the description
            # or thumbnail. Never interpret the image or snippet as a card.
            yield from _cards(item)
        elif (item.tag == "section" and {"dd", "s-dd"} <= classes
              or in_block and item.tag == "div" and "grp" in classes):
            # Yahoo never closes its block of related searches: the organic
            # sections after it are inside. Its own entries are no sections.
            yield from _cards(item, in_block=True)


def _one(node, *path):
    """Follow direct children only, rejecting ambiguous matches."""
    for tag, name in path:
        matches = [child for child in node.iterchildren(tag) if name in _classes(child)]
        if len(matches) != 1 or _excluded(matches[0]):
            return None
        node = matches[0]
    return node


def _inline(node, *, title=False):
    yield node.text or ""
    for index, child in enumerate(node):
        # Only the leading site badge belongs to the provider. Ordinary
        # spans often carry the full qualifier, number or negation.
        badge = (title and index == 0 and child.tag == "span"
                 and {"d-ib", "p-abs"} <= _classes(child) and child.find("span") is not None)
        if child.tag == "br":
            yield " "
        elif (not badge and child.tag in {"b", "em", "strong", "mark", "i", "span", "small", "u", "code"}
              and not _excluded(child)):
            yield from _inline(child)
        yield child.tail or ""


def _mobile(tree) -> list[_Result]:
    center = next(
        (s for s in tree.iter("section") if {"reg", "searchCenterMiddle"} <= _classes(s)), None
    )
    if center is None or _excluded(center) or any(_excluded(n) for n in center.iterancestors()):
        return []
    rows = []
    for card in islice(_cards(center), 60):
        link = _one(
            card, ("div", "grp-talgo"), ("div", "compTitle"), ("h3", "title"), ("a", "s-title")
        )
        if link is None or not (url := _target(link.get("href", ""))):
            continue
        title = " ".join("".join(_inline(link, title=True)).split())[:1000]
        if not title:
            continue
        desc = _one(card, ("div", "grp-talgo-ext"), ("div", "compText"), ("p", "s-desc"))
        body = " ".join("".join(_inline(desc)).split())[:2000] if desc is not None else ""
        rows.append(_Result(title, url, body))
    return rows


def _new_yahoo(client):
    """Fail closed if the optional DDGS engine/cache API differs."""
    try:
        # ddgs.DDGS may still refer to the lazy constructor proxy.
        from ddgs.ddgs import DDGS, ENGINES
        from ddgs.engines.yahoo import Yahoo

        if type(client) is not DDGS or ENGINES.get("text", {}).get("yahoo") is not Yahoo:
            return None
        cache = vars(client).get("_engines_cache")
        if Yahoo.disabled or not isinstance(cache, dict) or cache:
            return None
        (engine,) = client._get_engines("text", "yahoo")
        if type(engine) is not Yahoo or cache.get(Yahoo) is not engine:
            return None
        if "extract_results" in vars(engine) or not all(
            callable(method)
            for method in (engine.extract_results, engine.extract_tree, engine.post_extract_results)
        ):
            return None
        return engine
    except (ImportError, AttributeError, KeyError, RuntimeError, TypeError, ValueError):
        return None


def _temporary_error(tree):
    for heading in tree.iter("h2"):
        parent = heading.getparent()
        if (parent is not None and parent.tag == "div" and "zrp_yst" in _classes(parent)
                and "zrpmsg" in _classes(heading)
                and (heading.text or "").strip().startswith("We had temporary problems searching for web pages.")
                and not _excluded(heading) and not any(_excluded(p) for p in heading.iterancestors())):
            return True
    return False


@contextmanager
def yahoo_mobile_layout(client, max_bytes: int, *, observed: dict | None = None):
    """Offer a single extra parse of the same successful response, never a retry."""
    engine = _new_yahoo(client) if client is not None else None
    if engine is None:
        yield
        return

    def extract_once(*args, **kwargs):
        del engine.extract_results
        rows = engine.extract_results(*args, **kwargs)
        text = args[0] if args else kwargs.get("html_text")
        if rows or not isinstance(rows, list) or not isinstance(text, str):
            return rows
        try:
            if (
                len(text) <= max_bytes
                and ("searchCenterMiddle" in text or "zrpmsg" in text)
                and len(text.encode()) <= max_bytes
            ):
                tree = engine.extract_tree(text)
                if "zrpmsg" in text and _temporary_error(tree):
                    if observed is not None:
                        observed["yahoo_temporary_error"] = True
                    return rows
                extra = _mobile(tree)
                if observed is not None and extra:
                    observed["yahoo_section_candidates"] = len(extra)
                return extra or rows
        except (AttributeError, LxmlError, RuntimeError, TypeError, ValueError):
            pass
        return rows

    engine.extract_results = extract_once
    try:
        yield
    finally:
        # Timeouts, non-200 responses and skipped engines never call extract_once.
        vars(engine).pop("extract_results", None)
