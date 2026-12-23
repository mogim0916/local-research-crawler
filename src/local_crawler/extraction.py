"""Article extraction with explicit adapters for educational course materials.

Metadata and quality flags describe observable source markup. They do not claim
that a model has checked the meaning, equations, or pedagogical correctness.
"""

from __future__ import annotations

import base64
import binascii
import contextvars
import copy
import itertools
import json
import re
from collections import Counter
from datetime import date, datetime
from hashlib import sha1, sha256
from html import escape, unescape
from pathlib import PurePosixPath
from typing import NamedTuple
from unicodedata import category
from urllib.parse import parse_qsl, unquote, urljoin, urlsplit

from lxml import etree, html as lxml_html
import trafilatura

from .html_encoding import decode_html as _decode_html, invalid_reference_probe, mark_encoding_limits
from .network import normalize_url
from ._navigation_evidence import html_navigation_only
from .scholarly import canonical_doi
from .site_navigation import NavigationScope, embedded_from_tree, prune_navigation
from .source_public_domain_review import prepare_essay_body, select_essay_view
from .source_public_web_html import select_public_web_html
from .scholarly_landing import classify_scholarly_landing
from .source_dates import extract_source_dates
from .source_federal_register import select_federal_register
from .source_kff_news import is_kff_documentcloud_embed, select_kff_news
from .source_learning_html import clld_table_marker, learning_template, select_learning_html
from .source_research_square import is_research_square_version, select_research_square
from .source_research_square_export import is_research_square_export, select_research_square_export
from .source_sapiens import select_sapiens
from .source_scholarly_html import select_scholarly_html
from .source_springer_html import figure_caption_nodes, select_springer_html
from .structured_meta import extract_structured_metadata
from .wiki_extract import select_wiki_content

MAX_RESOURCES = 200
MAX_IMAGES = 100
MAX_LINKS = 1000
_EMBEDDED_IMAGE_MAX_BYTES = 1024 * 1024
_EMBEDDED_IMAGE_TOTAL_BYTES = 4 * _EMBEDDED_IMAGE_MAX_BYTES
_EMBEDDED_RASTER = {
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/gif": (b"GIF87a", b"GIF89a"),
}
_IMAGE_SOURCE_ATTRS = ("src", "data-src", "data-original", "data-original-src")
_SEP_FIGURE_ALT_LIMIT = 4096
_SPACE = re.compile(r"\s+")
_TEX = re.compile(r"\\\(.*?\\\)|\\\[.*?\\\]|\$\$.*?\$\$|(?<![\\\w])\$[^\n$]{1,2000}\$(?!\w)", re.S)
_HEADING_TAG = re.compile(r"h[1-6]")
_ATX_MARKER = re.compile(r"^#{1,6}(?=[ \t]+[^ \t])")
_HEADING_OTHER_BLOCK = re.compile(
    r"^(?:[>|]|(?:[-+*]|\d{1,9}[.)])[ \t]|\[[^]]+\]:|(?:[-*_][ \t]*){3,}$)",
)
_HEADING_HIDDEN_STYLE = re.compile(
    r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*(?:hidden|collapse))\b", re.I,
)
_HEADING_EXCLUDED = {
    "aside", "blockquote", "button", "code", "footer", "form", "nav", "noscript",
    "pre", "script", "style", "table", "template",
}
_HEADING_CHROME_ROLES = {
    "banner", "complementary", "contentinfo", "dialog", "menu", "navigation", "search", "toolbar",
}
_HEADING_FLOW_BOUNDARIES = {
    "blockquote", "details", "figure", "hr", "img", "ol", "pre", "table", "ul",
}
_HEADING_INLINE = {"a", "b", "em", "i", "small", "span", "strong"}
_BODY_HEADING = "self::h1 or self::h2 or self::h3 or self::h4 or self::h5 or self::h6"
_BODY_FILTER_STYLE = re.compile(r"(?:^|(?<=;))\s*filter\s*:([^;]*)", re.I)
_BODY_FILTER_IMPORTANT = re.compile(r"!\s*important\s*$", re.I)
_BODY_FILTER_SIMPLE_STYLE = re.compile(r"""(?:[^(){}\[\]'"\\]|[(][^;(){}\[\]'"\\]*[)])*""")
_BODY_BLUR = re.compile(r"\bblur\s*\(([^)]*)\)", re.I)
_BODY_ZERO_BLUR = re.compile(r"[+-]?(?:0+(?:\.0*)?|\.0+)(?:[a-z]+)?", re.I)
_BODY_EXTRA_HIDDEN_STYLE = re.compile(
    r"(?:^|;)\s*(?:content-visibility\s*:\s*hidden\b|opacity\s*:\s*0(?:\.0+)?\s*(?:[;!]|$))",
    re.I,
)
_ACCESS_RESTRICTED_CLASSES = {
    "private", "auth-only", "login-required", "requires-auth", "restricted", "locked",
    "paywall", "subscriber-only", "subscription-only",
}
_BODY_RESTRICTED_CLASSES = _ACCESS_RESTRICTED_CLASSES | {
    "blurred", "blurred-page", "blurred_page", "paywall-content", "bot-only",
}
_BODY_PROMOTIONS = {
    "ad", "ads", "ad-slot", "advertisement", "promo", "subscribe", "subscription-prompt",
    "related", "related-articles", "related-posts", "related-stories",
}
_TABLE_PARTS = {"td", "th", "tr", "thead", "tbody", "tfoot"}
_TABLE_ELEMENTS = _TABLE_PARTS | {"table", "caption"}
_PROMOTION_ELEMENTS = _TABLE_ELEMENTS | {
    "div", "section", "aside", "header", "article", "form", "p", "figure", "ul", "ol", "li", "span",
}
_ARTICLE_BODY_CLASSES = {"article-body", "bodycopy", "entry-content"}
_DISCLOSURE_ATTRIBUTE = "data-local-crawler-disclosure"
_DISCLOSURE_START = "<!-- local-crawler: public HTML details; collapsed_by_default -->"
_DISCLOSURE_END = "<!-- local-crawler: end public HTML details -->"
_BODY_CHROME_CLASSES = {
    "breadcrumb", "breadcrumbs", "skip-link", "toc", "table-of-contents", "toc-link-back",
    "pilcrow", "popup", "modal",
}
_BODY_CHROME_TAGS = {
    "base", "dialog", "embed", "footer", "link", "meta", "nav", "noscript", "object", "script",
    "style", "template", "title",
}


class ExtractionError(ValueError):
    """A recognized interstitial or unsupported HTML document."""


def _text(node) -> str:
    return _SPACE.sub(" ", node.text_content()).strip()


def _classes(name: str) -> str:
    return f"contains(concat(' ', normalize-space(@class), ' '), ' {name} ')"


def _first(nodes):
    return nodes[0] if nodes else None


def _meta_values(root, keys: set[str]) -> list[tuple[str, str]]:
    values = []
    for node in root.xpath("//head/meta[@content]"):
        key = (node.get("name") or node.get("property") or node.get("itemprop") or "").lower()
        content = _SPACE.sub(" ", node.get("content", "")).strip()
        if key in keys and content:
            values.append((key, content[:2000]))
    return values


def _explicit_date(root) -> tuple[str | None, dict | None]:
    # Deliberately exclude page modification, copyright/footer years and dates
    # guessed from URL paths. Unknown publication time stays unknown.
    candidates = _meta_values(root, {"article:published_time"})
    for node in root.xpath('//script[@type="application/ld+json"]')[:20]:
        raw = node.text or ""
        if len(raw) > 256_000:
            continue
        try:
            value = json.loads(raw)
        except (ValueError, RecursionError):
            continue
        queue = [(value, 0)]
        checked = 0
        while queue and checked < 200:
            item, depth = queue.pop(0)
            checked += 1
            if depth > 6:
                continue
            if isinstance(item, list):
                queue.extend((child, depth + 1) for child in item[:100])
            elif isinstance(item, dict):
                types = item.get("@type", [])
                types = [types] if isinstance(types, str) else types
                if (not types or any(isinstance(t, str) and t in {"Article", "NewsArticle", "BlogPosting", "ScholarlyArticle",
                                          "TechArticle", "WebPage", "Course", "LearningResource"}
                                     for t in types)) and isinstance(item.get("datePublished"), str):
                    candidates.append(("json-ld:datePublished", item["datePublished"][:200]))
                # Inspect graph/main-page objects, not author biographies or arbitrary nested dates.
                for key in ("@graph", "mainEntity", "mainEntityOfPage"):
                    if key in item:
                        queue.append((item[key], depth + 1))
    candidates.extend(_meta_values(root, {"citation_publication_date", "citation_date", "dc.date", "dcterms.date"}))
    for source, raw in candidates:
        normalized = raw.strip().replace("/", "-")
        try:
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", normalized):
                normalized = date.fromisoformat(normalized).isoformat()
            else:
                normalized = datetime.fromisoformat(normalized.replace("Z", "+00:00")).isoformat()
        except ValueError:
            continue
        return normalized, {"source": source if source.startswith("json-ld:") else f"meta:{source}",
                            "raw": raw}
    return None, None


def _publication_dates_compatible(first: str, second: str) -> bool:
    # A day-only value cannot contradict a time on that explicit source day.
    # Aware datetimes compare as instants, so +00:00 and -05:00 are not false
    # conflicts. Never invent a timezone for an unzoned source timestamp.
    if len(first) == 10 or len(second) == 10:
        return first[:10] == second[:10]
    try:
        return datetime.fromisoformat(first.replace("Z", "+00:00")) == datetime.fromisoformat(second.replace("Z", "+00:00"))
    except ValueError:
        return first == second


# Trafilatura's generic byline markers match class/id substrings, so markers
# such as Wikipedia's "authority-control" navbox become an author.
_AUTHOR_PREFIX_WORD = re.compile(r"author(?=i[stz])", re.I)


def _heuristic_author(root, author: str) -> str | None:
    """Recheck a byline guess without words like authority/authorize as markers."""
    def marked(node) -> bool:
        return isinstance(node.tag, str) and any(
            _AUTHOR_PREFIX_WORD.search(node.get(attribute, "")) for attribute in ("class", "id"))

    if not any(marked(node) for node in root.iter()):
        return author
    from trafilatura.metadata import extract_author

    if extract_author(root) != author:
        return author  # Metadata or JSON-LD supplied it, not the byline heuristic.
    clean = copy.deepcopy(root)
    for node in clean.iter():
        if marked(node):
            for attribute in ("class", "id"):
                if value := node.get(attribute):
                    node.set(attribute, _AUTHOR_PREFIX_WORD.sub("auth-", value))
    return extract_author(clean)


def _authors(root, meta) -> list[str]:
    explicit = _meta_values(root, {"citation_author"})
    if not explicit:
        explicit = _meta_values(root, {"author", "article:author", "dc.creator"})
    if explicit:
        return list(dict.fromkeys(value for _, value in explicit))[:50]
    author = _heuristic_author(root, meta.author) if meta and meta.author else None
    return [author] if author else []


def _check_interstitial(root, url: str) -> None:
    if (urlsplit(url).hostname or "").lower() == "unblock.federalregister.gov":
        # Cloud/datacenter networks are redirected here instead of to the document.
        raise ExtractionError(
            "The Federal Register redirected to its unblock page (automated access from this network "
            "is blocked); no document was extracted. Try the govinfo.gov PDF listed in fulltext_urls "
            "or another network.")
    title = _SPACE.sub(" ", " ".join(root.xpath("//title/text()"))).strip().lower()
    normalized_title = title.replace("\u2019", "'")
    visible = _text(root)[:20_000]
    body = _first(root.xpath("//body"))
    visible_body = _SPACE.sub(" ", " ".join(_text_outside(body, {"script", "style", "noscript"}))).strip()
    challenge = bool(root.xpath(
        '//*[@id="challenge-form" or starts-with(@id,"cf-chl-")'
        ' or @id="anubis_challenge" or @id="anubis_version"]'
        '|//script[contains(@src,"/cdn-cgi/challenge-platform/")'
        ' or contains(@src,"boq-recaptcha") or contains(@src,"RecaptchaChallengePageUi")]'
        '|//head/base[contains(@href,"/recaptcha/challengepage")]'
    ))
    challenge_title = any(term in normalized_title for term in (
        "just a moment", "checking your browser", "verify you are human",
        "security verification", "making sure you're not a bot",
    ))
    denied_title = title.strip(" .!…") in {"access denied", "attention required! | cloudflare"}
    if (challenge and challenge_title) or (denied_title and len(visible) < 2000):
        raise ExtractionError("Recognized bot challenge/access-denied page; no article was extracted.")
    has_password = bool(root.xpath('//input[translate(@type,"PASSWORD","password")="password"]'))
    login_title = any(term in title for term in ("sign in", "log in", "login", "로그인"))
    substantive = root.xpath("//article")
    stripped_title = normalized_title.strip(" .!…")
    exact_check_title = bool(re.fullmatch(
        r"(?:just a moment|checking your browser|verify you are human|security verification"
        r"|making sure you're not a bot)"
        r"(?:\s*[-–—|]\s*(?:recaptcha|hcaptcha|cloudflare|turnstile|anubis|ddos protection))?",
        stripped_title,
    ))
    visible_body_lower = visible_body.lower().replace("\u2019", "'")
    explicit_check_body = any(phrase in visible_body_lower for phrase in (
        "checking your browser", "verifying you are human", "verify you are human",
        "enable javascript and cookies", "enable cookies to continue",
        "making sure you're not a bot", "ensure the security of your connection",
    ))
    if (exact_check_title and explicit_check_body and len(visible_body) < 2000
            and not any(len(_text(node)) >= 300 for node in substantive)):
        raise ExtractionError("Recognized browser/human verification page; no article was extracted.")
    if has_password and login_title and not any(len(_text(node)) >= 300 for node in substantive) and sum(
            _prose_size(node) for node in root.xpath("//body//*[self::p or self::td or self::li or self::dd]"
                                                     "[not(ancestor::form) and not(.//input) and not(.//p|.//td|.//li|.//dd)]")
            if _prose_size(node) >= 40) < 400:
        raise ExtractionError("Recognized login page; authenticated content is not available.")
    # A few institutional endpoints return HTTP 200 with only an alert and
    # history.back/location assignment. Recognize this narrow executable shape;
    # prose/code examples and script strings are not navigation instructions.
    alert_navigation = re.compile(
        r'''^\s*(?:<!--\s*)?(?:window\.)?alert\s*\(\s*(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')'''
        r'''\s*\)\s*;?\s*(?:(?:window\.)?history\.(?:back|go)\s*\('''
        r'''|(?:(?:window|top|parent)\.)?location(?:\.href)?\s*=)''', re.S)
    if len(visible_body) < 100:
        for script in root.xpath('//script[not(@src)]'):
            if script.get("type", "").strip().lower() not in {
                "", "text/javascript", "application/javascript", "module",
            }:
                continue
            source = script.text or ""
            if len(source) <= 4000 and alert_navigation.search(source):
                raise ExtractionError(
                    "Recognized alert/navigation rejection page; no document body is available.")
    destination = urlsplit(url)
    saml_path = "/idp/profile/saml" in destination.path.lower() or "/sso" in destination.path.lower()
    identity_host = (destination.hostname or "").lower().startswith(("login.", "sso.", "idp."))
    if (title.startswith("web login service") and len(visible) < 3000
            and (saml_path or identity_host)
            and any(phrase in visible.lower() for phrase in ("log in", "stale request", "back button", "sign in"))):
        raise ExtractionError("Recognized SAML login/error page; the requested document is unavailable.")


def _nikl_header(root, url: str) -> dict | None:
    source = urlsplit(url)
    if (source.hostname not in {"www.korean.go.kr", "korean.go.kr"}
            or not re.fullmatch(r"/nkview/nklife/\d{4}_\d+/[^/]+\.html?", source.path)):
        return None
    body = _first(root.xpath("//body"))
    if body is None:
        return None
    titles = body.xpath('./p[@align="center"]//font[@size="4"]|./center//font[@size="5"]')
    title = _first(titles)
    if title is None or not 2 <= len(_text(title)) <= 250:
        return None
    title_block = next((parent for parent in title.iterancestors() if parent.getparent() is body), title)
    byline = None
    for candidate in body.xpath('./div[@align="right"]|./p[@align="right"]'):
        if 0 < body.index(candidate) - body.index(title_block) <= 3 and len(_text(candidate)) <= 250:
            byline = candidate
            break
    raw_byline = _text(byline) if byline is not None else ""
    author = None
    if "/" in raw_byline:
        candidate = raw_byline.split("/", 1)[0].strip()
        if re.fullmatch(r"[가-힣]{2,6}", candidate):
            author = candidate
    else:
        match = re.fullmatch(r"([가-힣]{2,6})\s+.*(?:대학교|교수|연구원|학과).*", raw_byline)
        if match:
            author = match[1]
    return {"title": _text(title), "author": author, "byline": raw_byline,
            "title_source": "NIKL legacy article centered font size 4/5 heading",
            "author_source": "NIKL legacy article adjacent right-aligned byline"}


def _prepare_nikl(body, header: dict):
    content = copy.deepcopy(body)
    for title in content.xpath('./p[@align="center"]//font[@size="4"]|./center//font[@size="5"]'):
        if _text(title) == header["title"]:
            block = next((parent for parent in title.iterancestors() if parent.getparent() is content), title)
            heading = lxml_html.Element("h1")
            heading.text, heading.tail = header["title"], block.tail
            block.getparent().replace(block, heading)
            break
    for paragraph in content.xpath('.//p[@align="center"]'):
        value = _text(paragraph)
        if (len(value) < 180 and paragraph.xpath(".//b")
                and re.match(r"^(?:[IVXLCDM]+\.|\d+\.|참\s*고\s*문\s*헌)", value)):
            heading = lxml_html.Element("h2")
            heading.text, heading.tail = value, paragraph.tail
            paragraph.getparent().replace(paragraph, heading)
    for call in content.xpath('.//sup[starts-with(@id,"sup_u")]'):
        suffix = call.get("id", "")[5:]
        if not suffix.isdigit():
            continue
        note = _first(content.xpath('.//div[@id="sup_d' + suffix + '"]'))
        if note is None:
            continue
        label = _text(call)
        for child in list(call):
            call.remove(child)
        call.text = None
        link = lxml_html.Element("a", href="#sup_d" + suffix)
        link.set("data-local-footnote-call", "true")
        link.text = label
        call.append(link)
        # A one-cell table is the source popup's container, not a data table.
        # Preserve actual multi-cell/nested tables if a different note uses one.
        for table in list(note.xpath(".//table")):
            if len(table.xpath(".//tr")) == 1 and len(table.xpath(".//td|.//th")) == 1:
                for wrapper in reversed(list(table.iter())):
                    if wrapper.tag in {"table", "tbody", "tr", "td", "th"}:
                        wrapper.drop_tag()
        note.attrib.pop("style", None)
        note.tag = "blockquote"
        marker = lxml_html.Element("a", id="sup_d" + suffix)
        marker.set("data-local-footnote-target", "true")
        heading = lxml_html.Element("p")
        heading.text = "주석 " + label
        note.insert(0, heading)
        note.insert(0, marker)
    # Several old articles omit closing </dd>; lxml nests their bibliography
    # items. Restore sibling entries in observed order without changing text.
    for definition_list in content.xpath(".//dl"):
        for item in list(definition_list.xpath(".//dd")):
            if item.getparent() is not None and item.getparent().tag == "dd":
                definition_list.append(item)
    return content


_EXCELSIOR_PRINT_PROMPT = (
    "After completing this activity, you may download or print a completion report that summarizes your results. "
    "To save a PDF copy of the report, click below and follow instructions for your browser."
)
_EXCELSIOR_PRINT_TABS = {"Edge", "Firefox", "Google Chrome", "Internet Explorer", "Safari"}


def _excelsior_lesson_entry(root, content, source_article, url: str):
    """Bind an Excelsior WordPress lesson entry to its captured page identity."""
    source = urlsplit(url)
    if (source.scheme != "https" or source.netloc != "owl.excelsior.edu" or source.query or source.fragment
            or not re.fullmatch(r"/(?:[a-z0-9-]+/)*[a-z0-9-]+/?", source.path)):
        return None
    canonicals = root.xpath('//head/link[@rel="canonical"]/@href')
    expected = "https://owl.excelsior.edu" + source.path.rstrip("/")
    if len(canonicals) != 1 or canonicals[0].rstrip("/") != expected:
        return None
    if (source_article.tag != "article"
            or not {"type-page", "status-publish"}.issubset(source_article.get("class", "").split())
            or not source_article.xpath('parent::div[' + _classes("hu-pad") + ']/parent::main[@id="content"]')):
        return None
    entries = content.xpath('./div[' + _classes("entry") + ' and ' + _classes("themeform") + ']')
    return entries[0] if len(entries) == 1 else None


def _excelsior_h5p_ids(entry) -> list[str]:
    return list(dict.fromkeys(
        iframe.get("data-content-id")
        for iframe in entry.xpath('./div[' + _classes("h5p-iframe-wrapper") + ']/iframe['
                                  + _classes("h5p-iframe") + ' and @src="about:blank"]')
        if re.fullmatch(r"[0-9]+", iframe.get("data-content-id", ""))
        and iframe.get("id") == "h5p-iframe-" + iframe.get("data-content-id")
    ))


def _clean_excelsior_grammar(entry, url: str) -> bool:
    """Remove a verified grammar printing widget while keeping the transcript."""
    if not re.fullmatch(r"/grammar-essentials/(?:[a-z0-9-]+/){1,2}[a-z0-9-]+/?", urlsplit(url).path):
        return False
    transcript = entry.xpath('./div[' + _classes("su-spoiler") + '][./div['
                             + _classes("su-spoiler-title") + ' and normalize-space(.)="Transcript"]]/div['
                             + _classes("su-spoiler-content") + '][.//p[normalize-space()]]')
    if len(transcript) != 1:
        return False
    panels = entry.xpath('./div[' + _classes("su-spoiler") + '][./div['
                         + _classes("su-spoiler-title") + ' and normalize-space(.)="Printing and Download Instructions"]]')
    if len(panels) == 1:
        panel = panels[0]
        tabs = panel.xpath('./div[' + _classes("su-spoiler-content") + ']/div['
                           + _classes("su-tabs") + ']/div[' + _classes("su-tabs-nav") + ']/span')
        if len(tabs) == len(_EXCELSIOR_PRINT_TABS) and {_text(tab) for tab in tabs} == _EXCELSIOR_PRINT_TABS:
            prompt = panel.getprevious()
            if prompt is not None and prompt.tag == "p" and not len(prompt) and _text(prompt) == _EXCELSIOR_PRINT_PROMPT:
                prompt.drop_tree()
            panel.drop_tree()
            return True
    return False


def _prepare_excelsior_lesson_paragraphs(entry) -> None:
    for reference in entry.xpath('.//div[' + _classes("style-apa-mla-reference") + ']'
                                 '[em][not(ancestor::pre or ancestor::code)]'
                                 '[not(.//div or .//p or .//ul or .//ol or .//table or .//figure)]'):
        if (reference.text or "").strip():
            # A div with an inline bibliography paragraph can lose its leading text.
            reference.tag = "p"
    for label in entry.xpath('.//div[' + _classes("teal-example") + '][not(ancestor::pre or ancestor::code)]'
                             '/div[' + _classes("example") + ']/strong[not(*) and normalize-space()]'):
        example = label.getparent()
        following = label.getnext()
        label_text = label.text or ""
        prose = label.tail or ""
        if (label.getprevious() is None and not (example.text or "").strip()
                and label_text.strip() and prose.strip()
                and (label_text[-1].isspace() or prose[0].isspace())
                and (following is None or following.tag in {"ul", "ol"})):
            # The single paragraph keeps the authored separator on either
            # side of the label boundary, including nonbreaking spaces.
            intro = lxml_html.Element("p")
            example.insert(0, intro)
            intro.append(label)


def _excelsior_h5p_sources(root, content_ids: list[str]) -> list[dict]:
    """Identify saved H5P payload strings without reading their activity content."""
    prefix = "H5PIntegration = "
    locator = '//script[not(@src) and starts-with(normalize-space(.), "H5PIntegration =")]'
    scripts = root.xpath(locator)
    if len(scripts) != 1:
        return []
    script = (scripts[0].text or "").strip()
    if len(script) > 512_000 or not script.startswith(prefix) or not script.endswith(";"):
        return []
    try:
        integration = json.loads(script[len(prefix):-1])
    except (ValueError, RecursionError):
        return []
    contents = integration.get("contents") if isinstance(integration, dict) else None
    if not isinstance(contents, dict):
        return []
    found = []
    for content_id in content_ids:
        key = "cid-" + content_id
        item = contents.get(key)
        payload = item.get("jsonContent") if isinstance(item, dict) else None
        if not isinstance(payload, str) or not payload.strip():
            continue
        try:
            utf8 = payload.encode("utf-8")
        except UnicodeEncodeError:
            continue
        found.append({
            "content_id": content_id, "script_xpath": locator,
            "source_field": f"H5PIntegration.contents[{key!r}].jsonContent",
            "source_value_type": "string", "characters": len(payload), "utf8_bytes": len(utf8),
            "utf8_sha256": sha256(utf8).hexdigest(), "status": "embedded_source_present_but_unread",
        })
    return found


def _rmit_lesson_body(root, url: str):
    parts = urlsplit(url)
    path = parts.path.rstrip("/")
    if parts.hostname != "learninglab.rmit.edu.au" or path not in {
        "/referencing/quoting", "/writing-fundamentals/writing-paragraphs/usage-linking-words",
        "/writing-fundamentals/writing-sentences/sentence-length",
    }:
        return None
    canonical = root.xpath('/html/head/link[@rel="canonical"]/@href')
    if len(canonical) != 1 or canonical[0].rstrip("/") != "https://learninglab.rmit.edu.au" + path:
        return None
    columns = root.xpath('//main[@id="theme-main"]/div[@id="page-content"]/div/div['
                         + _classes("col-xl-8") + '][a[@id="main-content"]][h1][p[' + _classes("lead") + ']]')
    if len(columns) != 1:
        return None
    body = copy.deepcopy(columns[0])
    linking = path.endswith("/usage-linking-words")
    sentence_length = path.endswith("/sentence-length")
    if linking:
        headings = body.xpath('./div/h2[@id="head-common-linking-words-and-phrases-1"]'
                             '/button[@aria-controls="body-common-linking-words-and-phrases-1"]')
        cards = body.xpath('./div/div[@id="body-common-linking-words-and-phrases-1"]'
                           '[@aria-labelledby="head-common-linking-words-and-phrases-1"]'
                           '//div[' + _classes("card-body") + '][h3][ul/li]')
        if len(headings) != 1 or not cards:
            return None
        headings[0].drop_tag()  # The button contains the actual lesson section title.
        highlight_regions = body.xpath('./blockquote/p')
    elif sentence_length:
        highlight_regions = body.xpath('./div[' + _classes("highlight-text") + '][div[' + _classes("key")
                                       + ']/ul/li]/div[' + _classes("content") + ']')
        if len(highlight_regions) != 1 or not _text(highlight_regions[0]):
            return None
        highlight_regions[0].tag = "p"  # The source stores the example as one text block.
        for intro in body.xpath('./p[' + _classes("visually-hidden") + ']'):
            if _text(intro).startswith("Screen reader users, this text uses visual highlights"):
                intro.drop_tree()
    elif body.xpath('./h2[normalize-space(.)="How to insert a direct quote"]/following-sibling::*[2][self::ol][li]'):
        highlight_regions = []
    else:
        return None
    for region in highlight_regions:
        for highlight in region.xpath('.//span[' + _classes("highlight-1") + ' or ' + _classes("highlight-2") + ']'):
            for cue in highlight.xpath('./span[' + _classes("visually-hidden") + ']'):
                if _text(cue) in {"Screen reader users, this is a linking word.",
                                  "Screen reader users, this is a combined sentence.",
                                  "Screen reader users, this is a short sentence."}:
                    badge = cue.getprevious()
                    if badge is not None and badge.tag == "sup" and badge.get("aria-hidden") == "true":
                        if sentence_length and _text(badge) in {"1", "2"}:
                            badge.tag, badge.text = "span", " [" + _text(badge) + "]"
                        elif linking and _text(badge) == "1":
                            badge.drop_tree()
                    cue.drop_tree()
            highlight.tag = "strong"
    for node in body.xpath('./div[@id="additional-info"]/div[@id="embedModal" or '
                           + _classes("keyword-embed-contain") + ']|./div[@id="additional-info"]/hr'):
        node.drop_tree()
    for card in body.xpath('./div[@id="additional-info"]/blockquote[' + _classes("complex") + ']'
                           '/a[@href][div[h3]][not(.//a)]'):
        # A multi-block HTML link cannot be serialized as one Markdown link.
        heading = card.xpath('./div/h3')[0]
        link = lxml_html.Element("a", href=card.get("href"))
        link.text, heading.text = heading.text, None
        for node in list(heading):
            link.append(node)
        heading.append(link)
        card.drop_tag()
    return body


