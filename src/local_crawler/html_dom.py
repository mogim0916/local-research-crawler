"""Small helpers and shared limits for reading HTML trees. Nothing here decides what a page's text is."""

from __future__ import annotations

import re

from lxml import html as lxml_html

from .errors import CrawlerError
from .urls import absolute_url

MAX_RESOURCES = 200
MAX_IMAGES = 100
MAX_LINKS = 1000
_IMAGE_SOURCE_ATTRS = ("src", "data-src", "data-original", "data-original-src")
_SPACE = re.compile(r"\s+")
_TEX = re.compile(r"\\\(.*?\\\)|\\\[.*?\\\]|\$\$.*?\$\$|(?<![\\\w])\$[^\n$]{1,2000}\$(?!\w)", re.S)
_HEADING_TAG = re.compile(r"h[1-6]")
_HEADING_INLINE = {"a", "b", "em", "i", "small", "span", "strong"}
_BODY_HEADING = "self::h1 or self::h2 or self::h3 or self::h4 or self::h5 or self::h6"
_TABLE_PARTS = {"td", "th", "tr", "thead", "tbody", "tfoot"}
_TABLE_ELEMENTS = _TABLE_PARTS | {"table", "caption"}
_ARTICLE_BODY_CLASSES = {"article-body", "bodycopy", "entry-content"}
_DISCLOSURE_ATTRIBUTE = "data-local-crawler-disclosure"
_DISCLOSURE_START = "<!-- local-crawler: public HTML details; collapsed_by_default -->"
_DISCLOSURE_END = "<!-- local-crawler: end public HTML details -->"


class ExtractionError(CrawlerError):
    """A recognized interstitial or unsupported HTML document."""


def _text(node) -> str:
    return _SPACE.sub(" ", node.text_content()).strip()


def _classes(name: str) -> str:
    return f"contains(concat(' ', normalize-space(@class), ' '), ' {name} ')"


def _first(nodes):
    return nodes[0] if nodes else None


_REGION_NOISE = {"a", "button", "footer", "nav", "noscript", "option", "script", "style", "template", "textarea"}
_REGION_PROSE = 200
_LINK_TARGET = re.compile(r"\]\([^()\s]*(?:\([^()\s]*\)[^()\s]*)*\)")


# Set by html_state on what a visible control opens; a stylesheet that hides it does not count.
OPENED = "data-local-crawler-opened"
# Set by html_state on a button whose words are text: "title" of what it opens, or a "card" of its own.
SPEAKS = "data-local-crawler-speaks"
MOTION_MARKS = ("data-aos", "data-w-id", "data-framer-appear-id", "data-animate", "data-animation", "data-sal",
                "data-reveal", "data-motion")


def _prose_size(node, *, links: bool = False) -> int:
    """Visible-looking characters outside controls and scripts, and outside links unless asked."""
    size, stack = 0, [node]
    while stack:
        current = stack.pop()
        if isinstance(current.tag, str) and (current.tag not in _REGION_NOISE or links and current.tag == "a"):
            size += len((current.text or "").strip())
            for child in current:
                size += len((child.tail or "").strip())
                stack.append(child)
    return size


def _carries_on(article) -> bool:
    """A further part of a long story is long itself and has no headline; the next story has its own."""
    return _prose_size(article) >= 2 * _REGION_PROSE and not article.xpath(".//h1|.//h2|.//h3")


def _plain_size(markdown: str) -> int:
    """Characters a reader sees, without link targets."""
    return len(_LINK_TARGET.sub("]", markdown))


_RECOVERY_BLOCK_TAGS = {"div", "section", "article", "main", "aside", "td", "th", "li", "blockquote"}
_RECOVERY_ANCHOR = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:-]{0,179}")
_TEXT_UNITS = {
    "p", "li", "dt", "dd", "h1", "h2", "h3", "h4", "h5", "h6", "figcaption", "caption",
    "td", "th", "pre", "summary",
}
_FLOW_BLOCKS = _TEXT_UNITS | _TABLE_PARTS | {
    "address", "article", "aside", "blockquote", "body", "details", "div", "dl", "figure", "footer",
    "form", "header", "hr", "main", "nav", "ol", "section", "table", "ul",
}


def _empty_table_part(node):
    # Preserve even a blank intervening row. A preceding rowspan must end
    # at the same source position, not at the next public row.
    node.text = ""
    for attr in set(node.attrib) - {"colspan", "rowspan"}:
        del node.attrib[attr]
    for child in list(node):
        if child.tag in _TABLE_PARTS and node.tag not in {"th", "td"}:
            child.tail = None
            _empty_table_part(child)
        else:
            node.remove(child)


