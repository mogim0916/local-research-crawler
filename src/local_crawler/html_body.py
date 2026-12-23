"""Prune one chosen body on the tree: hidden parts, controls and half-withheld units."""

from __future__ import annotations

import copy
import itertools
import re
from collections import Counter

from lxml import html as lxml_html

from .html_dom import (
    _DISCLOSURE_ATTRIBUTE, _FLOW_BLOCKS, _HEADING_INLINE, _TABLE_PARTS, _TEXT_UNITS, _classes, _drop,
    _empty_table_part, _suppress_ordinals, _text,
)
from .html_facts import _meta_values
from .html_visibility import (
    _body_access_limited, _body_chrome, _body_restricted, _disclosure_access_limited, _disclosure_restricted,
    _recovery_restricted, _recovery_visible, _visible_body_nodes,
)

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
    _drop_bullet_icons(content)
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
            # A comment or processing instruction has no readable content, only its tail.
            inside = [part.strip() for part in itertools.islice(sibling.itertext(), 40) if part.strip()] if (
                isinstance(sibling.tag, str) and sibling.tag != "svg") else []
            if inside:
                text = inside[0] if forward else inside[-1]
            elif forward:
                text = (sibling.tail or "").strip()
            current = sibling
        if text and (_VALUE_START.match(text) if forward else _VALUE_END.search(text)):
            return True
    return False


def _drawing(svg) -> tuple:
    return tuple((part.tag, *(part.get(name, "") for name in ("d", "points", "href", "{http://www.w3.org/1999/xlink}href",
                                                              "xlink:href", "class", "cx", "x", "width")))
                 for part in svg.iter() if isinstance(part.tag, str))


def _first_picture(entry):
    """The picture an entry of a list opens with, or None if words come first."""
    while not (entry.text or "").strip() and len(entry):
        entry = entry[0]
        if entry.tag == "svg":
            return entry
    return None


def _drop_bullet_icons(content) -> None:
    """Remove the picture that every entry of a list opens with. One that differs between entries says something."""
    for group in {svg_entry.getparent() for svg in content.iter("svg")
                  if (svg_entry := next(svg.iterancestors("li"), None)) is not None and svg_entry is not content}:
        pictures = [_first_picture(entry) for entry in group if entry.tag == "li"] if group is not None else []
        if (len(pictures) >= 2 and None not in pictures and len(set(map(_drawing, pictures))) == 1
                and not any(map(_svg_beside_value, pictures))):
            for picture in pictures:
                _drop(picture)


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
            if next(node.iterancestors("pre"), None) is not None:
                _drop(node)     # the icon of a language or a copy button; code has no pictures
            elif _svg_beside_value(node):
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