def _purdue_owl_lesson_body(root, url: str):
    """Select the observed static lesson, without OWL's nested layout articles."""
    parts = urlsplit(url)
    if (parts.hostname != "owl.purdue.edu"
            or not re.fullmatch(r"/owl/(?:[^/.]+/)*[^/.]+\.html", parts.path)
            or PurePosixPath(parts.path).name.lower() == "index.html"):
        return None
    articles = root.xpath('//main[@id="main"]/section[' + _classes("content__content") + ']'
                          '/article[' + _classes("row") + ']/article[@id="content__main"]'
                          '[@role="main"][' + _classes("content__main") + ']')
    if len(articles) != 1:
        return None
    headings = articles[0].xpath('./h1[@id="main-heading"]')
    lessons = articles[0].xpath('./section[' + _classes("content__group") + ']'
                                '[' + _classes("printarea") + ']')
    if (len(headings) != 1 or not _text(headings[0]) or len(lessons) != 1
            or not any(_text(paragraph) for paragraph in lessons[0].xpath('./p'))):
        return None
    # The siblings are breadcrumbs and print branding/legal information, while
    # the authored explanation, handout links and video live in this section.
    body = lxml_html.Element("section")
    body.append(copy.deepcopy(headings[0]))
    body.append(copy.deepcopy(lessons[0]))
    return body


_REGION_NOISE = {"a", "button", "footer", "nav", "noscript", "option", "script", "style", "template", "textarea"}
_REGION_PROSE = 200
_REGION_CANDIDATES = 200
_LINK_TARGET = re.compile(r"\]\([^()\s]*(?:\([^()\s]*\)[^()\s]*)*\)")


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


def _generic_region(root):
    """The first article, unless it is a nearly empty box or one card in a long list.

    Many news templates use <article> for the logo, the byline and every related card as well.
    Another region is taken only when it holds far more prose, so ordinary pages are unaffected.
    """
    articles = root.xpath("//article")[:_REGION_CANDIDATES]
    if articles and sum(map(_prose_size, articles)) >= _REGION_PROSE:
        # A comment, a dialog or a teaser in the page frame is an <article> in many templates too.
        articles = [article for article in articles if not _side_article(article)]
    main, body = _first(root.xpath("//main")), _first(root.xpath("//body"))
    body = body if body is not None else root
    first = articles[0] if articles else main if main is not None else body
    if first is body:
        return first
    size = _prose_size(first)
    if size >= 1500:
        return first

    def richer(other):
        return other >= max(2 * _REGION_PROSE, 10 * size)

    sizes = [_prose_size(article) for article in articles]
    whole = body if main is None or richer(_prose_size(body)) and not richer(_prose_size(main)) else main
    if size < _REGION_PROSE:
        best = max(sizes, default=0)
        if richer(best):
            return articles[sizes.index(best)]
        if richer(_prose_size(whole)):
            return whole
        # Front pages keep their words inside links; an empty first box is not the page either.
        seen = _prose_size(first, links=True)
        return whole if _prose_size(whole, links=True) >= max(600, 5 * seen) else first
    siblings = [other for article, other in zip(articles, sizes, strict=True)
                if article.getparent() is first.getparent() and size / 4 <= other < 4 * size]
    # A listing repeats similar cards side by side; one of them is not the page.
    if len(siblings) >= 5 and max(sizes) < 4 * size:
        return whole
    return whole if _prose_size(whole) >= max(1000, 3 * size) else first


def _side_article(node) -> bool:
    if node.get("itemprop", "").strip().lower() == "comment":
        return True
    for current in (node, *node.iterancestors()):
        if current.tag in {"aside", "footer", "nav", "noscript", "template"} or current.get("role", "").lower() in {"dialog", "alertdialog"}:
            return True
        tokens = _body_identity_tokens(current) if current.tag not in {"body", "html"} else set()
        if any(token.startswith(("comment", "modal", "popup", "loginmodal", "announcement-bar", "share-", "social")) for token in tokens):
            return True
    return False


def _plain_size(markdown: str) -> int:
    """Characters a reader sees, without link targets."""
    return len(_LINK_TARGET.sub("]", markdown))


_RECOVERY_SKIP_CLASSES = {
    "skip-link", "skip-links", "skip-nav", "skipnav", "skip-to-content", "skiplink", "skipmenu", "skip-menu",
    "a11y-skip", "accessibility-skip",
}
_RECOVERY_SKIP_TEXT = re.compile(
    r"^(?:(?:본문|메뉴|주\s*메뉴|대\s*메뉴|서브\s*메뉴|메인\s*메뉴|하단|카피라이트|컨텐츠|콘텐츠|메인|푸터)(?:\s*내용|\s*영역)?(?:으로|로)?\s*(?:바로\s*)?가기|바로\s*가기\s*메뉴"
    r"|skip\s+to\s+(?:main\s+|the\s+|footer\s+)?(?:content|navigation|menu|footer)|skip\s+navigation|jump\s+to\s+content)$",
    re.I,
)
_MD_LINK_TARGET = re.compile(r'\]\((?:[^()\s]*(?:\([^()\s]*\)[^()\s]*)*)(?:\s+"[^"]*")?\)')
_RECOVERY_MENU_TOKENS = {
    "gnb", "gnbwrap", "gnb-wrap", "gnb_wrap", "lnb", "snb", "mega-menu", "megamenu",
    "site-menu", "sitemenu", "allmenu", "all-menu", "all_menu", "mobile-menu", "mobile_menu",
    "sitemap", "breadcrumb", "breadcrumbs", "nav-menu", "top-menu", "main-menu", "main-nav",
    "mainnav", "topbar", "top-bar", "site-nav", "sitenav", "site-header", "site-footer",
}
_RECOVERY_COOKIE_RE = re.compile(
    r"(?:^|[-_\s])(?:cookie[-_]?(?:banner|notice|consent|bar|popup|modal|policy[-_]?banner|settings|preferences|dialog)"
    r"|cookiebanner|cookienotice|cookieconsent|cookiebot|cybotcookiebotdialog"
    r"|onetrust[-_]?(?:consent|banner|pc)|qc[-_]cmp2?|cc[-_](?:banner|window)"
    r"|gdpr[-_]?(?:banner|consent|modal|notice|bar)|consent[-_]?(?:banner|modal|popup|bar)"
    r"|privacy[-_]?(?:banner|consent|modal))(?:$|[-_\s])",
    re.I,
)
_RECOVERY_BLOCK_TAGS = {"div", "section", "article", "main", "aside", "td", "th", "li", "blockquote"}
_EMPTY_APPENDIX_FENCE = re.compile(r"^\s*(`{3,}|~{3,})[^\n]*\n[ \t]*\n?\1\s*$")
_SIMPLE_TABLE_INLINE = {
    "a", "abbr", "b", "cite", "code", "del", "em", "i", "img", "ins", "kbd", "mark",
    "q", "s", "samp", "small", "span", "strong", "time", "var",
}
_ADJ_LINK_OPEN = frozenset("([{\"'“‘「『〈《【")
_ADJ_LINK_CLOSE = frozenset(".,;:!?)]}\"'”’」』〉》】·|/—–-")


def _has_protected_token(node) -> bool:
    for part in node.itertext():
        if "LOCALCRAWLERPROTECTED" in part:
            return True
    return False


def _record_dropped_markers(node, dropped_markers: set[str] | None) -> None:
    if dropped_markers is not None:
        for part in node.itertext():
            if "LOCALCRAWLERPROTECTED" in part:
                dropped_markers.update(re.findall(r"LOCALCRAWLERPROTECTED\d{6}TOKEN", part))


def _is_cookie_banner(node, total_prose: int) -> bool:
    if node.tag not in {"div", "section", "aside", "form", "dialog"}:
        return False
    ident = f"{node.get('id', '')} {node.get('class', '')} {node.get('aria-label', '')}"
    if not ident.strip() or not _RECOVERY_COOKIE_RE.search(ident):
        return False
    if node.find(".//main") is not None or node.find(".//article") is not None:
        return False
    size = _prose_size(node)
    return size < 1500 and (total_prose <= 0 or size < 0.4 * total_prose)


def _prune_recovery_chrome(root, *, dropped_markers: set[str] | None = None) -> None:
    """Strip site menus, skip links and cookie banners from a recovery copy without dropping main prose."""
    total_prose = _prose_size(root)
    for node in list(root.iterdescendants()):
        if node.getparent() is None or not isinstance(node.tag, str):
            continue
        tag = node.tag
        if tag in {"nav", "footer", "script", "style", "noscript", "template"}:
            _record_dropped_markers(node, dropped_markers)
            _drop(node)
            continue
        if tag == "a":
            href = node.get("href", "").strip()
            txt = _text(node)
            if (href == "#" and not txt) or ("#" in href and _RECOVERY_SKIP_TEXT.fullmatch(txt)):
                _record_dropped_markers(node, dropped_markers)
                _drop(node)
            continue
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"} and not _text(node) and node.find(".//img") is None:
            _drop(node)
            continue
        if tag not in {"header", "div", "section", "aside", "ul", "ol", "dl", "p", "dialog"}:
            continue
        if node.find(".//main") is not None or node.find(".//article") is not None:
            continue
        ident = _body_identity_tokens(node)
        role = node.get("role", "").strip().lower()
        size = _prose_size(node)
        linked = _prose_size(node, links=True)
        # Skip-link bars
        if (ident & _RECOVERY_SKIP_CLASSES) and size < 200 and linked < 400:
            _record_dropped_markers(node, dropped_markers)
            _drop(node)
            continue
        if tag in {"div", "ul", "ol", "dl", "p"} and size < 40 and node.find(".//a") is not None:
            anchors = node.findall(".//a")
            if anchors and all(
                "#" in a.get("href", "") and _RECOVERY_SKIP_TEXT.fullmatch(_text(a))
                for a in anchors
            ):
                _record_dropped_markers(node, dropped_markers)
                _drop(node)
                continue
        # Cookie / consent banners
        if _is_cookie_banner(node, total_prose):
            _record_dropped_markers(node, dropped_markers)
            _drop(node)
            continue
        # Outer <header> chrome (never inside <article>)
        if tag == "header" and next(node.iterancestors("article"), None) is None:
            link_count = len(node.findall(".//a"))
            long_p = any(_prose_size(p) >= 80 for p in node.findall(".//p"))
            if not long_p and (link_count >= 4 or (size < 120 and linked >= 4 * max(1, size))):
                _record_dropped_markers(node, dropped_markers)
                _drop(node)
                continue
        # Non-content ARIA roles
        if role in {"navigation", "menu", "menubar", "contentinfo", "search", "dialog", "alertdialog"}:
            if size < 1500 and (total_prose <= 0 or size < 0.4 * total_prose):
                _record_dropped_markers(node, dropped_markers)
                _drop(node)
                continue
        # Link-heavy mega-menu / GNB / LNB / SNB wrappers
        if (ident & _RECOVERY_MENU_TOKENS) and size < 120 and (total_prose <= 0 or size < 0.25 * total_prose):
            if linked > size or node.find(".//a") is not None:
                _record_dropped_markers(node, dropped_markers)
                _drop(node)
                continue


def _links_stripped_by_renderer(content, markdown: str) -> bool:
    """True when the density renderer emitted text for links in content while dropping their link URLs."""
    md_links = len(_MD_LINK_TARGET.findall(markdown))
    prose, kept = _prose_size(content), _plain_size(markdown)
    linked = _prose_size(content, links=True)
    long_chars = sum(len(ln.strip()) for ln in markdown.splitlines() if len(ln.strip()) >= 80)
    if md_links == 0 and linked >= max(800, 3 * prose) and linked >= 0.5 * kept and long_chars < 0.4 * kept:
        return True
    if md_links > 0 and linked < max(300, 2 * prose):
        return False
    labels = []
    seen = set()
    for anchor in content.xpath(".//a[@href]"):
        if len(labels) >= 80:
            break
        href = anchor.get("href", "").strip()
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        if any(parent.tag in {"nav", "footer", "aside"}
               or (parent.tag == "header" and next(parent.iterancestors("article"), None) is None)
               for parent in anchor.iterancestors()):
            continue
        label = _SPACE.sub(" ", anchor.text_content()).strip()
        if len(label) < 4 or label in seen or _RECOVERY_SKIP_TEXT.fullmatch(label):
            continue
        seen.add(label)
        labels.append(label.casefold())
    if len(labels) < 6:
        return False
    kept_labels = {
        _SPACE.sub(" ", m).strip().casefold()
        for m in re.findall(r"\[([^\[\]]+)\]\(", markdown)
    }
    plain_md = _SPACE.sub(" ", markdown).casefold()
    text_only = sum(label not in kept_labels and label in plain_md for label in labels)
    if md_links == 0:
        return text_only >= 5
    return text_only >= 15 and md_links < text_only / 3


def _separate_adjacent_links(content) -> None:
    """Keep a space between directly adjacent sibling links so their labels do not run together."""
    for anchor in content.xpath(".//a[@href][not(ancestor::pre or ancestor::code)]"):
        if anchor.tail:
            continue
        nxt = anchor.getnext()
        if nxt is None or nxt.tag != "a" or "href" not in nxt.attrib:
            continue
        left = _SPACE.sub(" ", anchor.text_content()).strip()
        right = _SPACE.sub(" ", nxt.text_content()).strip()
        if not left or not right:
            continue
        if left[-1] in _ADJ_LINK_OPEN or right[0] in _ADJ_LINK_CLOSE:
            continue
        anchor.tail = " "


def _preserve_figcaptions_for_density(content) -> None:
    """Lift visible figcaptions out of <figure> so trafilatura keeps them when images are omitted."""
    for figure in list(content.xpath(".//figure")):
        if figure.getparent() is None:
            continue
        if any(parent.tag in {"pre", "code", "aside", "nav", "footer", "figure"}
               or (parent.tag == "details" and _DISCLOSURE_ATTRIBUTE in parent.attrib)
               for parent in figure.iterancestors()):
            continue
        captions = [cap for cap in figure.findall("figcaption") if _text(cap)]
        if not captions:
            continue
        insert_after = figure
        tail = figure.tail
        figure.tail = None
        parent = figure.getparent()
        for cap in captions:
            figure.remove(cap)
            cap.tag = "p"
            cap.tail = None
            parent.insert(parent.index(insert_after) + 1, cap)
            insert_after = cap
        insert_after.tail = tail


_DROPPED_CHROME_MARKERS: contextvars.ContextVar[set[str] | None] = contextvars.ContextVar(
    "_DROPPED_CHROME_MARKERS", default=None,
)


def _recover_dropped_prose(content, markdown, render, url, *, whole_page=False, arranged=False):
    """Read the chosen region again when the article detector dropped most of its prose.

    Front pages, listings and tiled layouts have no single article, so density scoring keeps one tile.
    """
    prose, kept = _prose_size(content), _plain_size(markdown)

    def enough(size):
        # A story of ordinary length explains a low share: the rest is comments, teasers and menus.
        # A page laid out with tables has no markup that tells a story from the rest: expect nearly all of it.
        return 5 * size >= 4 * prose if arranged else 2 * size >= prose or (size >= 1500 and 8 * size >= prose)

    # A front page or listing says most of what it says inside links. It has no story to protect:
    # a real article, however short, has a few full paragraphs.
    linked = _prose_size(content, links=True)
    paragraphs = sum(len(line) for line in _LINK_TARGET.sub("]", markdown).splitlines() if len(line) >= 80)
    front = _FRONT_PAGE.fullmatch(urlsplit(url).path) is not None and linked >= max(600, 1.5 * kept)
    links_stripped = _links_stripped_by_renderer(content, markdown)
    base_listing = whole_page or front or kept < 1500 and linked >= max(300, 3 * kept) and (
        paragraphs < 300 or (content.tag == "body" and linked >= 30 * kept))   # one notice above a long index
    listing = base_listing or links_stripped
    if not listing and (prose < (_REGION_PROSE / 2 if arranged else 2 * _REGION_PROSE) or enough(kept)):
        return markdown, False
    serialized = lxml_html.tostring(content, encoding="unicode")
    wider = "" if listing else render(serialized, favor_recall=True)
    local_dropped: set[str] = set()
    used_converter = False
    if listing or not enough(_plain_size(wider)):
        from ._html_markdown import _SourceMarkdownConverter

        clean = copy.deepcopy(content)
        _prune_recovery_chrome(clean, dropped_markers=local_dropped)
        _separate_adjacent_links(clean)
        clean_html = lxml_html.tostring(clean, encoding="unicode")
        wider = _SourceMarkdownConverter(
            heading_style="ATX", bullets="-", wrap=False, autolinks=False, strip=["img", "iframe"],
            table_infer_header=False,
        ).convert(clean_html)
        # Source indentation is not content, and four spaces would read as a code block.
        # Real code is still a placeholder here; list nesting stays.
        wider = re.sub(r"(?m)^[ \t\xa0]+(?![ \t\xa0]|[-*+] |\d+[.)] )", "", wider)
        wider = re.sub(r"(?<=\S)[ \t\xa0]{2,}(?=\S)", " ", wider)
        wider = re.sub(r"[ \t\xa0]+\n", "\n", wider)
        wider = re.sub(r"\n{3,}", "\n\n", wider).strip()
        used_converter = True
    wider_plain = _plain_size(wider)
    min_size = 1.2 * kept if arranged else max(200 if listing else 2 * _REGION_PROSE, 1.5 * kept)
    if links_stripped and used_converter:
        old_links = len(_MD_LINK_TARGET.findall(markdown))
        new_links = len(_MD_LINK_TARGET.findall(wider))
        links_ok = wider_plain >= max(200, 0.5 * kept) and new_links >= max(5, 2 * old_links)
        if not links_ok and not (base_listing and wider_plain >= min_size):
            return markdown, False
    elif wider_plain < min_size:
        return markdown, False
    dropped_markers = _DROPPED_CHROME_MARKERS.get()
    if used_converter and dropped_markers is not None and local_dropped:
        dropped_markers.update(local_dropped)
    return wider, True


def _select_content(root, url: str):
    host = (urlsplit(url).hostname or "").lower()
    path = urlsplit(url).path
    federal_register = select_federal_register(root, url)
    if federal_register is not None:
        return federal_register[0], "federal-register-document", federal_register[0]
    pdr_essay = select_essay_view(root, url)
    if pdr_essay is not None:
        content = prepare_essay_body(pdr_essay)
        return content, "public-domain-review-essay", content
    sapiens = select_sapiens(root, url)
    if sapiens is not None:
        return sapiens[0], "sapiens-article", sapiens[0]
    scholarly = select_scholarly_html(root, url)
    if scholarly is not None:
        return scholarly
    springer = select_springer_html(root, url)
    if springer is not None:
        return springer
    rmit = _rmit_lesson_body(root, url)
    if rmit is not None:
        return rmit, "rmit-learning-lab-lesson", rmit
    purdue_owl = _purdue_owl_lesson_body(root, url)
    if purdue_owl is not None:
        return purdue_owl, "purdue-owl-lesson", purdue_owl
    if host == "ocw.mit.edu" and re.match(r"^/ans7870/6/6\.005/[^/]+/classes/", path):
        main = _first(root.xpath('//main[' + _classes("container-fluid") + ']'))
        if main is not None:
            content = copy.deepcopy(main)
            return content, "mit-course-reading", content
    nikl = _nikl_header(root, url)
    if nikl:
        container = _prepare_nikl(_first(root.xpath("//body")), nikl)
        return container, "nikl-legacy-article", container
    if host in {"openstax.org", "www.openstax.org"} and path.startswith("/books/"):
        # Modern OpenStax pages mark their authored page/composite-page content.
        # Keep link-rich objectives, notes, captions and glossary definitions;
        # an article-density filter discards these teaching structures.
        main = _first(root.xpath('//main//*[@data-book-content="true"]'))
        if main is None:
            main = _first(root.xpath('//main//*[@id="main-content"]'))
        if main is not None:
            container = copy.deepcopy(main)
            for button in list(container.xpath('.//button[' + _classes("image-button-wrapper") + '][.//img]')):
                button.drop_tag()
            return container, "openstax-textbook", container
    if host == "ocw.mit.edu" and path.startswith("/courses/"):
        main = _first(root.xpath('//*[@id="course-content-section"]'))
        if main is not None:
            return copy.deepcopy(main), "mit-ocw-section", main
        main = _first(root.xpath('//*[@id="course-main-content"]'))
        resource = _first(root.xpath('//*[' + _classes("resource-page-container") + ']'))
        if "/resources/" in path and resource is not None:
            container = lxml_html.Element("section")
            heading = _first(root.xpath('//*[@id="course-title"]'))
            if heading is not None:
                container.append(copy.deepcopy(heading))
            container.append(copy.deepcopy(resource))
            return container, "mit-ocw-resource", container
        if main is not None and main.xpath('.//*[@id="course-description"]'):
            selected = copy.deepcopy(main)
            # Responsive desktop/mobile and search variants repeat entire blocks.
            for node in selected.xpath('.//*[@id="collapsed-description"]'
                                       '|.//*[@data-search-variant="learn"]'):
                node.drop_tree()
            for node in selected.xpath('.//button|.//i'):
                node.drop_tree()
            return selected, "mit-ocw-home", root
        description = _first(root.xpath('//*[@id="course-description"]'))
        if description is not None:
            selected = copy.deepcopy(description)
            for node in selected.xpath('.//*[@id="collapsed-description"]|.//button'):
                node.drop_tree()
            return selected, "mit-ocw-home", root
    if host == "see.stanford.edu" and "/transcripts/" in path.lower():
        body = _first(root.xpath("//body"))
        return copy.deepcopy(body if body is not None else root), "stanford-see-transcript", root
    if host == "oyc.yale.edu":
        region = _first(root.xpath('//*[' + _classes("layout-content") + ']'))
        if region is None:
            region = _first(root.xpath("//main"))
        if region is not None:
            container = copy.deepcopy(region)
            included = set(region.iter())
            supplementary = root.xpath('//*[@id="block-yale-oyc-views-block-session-resource-files-block-1"]'
                                       '|//*[' + _classes("field--name-field-session-assignment") + ']')
            for supplement in supplementary:
                if "field--name-field-session-assignment" in supplement.get("class", "").split():
                    parent = supplement.getparent()
                    if parent is not None and any(_text(heading).casefold() == "assignment"
                                                  for heading in parent.xpath("./h2")):
                        # Preserve the observed source label with its reading list.
                        supplement = parent
                if supplement not in included:
                    container.append(copy.deepcopy(supplement))
                    included.update(supplement.iter())
            # Yale embeds the entire hidden transcript inside the download table's
            # Transcript cell. A Markdown table would flatten every paragraph,
            # blockquote and verse line. Move only this identified transcript out
            # of the layout table; genuine data tables remain untouched.
            for transcript in list(container.xpath('.//*[@id="inline_content"]')):
                tables = [table for table in transcript.xpath("ancestor::table")
                          if any(ancestor is container for ancestor in table.iterancestors())]
                if tables:
                    outer_table = tables[0]
                    parent = outer_table.getparent()
                    parent.insert(parent.index(outer_table) + 1, transcript)
            return container, "yale-open-course", container
    if host in {"www.cmu.edu", "cmu.edu"} and path.startswith("/teaching"):
        main = _first(root.xpath('//*[@id="content"]'))
        if main is not None:
            container = copy.deepcopy(main)
            for node in list(container.xpath('.//*[@id="footer-grid"]|.//*[' + _classes("breadcrumbs") + ']')):
                _drop(node)
            return container, "cmu-teaching", container
    if host == "see.stanford.edu" and path.lower().startswith("/course/"):
        container = lxml_html.Element("section")
        for selector in ('//*[@class and ' + _classes("page-title") + ']',
                         '//*[' + _classes("video-player") + ']',
                         '//*[@id="course-details"]', '//*[@id="course-sessions"]'):
            node = _first(root.xpath(selector))
            if node is not None:
                container.append(copy.deepcopy(node))
        if len(container):
            for node in container.xpath('.//a[starts-with(@href,"#")]'):
                if _text(node).casefold() in {"show all", "hide all", "collapse all", "expand all"}:
                    node.drop_tree()
            return container, "stanford-see-course", container
    if host == "cs229.stanford.edu":
        info = _first(root.xpath('//*[@id="info"]'))
        if info is not None:
            container = lxml_html.Element("section")
            banner = _first(root.xpath('//*[' + _classes("jumbotron") + ']'))
            if banner is not None:
                container.append(copy.deepcopy(banner))
            container.append(copy.deepcopy(info))
            return container, "stanford-cs229-course", container
    # Generic news/blog pages keep Trafilatura's article selection. The main
    # candidate is also used for contextual figures, code and math provenance.
    main = _generic_region(root)
    return copy.deepcopy(main), "generic", main


def _body_identity_tokens(node) -> set[str]:
    return set(node.get("class", "").lower().split()) | {node.get("id", "").lower()}


def _restricted_attributes(node):
    attrs = node.attrib
    return any(attrs[attr].strip().lower() not in {"false", "0", "off"}
               for attr in ("data-private", "data-requires-auth", "data-auth-required", "data-paywall")
               if attr in attrs)


def _body_access_limited(node) -> bool:
    style = node.get("style")
    return (
        _restricted_attributes(node)
        or bool(_BODY_RESTRICTED_CLASSES & _body_identity_tokens(node))
        or bool(style and _body_blurred(style))
    )


def _body_blurred(style: str) -> bool:
    # Only admit a reset in simple declaration lists. Quoted text, comments or
    # nested CSS can contain lookalike declarations which do not apply.
    allow_reset = "/*" not in style and _BODY_FILTER_SIMPLE_STYLE.fullmatch(style) is not None
    blurred, prioritized = False, False
    for declaration in _BODY_FILTER_STYLE.findall(style):
        important = _BODY_FILTER_IMPORTANT.search(declaration)
        if prioritized and not important:
            continue
        value = _BODY_FILTER_IMPORTANT.sub("", declaration).strip().lower()
        if value == "none" and allow_reset:
            blurred, prioritized = False, bool(important)
        elif any(amount.strip() and not _BODY_ZERO_BLUR.fullmatch(amount.strip())
                 for amount in _BODY_BLUR.findall(value)):
            blurred, prioritized = True, bool(important)
    return blurred


def _body_restricted(node, *, authored: bool) -> bool:
    if node.tag in {"noscript", "template"}:
        return True
    if node.tag == "article" and (bodies := [
            parent for parent in node.iterancestors()
            if "articleBody" in parent.get("itemprop", "").split()
            or _ARTICLE_BODY_CLASSES.intersection(parent.get("class", "").split())]):
        # A nested story is not part of its enclosing article body. Some templates instead put
        # the story itself in an <article> inside that box; then it holds most of the prose.
        size = _prose_size(node)
        if size < _REGION_PROSE or 2 * size <= _prose_size(bodies[0]):
            return True
    attrs = node.attrib
    if not attrs:
        return False
    style = attrs.get("style")
    return (
        "hidden" in attrs or "inert" in attrs
        or ((authored or node.tag in _TABLE_ELEMENTS or node.tag in {"div", "section", "li", "span", "p"})
            and ({"hidden", "is-hidden", "d-none", "visually-hidden"} & _body_identity_tokens(node)
                 or (node.tag != "details" and attrs.get("data-state", "").strip().lower()
                     in {"hidden", "closed", "collapsed"})))
        # Use exact class tokens. Substrings and IDs can name ordinary prose.
        or (node.tag in _PROMOTION_ELEMENTS
            and bool(_BODY_PROMOTIONS.intersection(attrs.get("class", "").lower().split())))
        or bool(style and (_HEADING_HIDDEN_STYLE.search(style) or _BODY_EXTRA_HIDDEN_STYLE.search(style)))
        or _body_access_limited(node)
    )


def _body_chrome(node) -> bool:
    identities = _body_identity_tokens(node)
    return (
        node.tag in _BODY_CHROME_TAGS
        or node.get("role", "").lower() in _HEADING_CHROME_ROLES | {"tablist"}
        or (_BODY_CHROME_CLASSES & identities)
        or any(token.endswith(("-breadcrumb", "-breadcrumbs", "-popup", "-modal"))
               for token in identities)
        or (node.tag == "aside" and node.get("role") != "note"
            and not (node.getparent() is not None and node.getparent().tag in {"article", "section"}
                     and (node.xpath("./dl[dt and dd]") and node.xpath("./figure[figcaption]")
                          or node.xpath("./h2|./h3|./h4|./h5|./h6")
                          and node.xpath("./p[.//text()[not(ancestor::a) and normalize-space()]]"))))
        or (node.tag in {"ol", "ul"} and "tab" in identities
            and bool(node.xpath('./li/a[@href="#" and @onclick]')))
    )


def _body_visible(node, *, include_public_details: bool = False) -> bool:
    current = node
    while current is not None:
        if _body_restricted(current, authored=True) or (
                current.tag not in {"html", "body"} and _body_chrome(current)):
            return False
        parent = current.getparent()
        if (not include_public_details and parent is not None
                and parent.tag == "details" and "open" not in parent.attrib
                and current is not parent.find("summary")):
            return False
        current = parent
    return True


def _visible_body_nodes(scope, xpath):
    # Nested articles can independently declare a title and articleBody.
    return [node for node in scope.xpath(xpath)
            if (scope.tag != "article" or next(node.iterancestors("article"), None) is scope)
            and _body_visible(node)]


def _heading_matches_title(heading, title, *, allow_suffix=False):
    value = _text(heading)
    return bool(value and (title == value or any(
        title.startswith(value + delimiter) or (allow_suffix and title.endswith(delimiter + value))
        for delimiter in (" - ", " | ", " – ", " — ", " · ")
    )))