def _suppress_ordinals(ordered):
    ordered.tag = "ul"
    for attr in ("type", "start", "reversed"):
        ordered.attrib.pop(attr, None)
    for item in ordered.iterchildren("li"):
        item.attrib.pop("value", None)


def _absolute_url(raw: str, base: str, *, fragment: bool = False) -> str | None:
    return absolute_url(raw, base, keep_fragment=fragment)


_FORM_TEXT_SKIP = frozenset({"script", "style", "noscript", "nav", "footer", "select", "textarea", "button"})


def _text_outside(node, skip):
    """Yield text in document order. An XPath with ancestor tests takes quadratic time on long pages."""
    if node is None or any(parent.tag in skip for parent in (node, *node.iterancestors())):
        return
    stack = [(node, False)]
    while stack:
        current, after = stack.pop()
        if after:
            if current.tail:
                yield current.tail
            continue
        if current is not node:
            stack.append((current, True))
        if isinstance(current.tag, str) and current.tag not in skip:
            if current.text:
                yield current.text
            stack.extend((child, False) for child in reversed(current))


def _form_visible_text(node) -> str:
    return _SPACE.sub(" ", " ".join(_text_outside(node, _FORM_TEXT_SKIP))).strip()


def _login_marker(node) -> bool:
    markers = " ".join(node.get(key, "") for key in ("role", "id", "class", "name", "action", "aria-label"))
    return bool(re.search(r"(?<![a-z])(?:log[-_]?in|sign[-_]?in)"
                          r"(?:form|box|area|wrap|panel)?(?:$|[^a-z])|로그인", markers, re.I))


def _login_form(node) -> bool:
    return bool(node.xpath('.//input[translate(@type,"PASSWORD","password")="password"]')) or _login_marker(node)


def _search_or_login_form(node) -> bool:
    markers = " ".join(node.get(key, "") for key in ("role", "id", "class", "name", "action"))
    return bool(_login_form(node) or node.xpath('.//input[translate(@type,"SEARCH","search")="search"]')
                or re.search(r"(?<![a-z])search(?:form|box|area|wrap|panel)?(?:$|[^a-z])|검색", markers, re.I))


def _drop(node) -> None:
    if node.getparent() is not None:
        node.drop_tree()


_RECOVERED_HTML_ATTRS = {
    "a": {"href", "title", "name"}, "ol": {"type", "start", "reversed"}, "li": {"value"},
    "details": {"open"},
    "img": {"src", "alt", "title"}, "th": {"colspan", "rowspan", "scope", "headers"},
    "td": {"colspan", "rowspan", "headers"},
}
_RECOVERED_HTML_TAGS = {
    "a", "abbr", "b", "blockquote", "br", "caption", "cite", "code", "dd", "details", "div", "dl", "dt",
    "em", "h1", "h2", "h3", "h4", "h5", "h6", "i", "img", "li", "ol", "p", "pre", "q",
    "s", "small", "span", "strong", "sub", "summary", "sup", "table", "tbody", "td", "tfoot", "th",
    "thead", "tr", "ul", "figure", "figcaption", "hr", "kbd", "del", "ins", "mark", "samp", "var",
}


def _recovered_html(node):
    # Retain the semantic structure while excluding source layout and active
    # markup. HTML is needed for alphabetic list markers and merged cells.
    for child in list(node.iter()):
        if not isinstance(child.tag, str) or child.tag in {"svg", "iframe", "audio", "video", "picture"}:
            _drop(child)
            continue
        if child.tag not in _RECOVERED_HTML_TAGS:
            child.drop_tag()
            continue
        allowed = _RECOVERED_HTML_ATTRS.get(child.tag, set())
        for attribute in list(child.attrib):
            if attribute in {"href", "src"} and not child.get(attribute).startswith(("http://", "https://")):
                del child.attrib[attribute]
            elif attribute in {"id", "name"} and not _RECOVERY_ANCHOR.fullmatch(child.get(attribute)):
                del child.attrib[attribute]
            elif attribute != "id" and attribute not in allowed:
                del child.attrib[attribute]
    value = lxml_html.tostring(node, encoding="unicode", with_tail=False)
    # A blank physical line ends an HTML block in CommonMark. The equivalent
    # character references preserve newlines in preformatted source examples.
    return re.sub(r"\r?\n[ \t]*\r?\n", "&#10;&#10;", value)


_HEADING_LEVELS = {f"h{level}": level for level in range(1, 7)}


def _heading_level(node, tag) -> int:
    if level := _HEADING_LEVELS.get(tag):
        return level
    if node.get("role") == "heading":
        level = node.get("aria-level", "")
        if level in {"1", "2", "3", "4", "5", "6"}:
            return int(level)
    return 0
