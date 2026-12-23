"""Article extraction with explicit adapters for educational course materials.

Metadata and quality flags describe observable source markup. They do not claim
that a model has checked the meaning, equations, or pedagogical correctness.
"""

from __future__ import annotations

import contextvars
import copy
import re
from html import escape
from urllib.parse import urlsplit

import trafilatura
from lxml import etree, html as lxml_html

from ._navigation_evidence import html_navigation_only
from .html_body import _authored_body_copy, _prune_generic_body, _prune_recovered_structure
from .html_dom import (
    ExtractionError, MAX_IMAGES, MAX_LINKS, MAX_RESOURCES, _BODY_HEADING, _DISCLOSURE_ATTRIBUTE, _HEADING_INLINE,
    _HEADING_LEVELS, _LINK_TARGET, _REGION_PROSE, _SPACE, _absolute_url, _classes, _drop, _first,
    _form_visible_text, _heading_level, _login_form, _plain_size, _prose_size, _recovered_html, _text,
)
from .html_encoding import decode_html as _decode_html, invalid_reference_probe, mark_encoding_limits
from .html_facts import (
    _authors, _breadcrumb_title, _document_doi_metadata, _explicit_date, _meta_values,
    _publication_dates_compatible,
)
from .html_images import _embedded_image_inventory, _images, _preserve_inline_symbols
from .html_links import (
    _links_and_resources, _resource_type, _restrict_metadata_downloads, _script_resource_diagnostics,
)
from .html_regions import (
    _ACCOUNT_FIELD, _RECOVERY_TABLE_ROWS, _authored_form, _generic_body_scope, _notice_table, _other_panel,
    _public_main_blocks, _select_content, _source_structure_scope,
)
from .html_render import (
    _preserve_block_heading_links, _protect_special_content, _separate_adjacent_links, _unwrap_layout_tables,
)
from .html_sites import (
    _GITHUB_BLOB_CONTRACT, _SCRIBD_DOCUMENT_CONTRACT, _clean_excelsior_grammar, _excelsior_h5p_ids,
    _excelsior_h5p_sources, _excelsior_lesson_entry, _file_wrapper_page, _nikl_header,
    _prepare_excelsior_lesson_paragraphs, _prepare_sep_prose, _research_square_metadata_content,
    _select_generated_description, _select_github_blob, _sep_article_regions, _source_answer_markers,
    _uvu_handout_figures, html_source_contract,
)
from .html_visibility import (
    HTML_VISIBILITY_REVISION, _body_access_limited, _body_identity_tokens, _body_restricted, _body_visible,
    _check_interstitial, _disclosure_access_limited, _heading_node_visible, _heading_scope_visible,
    _prune_static_html, _public_disclosures, _record_visible, _recovery_restricted, _visible_body_nodes,
)
from .network import normalize_url
from .scholarly_landing import classify_scholarly_landing
from .site_navigation import NavigationScope, embedded_from_tree
from .source_dates import extract_source_dates
from .source_federal_register import select_federal_register
from .source_kff_news import select_kff_news
from .source_learning_html import clld_table_marker, learning_template, select_learning_html
from .source_public_web_html import select_public_web_html
from .source_research_square import is_research_square_version, select_research_square
from .source_research_square_export import is_research_square_export, select_research_square_export
from .source_sapiens import select_sapiens
from .structured_meta import extract_structured_metadata
from .wiki_extract import select_wiki_content

_ATX_MARKER = re.compile(r"^#{1,6}(?=[ \t]+[^ \t])")
_HEADING_OTHER_BLOCK = re.compile(
    r"^(?:[>|]|(?:[-+*]|\d{1,9}[.)])[ \t]|\[[^]]+\]:|(?:[-*_][ \t]*){3,}$)",
)
_HEADING_FLOW_BOUNDARIES = {
    "blockquote", "details", "figure", "hr", "img", "ol", "pre", "table", "ul",
}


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
_EMPTY_APPENDIX_FENCE = re.compile(r"^\s*(`{3,}|~{3,})[^\n]*\n[ \t]*\n?\1\s*$")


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