def _matches_document_heading(heading, *, allow_suffix=False):
    # The metadata extractor can derive its title from the very H1 being
    # checked. New recovery paths require independent document evidence.
    root = heading.getroottree().getroot()
    titles = root.xpath("./head/title")
    return (len(titles) == 1 and _heading_matches_title(heading, _text(titles[0]), allow_suffix=allow_suffix)
            and _text(heading).casefold() not in {
                value.casefold() for _, value in _meta_values(root, {"og:site_name", "application-name"})
            })


def _separate_article_heading(article):
    """Accept a preceding header only in a single, independently titled main/article."""
    main = article.getparent()
    if main is None or (main.tag != "main" and main.get("role") != "main"):
        return None
    root = main.getroottree().getroot()
    if (root.xpath("//main|//*[@role='main']") != [main] or main.xpath(".//article") != [article]
            or not _recovery_visible(article)):
        return None
    header = article.getprevious()
    while header is not None and header.tag == "nav" and not (header.tail or "").strip():
        header = header.getprevious()
    if header is None or header.tag != "header" or (header.tail or "").strip():
        return None
    heading = header.find("h1")
    if (heading is None or main.xpath(".//h1") != [heading] or not _recovery_visible(heading)
            or not _matches_document_heading(heading)):
        return None
    return heading


def _body_heading(region, scope, title):
    if region is scope or region.tag not in {"article", "main"} or region not in scope.iterancestors():
        return None
    headings = _visible_body_nodes(region, ".//h1")
    if not headings and region.tag == "article" and region.find(".//h1") is None:
        heading = _separate_article_heading(region)
    else:
        heading = headings[0] if len(headings) == 1 else None
    if (heading is None or heading not in scope.xpath("preceding::h1") or not _text(heading)
            or not _recovery_visible(heading)
            or any(node.tag not in _HEADING_INLINE or not _recovery_visible(node)
                   for node in heading.iterdescendants() if isinstance(node.tag, str))
            or (not _heading_matches_title(heading, title)
                and not (region.tag == "article" and heading.get("itemprop") == "headline"))):
        return None
    return heading


_HEADER_INLINE = {"abbr", "b", "br", "cite", "em", "i", "q", "small", "span", "strong", "time"}


def _header_prose(node):
    # A date in a qualification is not a standalone credit. Keep the entire
    # paragraph or quote only if every part is visible and free of controls.
    inline = _HEADER_INLINE | {"p"} if node.tag == "blockquote" else _HEADER_INLINE
    return (
        _recovery_visible(node)
        and node.xpath(".//text()[normalize-space() and not(ancestor::time)]")
        and all(child.tag in inline and _recovery_visible(child)
                and "byline" not in child.get("class", "").split()
                and "author" not in child.get("itemprop", "").split()
                for child in node.iterdescendants())
    )


def _unwrapped_header_lead(heading, embedded):
    # A short lead can be an unwrapped run of text and inline elements
    # immediately following the title. Do not isolate a time from that run.
    run = []
    for node in heading.itersiblings():
        if (node.tag not in _HEADER_INLINE or "byline" in node.get("class", "").split()
                or "author" in node.get("itemprop", "").split()):
            break
        run.append(node)
    if not run or not any((node.tail or "").strip() for node in (heading, *run)):
        return None
    paragraph = lxml_html.Element("p")
    paragraph.text = heading.tail
    for node in run:
        embedded.update(node.iter("time"))
        paragraph.append(copy.deepcopy(node))
    return paragraph if _header_prose(paragraph) else None


def _article_header_parts(heading):
    """Keep public qualifications and uniquely identified credits in DOM order."""
    header = heading.getparent()
    if header.tag != "header":
        return [heading]
    fields = []
    embedded = set()
    for node in header.xpath(
        "./h1|./p|./blockquote|./div/p|./div/blockquote|./div[.//time]"
        "|.//time|.//a[@rel or contains(@href,'?author=')]"
        "|.//*[self::a or self::span or self::p or self::div][@itemprop or " + _classes("byline") + "]"
    ):
        if node is heading:
            fields.append(("heading", node))
            lead = _unwrapped_header_lead(heading, embedded)
            if lead is not None:
                fields.append(("prose", lead))
            continue
        if node in embedded:
            continue
        if ("author" in node.get("itemprop", "").split()
                or "byline" in node.get("class", "").split()
                or (node.tag == "a" and ("author" in node.get("rel", "").split()
                                         or "?author=" in node.get("href", "")))):
            kind = "author"
        elif node.tag == "time":
            kind = "time"
        else:
            if node.tag in {"p", "div", "blockquote"} and _header_prose(node):
                fields.append(("prose", node))
                embedded.update(node.iterdescendants("time"))
            continue
        # A wrapper may contain a byline plus share controls or another story.
        # Copy only a visible inline credit, never the surrounding controls.
        parent = node.getparent()
        while parent is not header and parent.tag in {"p", "div", "span", "small"}:
            if kind == "time" and ((parent.text or "").strip()
                                   or any((child.tail or "").strip() for child in parent)
                                   or (parent.tag == "p" and parent.xpath(
                                       ".//text()[normalize-space() and not(ancestor::time)]"))):
                break  # Never detach a date from a sentence, including one rejected above.
            parent = parent.getparent()
        if (parent is header and _recovery_visible(node) and _text(node)
                and all(child.tag in {"b", "em", "i", "small", "span", "strong", "img"}
                        and _recovery_visible(child) for child in node.iterdescendants())):
            fields.append((kind, node))
    counts = Counter(kind for kind, _ in fields)
    return [node for kind, node in fields if kind == "prose" or counts[kind] == 1]


def _structured_article_body(region, body, title):
    # A plain article-body does not need a subheading to contain authored
    # structure. Require a real title, prose outside links and a specific
    # structure that article-density selection can discard or flatten.
    paragraphs = body.xpath("./p[.//text()[not(ancestor::a) and normalize-space()]]")
    if len(paragraphs) < 2:
        return False
    prose = (node for node in paragraphs if _body_visible(node))
    if next(prose, None) is None or next(prose, None) is None:
        return False
    heading = _body_heading(region, body, title)
    if heading is None or not _matches_document_heading(heading):
        return False
    parent = heading.getparent()
    if parent is not region and parent.tag != "header":
        return False
    # The class is weaker evidence than articleBody. Do not narrow the
    # selection past a separate source paragraph, note or other visible block.
    if (region.text or "").strip() or any(
        (node.tail or "").strip() or (
            node not in (body, parent, heading) and node.tag != "article"
            and _body_visible(node) and _text(node)
        ) for node in region
    ):
        return False
    if parent.tag == "header" and len(_article_header_parts(heading)) > 1:
        return True
    return any(_body_visible(node) for node in body.xpath(
        "./p[count(.//br) >= 2]|./blockquote[normalize-space()]|./figure/figcaption[normalize-space()]"
        "|./ol/li[.//text()[not(ancestor::a) and normalize-space()]]"
    )) or any(_notice_table(table) for table in body.iterchildren("table"))


def _authored_document_scope(region, title):
    """Require structural evidence before replacing article-density extraction."""
    if not _body_visible(region):
        return None
    if region.tag == "body":
        # A legacy standalone document can use a plain wrapper instead of
        # main/article. Its heading and prose must belong to the same wrapper
        # as the headed sections and data table.
        containers = _visible_body_nodes(
            region, "./div[h1 and p and count(section[h2 and p]) >= 2 and .//table[.//th]]",
        )
        matches = [node for node in containers
                   if len(node.findall("h1")) == 1
                   and _heading_matches_title(node.find("h1"), title)]
        return matches[0] if len(matches) == 1 else None
    if region.tag == "article":
        # Qualified source structures that a density filter would flatten.
        heading = region.find("h1")
        if (heading is not None and region.xpath("./table[caption and .//th]")
                and all(node.tag in {"h1", "p", "ol", "ul", "table"} for node in region)
                and region.xpath(".//h1") == [heading] and _recovery_visible(heading)
                and _matches_document_heading(heading)
                and len(_visible_body_nodes(region, "./p[.//text()[not(ancestor::a) and normalize-space()]]")) >= 2
                and any(_notice_table(table) for table in region.iterchildren("table"))):
            # A directly authored table can lack an article-body wrapper.
            # Preserve its caption and cell coordinates along with the prose.
            return region
        prose_sections = "./section[h2 and count(p[normalize-space()]) >= 2]"
        if (region.xpath(".//table[caption and .//tr[th and td]]") and region.xpath(prose_sections)
                or region.xpath(".//aside[dl[dt and dd] and figure[figcaption]]")
                and region.xpath("./header/h1") and region.xpath(".//section[h2 and .//p]")
                or len(_visible_body_nodes(region, "./div[@id][h1 and p and .//pre]")) >= 2):
            return region
        declared = _visible_body_nodes(
            region, "./div[" + _classes("article-body") + " or " + _classes("bodycopy") + "][.//p and .//h2]",
        )
        if len(declared) == 1:
            # The article wrapper can carry a separately declared byline.
            if region.xpath("./h1") and _visible_body_nodes(
                    region, "./div[" + _classes("byline") + "][p]"):
                return region
            return declared[0]
        if not declared:
            candidates = [node for node in region.iterchildren("div", "section")
                          if _ARTICLE_BODY_CLASSES.intersection(node.get("class", "").split())
                          and _body_visible(node)]
            if len(candidates) == 1 and _structured_article_body(region, candidates[0], title):
                return candidates[0]
    if region.tag == "main":
        # A document shell can put its title and text in separate sibling
        # containers, with controls and notices between them.
        bodies = _visible_body_nodes(
            region, ".//div[" + _classes("content") + "][blockquote and p and h2 and table[.//th]]",
        )
        matches = []
        for body in bodies:
            titles = _visible_body_nodes(
                body.getparent(), "./div[" + _classes("content") + "][h1]/h1",
            )
            if len(titles) == 1 and _heading_matches_title(titles[0], title):
                matches.append(body)
        if len(matches) == 1:
            return matches[0]
        # Modular authored pages may give the main landmark its title in a
        # hero and use headed sections for the prose and its cited resources.
        titled = _visible_body_nodes(region, "./section//h1")
        sections = _visible_body_nodes(region, "./section[.//h2]")
        if (len(titled) == 1 and _heading_matches_title(titled[0], title) and len(sections) >= 3
                and any(len(_visible_body_nodes(section, ".//p[normalize-space()]")) >= 2
                        for section in _visible_body_nodes(region, "./section"))):
            return region
    return None


_NOTICE_EXCLUDED = {
    "layout", "layout-table", "login", "sign-in", "pricing", "pricing-table", "price-table",
    "price-card", "offer", "teaser", "preview", "summary", "article-summary", "story-summary",
}
_NOTE_PREFIX = re.compile(r"(?:[※†‡]|\*{1,2}(?=\s)|(?:단|다만)[ ,，]|(?:except|unless|note)\b)", re.I)


def _notice_excluded(node):
    return (
        _NOTICE_EXCLUDED.intersection(_body_identity_tokens(node))
        or node.get("role", "").strip().lower() in {"none", "presentation"}
        or {"abstract", "offers", "price"}.intersection(node.get("itemprop", "").split())
        or any(value.rstrip("/").rsplit("/", 1)[-1] in {"Product", "Offer", "AggregateOffer"}
               for value in node.get("itemtype", "").split())
    )


def _notice_table(table, *, bulletin=False):
    """Require public row or column headings, actual data and normally a caption."""
    if ((not bulletin and table.find("caption") is None)
            or not _recovery_visible(table) or _notice_excluded(table)
            or any(_notice_excluded(node) for node in table.iterancestors())
            or table.xpath(".//table|.//form|.//input|.//button|.//select|.//textarea"
                           "|.//td//a[@href and not(starts-with(@href, '#'))]")):
        return False
    captions = table.findall("caption")
    rows = table.xpath(_RECOVERY_TABLE_ROWS)
    if len(captions) > 1 or not rows:
        return False

    def public_text(node):
        return any(isinstance(part.tag, str) and (part.text or "").strip() and _recovery_visible(part)
                   for part in node.iter())

    def labeled_row(row):
        label = row.find("th")
        return (label is not None and label.get("scope") == "row" and public_text(label)
                and any(public_text(cell) for cell in row.iterchildren("td")))

    if captions and not public_text(captions[0]):
        return False
    headers = rows[0].findall("th")
    if len(rows) == 1:
        # A separately titled bulletin with prose can have one key/value row.
        return (bulletin and [cell.tag for cell in rows[0]] == ["th", "td"]
                and headers[0].get("scope", "row") == "row" and all(public_text(cell) for cell in rows[0]))
    if len(headers) < 2:
        return labeled_row(rows[0]) and labeled_row(rows[1])
    if not _text(headers[0]) and _recovery_visible(headers[0]) and labeled_row(rows[1]):
        headers = headers[1:]  # Empty corner above a row label, not a missing column title.
    # A hidden column title retains a blank cell. Its presence must not
    # flatten verified public columns or shift their values to the left.
    return (all(h.get("scope", "col") in {"col", "colgroup"} for h in headers)
            and sum(public_text(h) for h in headers) >= min(2, len(headers))
            and any(public_text(cell) for row in rows[1:] if len(row) >= 2 for cell in row.iterchildren("td")))


def _table_notice_scope(root, region, title):
    # Short notices may have neither two prose paragraphs nor a head/title.
    # Only admit a single, self-contained notice with its own visible title.
    tables = region.xpath("./table|./div/table|./section/table")
    if len(tables) != 1:
        return None
    table = tables[0]
    body = table.getparent()
    declared = "articleBody" in body.get("itemprop", "").split()
    if body is not region and not (declared or _ARTICLE_BODY_CLASSES.intersection(body.get("class", "").split())):
        return None
    if not _notice_table(table) or len(root.xpath("//article")) > 1:
        return None
    headings = region.xpath(".//h1")
    if not headings:
        # Do not manufacture a heading from metadata.
        if not declared or not root.xpath("./head/title[normalize-space()]"):
            return None
    elif (len(headings) != 1 or not _recovery_visible(headings[0])
          or any(node.tag not in _HEADING_INLINE or not _recovery_visible(node)
                 for node in headings[0].iterdescendants() if isinstance(node.tag, str))
          or headings[0] not in table.xpath("preceding::h1") or not _heading_matches_title(headings[0], title)
          or (root.xpath("./head/title") and not _matches_document_heading(headings[0]))):
        return None
    # Keep the adjacent qualification even when it is just outside the
    # articleBody wrapper. Do not enlarge the selection into other panels.
    for container in {region, body}:
        if (container.text or "").strip():
            return None
        for block in container:
            tail = (block.tail or "").strip()
            if tail and (block not in (table, body) or not _NOTE_PREFIX.match(tail)):
                return None
            if block in (table, body) or not isinstance(block.tag, str) or not _body_visible(block):
                continue
            if (block.tag == "header" and headings and list(block) == headings
                    and _text(block) == _text(headings[0])):
                continue
            if block.tag == "h1":
                continue
            note = block.get("role") == "note" or _NOTE_PREFIX.match(_text(block))
            if container is not body and not (block.getprevious() is body and table.getnext() is None and note):
                return None
            if ((block.tag not in {"p", "small"} and not (block.tag == "div" and note))
                    or _notice_excluded(block)
                    or block.xpath(".//a|.//form|.//button|.//input|.//table")):
                return None
    return region


def _generic_body_scope(root, selected, title):
    """Find a bounded authored region from the supplied static HTML."""
    mains = _visible_body_nodes(root, "//main|//*[@role='main']")
    main = mains[0] if len(mains) == 1 else None
    if selected.tag == "article" and not _recovery_visible(selected):
        return None
    region = selected if selected.tag == "article" else main
    if region is not None or selected.tag == "body":
        notice = _table_notice_scope(root, region if region is not None else selected, title)
        if notice is not None:
            return notice
    if region is not None:
        declared = _visible_body_nodes(region, './/*[contains(concat(" ", normalize-space(@itemprop), " "),'
                                              ' " articleBody ")]')
        if len(declared) == 1:
            node = declared[0]
            # A marked body can use explicit line breaks instead of paragraphs.
            if node.xpath(".//p|.//br|.//blockquote") and _text(node):
                return node
        if main is not None and (region is main or main in selected.iterancestors()):
            if region is main:
                # Semantic sections carrying prose are stronger scope evidence than
                # an unlabelled div, including when sibling sections are card grids.
                sections = _visible_body_nodes(main, ".//section[@id][not(ancestor::article)]")
                if len(sections) >= 2 and main.xpath(".//h1"):
                    prose_sections = _visible_body_nodes(main, ".//section[not(ancestor::article)]")
                    if any(len(_visible_body_nodes(
                            section, ".//p[.//text()[not(ancestor::a) and normalize-space()]]",
                    )) >= 2 for section in prose_sections):
                        return main
            else:
                # A descriptive article may sit alongside structured record data.
                heading = _visible_body_nodes(main, f".//*[{_BODY_HEADING}]")
                tables = _visible_body_nodes(main, ".//table[not(ancestor::article)][.//th]")
                if heading and tables and len(main.xpath(".//article")) == 1:
                    return main
        entries = _visible_body_nodes(region, ".//*[" + _classes("entry-content") + "]")
        if len(entries) == 1 and _visible_body_nodes(entries[0], ".//blockquote[p]"):
            return entries[0]
        if region.tag == "article" and _visible_body_nodes(region, ".//dl[dt and dd]"):
            if _visible_body_nodes(region, ".//table[.//*[@rowspan or @colspan]]"):
                return region
        if region.tag == "article" and _visible_body_nodes(region, ".//blockquote[@cite][p]"):
            return region
        scope = _authored_document_scope(region, title)
        if scope is not None:
            return scope
    if region is None and selected.tag == "body":
        # The SPDX RDFa declaration distinguishes the public license text
        # from the hidden matching template even on a pre-landmark document.
        if (selected.get("typeof") == "spdx:License"
                and root.get("xmlns:spdx") in {"http://spdx.org/rdf/terms#", "https://spdx.org/rdf/terms#"}):
            texts = _visible_body_nodes(selected, './/*[@property="spdx:licenseText"][.//p or .//li]')
            if len(texts) == 1:
                container = texts[0].getparent()
                if container is not selected and container.xpath(".//h1|.//h2"):
                    return container
        # A legacy tabs view can explicitly display one record panel while its
        # sibling panels have display:none. Its own heading, prose, and table
        # identify a record; the tab controls themselves are navigation.
        panels = _visible_body_nodes(selected, './/div[@id and @style][.//p and .//table[.//th]]')
        for panel in panels:
            if (re.search(r"(?:^|;)\s*display\s*:\s*block\b", panel.get("style", ""), re.I)
                    and panel.xpath(f"./*[{_BODY_HEADING}]")
                    and panel.xpath("./ul/li/a[@href='#' and @onclick]")
                    and any(sibling.get("id") and _HEADING_HIDDEN_STYLE.search(sibling.get("style", ""))
                            for sibling in panel.itersiblings(tag=panel.tag))):
                return panel.getparent()
        return _authored_document_scope(selected, title)
    return None


_RECOVERY_HIDDEN_CLASSES = {
    "d-none", "is-collapsed", "is-spoiler", "sr-only", "visually-hidden",
    "spoiler", "spoiler-content", "collapsed",
}
_RECOVERY_ANCHOR = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:-]{0,179}")
_RECOVERY_TABLE_ROWS = "./tr|./thead/tr|./tbody/tr|./tfoot/tr"


def _recovery_restricted(node):
    return (
        node.get("aria-hidden", "").strip().lower() == "true"
        or node.get("data-state", "").strip().lower() in {"closed", "collapsed", "hidden"}
        or node.get("data-toggle-state", "").strip().lower() == "off"
        or bool(_body_identity_tokens(node) & _RECOVERY_HIDDEN_CLASSES)
    )


def _disclosure_access_limited(node):
    return bool(_ACCESS_RESTRICTED_CLASSES & _body_identity_tokens(node)) or _restricted_attributes(node)


def _disclosure_restricted(node):
    return (
        _disclosure_access_limited(node)
        or bool({"popover", "fancy_toc", "nav-disclosure"} & _body_identity_tokens(node))
        or "data-spoiler" in node.attrib
        or node.get("aria-expanded", "").strip().lower() == "false"
        or (node.tag != "details" and _recovery_restricted(node))
        or node.get("aria-hidden", "").strip().lower() == "true"
    )


def _collapsed_disclosure(node):
    for parent in node.iterancestors():
        if parent.tag == "details" and "open" not in parent.attrib and node is not parent.find("summary"):
            return parent
        node = parent
    return None


def _public_disclosures(content, source_scope, *, authored):
    details = content.xpath(".//details|self::details")
    if not details:
        return None

    # Only our extraction may set the state marker used by the converters.
    for node in content.xpath(f".//*[@{_DISCLOSURE_ATTRIBUTE}]|self::*[@{_DISCLOSURE_ATTRIBUTE}]"):
        del node.attrib[_DISCLOSURE_ATTRIBUTE]
    outer = tuple(source_scope.iterancestors())
    public = set()
    for node in details:
        summary = node.find("summary")
        if not ((node.text or "").strip() or any(
            (child.tail or "").strip()
            or (child is not summary and isinstance(child.tag, str) and not _body_chrome(child))
            for child in node
        )):
            continue
        lineage = (node, *node.iterancestors(), *outer)
        if (not authored and not any(parent.tag in {"article", "main"} or parent.get("role") == "main"
                                     for parent in lineage)):
            continue
        if any((_body_restricted(parent, authored=True) or _disclosure_restricted(parent)
                or (parent.tag not in {"html", "body"} and _body_chrome(parent))) for parent in lineage):
            continue
        public.add(node)
    return public


def _recovery_visible(node):
    return _body_visible(node) and not any(
        _recovery_restricted(ancestor) for ancestor in (node, *node.iterancestors())
    )


_NON_DOCUMENT_PANEL = re.compile(
    r"(?<![a-z])(?:comments?|repl(?:y|ies)|reviews?|feedback|profile|account|menu|nav|related|"
    r"recommend(?:ed|ations?)?|carousel|search[-_]?results?)(?:$|[^a-z])|댓글|답글|검색\s*결과", re.I,
)
_ACCOUNT_FIELD = re.compile(
    r"이름|성명|학번|전화번호|연락처|이메일|아이디|비밀번호|주민등록|생년월일|계좌번호|"
    r"\b(?:name|phone|password|e-?mail|account|username|student id|date of birth)\b", re.I,
)


def _panel_marker(node):
    if not node.attrib:
        return False
    markers = " ".join(node.get(key, "") for key in (
        "id", "class", "role", "itemprop", "itemtype", "name", "aria-label",
    ))
    return _NON_DOCUMENT_PANEL.search(re.sub(r"(?<=[a-z])(?=[A-Z])", " ", markers))


def _other_panel(node):
    return (_panel_marker(node) or _notice_excluded(node)
            or node.get("role", "").lower() in {"textbox", "searchbox", "combobox", "button", "link"}
            or "contenteditable" in node.attrib or "onclick" in node.attrib)


def _document_blocks(region, *, bulletin=False, skip=None):
    # Work on the source tree before detaching anything. A control or a hidden
    # fragment *inside* a sentence cannot safely be deleted from its text.
    if (region.text or "").strip() or any((child.tail or "").strip() for child in region):
        return []
    blocks = []
    for block in region:
        if block is skip or not isinstance(block.tag, str) or not _recovery_visible(block):
            continue
        if bulletin and block.tag in {"input", "button", "label"}:
            continue
        if (bulletin and block.tag == "div" and block.find(".//input") is not None
                and not (block.text or "").strip()
                and all(child.tag in {"label", "input", "button"} and not (child.tail or "").strip()
                        for child in block.iterdescendants())):
            continue
        if block.tag in {"aside", "nav", "footer"} or (
                block.tag in {"div", "section", "article"} and _other_panel(block)):
            continue
        for node in block.iter():
            if not isinstance(node.tag, str):
                continue
            if (node.tag in {"form", "input", "button", "select", "textarea", "label", "fieldset"}
                    or (node is not block and node.tag == "article")
                    or (node.attrib and (_other_panel(node) or _disclosure_restricted(node)
                                         or _body_restricted(node, authored=True)
                                         or (_body_chrome(node) and node.tag != "script")))):
                return []
        blocks.append(block)
    return blocks


def _bulletin_blocks(form):
    # Some read-only bulletin templates name the entire form searchForm.
    # A title corroborated by head/title, substantial prose and one data grid
    # can stand on their own. Do not unwrap an arbitrary search panel.
    if (not _search_or_login_form(form) or _login_form(form) or _other_panel(form)
            or form.get("action") or "onsubmit" in form.attrib
            or form.xpath(".//form|.//textarea|.//select|.//fieldset|.//*[@contenteditable or @formaction]")
            or any(node.get("role", "").lower() in {"textbox", "searchbox", "combobox", "spinbutton"}
                   for node in form.xpath(".//*[@role]"))
            or any(node.get("type", "").lower() not in {"hidden", "search"}
                   and not (node.get("type", "text").lower() == "text"
                            and node.get("name", "").lower() in {"q", "query", "keyword", "searchkeyword"})
                   for node in form.iter("input"))
            or (form.get("id") and form.getroottree().xpath('//*[@form=$id]', id=form.get("id")))):
        return []
    blocks = _document_blocks(form, bulletin=True)
    if (not blocks or blocks[0].tag != "h1" or not _matches_document_heading(blocks[0])
            or re.search(r"검색|로그인|댓글|\b(?:search|login|sign in)\b", _text(blocks[0]), re.I)
            or any(block.tag not in {"p", "table", "blockquote"} for block in blocks[1:])):
        return []
    tables = [block for block in blocks if block.tag == "table"]
    if (len(tables) != 1 or not _notice_table(tables[0], bulletin=True)
            or any(_ACCOUNT_FIELD.search(_text(cell)) for cell in tables[0].iter("th"))):
        return []
    index = blocks.index(tables[0])
    leads = [block for block in blocks[1:index] if block.tag == "p"]
    if (leads and all(not p.xpath(".//a") and len(_form_visible_text(p)) >= 80 for p in leads)
            and all(block.get("role") == "note" or _NOTE_PREFIX.match(_text(block))
                    for block in blocks[index + 1:])):
        return blocks
    return []


def _prose_block(block):
    if block.tag == "p":
        text = block.xpath(".//text()[not(ancestor::a or ancestor::script) and normalize-space()]")
        return any(char.isalnum() for run in text for char in run)
    return (block.tag in {"section", "div"}
            and ("articleBody" in block.get("itemprop", "").split()
                 or _ARTICLE_BODY_CLASSES.intersection(block.get("class", "").split())
                 or (block.tag == "section" and block.xpath("./h2[not(.//a)]")))
            and any(_prose_block(p) for p in block.iterchildren("p")))


_DOCUMENT_TOOL = re.compile(r"공유|프린트|인쇄|(?:주소|링크|url)\s*복사|\b(?:share|print|copy (?:link|url))\b", re.I)
_ACCOUNT_PANEL = re.compile(
    r"(?:고객|회원|개인)\s*(?:정보|명|번호|아이디)|(?:customer|member|user|personal)[-_ ]?"
    r"(?:info|name|id|number|details)|로그인|\b(?:log ?in|sign in)\b", re.I,
)


def _account_marker(node):
    return _login_marker(node) or _ACCOUNT_PANEL.search(" ".join(
        node.get(key, "") for key in ("id", "class", "name", "aria-label", "itemprop", "itemtype")
    ))


def _document_tools_only(selected):
    # Never skip prose or an image outside the buttons, even if the region
    # calls itself a toolbar.
    buttons = list(selected.iter("button"))
    if (not 2 <= len(buttons) <= 12
            or any(node.tag not in {"button", "span", "i", "img", "ul", "ol", "li", "div"}
                   or "form" in node.attrib or "formaction" in node.attrib or _account_marker(node)
                   or _body_restricted(node, authored=True) or _disclosure_restricted(node)
                   for node in selected.iterdescendants())
            or selected.xpath(".//text()[normalize-space() and not(ancestor::button)]"
                              "|.//img[not(ancestor::button)]")):
        return False
    for button in buttons:
        label = " ".join([_text(button), button.get("title", ""), button.get("aria-label", ""),
                          *button.xpath(".//img/@alt")])
        if (button.get("type", "button").lower() != "button" or len(label) > 120
                or _ACCOUNT_PANEL.search(label) or not _DOCUMENT_TOOL.search(label)):
            return False
    return True


def _article_after_tools(main, selected):
    # Some templates label the page actions as an article, wrapping them
    # separately from the document. Consider only the sole other article.
    articles = main.xpath(".//article")
    if len(articles) != 2 or articles[0] is not selected:
        return None
    article = articles[1]
    if (not _record_visible(article) or not _record_visible(selected.getparent())
            or selected.get("role", "").lower() not in {"", "toolbar"}
            or _body_restricted(selected, authored=True) or _disclosure_restricted(selected)):
        return None
    for region in articles:
        if (_other_panel(region) or _account_marker(region)
                or any(node.tag not in {"html", "body", "main", "div", "section", "header"}
                       or _other_panel(node) or _account_marker(node) for node in region.iterancestors())):
            return None
    # An isolated hidden state form can accompany the tools. A sign-in
    # panel or a data-entry form in this main makes the scope uncertain.
    if (main.xpath('.//input[translate(@type,"HIDDEN","hidden")!="hidden"]|.//select|.//textarea')
            or any(_account_marker(form) or form.get("action") or _text(form)
                   or any(child.tag != "input" for child in form) for form in main.iter("form"))):
        return None
    # Require an intact, independently titled read-only document. Do not
    # stitch around a hidden condition, a form, a comment or a link card.
    blocks = _document_blocks(article)
    if not blocks or len(blocks) != len(article):
        return None
    allowed = _TABLE_ELEMENTS | _HEADING_INLINE | {
        "header", "section", "div", "img", "br", "p", "ol", "ul", "li", "blockquote",
    }
    if any((node.tag not in allowed and not _HEADING_TAG.fullmatch(node.tag))
           or (node.attrib and (_account_marker(node)
                                or node.get("role", "").lower() not in {"", "heading", "region", "note"}))
           for node in article.iterdescendants()):
        return None
    text = _text(article)
    if _ACCOUNT_FIELD.search(text) or _ACCOUNT_PANEL.search(text) or _NON_DOCUMENT_PANEL.search(text):
        return None
    heading = next((node for node in article.iterdescendants() if _HEADING_TAG.fullmatch(node.tag)), None)
    if heading is None or not _matches_document_heading(heading, allow_suffix=True):
        return None
    lead = heading.getnext()
    if lead is None or lead is not article.find(".//p") or len(_text(lead)) < 60:
        return None
    for link in article.iter("a"):
        # Omit only stand-alone booking actions, never an inline qualification.
        row = link.getparent()
        if (row.tag != "div" or len(row) != 2 or row[1] is not link or not _HEADING_TAG.fullmatch(row[0].tag)
                or not re.fullmatch(r"[가-힣 ]{0,40}(?:예약|신청)(?:하기)?|(?:reserve|book|apply)(?: now)?", _text(link), re.I)
                or any(node.tag not in _HEADING_INLINE for node in link.iterdescendants())
                or (row.text or "").strip() or (row[0].tail or "").strip() or (link.tail or "").strip()):
            return None
    return article, blocks


def _public_main_blocks(root, selected):
    """Recover only a self-contained public main or a parallel series of headed articles."""
    if selected.tag != "article" and selected.find(".//form") is None:
        return None
    mains = [node for node in root.xpath("//main|//*[@role='main']") if _recovery_visible(node)]
    if not mains and selected.tag == "body":
        mains = [selected]
    if len(mains) != 1:
        return None
    main, = mains
    if any(node.tag not in {"html", "body", "div", "section", "main"} or _other_panel(node)
           for node in (main, *main.iterancestors())):
        return None
    if selected.getparent() is main and len(main) == 1:
        return None
    if (selected.tag == "article" and main in selected.iterancestors() and selected.find(".//button") is not None
            and _document_tools_only(selected)):
        return _article_after_tools(main, selected)
    unavailable = selected.tag == "article" and (
        not _recovery_visible(selected) or any(_panel_marker(n) for n in (selected, *selected.iterancestors()))
        or not any(((node.text or "").strip() or node.tag in {"img", "math", "pre", "table"}
                    or any((child.tail or "").strip() for child in node)) and _recovery_visible(node)
                   for node in selected.iter() if isinstance(node.tag, str))
    )
    if selected.tag != "article" or unavailable:
        forms = main.findall("form")
        if (len(forms) == 1 and _recovery_visible(forms[0]) and not (main.text or "").strip()
                and all(not (child.tail or "").strip()
                        and (child is forms[0] or child is selected or not _recovery_visible(child)) for child in main)):
            blocks = _bulletin_blocks(forms[0])
            if blocks:
                return forms[0], blocks
        if selected.tag != "article":
            return None
    if not unavailable and (selected.getparent() is not main or len(main.findall("article")) < 2):
        return None
    blocks = _document_blocks(main, skip=selected if unavailable else None)
    if not blocks:
        return None
    articles = [block for block in blocks if block.tag == "article"]
    if not articles:
        if (any(_prose_block(block) for block in blocks)
                and all(block.tag in {"h1", "h2", "p", "table", "blockquote", "pre", "ol", "ul"}
                        or _prose_block(block) for block in blocks)):
            return main, blocks
        return None
    if (blocks != articles and not (blocks[0].tag == "h1" and blocks[1:] == articles)
            or not unavailable and len(articles) < 2):
        return None
    levels = set()
    for article in articles:
        headings = article.xpath("./h1|./h2|./h3")
        if (len(headings) != 1 or not _text(headings[0]) or headings[0].xpath(".//a")
                or (len(articles) > 1 and _matches_document_heading(headings[0]))
                or not any(_prose_block(block) for block in article)):
            return None
        levels.add(headings[0].tag)
    return (main, blocks) if len(levels) == 1 else None


def _breadcrumb_title(root):
    """Some sites publish Home as og:title and the page path as og:site_name."""
    titles = root.xpath("./head/title")
    trails = _meta_values(root, {"og:site_name"})
    if (len(titles) != 1 or len(trails) != 1
            or _meta_values(root, {"og:title"}) != [("og:title", "Home")]):
        return None
    title = _text(titles[0])
    trail = trails[0][1]
    if len(title) > 200 or title not in {trail, trail + ">상세"}:
        return None
    parts = [part.strip() for part in trail.split(">")]
    if not (2 <= len(parts) <= 8 and all(parts) and re.search("[가-힣]{2}", parts[-1])):
        return None
    headings = [h for h in root.xpath("./body//h1|./body//h2")
                if _SPACE.sub(" ", h.text or "").strip() == _text(h) == parts[-1] and _record_visible(h)
                and not any(n.tag in {"a", "aside", "form", "button", "details"}
                            for n in (h, *h.iterancestors()))]
    return title if len(headings) == 1 else None


def _ordered_document_scope(main):
    # A document can place authored, linked clauses in a wrapper separate from
    # the navigational article cards and notices. Look for repeated headings
    # followed by their own ordered lists of addressable clauses.
    matches = []
    for region in main.xpath(".//div[@id][h2 and p and count(h3) >= 2 and ol/li[@id]]"
                             "|.//section[@id][h2 and p and count(h3) >= 2 and ol/li[@id]]"):
        if not _recovery_visible(region) or not _recovery_visible(region.find("h2")):
            continue
        headings_with_clauses = set()
        heading = None
        for child in region:
            if not isinstance(child.tag, str) or not _recovery_visible(child):
                continue
            if _HEADING_TAG.fullmatch(child.tag):
                heading = child if child.tag == "h3" and _text(child) else None
            if heading is not None and child.tag == "ol" and any(
                    _recovery_visible(item) and _text(item) for item in child.xpath("./li[@id]")):
                headings_with_clauses.add(heading)
        if len(headings_with_clauses) >= 2:
            matches.append(region)
    return matches[0] if len(matches) == 1 else None


def _headed_tables_scope(body):
    # Legacy document exports often style the header cells as bold TDs. Keep
    # their original tags and preserve sibling heading/table order.
    matches = []
    for region in [body, *body.xpath("./div[count(table) >= 2]")]:
        tables = region.findall("table")
        if len(tables) < 2 or not _recovery_visible(region):
            continue
        heading = None
        headings_with_tables = set()
        for child in region:
            if not isinstance(child.tag, str) or not _recovery_visible(child):
                continue
            if _HEADING_TAG.fullmatch(child.tag) and _text(child):
                heading = child
            if child.tag != "table" or heading is None:
                continue
            rows = child.xpath(_RECOVERY_TABLE_ROWS)
            if len(rows) < 2 or not _recovery_visible(rows[0]):
                continue
            cells = rows[0].xpath("./th|./td")
            if len(cells) >= 2 and all(
                    _recovery_visible(cell) and _text(cell)
                    and (cell.tag == "th" or cell.xpath(".//b|.//strong")) for cell in cells):
                headings_with_tables.add(heading)
        if len(headings_with_tables) >= 2:
            matches.append(region)
    return matches[0] if len(matches) == 1 else None


def _intro_scope(root, selected, title):
    document_title = _SPACE.sub(" ", "".join(root.xpath("/html/head/title/text()"))).strip()
    if selected.tag != "article" or selected.xpath(".//p[normalize-space()]|.//section"):
        return None, None
    matches = []
    for region in root.xpath("//section[@id][not(ancestor::article or ancestor::section)]"):
        if selected in region.iterdescendants("article") or not _recovery_visible(region):
            continue
        headings = [node for node in region.xpath("./h1|./h2|./div/h1|./div/h2")
                    if _recovery_visible(node)]
        if len(headings) != 1:
            continue
        heading = headings[0]
        label = _text(heading)
        if not label or not any(re.search(r"(?<!\w)" + re.escape(label) + r"(?!\w)", value, re.I)
                                for value in (title, document_title)):
            continue
        lead = heading.getnext()
        while lead is not None and not isinstance(lead.tag, str):
            lead = lead.getnext()
        if (lead is not None and lead.tag in {"p", "div"} and _recovery_visible(lead)
                and not lead.xpath(".//a|.//form|.//article|.//section|.//script")
                and len(_text(lead).split()) >= 8):
            matches.append((region, heading))
    return matches[0] if len(matches) == 1 else (None, None)


def _layout_record_form(main, dialog):
    """A viewer dialog can be the sole article inside a read-only detail page."""
    if (not (_body_identity_tokens(dialog) & {"dialog", "popup", "modal"}
             or dialog.get("role") in {"dialog", "alertdialog"})
            or dialog.find(".//button") is None or len(_text(dialog)) >= 300
            or main.xpath(".//article") != [dialog] or main.find(".//table") is not None):
        return False
    forms = list(main.iterancestors("form"))
    if len(forms) != 1:
        return False
    form, = forms
    # Permit hidden state and non-submitting viewer buttons. Even controls
    # outside main can make this a search, login or data-entry form.
    return not (
        _search_or_login_form(form) or "action" in form.attrib or "onsubmit" in form.attrib
        or form.get("method", "get").lower() not in {"get", "post"}
        or form.xpath('.//form|.//textarea|.//fieldset|.//*[@contenteditable or @formaction]'
                      '|.//select[@name or not(ancestor::nav)]|.//label[not(ancestor::nav)]'
                      '|.//input[translate(@type,"HIDDEN","hidden")!="hidden"]'
                      '|.//button[translate(@type,"BUTTON","button")!="button"]')
        or any(node.get("role", "").strip().lower() in {"textbox", "searchbox", "combobox", "spinbutton"}
               for node in form.xpath(".//*[@role]"))
        or (form.get("id") and main.getroottree().xpath('//*[@form=$id]', id=form.get("id")))
    )


def _record_visible(node):
    # Validate the original lineage before detaching any text from the page.
    return (_recovery_visible(node) and all(
        not _disclosure_restricted(part) and not _notice_excluded(part)
        and "onclick" not in part.attrib and "data-tex" not in part.attrib and "contenteditable" not in part.attrib
        and part.get("role", "").strip().lower() in {"", "main", "region", "heading"}
        and not _body_identity_tokens(part).intersection({"dialog", "recommendations", "carousel"})
        for part in (node, *node.iterancestors())
    ))


def _record_paragraphs(prose):
    # A single text column may have a trailing viewer button. Do not join
    # adjacent columns or skip a qualification between paragraphs.
    after = prose.getnext()
    if (prose.tail or "").strip() or (after is not None and after.tag == "p"):
        return []
    if prose.tag == "p":
        return [prose]
    column = prose.find("div")
    if column is None:
        column = prose
    for wrapper in {prose, column}:
        if (wrapper.text or "").strip():
            return []
        for child in wrapper:
            if (child.tail or "").strip():
                return []
            if child is column or (wrapper is column and child.tag in {"p", "br"}):
                continue
            if child.tag != "button" or child.getnext() is not None:
                return []
    return [p for p in column.findall("p") if _text(p)]


class _RecoveredBody(NamedTuple):
    scope: lxml_html.HtmlElement | None = None
    mode: str | None = None
    intro_heading: lxml_html.HtmlElement | None = None
    record_title: str | None = None


def _layout_record_scope(main, selected):
    if not _layout_record_form(main, selected):
        return None
    # Require one definition group immediately followed by the description.
    # Its values corroborate the record identity, never become body prose.
    lists = main.xpath(".//dl")
    if not lists:
        return None
    fields = lists[-1]
    while fields.getnext() is None and fields.getparent() is not main:
        fields = fields.getparent()
    prose = fields.getnext()
    if (prose is None or prose.tag not in {"div", "section", "p"}
            or fields.tag not in {"dl", "ul", "section", "div"} or (fields.tail or "").strip()
            or fields.xpath("self::dl|.//dl") != lists or not _record_visible(fields)):
        return None
    inline = {"b", "br", "em", "i", "small", "span", "strong"}
    record = {}
    title_keys = set()
    for row in lists:
        if (any(parent.tag not in {"html", "body", "main", "form", "div", "section", "ul", "li"}
                for parent in row.iterancestors())
                or [child.tag for child in row] != ["dt", "dd"] * len(row.findall("dt"))):
            return None
        for value in row.findall("dd"):
            label = value.getprevious()
            key = _text(label)
            if key.casefold() in {"제목", "작품명", "자료명", "title"}:
                title_keys.add(key)
            if key in record:
                return None
            if (key and _text(value) and all(
                    _record_visible(node) and (node is field or node.tag in inline)
                    for field in (label, value) for node in field.iter())):
                record[key] = _text(value)
    values = set(record.values())

    headings = main.xpath(f".//*[{_BODY_HEADING}][not(ancestor::article)]")
    preceding = set(fields.xpath(f"preceding::*[{_BODY_HEADING}]"))
    if (len(values) < 3 or not headings or headings[0] not in preceding
            or any(h.tag <= headings[0].tag for h in headings[1:])):
        return None
    heading = headings[0]
    if len(_text(heading)) > 512:
        return None
    parts = {part.strip() for part in re.split(r"[|·/—–]", _text(heading))} & values
    if len(parts) < 2:
        return None
    # A quoted artist cannot stand in for an explicitly labelled work title.
    if title_keys:
        parts &= {record.get(key) for key in title_keys}
        if len(parts) != 1 or len(title_keys) != 1:
            return None

    paragraphs = _record_paragraphs(prose)
    if (not paragraphs or len(_text(paragraphs[0])) < 100
            or len(set(map(_text, paragraphs))) != len(paragraphs)):
        return None
    # A prefix of another work's title (including a numbered sequel) is insufficient.
    text = _text(paragraphs[0])
    quotes = ("〈〉", "《》", "「」", "『』", "“”", "‘’", '""', "''")
    # A subsection headed by another work can mention this one in comparison.
    for subheading in headings[1:]:
        if subheading in preceding:
            label = _text(subheading)
            if any(label.startswith(left) and label.endswith(right) and label[1:-1] not in parts
                   for left, right in quotes):
                return None
    if not any(len(part) > 1 and any(c.isalpha() for c in part) and left + part + right in text
               for part in parts for left, right in quotes):
        return None
    scope = lxml_html.Element("div")
    for block in [heading, *paragraphs]:
        if ((block.tail or "").strip()
                or any(parent.tag not in {"html", "body", "form", "main", "div", "section", "header"}
                       for parent in block.iterancestors())
                or any((node is not block and node.tag not in inline) or not _record_visible(node)
                       for node in block.iter())):
            return None
        copied = copy.deepcopy(block)
        copied.tail = None
        scope.append(copied)
    return _RecoveredBody(scope, "record", record_title=next(iter(parts)) if title_keys else None)


def _source_structure_scope(root, selected, title, *, intact_dom):
    if selected.tag == "body":
        return _RecoveredBody(_headed_tables_scope(selected), "tables")
    if selected.tag != "article":
        return _RecoveredBody()
    mains = [node for node in root.xpath("//main|//*[@role='main']") if _recovery_visible(node)]
    if len(mains) == 1 and mains[0] not in selected.iterancestors():
        return _RecoveredBody(_ordered_document_scope(mains[0]), "clauses")
    # A stylesheet removal may have erased a field or part of a qualification.
    if len(mains) == 1 and intact_dom:
        return _layout_record_scope(mains[0], selected) or _RecoveredBody()
    if not mains:
        region, heading = _intro_scope(root, selected, title)
        return _RecoveredBody(region, "intro", heading)
    return _RecoveredBody()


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


def _omit_body_part(node, omissions):
    parent = node.getparent()
    if parent is None:
        return
    if node.tag in _TABLE_PARTS:
        # A trailing row outside any group has no subsequent cells to shift.
        if not (node.tag == "tr" and "hidden" in node.attrib
                and parent.tag == "table" and node.getnext() is None):
            _empty_table_part(node)
            return
    if node.tag == "li" and parent.tag == "ol":
        # The omitted item may have changed the counter. Reversed lists can
        # even depend on the total length. Do not infer survivors' numbers.
        _suppress_ordinals(parent)
        omissions.add("ordinals")
    if node.tag not in _FLOW_BLOCKS and next(node.iterancestors("a"), None) is not None:
        # Body pruning can run before NavigationScope.prune_label. Preserve
        # the same word boundary when an excluded label fragment is removed.
        node.tail = " " + (node.tail or "")
    _drop(node)
    if parent.tag == "li" and not len(parent) and not (parent.text or "").strip():
        _omit_body_part(parent, omissions)


def _withhold_inline_unit(node, root, omissions):
    # Removing only an inline token can turn an exclusion into permission,
    # or concatenate digits into an amount absent from the source.
    unit = node
    while unit is not root and unit.tag not in _FLOW_BLOCKS:
        unit = unit.getparent()
        if unit is None:
            return  # Already withheld with another fragment of the same unit.
    if unit is not root and unit.tag in _TEXT_UNITS:
        _omit_body_part(unit, omissions)
        return
    # Mixed-content wrappers can contain independent public paragraphs. Only
    # omit the run of inline siblings interrupted by this fragment.
    first = node
    while first.getparent() is not unit:
        first = first.getparent()
    previous = first.getprevious()
    if (first is node and node.tag != "svg" and previous is not None and previous.tag in _FLOW_BLOCKS
            and not (previous.tail or "").strip() and (node.tail or "")[:1].isspace()):
        # A separate element between a block boundary and a whitespace-led
        # public tail cannot join two fragments of a sentence.
        _drop(node)
        return
    while previous is not None and previous.tag not in _FLOW_BLOCKS:
        first = previous
        previous = first.getprevious()
    if previous is None:
        unit.text = None
    else:
        previous.tail = None
    while first is not None and first.tag not in _FLOW_BLOCKS:
        following = first.getnext()
        unit.remove(first)
        first = following


def _prune_recovered_structure(content, heading_path, omissions):
    if heading_path:
        heading = content
        for index in heading_path:
            heading = heading[index]
        # Omit the ribbon of links before the authored title. The title can
        # have its own wrapper, with a separate credit block after it.
        chain = [heading]
        if heading.getparent() is not content:
            chain.append(heading.getparent())
        for first in chain:
            first.getparent().text = None
            for previous in list(first.itersiblings(preceding=True)):
                first.getparent().remove(previous)
        for node in content.xpath(".//a[@data-toggle or @aria-expanded]|.//span[normalize-space()='|']"
                                  "|.//article"):
            _drop(node)
    for node in list(content.iterdescendants()):
        if isinstance(node.tag, str) and _recovery_restricted(node) and not _body_access_limited(node):
            _omit_body_part(node, omissions)


def _authored_body_copy(region, scope, title):
    content = copy.deepcopy(scope)
    heading = _body_heading(region, scope, title)
    if heading is None:
        return content, content
    # Keep the original heading separate from intervening navigation and ads.
    wrapper = lxml_html.Element("div")
    content.tail = None
    parts = _article_header_parts(heading) if region.tag == "article" else [heading]
    for source in parts:
        part = copy.deepcopy(source)
        part.tail = None
        if source is not heading and part.tag != "blockquote":
            for image in part.xpath(".//img"):
                _drop(image)
            if part.tag in {"div", "p"}:
                part.tag = "span"
            paragraph = lxml_html.Element("p")
            paragraph.append(part)
            part = paragraph
        wrapper.append(part)
    wrapper.append(content)
    return wrapper, content


def _prune_generic_body(content, *, authored: bool, disclosures=None, in_disclosure=False, omissions=None) -> bool:
    if omissions is None:
        omissions = set()
    interrupted = []
    access_limited = _prune_body_subtree(
        content, authored, disclosures, in_disclosure, omissions, interrupted,
    )
    for node in interrupted:
        _withhold_inline_unit(node, content, omissions)
    return access_limited


_ICON_HOLDERS = ("a", "button", "label", "h1", "h2", "h3", "h4", "h5", "h6")
_VALUE_START = re.compile(r"[\d.,+\-−±≤≥<>=~≈%‰°$€£¥₩(]")
_VALUE_END = re.compile(r"[\d+\-−±≤≥<>=~≈%‰°$€£¥₩]$")


def _svg_beside_value(svg) -> bool:
    """Whether an amount is next to this picture, which could then be its sign, unit or operator."""
    steps = 0
    for forward in (True, False):
        current = svg
        text = (svg.tail or "").strip() if forward else ""
        while not text:
            steps += 1
            if steps > 60:
                return True   # Too deep to tell: keep withholding the unit.
            sibling = current.getnext() if forward else current.getprevious()
            if sibling is None:
                parent = current.getparent()
                if parent is None:
                    break
                if not forward:
                    text = (parent.text or "").strip()
                if text or parent.tag in _FLOW_BLOCKS:
                    break
                current = parent
                if forward:
                    text = (parent.tail or "").strip()
                continue
            if not forward and (text := (sibling.tail or "").strip()):
                break
            if sibling.tag in _FLOW_BLOCKS:
                break
            inside = [part.strip() for part in itertools.islice(sibling.itertext(), 40) if part.strip()]
            if isinstance(sibling.tag, str) and sibling.tag != "svg" and inside:
                text = inside[0] if forward else inside[-1]
            elif forward:
                text = (sibling.tail or "").strip()
            current = sibling
        if text and (_VALUE_START.match(text) if forward else _VALUE_END.search(text)):
            return True
    return False


def _prune_body_subtree(content, authored, disclosures, in_disclosure, omissions, interrupted):
    # Walk only retained subtrees. A hidden or restricted ancestor cannot
    # contribute prose, tables, code, or fallback protection placeholders.
    access_limited = False
    admitted = disclosures is not None and content in disclosures
    in_disclosure = in_disclosure or admitted
    closed = content.tag == "details" and "open" not in content.attrib and not admitted
    summary = content.find("summary") if closed else None
    if closed:
        content.text = None
        if summary is not None:
            summary.tail = None
    for node in list(content):
        if closed and node is not summary:
            content.remove(node)  # drop_tree would reattach the hidden tail.
            continue
        if not isinstance(node.tag, str):
            continue
        limited = in_disclosure and _disclosure_restricted(node)
        access_restricted = ((in_disclosure or disclosures is not None)
                             and _disclosure_access_limited(node)
                             and (in_disclosure or node.tag == "details" or node.find(".//details") is not None))
        inert_math = (node.tag == "script"
                      and node.get("type", "").lower().split(";", 1)[0].strip() == "math/tex")
        if (limited or access_restricted or _body_restricted(node, authored=authored or in_disclosure)
                or ((authored or in_disclosure) and _body_chrome(node) and not inert_math)):
            restricted = access_restricted or _body_access_limited(node)
            if restricted and interrupted is not None and node.tag not in _FLOW_BLOCKS:
                interrupted.append(node)
                access_limited = True
            else:
                access_limited |= restricted and bool(_text(node))
                _omit_body_part(node, omissions)
        elif (node.tag == "svg" and interrupted is not None
              and ((node.tail or "").strip() or (content.text or "").strip()
                   or any(parent.tag in _TEXT_UNITS for parent in node.iterancestors()))):
            # SVG text, paths and styles are not a reliable sequence of
            # characters. Never render a signless value in their place.
            if authored or _svg_beside_value(node):
                interrupted.append(node)
                omissions.add("svg")
            elif next(node.iterancestors(*_ICON_HOLDERS), None) is not None:
                node.tail = " " + (node.tail or "")   # an ordinary menu, button or heading icon
                _drop(node)
            else:
                # It may be a tick or a cross. Say that something was there instead of guessing.
                node.tail = " ⟦icon⟧ " + (node.tail or "")
                _drop(node)
                omissions.add("icon")
        else:
            access_limited |= _prune_body_subtree(
                node, authored, disclosures, in_disclosure, omissions, interrupted,
            )
    if admitted:
        content.set(_DISCLOSURE_ATTRIBUTE, "open" if "open" in content.attrib else "collapsed_by_default")
    return access_limited


_GITHUB_BLOB_LANGUAGES = {
    ".md": ("Markdown", ""), ".markdown": ("Markdown", ""), ".txt": ("Text", "text"),
    ".py": ("Python", "python"), ".js": ("JavaScript", "javascript"), ".ts": ("TypeScript", "typescript"),
    ".json": ("JSON", "json"), ".html": ("HTML", "html"), ".css": ("CSS", "css"),
    ".sh": ("Shell", "sh"), ".go": ("Go", "go"), ".rs": ("Rust", "rust"),
}
_GITHUB_PAYLOAD_LIMIT = 4 * 1024 * 1024
_GITHUB_SOURCE_LIMIT = 1024 * 1024
_GITHUB_MAX_LINES = 20_000
_GITHUB_FILE_PATH = re.compile(r"/([\w.-]+)/([\w.-]+)/blob/(.+)", re.ASCII)
_GITHUB_BLOB_CONTRACT = "github_blob_v1"
_SCRIBD_DOCUMENT_PATH = re.compile(r"^/document/\d+(?:/|$)")
_SCRIBD_DOCUMENT_CONTRACT = "scribd_document_v1"
_GITHUB_MARKDOWN_COMMENT = re.compile(r"<!--(?!>|->)(?:(?!<!--|--!?>).)*-->", re.S)
_GITHUB_MARKDOWN_HTML = re.compile(r"(?i)<(?:[/!?]|[a-z][\w-]*(?=[\s/>]))")
_GITHUB_MARKDOWN_ACTIVE_LINK = re.compile(
    r"(?:\](?:\(|:)<?|<)(?:javascript|vbscript|data):", re.I,
)


def _github_safe_markdown(source):
    # The typed blob is still untrusted. Keep normal Markdown and source
    # comments, but leave any raw HTML or unsafe destination unverified.
    without_comments = _GITHUB_MARKDOWN_COMMENT.sub(lambda match: match[0][4:-3], source)
    destinations = re.sub(r"[\x00-\x20\x7f]+|\\(?=:)", "", unescape(without_comments))
    return (not _GITHUB_MARKDOWN_HTML.search(without_comments)
            and not _GITHUB_MARKDOWN_ACTIVE_LINK.search(destinations))


def _github_line_payload(app, target):
    declared = app.xpath('./script[@type="application/json" and @data-target="react-app.embeddedData"]')
    if len(declared) != 1 or not declared[0].text or len(declared[0].text) > _GITHUB_PAYLOAD_LIMIT:
        raise ValueError("payload_missing_or_oversized")

    def unique_fields(items):
        fields = dict(items)
        if len(fields) != len(items):
            raise ValueError("duplicate_payload_field")
        return fields

    payload = json.loads(declared[0].text, object_pairs_hook=unique_fields)["payload"]
    layout = payload["codeViewLayoutRoute"]
    view = payload["codeViewBlobLayoutRoute"]
    blob = view["blob"]
    repo, ref, path = layout["repo"], layout["refInfo"], layout["path"]
    owner, name, target_relative = _GITHUB_FILE_PATH.fullmatch(unquote(target.path)).groups()
    if (not isinstance(path, str) or not isinstance(ref["name"], str)
            or any(part in {"", ".", ".."} for value in (path, ref["name"]) for part in value.split("/"))
            or re.search(r"[\\\x00-\x20\x7f?#]", path + ref["name"])
            or target_relative != ref["name"] + "/" + path
            or view["path"] != path or view["refInfo"]["name"] != ref["name"]
            or not re.fullmatch(r"[0-9a-f]{40}", ref["currentOid"])
            or view["refInfo"]["currentOid"] != ref["currentOid"]
            or repo["name"].casefold() != name.casefold() or repo["ownerLogin"].casefold() != owner.casefold()
            or repo["public"] is not True or repo["private"] is not False or layout["currentUser"] is not None
            or PurePosixPath(path).name != blob["displayName"]):
        raise ValueError("payload_identity_mismatch")
    initial = urlsplit(app.get("initial-path", ""))
    display = urlsplit(blob["displayUrl"])
    if (initial.scheme or initial.netloc or initial.fragment or unquote(initial.path) != unquote(target.path)
            or display.scheme != "https" or display.netloc.lower() != "github.com"
            or unquote(display.path) != unquote(target.path)):
        raise ValueError("payload_url_mismatch")
    header = blob["headerInfo"]
    if (blob["viewable"] is not True or blob["isPlain"] is not True or blob["truncated"] is not False
            or blob["large"] is not False or blob["renderImageOrRaw"] is not False or blob["image"] is not False
            or header["isGitLfs"] is not False or header["mode"] != "file"):
        raise ValueError("payload_not_complete_public_text")
    language, fence_lang = _GITHUB_BLOB_LANGUAGES[PurePosixPath(path).suffix.lower()]
    if blob["language"] != language:
        raise ValueError("payload_language_mismatch")
    lines = payload["codeViewBlobLayoutRoute.StyledBlob"]["rawLines"]
    counts = header["lineInfo"]
    if (not isinstance(lines, list) or not 0 < len(lines) <= _GITHUB_MAX_LINES
            or counts["truncatedLoc"] != str(len(lines))
            or any(not isinstance(line, str) or re.search(r"[\x00-\x08\x0a-\x1f\x7f]", line) for line in lines)
            or counts["truncatedSloc"] != str(sum(bool(line.strip()) for line in lines))
            or sum(map(len, lines)) + len(lines) > _GITHUB_SOURCE_LIMIT):
        raise ValueError("payload_line_count_or_size")
    source = "\n".join(lines)
    raw = source.encode("utf-8")
    prefix = header["shortPath"]
    if not raw.strip() or len(raw) + 1 > _GITHUB_SOURCE_LIMIT or not re.fullmatch(r"[0-9a-f]{7,40}", prefix):
        raise ValueError("payload_size_or_blob_id")
    # rawLines does not record a terminal newline. Accept only the exact join
    # whose Git blob hash agrees with the displayed blob ID, with or without LF.
    matches = [value for value in (raw, raw + b"\n") if sha1(
        f"blob {len(value)}\0".encode("ascii") + value, usedforsecurity=False,
    ).hexdigest().startswith(prefix)]
    if len(matches) != 1:
        raise ValueError("payload_blob_id_mismatch")
    if not fence_lang and not _github_safe_markdown(source):
        raise ValueError("payload_active_markdown")
    source = matches[0].decode("utf-8")
    if fence_lang:
        fence = "`" * max(3, max((len(run) + 1 for run in re.findall(r"`+", source)), default=3))
        source = fence + fence_lang + "\n" + source + ("" if source.endswith("\n") else "\n") + fence + "\n"
    return source, {"adapter": "github-public-file", "source_scope": "public_blob_raw_lines",
                    "repository": f"{owner}/{name}", "path": path, "ref": ref["name"],
                    "commit_oid": ref["currentOid"], "blob_id_prefix": prefix, "language": language,
                    "source_line_count": len(lines), "source_sha256": sha256(matches[0]).hexdigest()}


def html_source_contract(url: str) -> str | None:
    """Revision of a source-specific HTML extraction contract, when applicable."""
    target = urlsplit(url)
    if (target.scheme == "https" and target.netloc.lower() == "github.com"
            and _GITHUB_FILE_PATH.fullmatch(unquote(target.path))):
        return _GITHUB_BLOB_CONTRACT
    if (target.netloc.lower() in {"scribd.com", "www.scribd.com"}
            and _SCRIBD_DOCUMENT_PATH.match(unquote(target.path))):
        return _SCRIBD_DOCUMENT_CONTRACT
    return None


HTML_VISIBILITY_REVISION = "static-html-v7"


def _prune_static_html(root, *, preserve_gaps=False):
    # Avoid loading the style helpers, or traversing the full DOM in Python,
    # for ordinary pages with no embedded stylesheet.
    if next(root.iter("style"), None) is None:
        return None
    from .visual_source import VisualUnavailable, _static_hidden_html_nodes

    try:
        hidden = _static_hidden_html_nodes(root)
    except VisualUnavailable:
        raise ExtractionError("Embedded HTML visibility could not be checked within its static limits.") from None
    if not hidden:
        return None
    # Match every selector before editing the tree. Keep original image
    # positions even when an earlier image is removed from the projection.
    image_ordinals = list(enumerate(root.iter("img"), 1))
    scripts = (node for node in root.iter("script")
               if node.get("type", "").split(";", 1)[0].strip().lower() == "application/ld+json")
    script_indices = {node: index for index, node in enumerate(scripts)}
    topmost = [node for node in root.iter() if node in hidden
               and not any(parent in hidden for parent in node.iterancestors())]
    for node in topmost:
        if node.tag in {"html", "body"}:
            body = node if node.tag == "body" else node.find("body")
            if body is not None:
                body.clear()
        elif node.tag in _TABLE_PARTS:
            _empty_table_part(node)
        elif preserve_gaps and node.tag not in _FLOW_BLOCKS and _body_access_limited(node):
            # Keep only a blank restriction marker until source selection.
            # Removing it now could splice two public fragments together.
            node.clear(keep_tail=True)
            node.tag = "span"
            node.set("hidden", "")
            node.set("data-private", "")
        elif preserve_gaps and node.tag == "li" and node.getparent().tag == "ol":
            # Delay the numbering decision until the article is selected.
            node.clear(keep_tail=True)
            node.set("hidden", "")
        else:
            _drop(node)
    return image_ordinals, script_indices


def _select_github_blob(root, url):
    target = urlsplit(url)
    apps = root.xpath('//main//react-app[@app-name="code-view"]')
    if len(apps) == 1 and _body_visible(apps[0]) and not any(
        _body_access_limited(node) for node in apps[0].iterdescendants()
    ):
        try:
            return _github_line_payload(apps[0], target)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            pass
    # Avoid falling back to flattened code-view chrome and line gutters.
    return "", {"adapter": "github-public-file", "source_scope": "unverified_file_wrapper"}


def _public_metadata_text(node, *, include_disclosures=False):
    visible = copy.deepcopy(node)
    disclosures = _public_disclosures(visible, node, authored=True) if include_disclosures else None
    # This wrapper label is explicitly non-authored metadata. Keep its visible
    # tails independently from the interrupted-clause policy for source text.
    _prune_body_subtree(visible, True, disclosures, False, omissions=set(), interrupted=None)
    collapsed = (disclosures and bool(visible.xpath(f'.//details[@{_DISCLOSURE_ATTRIBUTE}="collapsed_by_default"]')))
    return _text(visible), bool(collapsed)


def _select_generated_description(root):
    wrappers = root.xpath('//*[@data-e2e="center-col-desktop-metadata"]')
    descriptions, labeled_wrapper = [], False
    for wrapper in wrappers:
        markers = wrapper.xpath('.//*[@data-e2e="ai-enhanced-tag"]')
        # A hidden marker still identifies a generated-content wrapper. Only
        # the visible label can be emitted as attribution.
        labeled_wrapper |= bool(markers)
        labels = [node for node in markers if _body_visible(node)]
        prose = _visible_body_nodes(wrapper, './/*[@data-e2e="description"]')
        titles = _visible_body_nodes(wrapper, './/h1[@data-e2e="doc_page_title"]/following-sibling::p[1]')
        if len(labels) == len(prose) == len(titles) == 1:
            label, _ = _public_metadata_text(labels[0])
            title, _ = _public_metadata_text(titles[0])
            description, collapsed = _public_metadata_text(prose[0], include_disclosures=True)
            if label and description and title:
                descriptions.append((label, description, title, collapsed))
    if not labeled_wrapper:
        return None
    if len(set(descriptions)) != 1:
        return None, {}
    label, description, title, collapsed = descriptions[0]
    return title, {"generated_description": {
        "label": label, "text": description[:4000], "truncated": len(description) > 4000,
        "source": "Scribd document wrapper", "source_scope": "generated_description",
        "authored_document_text": False,
        **({"contains_collapsed_by_default": True} if collapsed else {}),
    }}


def _file_wrapper_page(title, adapter, encoding_info, warnings, *, scope, markdown="", metadata=None, quality=None):
    limited = not markdown
    if limited:
        from ._html_markdown import _AuthoredBodyMarkdownConverter

        converter = _AuthoredBodyMarkdownConverter()
        identity = converter.escape(_SPACE.sub(" ", title).strip(), set())
        markdown = "## Document identity metadata (authored body unavailable)\n\n" + identity
    return {
        "title": title, "authors": [], "published_at": None, "encoding": encoding_info,
        "markdown": markdown,
        "engine": adapter, "representation": adapter, "content_scope": scope, "full_text": not limited,
        "content_kind": "metadata_observation" if limited else "public_file_source",
        "structured_metadata": metadata or {},
        "quality": {"method": "structural", "adapter": adapter, "source_scope": scope,
                    "status": "metadata_only" if limited else "extracted", "source_reviewed": False,
                    **({"body_usable": False} if limited else {}), **(quality or {})},
        "links": [], "resources": [], "warnings": warnings,
    }


def _absolute_url(raw: str, base: str, *, fragment: bool = False) -> str | None:
    try:
        joined = urljoin(base, raw.strip())
        clean = normalize_url(joined)
        suffix = urlsplit(joined).fragment
        return clean + ("#" + suffix if fragment and suffix else "")
    except (ValueError, TypeError):
        return None


def _resource_type(url: str, label: str, base: str, adapter: str) -> str | None:
    parsed = urlsplit(url)
    suffix = PurePosixPath(parsed.path).suffix.lower()
    lower = (label + " " + parsed.path).lower()
    if "transcript" in lower or "자막" in lower or "대본" in lower:
        return "transcript"
    if suffix == ".pdf" or (parsed.hostname == "arxiv.org" and parsed.path.startswith("/pdf/")):
        return "pdf"
    if suffix in {".docx", ".zip"}:
        return suffix[1:]
    if suffix in {".mp4", ".webm", ".mov", ".m4v"} or parsed.hostname in {
        "youtube.com", "www.youtube.com", "youtu.be", "vimeo.com", "player.vimeo.com",
    }:
        return "video"
    if suffix in {".txt", ".srt", ".vtt"}:
        return "text" if suffix == ".txt" else "transcript"
    source = urlsplit(base)
    if adapter.startswith("mit-ocw"):
        course_root = "/".join(source.path.split("/")[:3]) + "/"
        if parsed.hostname == source.hostname and parsed.path.startswith(course_root):
            return "course_page"
    if adapter == "mit-course-reading" and parsed.hostname == source.hostname:
        course_root = "/".join(source.path.split("/")[:5]) + "/"
        if parsed.path.startswith(course_root):
            return "course_page"
    if adapter.startswith("stanford") and parsed.hostname == source.hostname:
        return "video" if re.search(r"\b(video|lecture)\b", lower) else "course_page"
    if adapter in {"yale-open-course", "cmu-teaching"} and parsed.hostname == source.hostname:
        return "course_page"
    if adapter == "openstax-textbook" and parsed.hostname == source.hostname:
        book_root = "/".join(source.path.split("/")[:3]) + "/pages/"
        if parsed.path.startswith(book_root):
            return "book_section"
        if parsed.path.startswith("/l/"):
            # OpenStax shortlinks may lead to audio, video or another learning
            # resource. Keep the observed label without guessing the target.
            return "learning_resource"
    if parsed.hostname == source.hostname and "/courses/" in parsed.path:
        return "course_page"
    return None


def _attachment_hint(anchor, url: str, label: str) -> dict | None:
    """Describe an explicit filename hint, without certifying downloaded bytes."""
    formats = {"pdf", "docx", "epub", "hwp", "hwpx"}
    suffix = PurePosixPath(urlsplit(url).path).suffix.lower().lstrip(".")
    if suffix in formats:
        candidates = [("url_path", "." + suffix)]
    else:
        candidates = [("download_attribute", anchor.get("download", "")), ("link_label", label)]
        try:
            parameters = parse_qsl(urlsplit(url).query, max_num_fields=100)
        except ValueError:
            parameters = []
        for key, value in parameters:
            if re.sub(r"[_-]", "", key).casefold() in {
                "filename", "downloadfilename", "originalfilename", "orgfilename", "origfilename",
                "attachmentfilename", "attachfilename", "fname", "furl",
            }:
                candidates.append(("url_query_filename", value))
    for source, value in candidates:
        match = re.search(r"\.(pdf|docx|epub|hwpx|hwp)(?=$|[\s)\]}>'\"])", value, re.I)
        if match:
            kind = match.group(1).lower()
            hint = {"type": kind, "format_hint": kind, "format_hint_source": source,
                    "format_verified": False, "downloaded": False}
            if kind == "hwp":
                hint.update(parser_support="unsupported", unsupported_reason="legacy_hwp_not_supported")
            return hint
    return None


def _restrict_metadata_downloads(root, url, metadata, navigation, *, preprint=False):
    """Keep the original metadata-only classification, even when its link is withheld."""
    fields = ("same_version_pdf_candidates",) if preprint else ("full_text_links", "candidate_full_text_links")
    if not any(metadata.get(key) for key in fields):
        return
    targets = root.xpath(".//a[@href]|.//link[@href]|.//meta[@content]|.//object[@data]|.//iframe[@src]")
    if all(navigation.allows(node) for node in targets):
        return
    # A publisher's citation URL can differ from its link. Recheck its own
    # matching rules, never admit a new target or grant a broader text scope.
    view = prune_navigation(copy.deepcopy(root))
    public = {}
    if view is not None:
        if preprint:
            selected = select_research_square(view, url)
            if selected:
                public = selected[1]
        else:
            public = classify_scholarly_landing(view, url) or {}
    for key in fields:
        if key in metadata:
            metadata[key] = [item for item in metadata[key] if item in public.get(key, ())]


def _script_resource_diagnostics(root, navigation) -> tuple[list[dict], int, int]:
    """Keep unresolved source observations; never assemble or execute a URL."""
    unresolved = []
    script_links = 0
    for node in root.xpath('.//a[@href or @onclick]|.//button[@onclick]'):
        href = node.get("href", "").strip()
        handler = node.get("onclick", "").strip()
        script_href = re.sub(r"[\x00-\x20\x7f]", "", href).lower().startswith("javascript:")
        if (not handler and not script_href) or not navigation.allows(node):
            continue
        script_links += 1
        label = navigation.label(node) or node.get("title", "")
        observed = handler or href
        if len(unresolved) < 50 and re.search(
                r"download|filedown|downfile|첨부|다운로드|모집요강|\.(?:pdf|docx|epub|hwpx?)\b",
                label + " " + observed, re.I):
            unresolved.append({"label": label[:200], "reason": "script_navigation_unresolved",
                               "attribute": "onclick" if handler else "href",
                               "raw_attribute": observed[:200]})
    post_forms = sum(navigation.allows(form) for form in root.xpath('.//form[translate(@method,"POST","post")="post"]'))
    return unresolved, script_links, post_forms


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


def _authored_form(node, total_text_length: int) -> bool:
    """Distinguish content wrappers from search/login controls before removal."""
    if total_text_length >= 1000 and _prose_size(node) >= .6 * total_text_length:
        return True  # One form around the whole page, as ASP.NET emits; its search box is only a part.
    if _search_or_login_form(node):
        return False
    if node.xpath(".//table|.//h1|.//h2|.//h3|.//h4"):
        return True
    if any(len(_form_visible_text(paragraph)) >= 100 for paragraph in node.xpath(".//p")):
        return True
    length = len(_form_visible_text(node))
    return length >= 80 and length >= .6 * total_text_length


def _links_and_resources(root, resource_root, url: str, adapter: str, navigation):
    links = []
    for anchor in root.xpath(".//a[@href]"):
        if not navigation.allows(anchor):
            continue
        resolved = _absolute_url(anchor.get("href", ""), url)
        if resolved and resolved not in links:
            links.append(resolved)
        if len(links) >= MAX_LINKS:
            break
    resources = []
    seen = set()
    row_labels = {}
    for anchor in resource_root.xpath(".//a[@href]"):
        href = anchor.get("href", "")
        if not href or href.startswith("#") or not navigation.allows(anchor):
            continue
        resolved = _absolute_url(href, url, fragment=True)
        if not resolved or resolved in seen:
            continue
        label = navigation.label(anchor) or anchor.get("title", "")
        kind = _resource_type(resolved, label, url, adapter)
        hint = _attachment_hint(anchor, resolved, label)
        # Keep established typed resources unchanged. Filename-only hints apply
        # to download endpoints or previously unsupported document extensions.
        inferred = hint if hint and kind in {None, "course_page", "book_section", "learning_resource"} else None
        if inferred:
            kind = inferred["type"]
        if not kind:
            continue
        if len(label) < 16 or label.casefold() in {"download", "pdf", "html", "zip", "watch video"}:
            row = _first(anchor.xpath("ancestor::tr[1]"))
            # Other column headings do not describe this attachment. Only
            # borrow context from a data row and keep its cell boundaries.
            if row is not None and row.find("td") is not None:
                if row not in row_labels:
                    parts = (navigation.label(cell) for cell in row.iterchildren("th", "td"))
                    row_labels[row] = " ".join(filter(None, parts))[:400]
                label = row_labels[row] or label
        resources.append({"url": resolved, "label": (label or PurePosixPath(urlsplit(resolved).path).name)[:500],
                          "type": kind, **(inferred or {})})
        seen.add(resolved)
    for media in resource_root.xpath(".//iframe[@src]|.//video[@src]|.//video/source[@src]|.//track[@src]"):
        if not navigation.allows(media):
            continue
        src = media.get("src", "")
        resolved = _absolute_url(src, url)
        if resolved and resolved not in seen:
            if (adapter == "kff-health-news-article" and media.tag == "iframe"
                    and is_kff_documentcloud_embed(src)):
                resources.append({"url": src, "label": "DocumentCloud embedded document (URL only)",
                                  "type": "document_embed", "source": "iframe@src",
                                  "provider": "DocumentCloud", "downloaded": False})
                seen.add(resolved)
                continue
            kind = _resource_type(resolved, media.get("title", ""), url, adapter)
            if kind == "video" or media.tag in {"video", "source", "track"}:
                is_caption = media.tag == "track"
                resources.append({"url": resolved,
                                  "label": media.get("label") or media.get("title") or
                                  ("Caption track (URL only)" if is_caption else "Embedded video (URL only)"),
                                  "type": "transcript" if is_caption else "video", "downloaded": False})
                seen.add(resolved)
    return links, resources[:MAX_RESOURCES], len(resources)


def _uvu_handout_figures(content, url: str) -> dict:
    """Find teaching examples with captions next to the picture in UVU's handouts."""
    parts = urlsplit(url)
    if (parts.scheme != "https" or parts.netloc != "www.uvu.edu" or parts.query or parts.fragment
            or parts.path not in {"/writingcenter/handouts/author-date.html",
                                  "/writingcenter/handouts/notes-and-bibliography.html",
                                  "/writingcenter/handouts/mla-format.html"}
            or content.tag != "main" or content.get("id") != "content-wrap"):
        return {}
    figures = {}
    for node in content.xpath('.//div[' + _classes("region") + ']//p[' + _classes("text-center") + ']/img[@alt]'):
        source = node.get("src", "")
        if not node.get("alt", "").strip() or not re.fullmatch(
                r"/writingcenter/images/handouts/[a-z0-9_.-]+\.(?:png|svg|jpe?g|webp)", source, re.I):
            continue
        caption = node.getparent().getnext()
        if caption is not None and caption.tag == "p" and re.match(r"^(?:Figure|Fig\.)\s+\d+\.?\s+\S", _text(caption)):
            figures[node] = _text(caption)[:1500]
    return figures


def _sep_article_regions(content, url: str):
    source = urlsplit(url)
    if (source.scheme != "https" or source.netloc != "plato.stanford.edu" or source.query or source.fragment
            or not re.fullmatch(r"/entries/[a-z0-9-]+/?", source.path)):
        return None
    entries = content.xpath('.//div[@id="article"]/div[@id="article-content"]/div[@id="aueditable"][h1]')
    if len(entries) != 1:
        return None
    main = entries[0].xpath('./div[@id="main-text"]')
    bibliography = entries[0].xpath('./div[@id="bibliography"]')
    preamble = entries[0].xpath('./div[@id="preamble"]')
    return (main[0], bibliography[0], preamble[0]) if len(main) == len(bibliography) == len(preamble) == 1 else None


def _join_source_line_wraps(blocks, pattern) -> None:
    for block in blocks:
        # Touch the text in the paragraph or item, and the text after any
        # inline child. Text inside code, links or rendered math stays intact.
        for node, attribute in [(block, "text"), *((child, "tail") for child in block)]:
            text = getattr(node, attribute)
            if text:
                setattr(node, attribute, pattern.sub(" ", text))


def _prepare_sep_prose(main, bibliography, preamble) -> list:
    normal_prose = '[not(ancestor-or-self::*[self::pre or self::code or contains(@style,"white-space")])]'
    paragraphs = preamble.xpath('.//p' + normal_prose) + main.xpath('.//p' + normal_prose)
    references = bibliography.xpath('.//li' + normal_prose)
    arithmetic_wrap = re.compile(r"(?<=\d)[ \t]*\r?\n[ \t]*(?=\+[ \t]*\d+[ \t]*=[ \t]*\d+\b)")
    terminal_year_wrap = re.compile(r"(?<=,)[ \t]*\r?\n[ \t]*(?=[12][0-9]{3}\.[ \t\r\n]*$)")
    _join_source_line_wraps(paragraphs, arithmetic_wrap)
    _join_source_line_wraps(references, terminal_year_wrap)
    marks = []
    for block in paragraphs + references:
        for node in block.xpath('./*[self::strong or self::em or self::b or self::i][not(*)][normalize-space()]'):
            before = node.getprevious()
            left = (before.tail if before is not None else block.text) or ""
            right = node.tail or ""
            text = node.text
            # Markdown emphasis cannot open on punctuation after a word or
            # close on punctuation before a word in these source positions.
            if ((left and left[-1].isalnum() and category(text[0]).startswith(("P", "S")))
                    or (right and right[0].isalnum() and category(text[-1]).startswith(("P", "S")))):
                marks.append(node)
    return marks


def _images(content, url: str, *, keep_unknown: bool = False,
            extended_figure_captions: bool = False, authored_captions: dict | None = None,
            sep_figures: set | None = None) -> tuple[list[dict], int]:
    images = []
    seen = set()
    authored_captions = authored_captions or {}
    for node in content.xpath(".//img"):
        full_alt = _SPACE.sub(" ", node.get("alt", "")).strip()
        sep_figure = sep_figures is not None and node in sep_figures
        alt = full_alt[:_SEP_FIGURE_ALT_LIMIT if sep_figure else 1000]
        figure = _first(node.xpath("ancestor::figure[1]"))
        authored = node in authored_captions
        caption = authored_captions.get(node, "")
        if figure is not None and not authored:
            caption_nodes = figure_caption_nodes(figure) if extended_figure_captions else figure.xpath(".//figcaption")
            caption = " ".join(_text(item) for item in caption_nodes)[:1500]
        elif not authored:
            table = _first(node.xpath("ancestor::table[1]"))
            if table is not None:
                caption = " ".join(_text(item) for item in table.xpath("./caption"))[:1500]
            image_container = _first(node.xpath('ancestor::*[' + _classes("course-image-container") + '][1]'))
            if image_container is not None and not caption:
                caption = " ".join(_text(item) for item in image_container.xpath(
                    './/*[' + _classes("course-image-caption") + ']'))[:1500]
        if not authored and figure is None and ((not alt and not keep_unknown)
                                                or re.search(r"\b(logo|icon|avatar|social|headshot)\b|^photo of\b", alt, re.I)):
            continue
        source = (node.get("src") or node.get("data-src") or node.get("data-original")
                  or node.get("data-original-src") or "")
        if not authored and figure is None and re.search(r"/(icons?|logos?|avatars?|social|instructors)/", source, re.I):
            continue
        if re.search(r"(?:resources-download|spacer)[^/]*\.(?:svg|gif|png)$", source, re.I):
            continue
        if not authored and re.search(r"logo[^/]*\.(?:svg|gif|png)$", source, re.I):
            continue
        width = node.get("width", "")
        if not authored and figure is None and not keep_unknown and width.isdigit() and int(width) < 64:
            continue
        resolved = _absolute_url(source, url)
        if resolved and resolved not in seen:
            image = {"src": resolved, "alt": alt, "caption": caption}
            if sep_figure and len(alt) < len(full_alt):
                image.update(alt_truncated=True, alt_source_characters=len(full_alt))
            if node.get("data-original-src"):
                original = _absolute_url(node.get("data-original-src"), url)
                if original:
                    image["original_src"] = original
            if figure is not None:
                source_link = next(node.iterancestors("a"), None)
                if (source_link is not None and figure in source_link.iterancestors()
                        and re.fullmatch(r"\d{1,5}x\d{1,5}", source_link.get("data-size", ""))
                        and _body_visible(node)):
                    original = _absolute_url(source_link.get("href", ""), url)
                    if original:
                        image["linked_src"] = original
                        image["linked_size_raw"] = source_link.get("data-size")
            images.append(image)
            seen.add(resolved)
    return images[:MAX_IMAGES], len(images)


def _embedded_image_inventory(root, scope, raw: bytes, url: str, *, retained=None, disclosures=None,
                              image_ordinals=None) -> dict:
    """Locate public embedded raster bytes without exposing a data URL."""
    if not scope.xpath(".//img"):
        return {}
    sources = {}
    headings = {}
    disclosure_headings = {}
    for node in scope.iter():
        if not isinstance(node.tag, str) or (retained is not None and node not in retained):
            continue
        if not (_HEADING_TAG.fullmatch(node.tag) or node.tag == "img"):
            continue
        disclosure = _collapsed_disclosure(node) if disclosures is not None else None
        path = headings
        if disclosure is not None:
            from .visual_source import _disclosure_image_eligible

            if (retained is None or retained.get(disclosure) not in disclosures
                    or not _disclosure_image_eligible((node, *node.iterancestors()))):
                continue
            enclosing = _collapsed_disclosure(disclosure)
            path = disclosure_headings.setdefault(disclosure, disclosure_headings.get(enclosing, headings).copy())
        collapsed = disclosure is not None
        if _HEADING_TAG.fullmatch(node.tag) and _body_visible(node, include_public_details=collapsed):
            level = int(node.tag[1])
            for key in list(path):
                if key >= level:
                    del path[key]
            path[level] = _text(node)[:180]
        elif node.tag == "img":
            source_attr = next((name for name in _IMAGE_SOURCE_ATTRS if node.get(name)), None)
            if (source_attr and node.get(source_attr).lstrip()[:5].lower() == "data:"
                    and "data-placeholder-resp" not in node.attrib
                    and _body_visible(node, include_public_details=collapsed)
                    and node.get("aria-hidden", "").lower() != "true"
                    and not any(ancestor.tag in {"code", "pre", "svg", "math"}
                                or ancestor.get("aria-hidden", "").lower() == "true"
                                for ancestor in node.iterancestors())):
                sources[node] = (source_attr, list(path.values()), collapsed)
    if not sources:
        return {}
    parent_sha, bytes_retained = sha256(raw).hexdigest(), 0
    rows = []
    for ordinal, node in (image_ordinals if image_ordinals is not None else enumerate(root.iter("img"), 1)):
        if node not in sources or len(rows) >= MAX_IMAGES:
            continue
        attr, heading, collapsed = sources[node]
        header, sep, encoded = node.get(attr).strip().partition(",")
        media_type, _, encoding = header[5:].lower().partition(";")
        remaining = min(_EMBEDDED_IMAGE_MAX_BYTES, _EMBEDDED_IMAGE_TOTAL_BYTES - bytes_retained)
        if (not sep or encoding != "base64" or media_type not in _EMBEDDED_RASTER
                or len(encoded) > 4 * ((remaining + 2) // 3)):
            continue
        try:
            image = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error):
            continue
        if len(image) > remaining or not image.startswith(_EMBEDDED_RASTER[media_type]):
            continue
        bytes_retained += len(image)
        caption = ""
        figure = next(node.iterancestors("figure"), None)
        if figure is not None and (figure is scope or scope in figure.iterancestors()):
            caption_source = _first([caption for caption in figure.findall("figcaption")
                                     if _body_visible(caption, include_public_details=collapsed)])
            if collapsed and caption_source is not None and not _disclosure_image_eligible(
                    (caption_source, *caption_source.iterancestors())):
                caption_source = None
            if retained is not None:
                caption_source = retained.get(caption_source)
            if caption_source is not None:
                caption_node = copy.deepcopy(caption_source)
                _prune_generic_body(caption_node, authored=True, in_disclosure=collapsed)
                caption = _text(caption_node)[:600]
        declared_alt = node.get("alt")
        rows.append({
            "media_type": media_type, "sha256": sha256(image).hexdigest(), "size_bytes": len(image),
            "declared_alt": declared_alt[:400] if declared_alt is not None else None,
            "caption": caption, "heading_path": heading, "visual_unread": True,
            "source": {
                "url": url, "raw_sha256": parent_sha, "img_ordinal": ordinal,
                "line": node.sourceline, "attribute": attr,
                **({"disclosure_state": "collapsed_by_default"} if collapsed else {}),
            },
        })
    return {
        "embedded_images": rows, "embedded_image_count": len(sources),
        "embedded_images_omitted": len(sources) - len(rows),
    }


def _preserve_inline_symbols(content) -> list[dict]:
    """Use declared game-symbol tokens in their original prose position."""
    observations = []
    for node in content.xpath(".//mana-icon[@mana][ancestor::p or ancestor::li]"):
        if not _body_visible(node) or len(node) or _text(node):
            continue
        if any(parent.tag in {"code", "pre", "svg", "math"} for parent in node.iterancestors()):
            continue
        literal = node.get("mana")
        if re.fullmatch(r"[A-Za-z0-9]{1,4}(?:/[A-Za-z0-9]{1,4}){0,2}", literal):
            tag = node.tag
            node.tag, node.text = "span", literal
            node.attrib.clear()
            if len(observations) < MAX_IMAGES:
                observations.append({"tag": tag, "attribute": "mana", "literal": literal, "source_line": node.sourceline})
    return observations


def _preserve_block_heading_links(content) -> None:
    # A linked resource card can wrap a real heading plus descriptive blocks.
    # Markdown links cannot wrap headings, so link the original heading label.
    for card in content.xpath(f".//a[@href][.//*[{_BODY_HEADING}]]"
                              "[not(.//a or ancestor::pre or ancestor::code)]"):
        headings = card.xpath(f".//*[{_BODY_HEADING}]")
        if len(headings) != 1:
            continue
        heading = headings[0]
        link = lxml_html.Element("a", href=card.get("href"))
        link.text, heading.text = heading.text, None
        link.extend(list(heading))
        heading.append(link)
        card.drop_tag()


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
    value = re.sub(r"\r?\n[ \t]*\r?\n", "&#10;&#10;", value)
    return re.sub(r"<span>(LOCALCRAWLERPROTECTED\d{6}TOKEN)</span>", r"\1", value)


def _layout_table(table) -> bool:
    """A table that only arranges the page: it holds other tables, or whole blocks and no labels."""
    if table.get("role", "").strip().lower() in {"presentation", "none"}:
        return True
    if table.xpath("./caption|./thead|./tr/th|./tbody/tr/th|./tfoot/tr/th"
                   "|./tr/td[@scope]|./tbody/tr/td[@scope]|./tfoot/tr/td[@scope]"):
        return False
    if table.find(".//table") is not None:
        # Preserve an outer wrapper around a nested scope-labelled table so citations keep scope=.
        return table.find(".//table//*[@scope]") is None
    rows = table.xpath("./tr|./tbody/tr")
    cells = table.xpath("./tr/td|./tbody/tr/td")
    if not cells:
        return False
    if len(rows) == 1 or len(cells) == len(rows):
        return True
    blocks = sum(cell.find(".//h1") is not None or cell.find(".//h2") is not None or cell.find(".//h3") is not None
                 or cell.find(".//ul") is not None or len(cell.findall(".//p")) > 2 for cell in cells)
    return 3 * blocks >= len(cells)


def _has_real_span(table) -> bool:
    """True if any cell directly belonging to table spans more than one row or column (or is invalid/0)."""
    for cell in table.xpath("./tr/*[@rowspan or @colspan]|./thead/tr/*[@rowspan or @colspan]"
                            "|./tbody/tr/*[@rowspan or @colspan]|./tfoot/tr/*[@rowspan or @colspan]"):
        for attr in ("rowspan", "colspan"):
            raw = cell.get(attr)
            if raw is None:
                continue
            val = raw.strip()
            if val != "1":
                return True
    return False


def _simple_markdown_table(table) -> bool:
    """True when table can be rendered as a faithful GFM pipe table without losing spans, scope or structure."""
    if (table.find("./caption") is not None or table.find(".//table") is not None
            or table.find(".//*[@scope]") is not None or table.find(".//*[@headers]") is not None
            or _has_real_span(table)):
        return False
    children = [child for child in table if isinstance(child.tag, str) and child.tag != "colgroup"]
    tags = [child.tag for child in children]
    if tags == ["thead", "tbody"]:
        head_rows = children[0].findall("tr")
        body_rows = children[1].findall("tr")
        if len(head_rows) != 1 or not body_rows:
            return False
    elif tags == ["tbody"] or (tags and all(tag == "tr" for tag in tags)):
        all_rows = children[0].findall("tr") if tags == ["tbody"] else children
        if len(all_rows) < 2:
            return False
        head_rows, body_rows = [all_rows[0]], all_rows[1:]
    else:
        return False
    head_cells = [cell for cell in head_rows[0] if isinstance(cell.tag, str)]
    if not head_cells or any(cell.tag != "th" for cell in head_cells):
        return False
    width = len(head_cells)
    for row in body_rows:
        cells = [cell for cell in row if isinstance(cell.tag, str)]
        if len(cells) != width or any(cell.tag != "td" for cell in cells):
            return False
    for row in (*head_rows, *body_rows):
        for cell in row:
            if not isinstance(cell.tag, str):
                continue
            if "LOCALCRAWLERPROTECTED" in (cell.text or ""):
                return False
            for desc in cell.iterdescendants():
                if not isinstance(desc.tag, str):
                    continue
                if desc.tag in {"div", "p"}:
                    # Allow a single inline-only badge/text wrapper directly inside a table cell.
                    if (desc.getparent() is cell and len(cell) == 1
                            and not (cell.text or "").strip() and not (desc.tail or "").strip()):
                        continue
                    return False
                if desc.tag not in _SIMPLE_TABLE_INLINE:
                    return False
                if desc.tag == "code" and desc.get("data-tex"):
                    return False
                if "LOCALCRAWLERPROTECTED" in (desc.text or "") or "LOCALCRAWLERPROTECTED" in (desc.tail or ""):
                    return False
    return True


def _unwrap_layout_tables(content) -> int:
    """Turn arrangement tables into plain blocks, so their text reads as text. Data tables stay."""
    chosen = [table for table in content.iter("table")
              if not table.xpath("ancestor::pre|ancestor::code") and _layout_table(table)]
    for table in chosen:
        for part in table.xpath("./tr|./tbody|./tbody/tr|./tfoot|./tfoot/tr|./tr/td|./tbody/tr/td|./tfoot/tr/td"):
            part.tag = "div"
            for name in ("rowspan", "colspan"):
                part.attrib.pop(name, None)
        for part in table.xpath("./colgroup|./col"):
            _drop(part)
        table.tag = "div"
    return len(chosen)


_TABLE_HTML_ATTRS = {"colspan", "rowspan", "scope", "headers", "href", "src", "alt", "id"}


def _plain_table_html(table) -> str:
    """The table's cells and spans without its styling."""
    for node in table.iter():
        if isinstance(node.tag, str):
            for name in set(node.attrib) - _TABLE_HTML_ATTRS:
                del node.attrib[name]
            if node.tag not in {"pre", "code"} and not any(
                    parent.tag in {"pre", "code"} for parent in node.iterancestors()):
                node.text = re.sub(r"\s*[\r\n]\s*", "\n", node.text) if node.text else node.text
                node.tail = re.sub(r"\s*[\r\n]\s*", "\n", node.tail) if node.tail and node is not table else node.tail
    return etree.tostring(table, encoding="unicode", with_tail=False)


def _missing_headline(root, title: str, markdown: str) -> str:
    """The page's own headline when the text starts without it, checked against the document title."""
    document_title = _SPACE.sub(" ", " ".join(root.xpath("/html/head/title/text()"))).strip()
    if not document_title or not title:
        return ""
    sites = {value.casefold() for _, value in _meta_values(root, {"og:site_name", "application-name"})}
    have = re.sub(r"\W+", "", _LINK_TARGET.sub("]", markdown)).casefold()
    for heading in root.xpath("//body//h1|//body//h2|//body//h3")[:60]:
        text = _text(heading)
        plain = re.sub(r"\W+", "", text).casefold()
        if (6 <= len(plain) and len(text) <= 300 and text.casefold() not in sites
                and (document_title.startswith(text) or document_title.endswith(text))
                and _heading_node_visible(heading) and all(map(_heading_node_visible, heading.iterancestors()))
                and not any(_body_restricted(node, authored=False) for node in (heading, *heading.iterancestors()))):
            return "" if plain in have else text
    return ""


def _protect_special_content(content, *, preserve_tables: bool = False, render_tables: bool = False,
                             inline_prose_marks=(), authored_tables: bool = False,
                             render_clause_lists: bool = False, recovered_tables: bool = False,
                             public_disclosures: bool = False, density_lists: bool = False):
    replacements: dict[str, tuple[str, str]] = {}
    warnings = []
    math_count = 0
    code_count = 0

    def token(value: str, kind: str) -> str:
        key = f"LOCALCRAWLERPROTECTED{len(replacements):06d}TOKEN"
        replacements[key] = (value, kind)
        return key

    def replace_node(node, value: str, kind: str):
        parent = node.getparent()
        lift_figure = (
            density_lists and kind in {"code", "math_pre"}
            and parent is not None and parent.tag == "figure" and parent.getparent() is not None
            and parent.find(".//img") is None
        )
        block_tag = "p" if (
            kind == "density_list"
            or lift_figure
            or (density_lists and kind in {"code", "math_pre", "table"}
                and parent is not None and parent.tag in _RECOVERY_BLOCK_TAGS)
            or (density_lists and kind == "inline_code"
                and parent is not None and parent.tag in {"div", "section", "article", "main"}
                and not (parent.text or "").strip() and not (node.tail or "").strip()
                and (node.getprevious() is None or node.getprevious().tag in _RECOVERY_BLOCK_TAGS | {"h1", "h2", "h3", "h4", "h5", "h6", "p"})
                and (node.getnext() is None or node.getnext().tag in _RECOVERY_BLOCK_TAGS | {"h1", "h2", "h3", "h4", "h5", "h6", "p"}))
        ) else "span"
        replacement = lxml_html.Element(block_tag)
        replacement.text = token(value, kind)
        if lift_figure:
            # Trafilatura discards <figure> when include_images=False; lift code out of image-free figures.
            fig_parent = parent.getparent()
            replacement.tail = parent.tail
            parent.tail = None
            fig_parent.insert(fig_parent.index(parent) + 1, replacement)
            parent.remove(node)
            if not _text(parent) and not len(parent):
                fig_parent.remove(parent)
            return
        replacement.tail = node.tail
        parent.replace(node, replacement)

    # CommonMark counts consecutive list items. It cannot encode li[value],
    # reverse order or nondecimal markers. Keep the outer list as sanitized
    # source HTML instead of computing or guessing the displayed ordinals.
    literal_lists = {}
    if render_clause_lists:
        literal_lists = dict.fromkeys(content.xpath(".//ol[not(ancestor::ol or ancestor::ul)]"))
    elif (authored_tables or density_lists) and content.find(".//ol") is not None:
        for ordered in content.xpath(".//ol[@start or @reversed or @type or li[@value]]"):
            outer = ordered
            for parent in ordered.iterancestors("ol", "ul"):
                outer = parent
            if density_lists and (
                not _body_visible(outer, include_public_details=True)
                or not outer.xpath("./li[.//text()[normalize-space() and not(ancestor::a)]]")
                or any((child.tag != "script" and _body_chrome(child)) or _body_restricted(child, authored=True)
                       for child in outer.iterdescendants() if isinstance(child.tag, str))
            ):
                # A density renderer can restart the list at one even when
                # its unverified layout cannot safely be copied as HTML.
                _suppress_ordinals(ordered)
                warnings.append("번호 목록의 공개된 구조를 확인할 수 없어 번호 표시는 생략했습니다.")
                continue
            if not outer.xpath("ancestor::pre|ancestor::code|ancestor::table"):
                literal_lists[outer] = None

    def in_literal_list(node):
        return bool(literal_lists) and any(parent in literal_lists for parent in node.iterancestors())

    for node in inline_prose_marks:
        tag = "strong" if node.tag in {"strong", "b"} else "em"
        inline_text = re.sub(r"[ \t\r\n\f]+", " ", node.text)
        replace_node(node, f"<{tag}>{escape(inline_text, quote=False)}</{tag}>", "inline_prose_emphasis")

    # A preformatted block can contain real mathematical markup rather than
    # literal executable code. Protect its complete structure before extracting
    # MathML/superscripts or flattening ordinary pre text; nested code fences
    # would otherwise collide when protected MathML is restored inside a pre.
    for node in list(content.xpath('.//pre[.//sup or .//sub or .//*[local-name()="math"]]')):
        if node.getparent() is None or not any(parent is content for parent in node.iterancestors()):
            continue
        if in_literal_list(node):
            continue  # Keep safe semantic tags inside the literal clause block.
        math_count += len(node.xpath('.//sup|.//sub|.//*[local-name()="math"]'))
        semantic = copy.deepcopy(node)
        for script in list(semantic.xpath(".//script")):
            if script.get("type", "").lower().startswith("math/tex"):
                # Keep explicit source TeX inert inside the retained HTML.
                literal = lxml_html.Element("code")
                literal.set("data-source-math-format", script.get("type"))
                literal.text, literal.tail = script.text or "", script.tail
                script.getparent().replace(script, literal)
                math_count += 1
            else:
                _drop(script)
        for active in list(semantic.xpath(".//iframe|.//object|.//embed|.//style|.//input|.//button")):
            _drop(active)
        for element in semantic.iter():
            for attribute in list(element.attrib):
                lower = attribute.lower()
                if lower.startswith("on") or lower in {"style", "srcdoc"}:
                    del element.attrib[attribute]
                elif lower in {"href", "src", "xlink:href"}:
                    value = element.get(attribute, "").strip()
                    # Source literals remain relative where written. Only
                    # active schemes are removed; no source URL is invented.
                    if re.sub(r"[\x00-\x20\x7f]", "", value).lower().startswith(
                            ("javascript:", "vbscript:", "data:")):
                        del element.attrib[attribute]
        source = etree.tostring(semantic, encoding="unicode", with_tail=False)
        fence = "`" * max(3, max((len(run) + 1 for run in re.findall(r"`+", source)), default=3))
        value = ("\n\n[수식 표기를 포함한 원문 서식 블록 — HTML 구조 보존]\n"
                 + fence + "html\n" + source + "\n" + fence + "\n\n")
        replace_node(node, value, "math_pre")
        warnings.append("pre 안의 위첨자·아래첨자·수식 태그를 원문 HTML 구조로 보존했습니다. 실행 코드 여부와 수식 의미는 확인하지 않았습니다.")

    for node in list(content.xpath('.//code[not(ancestor::pre)]')):
        # Inline code is source text, not a block-level fence. Trafilatura's
        # Markdown conversion otherwise turns some <code> words into fenced
        # blocks and consumes adjacent narrative. Preserve literal backticks
        # with a longer delimiter, using CommonMark's single padding space.
        if node.getparent() is None or node.get("data-tex") or node.xpath(
                './/sup|.//sub|.//*[local-name()="math"]|ancestor::*[local-name()="math"]'):
            continue
        if in_literal_list(node):
            continue  # Addressable clauses keep the source inline code tag.
        if any(preserve_tables or render_tables
               or (not density_lists and table.xpath('.//*[@rowspan or @colspan]'))
               or (density_lists and _has_real_span(table))
               or (public_disclosures and table.xpath(f'ancestor::details[@{_DISCLOSURE_ATTRIBUTE}]'))
               for table in node.xpath('ancestor::table')):
            continue  # Keep original <code> inside tables retained as HTML or rendered by markdownify.
        text = node.text_content().replace("\r\n", "\n").replace("\r", "\n").replace("\n", " ")
        if not text:
            node.drop_tag()
            continue
        fence = "`" * max(1, max((len(run) + 1 for run in re.findall(r"`+", text)), default=1))
        pad = " " if (text.startswith("`") or text.endswith("`")
                      or (text.startswith(" ") and text.endswith(" ") and text.strip())) else ""
        replace_node(node, fence + pad + text + pad + fence, "inline_code")

    for node in list(content.xpath('.//script[starts-with(translate(@type,"MATH/TEX","math/tex"),"math/tex")]'
                                   '|.//*[local-name()="math"]|.//*[@data-tex and string-length(@data-tex)>0]')):
        if node.getparent() is None:
            continue
        math_count += 1
        mathml = None
        if node.get("data-tex"):
            value = "\\(" + node.get("data-tex") + "\\)"
        elif node.tag == "script":
            tex = node.text or ""
            display = "mode=display" in node.get("type", "")
            value = "$$\n" + tex + "\n$$" if display else "\\(" + tex + "\\)"
        else:
            annotations = node.xpath('.//*[local-name()="annotation" and contains(@encoding,"tex")]')
            if annotations:
                value = "\\(" + "".join(annotations[0].itertext()) + "\\)"
            else:
                mathml = etree.tostring(node, encoding="unicode", with_tail=False)
                value = "\n\n[MathML 원문 — 수식 의미와 렌더링 확인 필요]\n```xml\n" + mathml + "\n```\n\n"
                warnings.append("MathML은 원문 XML로 보존했습니다. 수식 렌더링과 의미는 직접 확인해야 합니다.")
            katex = _first(node.xpath('ancestor::*[' + _classes("katex") + '][1]'))
            if katex is not None:
                node = katex
        if in_literal_list(node):
            # Restored inside raw list HTML, source math must remain inert.
            value = escape(mathml if mathml is not None else value, quote=False).replace("\n", "&#10;")
            if mathml is not None:
                value = "<code>" + value + "</code>"
        replace_node(node, value, "math")
    # Math source scripts have already become inert placeholders. Remove all
    # remaining active elements before any raw table/superscript is retained.
    for node in list(content.xpath(".//script|.//iframe")):
        _drop(node)
    for node in list(content.xpath(".//pre")):
        if node.getparent() is None:
            continue
        if in_literal_list(node):
            code_count += 1
            continue  # Keep the literal preformatted block within the clause.
        code = node.text_content()
        if density_lists and not code.strip():
            _drop(node)
            continue
        fence = "`" * max(3, max((len(run) + 1 for run in re.findall(r"`+", code)), default=3))
        replace_node(node, "\n\n" + fence + "\n" + code.rstrip("\n") + "\n" + fence + "\n\n", "code")
        code_count += 1
    for node in list(content.xpath(".//sup|.//sub")):
        if node.getparent() is None:
            continue
        # Semantic grouping is essential: A<sup>-1</sup> is an inverse, not A-1.
        semantic = copy.deepcopy(node)
        for element in semantic.iter():
            if isinstance(element.tag, str):
                allowed = {"href", "title"} if element.tag == "a" else set()
                for attribute in list(element.attrib):
                    if attribute not in allowed:
                        del element.attrib[attribute]
        value = etree.tostring(semantic, encoding="unicode", with_tail=False)
        replace_node(node, value, "math")
        math_count += 1
    table_selector = './/table' if preserve_tables or render_tables else './/table[.//*[@rowspan or @colspan]]'
    if public_disclosures and not (preserve_tables or render_tables):
        table_selector += f"|.//details[@{_DISCLOSURE_ATTRIBUTE}]//table"
    for node in list(content.xpath(table_selector)):
        if node.getparent() is None or not any(parent is content for parent in node.iterancestors()):
            continue
        if in_literal_list(node):
            continue
        disclosure_table = public_disclosures and node.xpath(f'ancestor::details[@{_DISCLOSURE_ATTRIBUTE}]')
        if ((render_tables and authored_tables)
                or (disclosure_table and density_lists and not preserve_tables)) and _simple_markdown_table(node):
            continue
        if (density_lists and not (preserve_tables or render_tables or disclosure_table)
                and node.find(".//table") is None
                and not _has_real_span(node)
                and node.find(".//*[@scope]") is None and node.find(".//*[@headers]") is None):
            for cell in node.xpath("./tr/*[@rowspan or @colspan]|./thead/tr/*[@rowspan or @colspan]"
                                   "|./tbody/tr/*[@rowspan or @colspan]|./tfoot/tr/*[@rowspan or @colspan]"):
                cell.attrib.pop("rowspan", None)
                cell.attrib.pop("colspan", None)
            continue
        for element in node.iter():
            # An authored empty corner is still a cell. XML's <th/> would
            # leave its HTML scope open and make later labels ambiguous.
            if authored_tables and element.tag in _TABLE_ELEMENTS and element.text is None and not len(element):
                element.text = ""
            for attribute in list(element.attrib):
                if attribute.lower().startswith("on") or attribute.lower() == "srcdoc":
                    del element.attrib[attribute]
        # A labelled table can be cited cell by cell: that check compares it with the source verbatim.
        table_html = (_plain_table_html(node) if density_lists and node.find(".//*[@scope]") is None
                      else etree.tostring(node, encoding="unicode", with_tail=False))
        table_html = re.sub(r"<span>(LOCALCRAWLERPROTECTED\d{6}TOKEN)</span>", r"\1", table_html)
        table_markers = re.findall(r"LOCALCRAWLERPROTECTED\d{6}TOKEN", table_html)
        disclosure_table = public_disclosures and node.xpath(f'ancestor::details[@{_DISCLOSURE_ATTRIBUTE}]')
        can_render = (render_tables or disclosure_table) and all(
            replacements.get(marker, ("", ""))[0].startswith(("<sup", "<sub")) for marker in table_markers
        )
        if can_render:
            # The HTML block has no blank source line that could end it inside
            # CommonMark. Drop active markup before returning clickable tables.
            for active in list(node.xpath(".//style|.//object|.//embed|.//form|.//svg|.//template|.//link"
                                         "|.//audio|.//video|.//source|.//track|.//picture")):
                _drop(active)
            for element in node.iter():
                for attribute in list(element.attrib):
                    if (attribute not in {"id", "name", "href", "src", "alt", "title", "class", "colspan",
                                         "rowspan", "scope", "headers", "width", "height", "lang", "dir"}
                            and not (authored_tables and element.tag in {"li", "ol"}
                                     and attribute in _RECOVERED_HTML_ATTRS[element.tag])
                            and not (element.tag == "details" and element.get(_DISCLOSURE_ATTRIBUTE)
                                     and attribute in {_DISCLOSURE_ATTRIBUTE, "open"})):
                        del element.attrib[attribute]
            if recovered_tables:
                # Strip layout-only wrappers from exported tables, then keep
                # each row on one line so the saved source stays navigable.
                for inline in node.xpath(".//span[not(@id)]"):
                    inline.drop_tag()
                for row in node.xpath(".//tr"):
                    for inline in row.iter():
                        if inline.tag in {"pre", "code"} or any(
                                parent.tag in {"pre", "code"} for parent in inline.iterancestors()):
                            continue
                        if inline.text:
                            inline.text = re.sub(r"[ \t\r\n]+", " ", inline.text)
                        if inline.tail:
                            inline.tail = re.sub(r"[ \t\r\n]+", " ", inline.tail)
                    row.tail = "\n"
                table_html = _recovered_html(node)
            else:
                table_html = etree.tostring(node, encoding="unicode", with_tail=False)
                table_html = re.sub(r"<span>(LOCALCRAWLERPROTECTED\d{6}TOKEN)</span>", r"\1", table_html)
            if authored_tables:
                # XML serialization escapes CR from original CRLF lines.
                table_html = table_html.replace("&#13;\n", "\n")
            table_html = re.sub(r"\n[ \t\r]*\n", "\n", table_html)
            value = "\n\n" + table_html + "\n\n"
        else:
            fence = "```"
            if authored_tables:
                protected = [replacements[marker][0] for marker in table_markers if marker in replacements]
                longest = max((len(run) for text in (table_html, *protected)
                               for run in re.findall(r"`+", text)), default=0)
                fence = "`" * max(3, longest + 1)
            value = ("\n\n[병합 셀이 있는 원문 표 — 행·열 관계 확인 필요]\n"
                     + fence + "html\n" + table_html + "\n" + fence + "\n\n")
        replace_node(node, value, "table")
        warnings.append("표의 줄·열 및 병합 구조를 유지하기 위해 원문 HTML로 보존했습니다. 시각적 배열은 검토하지 않았습니다."
                        if preserve_tables or render_tables or disclosure_table else
                        "rowspan/colspan 병합 표는 잘못된 Markdown 열로 변환하지 않고 원문 HTML로 보존했습니다.")
    for node in literal_lists:
        if not any(parent is content for parent in node.iterancestors()):
            continue
        value = _recovered_html(node)
        replace_node(node, "\n\n" + value + "\n\n", "density_list" if density_lists else "clause_list")
    for node in content.iter():
        if not isinstance(node.tag, str) or node.tag in {"script", "style", "code"}:
            continue
        for attribute in ("text", "tail"):
            value = getattr(node, attribute)
            if not value:
                continue
            def preserve(match):
                nonlocal math_count
                math_count += 1
                return token(match[0], "math")
            setattr(node, attribute, _TEX.sub(preserve, value))
    return replacements, math_count, code_count, warnings


def _density_row_table(source, markdown, render):
    """Restore only a complete, uniquely located projection of one public row-labelled table."""
    if source.tag not in {"article", "main"} or "\n|" not in markdown:
        return markdown, False
    candidates = source.xpath(
        './/table[caption and tbody/tr/th[@scope="row"] and not(thead or tfoot)]'
    )
    tables = [table for table in candidates if _notice_table(table)]
    if len(tables) != 1:
        return markdown, False
    table = tables[0]
    rows = table.xpath(_RECOVERY_TABLE_ROWS)
    menus = {"menu", "nav", "navigation"}
    if (len(rows) > markdown.count("\n| ") or not _record_visible(table)
            or menus & _body_identity_tokens(table)
            or any(part.tag not in {"html", "body", "article", "main", "section", "div"}
                   or menus & _body_identity_tokens(part) for part in table.iterancestors())
            or table.xpath(".//*[@rowspan or @colspan or @headers]")
            or not all(len(row) == 2 and row[0].tag == "th" and row[0].get("scope") == "row"
                       and row[1].tag == "td" and _text(row[0]) and _text(row[1]) for row in rows)):
        return markdown, False
    # Check the original DOM, before controls and hidden fragments are pruned.
    allowed = {"caption", "colgroup", "col", "tbody", "tr", "th", "td", "div", "p", "br",
               "span", "b", "strong", "em", "i"}
    for node in table.iterdescendants():
        if node.tag not in allowed:
            return markdown, False
        if (set(node.attrib) - {"scope", "width"}
                and (menus & _body_identity_tokens(node) or not _record_visible(node))):
            return markdown, False

    # Replacing a long table with a placeholder can change which surrounding
    # prose survives density selection. Match the renderer's own output as a
    # whole block instead, without parsing or rebuilding its cells from pipes.
    original = lxml_html.tostring(table, encoding="unicode", with_tail=False)
    if "LOCALCRAWLERPROTECTED" in original:
        return markdown, False
    projected = render(original)
    if (not projected.startswith("| ") or projected.count("\n| ") != len(rows)
            or markdown.count(projected) != 1):
        return markdown, False
    before, _, after = markdown.partition(projected)
    if ((before and not before.endswith("\n\n"))
            or (after.strip() and not after.lstrip(" \t").startswith("\n\n"))):
        return markdown, False
    return before + _recovered_html(copy.deepcopy(table)) + after, True


_DENSITY_WRAPPERS = {"html", "body", "main", "article", "section", "div"}
_DENSITY_PANEL = re.compile(
    r"(?<![a-z])(?:blind|hide|hidden|invisible|screen[-_]?reader|offscreen|navigation|side(?:bar|nav)|"
    r"header|footer|banner|gnb|lnb|snb|breadcrumbs?|toolbar|share|search|pagination|advert(?:isement)?|"
    r"modal|popup|tooltip|login|private|restricted|paywall|spoiler|collapsed?)(?![a-z])", re.I,
)
_DENSITY_UNSAFE_TEXT = re.compile(r"LOCALCRAWLERPROTECTED|[\x60\\$@]|https?://", re.I)
_CELL_BACKGROUND = re.compile(r"\s*background(?:-color)?\s*:\s*#(?:[a-f0-9]{3}){1,2}\s*;?\s*", re.I)


def _density_panel(node):
    names = node.get("class", "") + " " + node.get("id", "")
    return _DENSITY_PANEL.search(re.sub(r"(?<=[a-z])(?=[A-Z])", " ", names))


def _density_public(node, parents=_DENSITY_WRAPPERS):
    # Validate the original, attached DOM. Pruning a control or a hidden
    # inline child first could change the meaning of an otherwise plain label.
    if not _record_visible(node):
        return False
    for part in (node, *node.iterancestors()):
        if part is not node and part.tag not in parents:
            return False
        if part.attrib and (_other_panel(part) or _density_panel(part)
                            or (part.tag not in {"html", "body"} and "style" in part.attrib)):
            return False
    return True


def _density_definition(table, markdown, render):
    # The dt and its complete qualification must be the only siblings of
    # this grid in one list item. A term from a preceding item cannot label it.
    wrapper = table.getparent()
    item = wrapper.getparent()
    if (wrapper.tag != "div" or len(wrapper) != 1 or item is None or item.tag != "li"
            or item.getparent() is None or item.getparent().tag != "ul" or not _density_public(item.getparent())
            or len(item) != 2 or item[1] is not wrapper
            or item[0].tag != "dl" or [part.tag for part in item[0]] != ["dt", "dd"]
            or any((part.text or "").strip() for part in (wrapper, item, item[0]))
            or any((part.tail or "").strip() for part in (table, wrapper, item[0], *item[0]))):
        return None
    label = item[0]
    for part in label.iter():
        if (set(part.attrib) - {"class"} or not _density_public(part, _DENSITY_WRAPPERS | {"dl", "ul", "li"})
                or (part is not label and (len(part) or not _text(part) or _text(part) in markdown))):
            return None
    term, definition = map(_text, label)
    value = term + " " + definition
    if (len(value) > 500 or _ACCOUNT_FIELD.search(value) or _DENSITY_UNSAFE_TEXT.search(value)
            or re.search(r"[*_\[\]<>~&#|]", value) or _HEADING_OTHER_BLOCK.match(definition)):
        return None
    # Keep the same plain dt/dd layout as the density renderer. In particular,
    # do not turn this term into an ATX heading for the rest of the document.
    projected = render(lxml_html.tostring(label, encoding="unicode", with_tail=False))
    return projected if projected == f"- {term}\n  {definition}" else None


def _density_column_projection(table, listed, markdown):
    shape = [part.tag for part in table]
    prefix = ["caption"] if listed else []
    if shape not in (prefix + ["thead", "tbody"], prefix + ["colgroup", "thead", "tbody"]):
        return None
    if listed and len(table[0]):
        return None
    head = table.xpath("./thead/tr")
    rows = table.xpath("./tbody/tr")
    if (len(head) != 1 or len(table[-2]) != 1 or len(table[-1]) != len(rows)
            or not 2 <= len(head[0]) <= 16 or not 2 <= len(rows) <= 100
            or any(c.tag != "col" or len(c) for c in table.xpath("./colgroup/*"))
            or any(c.tag != "th" or c.get("scope") != "col" or len(c) or not _text(c) for c in head[0])
            or not _notice_table(table, bulletin=not listed)):
        return None
    # Only inert, unmerged text and unordered lists. No guesswork about
    # inline boundaries, numbering, code, form controls or nested tables.
    # Check every styled descendant once. A caption can label a table only
    # when it is already present in the exact projection matched below.
    allowed = {"table", "caption", "colgroup", "col", "thead", "tbody", "tr", "th", "td", "ul", "li"}
    list_items = 0
    for node in table.iter():
        if (node.tag not in allowed or set(node.attrib) - {"class", "scope", "style"}
                or ("style" in node.attrib and not (node.tag == "td" and _CELL_BACKGROUND.fullmatch(node.get("style"))))
                or ("scope" in node.attrib and node.tag != "th")
                or (node is not table and (node.tail or "").strip())
                or (node.tag not in {"caption", "td", "th", "li"} and (node.text or "").strip())
                or (node.attrib and (not _record_visible(node) or _other_panel(node)
                                     or (node.tag != "caption" and _density_panel(node))))):
            return None
        if node.tag == "ul" and (not len(node) or any(child.tag != "li" for child in node)):
            return None
        if node.tag == "li":
            list_items += 1
            text = (node.text or "").strip()
            if (list_items > 64 or not text or len(text) > 1000 or text in markdown
                    or _DENSITY_UNSAFE_TEXT.search(text)
                    or _ACCOUNT_FIELD.search(text) or any(child.tag != "ul" for child in node)):
                return None
    # Reconstruct the *old* projection, including the empty field. Never
    # reassign a pipe value, or insert a missing list by matching its row alone.
    width = len(head[0])
    titles = [_text(c) for c in head[0]]
    if len(set(titles)) != width:
        return None
    lines = []
    separator = "|---" * width + "|"
    if listed:
        lines.extend(["| " + _text(table.find("caption")) + " | " + " | " * (width - 1), separator])
    lines.extend(["| " + " | ".join(titles) + " | ", separator])
    seen, list_column = set(), None
    for row in rows:
        if len(row) != width or any(c.tag != "td" for c in row):
            return None
        values = []
        for i, cell in enumerate(row):
            if len(cell):
                if (len(cell) != 1 or cell[0].tag != "ul" or not len(cell[0]) or (cell.text or "").strip()
                        or list_column not in {None, i}):
                    return None
                list_column = i
                values.append("")
            elif _text(cell):
                values.append(_text(cell))
            else:
                return None
        if listed != ("" in values) or tuple(values) in seen:
            return None
        seen.add(tuple(values))
        lines.append("| " + " | ".join(values) + " | ")
    # The renderer escapes a source tilde. Never strip a literal backslash
    # from either side to make a match.
    body = _text(table)
    if "|" in body or _DENSITY_UNSAFE_TEXT.search(body):
        return None
    return "\n".join(lines).rstrip().replace("~", r"\~")


def _density_column_table(source, markdown, render):
    """Prove every existing pipe cell before rejoining lost lists or a definition."""
    if "|---" not in markdown:
        return markdown, None
    tables = source.xpath(".//table[not(.//*[@colspan or @rowspan])]")
    if len(tables) != 1:
        return markdown, None
    table = tables[0]
    listed = table.find(".//ul") is not None
    if listed != (table.find("caption") is not None):
        return markdown, None
    if not _density_public(table, _DENSITY_WRAPPERS if listed else _DENSITY_WRAPPERS | {"li", "ul"}):
        return markdown, None
    label = None if listed else _density_definition(table, markdown, render)
    if not listed and not label:
        return markdown, None
    projected = _density_column_projection(table, listed, markdown)
    if not projected or markdown.count(projected) != 1:
        return markdown, None
    before, _, after = markdown.partition(projected)
    if ((before and not before.endswith("\n\n")) or re.search(r"[\x60<]|~~~|\$\$|\\\[", before)
            or (after.strip() and not after.lstrip(" \t").startswith("\n\n"))):
        return markdown, None
    if listed:
        return before + _recovered_html(copy.deepcopy(table)) + after, "lists"
    return before + label + "\n\n" + projected + after, "definition"


def _protect_density_disclosures(content, replacements, url):
    from ._html_markdown import _AuthoredBodyMarkdownConverter

    # Preserve whole source disclosures when the surrounding article still
    # needs density selection. A dropped anchor cannot be restored out of place.
    for node in content.xpath(f".//details[@{_DISCLOSURE_ATTRIBUTE}]"
                              f"[not(ancestor::details[@{_DISCLOSURE_ATTRIBUTE}])]"):
        value = _AuthoredBodyMarkdownConverter(
            heading_style="ATX", bullets="-", wrap=False, autolinks=False,
            document_url=normalize_url(url), keep_inline_images_in=["td", "p"], table_infer_header=False,
            clause_anchors=False,
        ).convert(lxml_html.tostring(node, encoding="unicode", with_tail=False)).strip()
        if not value:
            _drop(node)
            continue
        marker = f"LOCALCRAWLERPROTECTED{len(replacements):06d}TOKEN"
        replacements[marker] = ("\n\n" + value + "\n\n", "public_disclosure")
        placeholder = lxml_html.Element("p")
        placeholder.text, placeholder.tail = marker, node.tail
        wrapper = node.getparent()
        wrapper.replace(node, placeholder)
        if (wrapper.tag == "div" and len(wrapper) == 1 and not (wrapper.text or "").strip()
                and not (placeholder.tail or "").strip()):
            # A wrapper carrying only the anchored disclosure can have a
            # layout class (such as api_metadata) that density removes.
            wrapper.drop_tag()


def _source_answer_markers(content) -> list[dict]:
    markers = []
    for node in content.xpath('.//*[' + _classes("correctness-icon-correct") + ' or '
                              + _classes("correctness-icon-wrong") + ']'):
        correct = "correctness-icon-correct" in node.get("class", "").split()
        label = _first(node.xpath("ancestor::label[1]"))
        option = _SPACE.sub(" ", label.text_content()).strip() if label is not None else ""
        option = re.sub(r"\s*(?:check|close)\s*$", "", option).strip()
        node.text = " [원문 정답 표시: " + ("정답" if correct else "오답") + "] "
        for child in list(node):
            node.remove(child)
        markers.append({"option": option[:1000], "correct": correct,
                        "source": "page correctness-icon class", "is_user_answer": False})
    return markers


def _research_square_metadata_content(metadata):
    """Keep the verified title, DOI and status if the body was not available."""
    content = lxml_html.Element("section")
    etree.SubElement(content, "h1").text = metadata["observed_title"]
    doi = "https://doi.org/" + metadata["observed_doi"]
    paragraph = etree.SubElement(content, "p")
    etree.SubElement(paragraph, "a", href=doi).text = doi
    for line in metadata.get("visible_publication_status", []):
        if line != doi:
            etree.SubElement(content, "p").text = line
    return content


def _document_doi_metadata(root) -> dict:
    """Document-level DOI claims only; body references are not work identity."""
    observations = []
    valid = {}
    truncated = invalid = False
    for element in root.xpath("./head//meta"):
        name = (element.get("name") or element.get("property") or "").lower()
        if name not in {"citation_doi", "dc.identifier", "dc.identifier.doi", "prism.doi"}:
            continue
        raw = element.get("content")
        if not raw:
            continue
        overlong = len(raw) > 4096
        try:
            normalized = canonical_doi(raw) if not overlong else None
        except ValueError:
            normalized = None
        if normalized is None and name == "dc.identifier":
            continue  # Generic DC identifiers may be ISBNs or ordinary URLs.
        invalid |= normalized is None
        truncated |= overlong or len(observations) >= 100
        if len(observations) < 100:
            observations.append({"raw": raw[:4096], "normalized": normalized,
                                 "source": f"html head meta {name}", "verified": False,
                                 **({"raw_truncated": True} if overlong else {})})
        if normalized and len(valid) < 2:
            valid.setdefault(normalized, raw)
    if not observations:
        return {}
    metadata = {"doi_observations": observations,
                "doi_observations_truncated": truncated,
                "doi_ambiguous": len(valid) > 1 or truncated or invalid}
    if len(valid) == 1 and not metadata["doi_ambiguous"]:
        metadata["identifiers"] = {"doi": next(iter(valid.values()))}
        metadata["identity_provenance"] = {"source": "html head DOI metadata", "verified": False}
    return metadata


_HEADING_LEVELS = {f"h{level}": level for level in range(1, 7)}


def _heading_level(node, tag) -> int:
    if level := _HEADING_LEVELS.get(tag):
        return level
    if node.get("role") == "heading":
        level = node.get("aria-level", "")
        if level in {"1", "2", "3", "4", "5", "6"}:
            return int(level)
    return 0


def _heading_node_visible(node) -> bool:
    if node.tag in _HEADING_EXCLUDED:
        return False
    attrs = node.attrib
    if not attrs:
        return True
    style = attrs.get("style")
    role = attrs.get("role")
    return not ("hidden" in attrs or "inert" in attrs
                or attrs.get("aria-hidden", "").strip().lower() == "true"
                or (style and _HEADING_HIDDEN_STYLE.search(style))
                or (role and _HEADING_CHROME_ROLES.intersection(role.lower().split())))


def _heading_scope_visible(node) -> bool:
    inside_article = False
    for ancestor in [*reversed(list(node.iterancestors())), node]:
        if not _heading_node_visible(ancestor) or (ancestor.tag == "header" and not inside_article):
            return False
        inside_article |= ancestor.tag == "article"
    return True


def _heading_source_blocks(node, inside_article):
    """Yield authored paragraphs and headings in DOM order, with barriers between runs."""
    for child in node.iterchildren(tag=etree.Element):
        tag = child.tag
        if tag in _HEADING_FLOW_BOUNDARIES:
            yield None, 0
        elif (tag != "header" or inside_article) and _heading_node_visible(child):
            level = _heading_level(child, tag)
            if level or tag == "p":
                yield child, level
            elif tag not in _HEADING_INLINE:
                if child.text and child.text.strip():
                    yield None, 0
                yield from _heading_source_blocks(child, inside_article or tag == "article")
        if child.tail and child.tail.strip():
            yield None, 0


_HEADING_MARKDOWN_EVENTS = re.compile(
    r"^#{1,6}(?=[ \t])|^[^\S\n]*(?:<|\||>|\x60{3}|~{3})", re.M,
)
_HEADING_BLANK_LINE = re.compile(r"\n[ \t]*\n")
_HEADING_CLOSING_MARKER = re.compile(r"[ \t]#+[ \t]*$")


def _heading_markdown_matches(markdown: str, headings: list) -> bool:
    """Prove the renderer kept every plain heading as a standalone ATX block."""
    if "$$" in markdown or r"\[" in markdown:
        return False
    remaining = iter(headings)
    for event in _HEADING_MARKDOWN_EVENTS.finditer(markdown):
        start, label_start = event.span()
        if markdown[start] != "#":
            # Fences, HTML, tables and quotes can contain apparent headings.
            return False
        node, level = next(remaining, (None, 0))
        if node is None or level != label_start - start or len(node):
            return False
        if start:
            previous = markdown.rfind("\n", 0, start - 1)
            if previous == -1 or markdown[previous + 1:start - 1].strip(" \t"):
                return False
        end = markdown.find("\n", label_start)
        if end != -1 and not _HEADING_BLANK_LINE.match(markdown, end):
            return False
        label = markdown[label_start:end] if end != -1 else markdown[label_start:]
        key = " ".join(label.split())
        if (not key or "LOCALCRAWLERPROTECTED" in key or _HEADING_CLOSING_MARKER.search(label)
                or key != " ".join((node.text or "").split())):
            return False

    # Each source occurrence must consume a separate Markdown block, in order.
    # A same-level hit makes the edit a no-op even if the full index would
    # find additional matches: multiple hits are already treated as ambiguous.
    return next(remaining, None) is None


def _heading_markdown_blocks(markdown: str) -> tuple[dict, dict]:
    """Index standalone lines from the generic renderer's blank-separated blocks."""
    blocks, unmarked, offset, fence = {}, {}, 0, None
    for index, block in enumerate(re.split(r"\n[ \t]*\n(?:[ \t]*\n)*", markdown)):
        start = markdown.find(block, offset)
        offset = start + len(block)
        outside_fence = fence is None
        for line in block.split("\n"):
            marker = re.match(r"^ {0,3}(\x60{3,}|~{3,})(.*)$", line)
            if marker:
                delimiter, suffix = marker.groups()
                if fence is None:
                    fence = delimiter
                elif delimiter.startswith(fence) and not suffix.strip():
                    fence = None
            if fence is None and line.lstrip().startswith("<"):
                # A raw HTML block can span blank lines and carry Markdown-like text.
                return blocks, unmarked
        if (not outside_fence or fence or "\n" in block or not block
                or block[0].isspace() or _HEADING_OTHER_BLOCK.match(block)
                or _HEADING_CLOSING_MARKER.search(block)):
            continue
        marker = _ATX_MARKER.match(block)
        marker_width = marker.end() if marker else 0
        key = _SPACE.sub(" ", block[marker_width:]).strip()
        hit = index, start, marker_width
        blocks.setdefault(key, []).append(hit)
        if not marker_width:
            unmarked.setdefault(key, []).append(hit)
    return blocks, unmarked


def _heading_single_hit(parts):
    primary, alternate = parts
    if len(primary) + len(alternate) == 1:
        return (primary or alternate)[0]
    return None


def _heading_missing_title_start(before, after, following):
    following_numbers = {number for part in following for number, _, _ in part}
    pairs = [(number, start) for part in after for number, start, _ in part
             if number + 1 in following_numbers]
    if len(pairs) == 1:
        number, start = pairs[0]
        # Each part retains Markdown order. Even an ambiguous preceding
        # source block must have all its matches before this insertion.
        if all(not part or part[-1][0] < number for part in before):
            return start
    return None


def _dom_heading_edits(root, content, markdown: str) -> list[tuple[int, int, str]]:
    """Find reversible ATX edits supported by a visible DOM heading and its neighbors."""
    if content.tag not in {"main", "article", "body", "div", "section"} or not markdown or not _heading_scope_visible(content):
        return []
    inside_article = content.tag == "article" or next(content.iterancestors("article"), None) is not None
    candidates = list(_heading_source_blocks(content, inside_article))
    headings = [(node, level) for node, level in candidates if level]
    if not headings or _heading_markdown_matches(markdown, headings):
        return []
    blocks, unmarked = _heading_markdown_blocks(markdown)
    if not blocks:
        return []
    site_names = {_SPACE.sub(" ", value).strip().casefold() for value in root.xpath(
        './head/meta[@property="og:site_name" or @name="application-name"]/@content'
    )}
    empty = (), ()
    converter = None

    def matches(node, level, value, inline_only):
        nonlocal converter
        if not value or "LOCALCRAWLERPROTECTED" in value:
            return empty
        index = unmarked if node.tag == "p" and not level else blocks
        primary, alternate = index.get(value, ()), ()
        if len(node) and inline_only:
            if converter is None:
                from ._html_markdown import _SourceMarkdownConverter

                converter = _SourceMarkdownConverter(heading_style="ATX", wrap=False, bullets="-")
            rendered = converter.convert(lxml_html.tostring(node, encoding="unicode", with_tail=False))
            inline_value = _SPACE.sub(" ", _ATX_MARKER.sub("", rendered.strip(), count=1)).strip()
            if inline_value != value:
                alternate = index.get(inline_value, ())
        # Each Markdown block has exactly one key. The two distinct keys
        # therefore represent disjoint matches and can share the index lists.
        return primary, alternate

    values = []
    locations = []
    for node, level in candidates:
        value, inline_only = "", False
        if node is not None:
            if not len(node):
                value, inline_only = " ".join((node.text or "").split()), True
            else:
                value = _text(node)
                # The traversal already checked candidate ancestry.
                inline_only = all(child.tag in _HEADING_INLINE and _heading_node_visible(child)
                                  for child in node.iterdescendants())
        values.append((value, inline_only))
        locations.append(matches(node, level, value, inline_only))

    first_h1 = True
    source_text = None
    edits = []
    for index, (node, level) in enumerate(candidates):
        if not level:
            continue
        missing_h1 = first_h1 and level == 1
        first_h1 = first_h1 and level != 1
        value, inline_only = values[index]
        folded = value.casefold()
        if not value or not inline_only or folded in site_names:
            continue
        hits = locations[index]
        before = locations[index - 1] if index else empty
        after = locations[index + 1] if index + 1 < len(locations) else empty
        hit = _heading_single_hit(hits)
        edit = None
        if hit is not None:
            number, start, width = hit
            prior_hit, next_hit = _heading_single_hit(before), _heading_single_hit(after)
            adjacent = (prior_hit is not None and prior_hit[0] == number - 1
                        or next_hit is not None and next_hit[0] == number + 1)
            ordered = (prior_hit is None or prior_hit[0] < number) and (
                next_hit is None or next_hit[0] > number)
            if level != width and adjacent and ordered:
                marker = "#" * level + ("" if width else " ")
                edit = start, start + width, marker
        elif (not any(hits) and missing_h1 and node.text_content().strip() == value and not len(node)
              and folded not in _SPACE.sub(" ", markdown).casefold() and not _HEADING_OTHER_BLOCK.match(value)
              and not re.search(r"[\\\x60*_\[\]<>~$]|^#{1,6}[ \t]|(?:^|[ \t])#+$|&(?:#\w+|\w+);", value)):
            # Two successive source blocks also disambiguate a short opening
            # label repeated in unrelated front matter, e.g. "Note".
            following = locations[index + 2] if index + 2 < len(locations) else empty
            start = _heading_missing_title_start(before, after, following)
            if start is not None:
                edit = start, start, "# " + value + "\n\n"
        if edit is not None:
            if source_text is None:
                body = _first(root.xpath("//body"))
                source_text = _text(body if body is not None else root).casefold()
            # Match str.count's non-overlapping semantics, stopping at two hits.
            at = source_text.find(folded)
            if at != -1 and source_text.find(folded, at + len(folded)) == -1:
                edits.append(edit)
    return sorted(edits)


def _density_section_headings(source, markdown):
    """Rejoin a plain section heading between two unique, intact paragraphs."""
    if not markdown or any(token in markdown for token in ("\x60", "~~~", "$$", r"\[")):
        return markdown
    # A restored heading must not extend over a later unproven boundary.
    # Consider only a final run of headings between direct sibling paragraphs.
    candidates = []
    for heading in source.iter(*_HEADING_LEVELS):
        before, after = heading.getprevious(), heading.getnext()
        if (heading.tag == "h1" or before is None or before.tag != "p"
                or after is None or after.tag != "p"):
            candidates.clear()
        elif len(candidates) >= 32:
            return markdown
        else:
            candidates.append((before, heading, after))
    if not candidates:
        return markdown
    _, blocks = _heading_markdown_blocks(markdown)
    source_text = _text(source)
    site_names = {value.casefold() for _, value in _meta_values(
        source.getroottree().getroot(), {"og:site_name", "application-name"},
    )}

    def anchor(node):
        if set(node.attrib) - {"class"} or not _density_public(node):
            return None
        value = _text(node)
        if len(value) < 30 or "\\" in value or source_text.count(value) != 1:
            return None
        # A protected superscript or subscript has a literal HTML boundary
        # in the saved text. Never compare by stripping or moving that mark.
        pieces = [node.text or ""]
        for mark in node:
            if (mark.tag not in {"sup", "sub"} or len(mark) or set(mark.attrib) - {"class"}
                    or not _record_visible(mark)):
                return None
            pieces.extend((f"<{mark.tag}>{escape(mark.text or '', quote=False)}</{mark.tag}>", mark.tail or ""))
        key = _SPACE.sub(" ", "".join(pieces)).strip().replace("~", r"\~")
        hits = blocks.get(key, ())
        return hits[0] if len(hits) == 1 else None

    limit = len(markdown)
    for before, heading, after in reversed(candidates):
        value = _text(heading)
        if (len(heading) or set(heading.attrib) - {"class"} or not _density_public(heading)
                or not value or len(value) > 180 or value in markdown or source_text.count(value) != 1
                or value.casefold() in site_names or _ACCOUNT_FIELD.search(value)
                or _DENSITY_UNSAFE_TEXT.search(value) or re.search(r"[*_\[\]<>~&#|]", value)
                or _HEADING_OTHER_BLOCK.match(value) or (heading.tail or "").strip() or (before.tail or "").strip()):
            break
        left, right = anchor(before), anchor(after)
        if not left or not right or left[0] + 1 != right[0] or right[1] >= limit:
            break
        limit = right[1]
        label = "#" * _HEADING_LEVELS[heading.tag] + " " + value + "\n\n"
        markdown = markdown[:limit] + label + markdown[limit:]
    return markdown


def extract_html_page(raw: bytes, url: str, *, content_type: str = "") -> dict:
    """Extract readable content while preserving educational links, math and provenance."""
    decoded, encoding_info, decoding_warnings = _decode_html(raw, url, content_type)
    page = _extract_decoded_page(raw, url, decoded, encoding_info.copy(), list(decoding_warnings))
    whole_page = _nearly_empty(page) and _FRONT_PAGE.fullmatch(urlsplit(url).path) is not None
    if whole_page:
        try:
            wider = _extract_decoded_page(raw, url, decoded, encoding_info.copy(), list(decoding_warnings),
                                          whole_page=True)
        except ExtractionError:
            wider = page
        whole_page = (wider.get("full_text") is not False
                      and _plain_size(wider["markdown"]) >= max(300, 3 * _plain_size(page["markdown"])))
        if whole_page:
            page = wider
    lost_reference = False
    if not encoding_info["uncertain"] and (probe := invalid_reference_probe(decoded)):
        # Apply exactly the same public-text selection to the diagnostic copy.
        # Never return the copy or substitute its text in the original page.
        try:
            checked = _extract_decoded_page(raw, url, probe, encoding_info.copy(), [], whole_page=whole_page)
            lost_reference = "\ufffd" in checked["markdown"] or "\ufffd" in (checked.get("title") or "")
        except ExtractionError:
            lost_reference = True
    return mark_encoding_limits(page, raw=raw, lost_reference=lost_reference)


# A site's front page has no article to protect. Elsewhere a doubtful region stays unread on purpose.
_FRONT_PAGE = re.compile(r"/?(?:(?:[a-z]{2}|main|home)/)?(?:(?:index|main|home|default)(?:\.\w{2,5})?)?/?", re.I)


def _nearly_empty(page: dict) -> bool:
    """An ordinary page whose chosen region said almost nothing, for no reason we already reported."""
    return (page["quality"].get("adapter") == "generic" and page.get("full_text") is not False
            and _plain_size(page["markdown"]) < _REGION_PROSE)


def _extract_decoded_page(raw, url, decoded, encoding_info, decoding_warnings, *, whole_page=False):
    from .html_tree import parse_decoded_html
    root = parse_decoded_html(decoded)
    if root is None:
        raise ExtractionError("HTML could not be parsed.")
    _check_interstitial(root, url)
    pruned = _prune_static_html(root, preserve_gaps=True)
    image_ordinals, script_indices = pruned if pruned is not None else (None, None)
    doi_metadata = _document_doi_metadata(root)
    structured_metadata = extract_structured_metadata(root, script_indices=script_indices)
    wiki_selection = select_wiki_content(root, url)
    if (urlsplit(url).hostname or "").lower() == "journals.plos.org":
        # The thumbnail carousel renders as an empty "Figures" heading; drop only that heading and
        # keep the carousel images so the image inventory (and its "Figure N" alt text) is unchanged.
        for heading in root.xpath('//*[@id="figure-carousel-section"]/h2'):
            heading.drop_tree()
    scholarly_landing = classify_scholarly_landing(root, url)
    navigation = NavigationScope()
    if scholarly_landing:
        _restrict_metadata_downloads(root, url, scholarly_landing, navigation)
    # Trafilatura supplies fallback titles and authors. Publication dates use
    # the source observations below, so the extensive date search is redundant.
    metadata_html = decoded if image_ordinals is None else lxml_html.tostring(root, encoding="unicode")
    try:
        meta = trafilatura.extract_metadata(metadata_html, default_url=url, extensive=False)
    except (ValueError, OverflowError):   # e.g. an impossible time zone in a date the page invented
        meta = None
    titles = _meta_values(root, {"citation_title"})
    title = titles[0][1] if titles else (meta.title if meta and meta.title else url)
    source_contract = html_source_contract(url)
    if source_contract == _GITHUB_BLOB_CONTRACT:
        markdown, quality = _select_github_blob(root, url)
        return _file_wrapper_page(
            title, quality["adapter"], encoding_info,
            decoding_warnings + ([] if markdown else [
                "저장된 GitHub 파일 화면에서 완전한 공개 원문을 확인하지 못했습니다."
            ]),
            scope=quality["source_scope"], markdown=markdown,
            quality={**quality, "html_source_contract": source_contract,
                     "html_visibility_revision": HTML_VISIBILITY_REVISION},
        )
    generated = _select_generated_description(root) if source_contract == _SCRIBD_DOCUMENT_CONTRACT else None
    if generated is not None:
        observed_title, metadata = generated
        warning = ("발행 화면의 AI 설명은 문서 원문이 아니며 메타데이터로 표시됩니다." if metadata else
                   "발행 화면에 AI 설명 표시가 있으나 공개 설명과 문서의 대응을 확인하지 못했습니다.")
        return _file_wrapper_page(
            observed_title or _SPACE.sub(" ", "".join(root.xpath("/html/head/title/text()"))).strip() or url,
            "document-wrapper-metadata", encoding_info,
            [*decoding_warnings, warning],
            scope="generated_description_metadata_only",
            metadata=metadata, quality={"html_source_contract": source_contract,
                                        "html_visibility_revision": HTML_VISIBILITY_REVISION},
        )
    if (urlsplit(url).hostname or "").lower() == "oyc.yale.edu":
        heading = _first(root.xpath('//*[' + _classes("session-full__title") + ']'))
        if heading is not None:
            title = _text(heading)
    if (urlsplit(url).hostname or "").lower() == "see.stanford.edu":
        heading = _first(root.xpath('//*[' + _classes("video-player") + ']//h2'))
        if heading is not None:
            title = _text(heading)
    published_at, date_provenance = _explicit_date(root)
    source_dates = extract_source_dates(root, url)
    date_warnings = list(source_dates.pop("warnings"))
    primary_publication = source_dates.pop("microdata_published_at")
    primary_provenance = source_dates.pop("microdata_date_provenance")
    observed_publications = source_dates["publication_date_observations"]
    if published_at is not None:
        explicit = {"value": published_at, "valid": True,
                    "raw": date_provenance.get("raw", published_at) if date_provenance else published_at,
                    "source": date_provenance.get("source", "explicit publication metadata") if date_provenance else "explicit publication metadata",
                    "scope": "document publication metadata"}
        conflict = source_dates["publication_date_ambiguous"] or any(
            item["valid"] and not _publication_dates_compatible(published_at, item["value"])
            for item in observed_publications)
        observed_publications.insert(0, explicit)
        if conflict:
            source_dates["publication_date_ambiguous"] = True
            published_at, date_provenance = None, None
            date_warnings.append("명시 발행 메타데이터와 본문 발행 시각이 일치하지 않습니다. 관찰값을 보존하고 발행 시각을 미확정으로 남겼습니다.")
    elif primary_publication is not None:
        published_at, date_provenance = primary_publication, primary_provenance
    if len(observed_publications) > 100:
        source_dates["publication_date_observations_truncated"] = True
        source_dates["publication_date_observations"] = observed_publications[:100]
    learning_adapter = learning_template(url)
    learning = select_learning_html(root, url, learning_adapter) if learning_adapter else None
    kff_selection = select_kff_news(root, url)
    kff_metadata = None
    research_square_adapter = research_square_selection = research_square_metadata = None
    if is_research_square_version(url):
        research_square_adapter = "research-square-versioned-article"
        research_square_selection = select_research_square(root, url)
    elif is_research_square_export(url):
        research_square_adapter = "research-square-standalone-export"
        research_square_selection = select_research_square_export(root, url)
    public_web = None
    if research_square_selection is not None:
        content, research_square_metadata = research_square_selection
        _restrict_metadata_downloads(root, url, research_square_metadata, navigation, preprint=True)
        if content is None:
            content = _research_square_metadata_content(research_square_metadata)
            scholarly_landing = {
                "template": research_square_adapter,
                "source_region": "verified version identity",
                "abstracts": [],
                "full_text_links": [item["url"] for item in research_square_metadata["same_version_pdf_candidates"]],
            }
        adapter, resource_root = research_square_adapter, content
    elif learning is not None:
        content = resource_root = learning.content
        adapter = learning.adapter
    elif kff_selection is not None:
        content, kff_metadata = kff_selection
        adapter, resource_root = "kff-health-news-article", content
    elif wiki_selection is not None:
        content = resource_root = wiki_selection["content"]
        adapter = "html-mediawiki"
        headings = _visible_body_nodes(root, "//main//h1[@id='firstHeading']")
        if (len(headings) == 1 and not content.xpath(".//h1")
                and all(_body_visible(node) and node.tag in _HEADING_INLINE
                        for node in headings[0].iterdescendants() if isinstance(node.tag, str))):
            wrapper = lxml_html.Element("div")
            heading = copy.deepcopy(headings[0])
            heading.tail = None
            wrapper.extend((heading, content))
            content = wrapper
    elif (public_web := select_public_web_html(root, url)) is not None:
        content = resource_root = public_web.content
        adapter = public_web.adapter
        if public_web.title is not None:
            title = public_web.title
    else:
        content, adapter, resource_root = _select_content(root, url)
        if whole_page and adapter == "generic" and (body := _first(root.xpath("//body"))) is not None:
            content, resource_root = copy.deepcopy(body), body
    omissions = set()
    authored_body = access_limited = False
    disclosures = None
    scope = recovery_mode = retained_image_source = record_title = None
    if adapter == "generic" and not (scholarly_landing or research_square_adapter):
        blocks = _public_main_blocks(root, resource_root) if pruned is None and not whole_page else None
        if blocks is not None:
            scope, parts = blocks
            # A page-wide guessed byline can belong to the excluded panel.
            # Keep explicit head metadata and the original restriction signal.
            meta = None
            access_limited = any(_body_access_limited(part) for part in (
                resource_root, *resource_root.iterancestors(), *scope,
            ) if isinstance(part.tag, str))
            content = resource_root = lxml_html.Element("div")
            retained_image_source = {}
            for part in parts:
                copied = copy.deepcopy(part)
                copied.tail = None
                content.append(copied)
                if part.find(".//img") is not None:
                    retained_image_source.update(zip(copied.iter(), part.iter(), strict=True))
            if scope.tag == "article":  # Separate heading actions checked by _article_after_tools.
                for link in content.xpath(".//a"):
                    link.drop_tree()
            if not titles and not _meta_values(root, {"og:title", "twitter:title"}):
                labels = root.xpath("./head/title[normalize-space()]") or content.xpath("./h1[normalize-space()]")
                title = _text(labels[0]) if len(labels) == 1 else url
            authored_body = True
        elif (scope := _generic_body_scope(root, resource_root, title)) is not None:
            content, copied_scope = _authored_body_copy(resource_root, scope, title)
            if scope.find(".//details") is not None and scope.find(".//img") is not None:
                retained_image_source = dict(zip(copied_scope.iter(), scope.iter(), strict=True))
            authored_body = True
        else:
            scope, recovery_mode, intro_heading, record_title = _source_structure_scope(
                root, resource_root, title, intact_dom=pruned is None,
            )
            if scope is not None:
                heading_path = []
                while intro_heading is not None and intro_heading is not scope:
                    parent = intro_heading.getparent()
                    heading_path.insert(0, parent.index(intro_heading))
                    intro_heading = parent
                content = copy.deepcopy(scope)
                if scope.xpath(".//img"):
                    retained_image_source = dict(zip(content.iter(), scope.iter(), strict=True))
                _prune_recovered_structure(content, heading_path, omissions)
                if recovery_mode == "tables":
                    for heading in content.xpath(f".//*[{_BODY_HEADING}][hr]"):
                        if not _text(heading):
                            heading.drop_tag()  # A divider is not a section title.
                resource_root = content
                authored_body = True
            else:
                recovery_mode = None
        # Correct the displayed label only after body selection. A breadcrumb
        # does not independently establish that a text should be extracted.
        if not titles and title == "Home":
            title = _breadcrumb_title(root) or title
    if adapter == "generic":
        source_scope = scope if scope is not None else resource_root
        body_ancestry = (content, *source_scope.iterancestors())
        disclosures = _public_disclosures(content, source_scope, authored=authored_body)
        if disclosures is not None and content is not source_scope:
            body_ancestry += (source_scope,)
        if any(_body_restricted(node, authored=authored_body or source_scope.tag == "article")
               or (source_scope.tag == "article" and _recovery_restricted(node))
               or (node.tag == "form" and (_login_form(node) or node.get("role", "").strip().lower() == "search"))
               or (disclosures is not None and _disclosure_access_limited(node)) for node in body_ancestry):
            access_limited = any(_body_access_limited(node)
                                 or (disclosures is not None and _disclosure_access_limited(node))
                                 for node in body_ancestry)
            content = lxml_html.Element("div")
            scope = None
        else:
            access_limited |= _prune_generic_body(
                content, authored=authored_body, disclosures=disclosures, omissions=omissions,
            )
    excelsior_h5p_ids = []
    excelsior_entry = _excelsior_lesson_entry(root, content, resource_root, url) if adapter == "generic" else None
    if excelsior_entry is not None:
        _prepare_excelsior_lesson_paragraphs(excelsior_entry)
        excelsior_h5p_ids = _excelsior_h5p_ids(excelsior_entry)
        if _clean_excelsior_grammar(excelsior_entry, url):
            # Density filtering drops the transcript's final headings when
            # the print panel no longer follows them. Keep source structure.
            adapter, resource_root = "excelsior-grammar-lesson", content
    excelsior_h5p_sources = _excelsior_h5p_sources(root, excelsior_h5p_ids) if excelsior_h5p_ids else []
    federal_register = select_federal_register(root, url)[1] if adapter == "federal-register-document" else None
    sapiens = select_sapiens(root, url)[1] if adapter == "sapiens-article" else None
    nikl = _nikl_header(root, url) if adapter == "nikl-legacy-article" else None
    authors = _authors(root, meta)
    if federal_register:
        title = federal_register["observed_title"] or federal_register["fallback_title"]
        # Agency and signatory are distinct roles, preserved in source metadata.
        authors = []
        published_at = federal_register["published_at"]
        date_provenance = federal_register["date_provenance"]
        source_dates["publication_date_observations"] = federal_register["publication_date_observations"]
        source_dates["publication_date_ambiguous"] = federal_register["publication_date_ambiguous"]
    if sapiens:
        title = sapiens["observed_title"] or title
        authors = sapiens["visible_authors"]
    if kff_metadata is not None:
        title = kff_metadata["observed_title"]
        authors = kff_metadata["visible_authors"]
    if research_square_metadata is not None:
        title = research_square_metadata["observed_title"]
        authors = research_square_metadata["visible_authors"]
        if research_square_adapter == "research-square-standalone-export":
            published_at = date_provenance = None
    if nikl:
        title = nikl["title"]
        if nikl["author"]:
            authors = [nikl["author"]]
    if adapter == "purdue-owl-lesson":
        title = _text(content.xpath('./h1[@id="main-heading"]')[0])
    source_unit = learning.source_unit if learning is not None else None
    if record_title is not None:
        source_unit = {"type": "collection_item", "scope": "single_source_page",
                       "record_title": record_title,
                       "provenance": "Visible title field matching the record heading and quoted prose"}
    if adapter == "openstax-textbook":
        classes = content.get("class", "").split()
        unit_type = ("textbook_section" if "chapter-content-module" in classes else
                     "chapter_introduction" if "introduction" in classes else
                     "preface" if "preface" in classes else
                     "glossary" if content.get("data-uuid-key") == "glossary" else "textbook_page")
        source_unit = {"type": unit_type, "scope": "single_source_page",
                       "source_page_id": content.get("id"), "chapter_assembly_performed": False,
                       "provenance": "OpenStax data-book-content element class/data-uuid-key"}
    answer_markers = _source_answer_markers(content)
    unresolved_resources, script_navigation_links, post_forms = _script_resource_diagnostics(root, navigation)
    content_forms_unwrapped = int(scope is not None and scope.tag == "form")
    noncontent_forms_removed = 0
    if adapter == "generic":
        total_text_length = len(_form_visible_text(content))
        for node in list(content.xpath(".//form")):
            if _authored_form(node, total_text_length):
                node.drop_tag()
                content_forms_unwrapped += 1
            else:
                _drop(node)
                noncontent_forms_removed += 1
    for node in list(content.xpath(".//nav|.//footer|.//style|.//noscript|.//input")):
        _drop(node)
    for node in list(content.xpath(".//form")):
        # Read-only bulletin pages often wrap their authored body in a form.
        # Unwrap it instead of deleting its paragraphs, tables and attachments.
        node.drop_tag()
    if adapter == "generic":
        for node in list(content.xpath(".//select|.//textarea")):
            _drop(node)
        for node in list(content.xpath(".//label")):
            node.drop_tag()
    for node in list(content.xpath(".//button")):
        node.drop_tag() if "video-player-tag" in node.get("class", "").split() else node.drop_tree()
    if retained_image_source is not None:
        retained_image_source = {retained_image_source[node]: node for node in content.iter()
                                 if node in retained_image_source}
    embedded_images = (_embedded_image_inventory(root, scope, raw, url, retained=retained_image_source,
                                                 disclosures=disclosures,
                                                 image_ordinals=image_ordinals)
                       if scope is not None else {})
    inline_symbols = _preserve_inline_symbols(content) if authored_body else []
    uvu_figures = _uvu_handout_figures(content, url) if adapter == "generic" else {}
    sep = _sep_article_regions(content, url) if adapter == "generic" else None
    sep_prose_marks, sep_figures = (), None
    if sep:
        sep_prose_marks = _prepare_sep_prose(*sep)
        sep_figures = set(sep[0].xpath('.//div[' + _classes("figure") + '][starts-with(@id,"fig")]/img'))
    images, image_count = _images(
        content, url, keep_unknown=(adapter in {"cmu-teaching", "nikl-legacy-article",
                                               "dcs-nurimedia-article", "illinois-pressbooks-chapter"}
                                    or adapter.startswith("mit-ocw")),
        extended_figure_captions=adapter == "springer-nature-full-article",
        authored_captions=uvu_figures,
        sep_figures=sep_figures,
    )
    links, resources, resource_count = _links_and_resources(root, resource_root, url, adapter, navigation)
    for embedded in embedded_from_tree(root, url):
        if embedded["url"] not in links and len(links) < MAX_LINKS:
            links.append(embedded["url"])
        if not any(row["url"] == embedded["url"] for row in resources):
            resource_count += 1
            if len(resources) < MAX_RESOURCES:
                resources.append({**embedded, "label": "Embedded PDF (literal source URL)", "type": "pdf",
                                  "downloaded": False, "format_verified": False})
    if scholarly_landing:
        present = {resource["url"] for resource in resources}
        for target in scholarly_landing["full_text_links"]:
            if target not in present:
                resource_count += 1
                if len(resources) < MAX_RESOURCES:
                    resources.append({"url": target, "label": "PDF", "type": "pdf"})
    # Resolve real content URLs before preserving merged tables/superscripts as
    # raw HTML. Literal source examples inside pre/code must stay unchanged.
    for anchor in content.xpath(".//a[@href][not(ancestor::pre or ancestor::code)]"):
        if not navigation.prune_label(anchor):
            continue
        if (adapter == "nikl-legacy-article" and anchor.get("data-local-footnote-call") == "true"
                and re.fullmatch(r"#sup_d\d+", anchor.get("href", ""))):
            # This target was emitted into the saved Markdown, so the citation
            # must stay local rather than reopen the source's hidden popup.
            continue
        if (learning and anchor.get("data-local-learning-call") == "true"
                and re.fullmatch(r"#[\w.:-]{1,180}", anchor.get("href", ""))):
            continue
        if (adapter == "springer-nature-full-article" and anchor.get("data-local-footnote-call") == "true"
                and re.fullmatch(r"#Fn\d+", anchor.get("href", ""))):
            continue
        href = anchor.get("href", "")
        resolved = _absolute_url(href, url, fragment=True) if href.strip() or not authored_body else None
        if resolved:
            anchor.set("href", resolved)
        else:
            anchor.attrib.pop("href", None)
    if authored_body:
        _preserve_block_heading_links(content)
    for image in content.xpath(".//img[not(ancestor::pre or ancestor::code)]"):
        if learning and clld_table_marker(image, adapter):
            continue
        src = (image.get("src") or image.get("data-src") or image.get("data-original")
               or image.get("data-original-src") or "")
        resolved = _absolute_url(src, url) if src.strip() or not authored_body else None
        if resolved:
            image.set("src", resolved)
        else:
            _drop(image)
    for node in list(content.xpath(".//iframe[@src]")):
        if not navigation.allows(node):
            node.attrib.pop("src", None)
            continue
        resolved = _absolute_url(node.get("src", ""), url)
        if resolved and _resource_type(resolved, node.get("title", ""), url, adapter) == "video":
            link = lxml_html.Element("a", href=resolved)
            link.text = "동영상 원문 링크 (영상 미다운로드)"
            link.tail = node.tail
            node.getparent().replace(node, link)
    arranged = False
    if adapter == "generic" and not authored_body:
        arranged = bool(_unwrap_layout_tables(content))
    if adapter == "generic":
        _separate_adjacent_links(content)
    # Preserve the role of visible links even if density extraction later
    # flattens the whole index into a single paragraph.
    navigation_only = adapter == "generic" and not scholarly_landing and html_navigation_only(
        content, pruned_menu=resource_root.find(".//nav") is not None)
    replacements, math_count, code_count, warnings = _protect_special_content(
        content, preserve_tables=adapter in {"nikl-legacy-article", "federal-register-document"}
        or research_square_metadata is not None,
        render_tables=authored_body or learning is not None or adapter == "html-mediawiki" or public_web is not None,
        inline_prose_marks=sep_prose_marks, authored_tables=authored_body,
        render_clause_lists=recovery_mode == "clauses", recovered_tables=recovery_mode == "tables",
        public_disclosures=bool(disclosures), density_lists=adapter == "generic" and not authored_body)
    if disclosures and adapter == "generic" and not authored_body:
        _protect_density_disclosures(content, replacements, url)
    warnings.extend(decoding_warnings)
    warnings.extend(date_warnings)
    if access_limited:
        warnings.append("저장된 HTML에 흐림 처리 또는 접근 제한 표시가 있어 해당 영역을 본문에서 제외했습니다.")
    if "ordinals" in omissions:
        warnings.append("일부 목록 항목이 제외되어 나머지 항목의 번호는 표시하지 않았습니다.")
    if "svg" in omissions:
        warnings.append("인라인 SVG의 기호를 확인할 수 없어 해당 문장·목록 항목·셀을 제외했습니다.")
    if "icon" in omissions:
        warnings.append("뜻을 확인하지 못한 아이콘 자리를 ⟦icon⟧으로 표시했습니다. 표시·미표시나 지원·미지원을 뜻할 수 있습니다.")
    incomplete_body = access_limited or "svg" in omissions
    if adapter == "html-mediawiki":
        warnings.extend(wiki_selection["warnings"])
    public_web_scope = public_web.limited_scope if public_web is not None else None
    if public_web_scope == "article_summary":
        warnings.append("저장된 HTML에서 기사 본문을 확인하지 못해 발행처가 표시한 요약만 보존했습니다.")
    elif public_web_scope == "suspect_text_extraction":
        warnings.append("저장된 HTML에서 요청한 본문 단위를 확인하지 못했습니다.")
    if structured_metadata:
        warnings.extend(structured_metadata["warnings"])
    if excelsior_h5p_sources:
        warnings.append("저장된 HTML에 H5P 활동 데이터가 있습니다. 활동 데이터는 파싱하지 않았으며 본문은 정적 수업 텍스트만 포함합니다.")
    elif excelsior_h5p_ids:
        warnings.append("임베드된 H5P 활동은 미확인입니다. 본문은 저장된 정적 수업 텍스트만 포함합니다.")
    if learning_adapter and learning is None:
        warnings.append("발행처 본문 경로와 저장된 문서의 본문·식별 표지가 일치하지 않아 원문 단위를 미확정으로 남겼습니다.")
    unresolved_research_square = research_square_adapter is not None and research_square_metadata is None
    if unresolved_research_square:
        warnings.append("Research Square 버전의 본문·식별 표지를 확인할 수 없어 원문 단위를 미확정으로 남겼습니다.")
    if federal_register:
        warnings.extend(federal_register["warnings"])
    if scholarly_landing:
        if scholarly_landing["full_text_links"]:
            warnings.append("이 HTML은 논문 정보 레코드입니다. 논문 본문은 별도 PDF 링크에서 확인하세요.")
        else:
            warnings.append("이 HTML에는 논문·저널 메타데이터만 포함되어 있습니다.")
    if sapiens and sapiens["author_metadata_conflict"]:
        warnings.append("화면에 표시된 기사 필자와 저자 메타데이터가 다릅니다. 표시된 필자를 사용하고 충돌한 메타데이터를 별도로 보존했습니다.")
    if uvu_figures:
        # Enable Markdown images for the verified teaching placements only.
        for image in content.xpath(".//img"):
            if image in uvu_figures:
                image.attrib.pop("title", None)  # Trafilatura would append the title to the source alt text.
            else:
                _drop(image)
    elif adapter == "generic" and not authored_body:
        _preserve_figcaptions_for_density(content)
    serialized = lxml_html.tostring(content, encoding="unicode", with_tail=not authored_body)
    row_table_preserved = False
    dropped_chrome_markers: set[str] = set()
    if authored_body:
        from ._html_markdown import _AuthoredBodyMarkdownConverter

        markdown = _AuthoredBodyMarkdownConverter(
            heading_style="ATX", bullets="-", wrap=False, autolinks=False,
            document_url=normalize_url(url), keep_inline_images_in=["td", "p"], table_infer_header=False,
            clause_anchors=recovery_mode == "clauses",
        ).convert(serialized)
        engine = "markdownify:generic-authored-body"
    elif adapter == "generic":
        # Trafilatura's document pipeline needs body/html wrappers; passing a
        # bare <main> can silently discard its entire contents.
        def render(fragment, **options):
            article_html = "<html><body>" + fragment + "</body></html>"
            return trafilatura.extract(article_html, url=url, output_format="markdown",
                                       include_links=True, include_tables=True,
                                       include_images=bool(uvu_figures),
                                       include_comments=False, **options) or ""

        markdown = render(serialized)
        if not (scholarly_landing or research_square_adapter or access_limited or learning_adapter):
            cv_token = _DROPPED_CHROME_MARKERS.set(dropped_chrome_markers)
            try:
                markdown, recovered_prose = _recover_dropped_prose(
                    content, markdown, render, url,
                    **({"whole_page": True} if whole_page else {}), **({"arranged": True} if arranged else {}))
            finally:
                _DROPPED_CHROME_MARKERS.reset(cv_token)
            if recovered_prose:
                warnings.append("본문 하나를 고르기 어려운 화면이라 선택한 영역의 글을 넓게 보존했습니다. 메뉴나 목록 문구가 섞일 수 있습니다.")
        if pruned is None and not (scholarly_landing or research_square_adapter):
            markdown, row_table_preserved = _density_row_table(resource_root, markdown, render)
            if row_table_preserved:
                warnings.append("표의 행 이름과 셀의 문단 구조를 HTML로 보존했습니다. 시각적 배열은 검토하지 않았습니다.")
        engine = "trafilatura"
    else:
        from ._html_markdown import _SourceMarkdownConverter, _SpringerMarkdownConverter

        springer_body = adapter == "springer-nature-full-article"
        converter = _SpringerMarkdownConverter if springer_body else _SourceMarkdownConverter
        markdown = converter(
            heading_style="ATX", bullets="-", wrap=False,
            semantic_inline_html=learning is not None or adapter == "html-mediawiki",
            transcript_inline_boundaries=adapter in {"stanford-see-transcript", "yale-open-course"},
            escape_literal_link_labels=adapter == "federal-register-document",
            federal_register_prose=adapter == "federal-register-document",
            autolinks=learning is None and not springer_body,
            keep_inline_images_in=["td", "p"] if learning else ["td"], table_infer_header=False,
        ).convert(serialized)
        engine = "markdownify:" + adapter
    missing = []
    # A protected table may contain previously protected exponents/code. Expand
    # inner markers first, then restore outer blocks without leaking sentinels.
    marker_pattern = re.compile(r"LOCALCRAWLERPROTECTED\d{6}TOKEN")
    contained_markers = {inner for value, _ in replacements.values()
                         for inner in marker_pattern.findall(value)}
    for marker, (value, kind) in list(replacements.items()):
        value = marker_pattern.sub(lambda match: replacements.get(match[0], (match[0], ""))[0], value)
        replacements[marker] = (value, kind)
    present_markers = set(marker_pattern.findall(markdown))
    if present_markers:
        markdown = marker_pattern.sub(
            lambda match: replacements[match[0]][0] if match[0] in replacements else match[0],
            markdown,
        )
    for marker, (value, kind) in replacements.items():
        if marker in present_markers:
            continue
        elif kind == "inline_prose_emphasis":
            warnings.append("원문의 인라인 강조를 추출된 위치에 유지하지 못했습니다.")
        elif kind == "public_disclosure":
            warnings.append("공개 HTML 접힘 영역의 원문 위치를 확인하지 못해 본문에서 제외했습니다.")
        elif kind == "density_list":
            if marker not in contained_markers:
                warnings.append("번호 목록의 원문 위치를 확인하지 못해 본문에서 제외했습니다.")
                incomplete_body = True
        elif marker not in contained_markers and marker not in dropped_chrome_markers:
            stripped = value.strip()
            if stripped and not _EMPTY_APPENDIX_FENCE.match(stripped):
                missing.append(stripped)
    if missing and authored_body:
        warnings.append("일부 수식·코드·표의 원문 위치를 확인하지 못해 이 본문에서 제외했습니다.")
    elif missing:
        markdown += "\n\n## 본문 추출에서 위치가 유지되지 않은 수식·코드·표 원문\n\n" + "\n\n".join(missing)
        warnings.append("일부 수식·코드·표의 본문 위치를 유지하지 못해 원문을 끝에 덧붙였습니다.")
    markdown = markdown.strip()
    short = len(markdown) < 300
    density_restored = False
    if adapter == "generic" and not authored_body and _heading_scope_visible(resource_root):
        for start, end, replacement in reversed(_dom_heading_edits(root, content, markdown)):
            markdown = markdown[:start] + replacement + markdown[end:]
        if (pruned is None and not (scholarly_landing or research_square_adapter or navigation_only
                                    or incomplete_body or disclosures or omissions or missing)):
            markdown, restored = _density_column_table(resource_root, markdown, render)
            if restored == "lists":
                row_table_preserved = True
                warnings.append("표의 빈 열에 해당하는 원문 목록을 같은 셀에 HTML로 보존했습니다.")
            elif restored == "definition":
                warnings.append("표와 같은 목록 항목에 있는 원문 용어와 설명을 표 앞에 보존했습니다.")
            previous = markdown
            markdown = _density_section_headings(resource_root, markdown)
            if markdown != previous:
                warnings.append("인접한 두 문단의 원문 위치를 대조해 누락된 중간 제목을 보존했습니다.")
            density_restored = bool(restored) or markdown != previous
        if (markdown and not (scholarly_landing or research_square_adapter or navigation_only or incomplete_body)
                and (headline := _missing_headline(root, title, markdown))):
            markdown = f"# {headline}\n\n{markdown}"
    if navigation_only:
        warnings.append("목차·링크·탐색 안내 외에 독립된 본문을 확인하지 못했습니다.")
    if short:
        warnings.append("본문이 짧습니다. 원문이 짧은지, 선택자나 JS 렌더링 때문에 누락됐는지 확인하세요.")
    if math_count:
        warnings.append("수식 원문을 보존했지만 수식의 의미·정확성과 렌더링은 자동 검증하지 않았습니다.")
    if image_count:
        warnings.append("그림의 주소·대체 텍스트·캡션만 수집했습니다. 이미지를 내려받거나 시각적으로 검토하지 않았습니다.")
    if embedded_images:
        warnings.append("visual_unread: 원문에 내장된 그림의 시각 내용은 읽지 않았습니다. 그림에만 표시된 수치나 조건은 원본을 확인하세요.")
    if any(not image["alt"] and not image["caption"] for image in images):
        warnings.append("설명 없는 이미지 주소가 있습니다. 해당 이미지의 의미는 확인하지 못했습니다.")
    if answer_markers:
        warnings.append("정답·오답 표시는 원문이 제공한 답안 정보이며 사용자의 풀이 결과가 아닙니다.")
    if resource_count > MAX_RESOURCES:
        warnings.append(f"자료 링크는 전체 {resource_count}개 중 {MAX_RESOURCES}개까지 반환합니다.")
    if image_count > MAX_IMAGES:
        warnings.append(f"그림 정보는 전체 {image_count}개 중 {MAX_IMAGES}개까지 반환합니다.")
    preserved_tables = sum(kind == "table" for _, kind in replacements.values())
    preserved_tables += int(row_table_preserved)
    preserved_math_pre = sum(kind == "math_pre" for _, kind in replacements.values())
    inline_code_spans = sum(kind == "inline_code" for _, kind in replacements.values())
    complex_tables = sum(kind == "table" and bool(re.search(r"\s(?:rowspan|colspan)=", value))
                         for value, kind in replacements.values())
    return {
        "title": title, "authors": authors, "published_at": published_at,
        **doi_metadata,
        **({"structured_metadata": structured_metadata} if structured_metadata else {}),
        **({"representation": "html-mediawiki", "source_kind_hint": "wiki_mediawiki",
            "wiki_observations": wiki_selection["observations"]} if adapter == "html-mediawiki" else {}),
        **({"federal_register": federal_register,
            "document_number": federal_register["document_number"],
            "observed_title": federal_register["observed_title"],
            "title_is_fallback": federal_register["observed_title"] is None,
            "title_provenance": federal_register["title_provenance"]}
           if federal_register else {}),
        **({"title_provenance": public_web.title_provenance}
           if public_web is not None and public_web.title_provenance is not None else {}),
        **({"title_provenance": nikl["title_source"],
            "author_provenance": {"source": nikl["author_source"], "raw": nikl["byline"]}
            if nikl["author"] else None} if nikl else {}),
        **({key: value for key, value in sapiens.items() if key not in {"visible_authors", "observed_title"}}
           if sapiens else {}),
        **({"kff_health_news": kff_metadata} if kff_metadata is not None else {}),
        **(learning.metadata if learning else {}),
        "date_provenance": date_provenance, "markdown": markdown, "engine": engine,
        **({"research_square": research_square_metadata,
            "title_provenance": research_square_metadata["title_provenance"],
            "author_provenance": research_square_metadata["author_provenance"],
            "identifiers": {"doi": research_square_metadata["observed_doi"]},
            "publication_type": "preprint",
            "full_text": research_square_metadata["body_status"] == "rendered_article_sections"}
           if research_square_metadata is not None else {}),
        **({"full_text": False, "content_scope": "suspect_text_extraction"}
           if (learning_adapter and learning is None) or unresolved_research_square or incomplete_body else {}),
        **({"full_text": False, "content_scope": public_web_scope} if public_web_scope else {}),
        **({"full_text": False, "content_scope": "partial_static_lesson"} if excelsior_h5p_ids else {}),
        **({"embedded_h5p_sources": excelsior_h5p_sources} if excelsior_h5p_sources else {}),
        **({"full_text": False, "content_scope": "abstract_metadata_or_references",
            "scholarly_landing": scholarly_landing} if scholarly_landing else {}),
        **({"abstract": "\n\n".join(scholarly_landing["abstracts"])}
           if scholarly_landing and scholarly_landing["abstracts"] else {}),
        **source_dates,
        "encoding": encoding_info, "answer_markers": answer_markers[:200],
        **({"source_unit": source_unit} if source_unit is not None else {}),
        "answer_marker_count": len(answer_markers), "answer_markers_truncated": len(answer_markers) > 200,
        "links": links, "resources": resources, "resource_count": resource_count,
        "resources_truncated": resource_count > MAX_RESOURCES,
        **({"unresolved_resources": unresolved_resources} if unresolved_resources else {}),
        **embedded_images,
        **({"inline_symbols": inline_symbols} if inline_symbols else {}),
        "images": images, "image_count": image_count, "images_truncated": image_count > MAX_IMAGES,
        "quality": {"method": "heuristic", "status": "needs_review" if scholarly_landing or short or math_count or image_count or preserved_tables
                    or navigation_only or density_restored
                    or embedded_images
                    or source_dates["publication_date_ambiguous"] or source_dates["updated_date_ambiguous"]
                    or (federal_register and federal_register["warnings"])
                    or (sapiens and sapiens["author_metadata_conflict"])
                    or (learning_adapter and learning is None) or unresolved_research_square
                    or public_web_scope or excelsior_h5p_ids or incomplete_body or omissions else "extracted",
                    "adapter": adapter, "short_content": short, "math_count": math_count,
                    **({"navigation_only": True} if navigation_only else {}),
                    "figure_count": image_count, "code_blocks": code_count,
                    "complex_tables": complex_tables, "preserved_tables": preserved_tables,
                    "preserved_math_pre_blocks": preserved_math_pre,
                    "inline_code_spans": inline_code_spans,
                    **({"content_forms_unwrapped": content_forms_unwrapped,
                        "noncontent_forms_removed": noncontent_forms_removed} if adapter == "generic" else {}),
                    **({"script_navigation_links": script_navigation_links} if script_navigation_links else {}),
                    **({"post_forms": post_forms} if post_forms else {}),
                    **({"authority_paragraphs": federal_register["authority_paragraph_count"]} if federal_register else {}),
                    **({"author_metadata_conflict": sapiens["author_metadata_conflict"]} if sapiens else {}),
                    **({"embedded_h5p_read": False} if excelsior_h5p_ids else {}),
                    "source_reviewed": False, "html_visibility_revision": HTML_VISIBILITY_REVISION,
                    **({"visual_unread": True, "embedded_image_count": embedded_images["embedded_image_count"],
                        "embedded_images_omitted": embedded_images["embedded_images_omitted"]} if embedded_images else {}),
                    **({"html_source_contract": source_contract} if source_contract else {})},
        "warnings": list(dict.fromkeys(warnings)),
    }
