"""Select static wiki content from structural evidence, without fetching or mutation.

This adapter observes markup, not the truth or authorship of a wiki's claims.
The returned clone still needs the caller's normal URL and Markdown pipeline.
"""

from __future__ import annotations

import copy
import re

from lxml import etree, html


def _class(name: str) -> str:
    return f"contains(concat(' ', normalize-space(@class), ' '), ' {name} ')"


def _text(node) -> str:
    return " ".join(node.text_content().split())


def _portable_boxes(root) -> list:
    # A class name alone is insufficient: require an actual label/value field.
    return root.xpath(
        'descendant-or-self::aside[' + _class("portable-infobox") + ']'
        '[.//*[' + _class("pi-data") + '][./*[' + _class("pi-data-label") + ']'
        ' and ./*[' + _class("pi-data-value") + ']]]'
    )


def _portable_table(box) -> None:
    """Map only explicit label/value pairs; keep other source units in wide cells."""
    table = html.Element("table", attrib=dict(box.attrib))
    table.set("class", box.get("class", "") + " infobox")
    table.tail = box.tail

    def wide(node=None, text=None):
        row = etree.SubElement(table, "tr")
        cell = etree.SubElement(row, "td", colspan="2")
        cell.text = text
        if node is not None:
            cell.append(node)

    def append_units(container):
        if container.text and container.text.strip():
            # Whitespace is harmless, but visible loose text must not disappear.
            wide(text=container.text)
        for node in list(container):
            if not isinstance(node.tag, str):
                wide(node)
                continue
            classes = set(node.get("class", "").split())
            if "pi-data" in classes:
                labels = node.xpath('./*[' + _class("pi-data-label") + ']')
                values = node.xpath('./*[' + _class("pi-data-value") + ']')
                if len(labels) == len(values) == 1 and len(node) == 2:
                    row = etree.SubElement(table, "tr", attrib=dict(node.attrib))
                    row.text, row.tail = node.text, node.tail
                    for child in list(node):
                        child.tag = "th" if child is labels[0] else "td"
                        row.append(child)
                    continue
            if "pi-group" in classes and node.tag in {"section", "div"}:
                append_units(node)
                if node.tail and node.tail.strip():
                    wide(text=node.tail)
            else:
                # Images, credits, group headings and unknown/horizontal layouts
                # remain whole rather than guessing a field association.
                wide(node)

    append_units(box)
    box.getparent().replace(box, table)


def _sanitize(content) -> int:
    removed = 0
    for node in list(content.xpath(
        './/script|.//style|.//iframe|.//object|.//embed|.//link|.//meta|.//base'
        '|.//input|.//template'
    )):
        # Explicit math source is consumed as inert TeX by the caller.
        if node.tag == "script" and node.get("type", "").lower().startswith("math/tex"):
            continue
        node.drop_tree()
        removed += 1
    for node in list(content.xpath('.//form|.//button')):
        node.drop_tag()  # Keep authored text if it happens to be in a control.
    for node in content.iter():
        if not isinstance(node.tag, str):
            continue
        for attribute in list(node.attrib):
            lower = attribute.lower()
            if lower.startswith("on") or lower in {"style", "srcdoc", "srcset", "action", "formaction"}:
                del node.attrib[attribute]
            elif lower in {"href", "src", "xlink:href", "poster", "data"}:
                value = re.sub(r"[\x00-\x20\x7f]", "", node.get(attribute, "")).lower()
                if value.startswith(("javascript:", "vbscript:", "data:", "file:")):
                    del node.attrib[attribute]
    return removed


def select_wiki_content(root, url: str | None = None) -> dict | None:
    """Return a cloned wiki unit, or ``None`` when structural evidence is absent.

    ``url`` is accepted for a stable integration signature, never for detection.
    Observed author/date/site literals stay separate from scholarly authorship.
    No original node or attribute is changed, including on a rejected document.
    """
    generators = root.xpath(
        'descendant-or-self::*/meta[translate(@name,"GENERATOR","generator")="generator"]'
    )
    generators = [node.get("content", "") for node in generators
                  if re.match(r"^MediaWiki(?:\s|$)", node.get("content", ""), re.I)]
    outputs = root.xpath('descendant-or-self::*[' + _class("mw-parser-output") + ']')
    # Avoid choosing a nested parser fragment over the surrounding article.
    outputs = [node for node in outputs
               if not node.xpath('ancestor::*[' + _class("mw-parser-output") + ']')]
    portable = _portable_boxes(root)
    if not generators and not outputs and not portable:
        return None

    containers = root.xpath('descendant-or-self::*[@id="mw-content-text"]')
    selection = None
    selector = None
    if len(outputs) == 1:
        selection, selector = outputs[0], "mw-parser-output"
    elif len(containers) == 1:
        selection, selector = containers[0], "#mw-content-text"
    else:
        # Portable widgets are sometimes embedded in ordinary non-wiki pages.
        # Require a single authored main/article region containing all boxes.
        candidates = root.xpath('descendant-or-self::*[self::main or self::article]')
        if portable:
            candidates = [node for node in candidates if all(
                box is node or node in box.iterancestors() for box in portable)]
        candidates = [node for node in candidates
                      if not any(parent in candidates for parent in node.iterancestors())]
        if len(candidates) == 1 and (generators or portable):
            selection, selector = candidates[0], candidates[0].tag
    if selection is None or not _text(selection):
        return None

    content = copy.deepcopy(selection)
    # IDs/classes here are wiki controls, not a broad aside/sidebar deletion.
    chrome_classes = {
        "mw-editsection", "mw-editsection-like", "navbox", "vertical-navbox",
        "toc", "mw-toc", "vector-toc", "catlinks", "printfooter",
        "mw-jump-link", "mw-indicators",
    }
    chrome_ids = {"toc", "catlinks", "mw-navigation", "mw-page-base", "mw-head-base"}
    removed_chrome = 0
    for node in list(content.iterdescendants()):
        if (isinstance(node.tag, str) and node.getparent() is not None
                and (set(node.get("class", "").split()) & chrome_classes
                     or node.get("id") in chrome_ids)):
            node.drop_tree()
            removed_chrome += 1
    active_removed = _sanitize(content)
    converted = 0
    for box in _portable_boxes(content):
        if box is content or box.getparent() is None:
            continue
        _portable_table(box)
        converted += 1

    metadata = []
    names = {"og:site_name", "og:url", "author", "article:published_time", "article:modified_time"}
    for node in root.xpath('descendant-or-self::*/meta[@content]'):
        key = (node.get("property") or node.get("name") or "").lower()
        if key in names and len(metadata) < 40:
            metadata.append({"field": key, "value": node.get("content", "")[:2000],
                             "source": "html meta", "verified": False})
    title_nodes = root.xpath('descendant-or-self::*[@id="firstHeading"]')
    observations = {
        "detection_signals": [name for name, present in (
            ("mediawiki_generator", bool(generators)), ("mw_parser_output", bool(outputs)),
            ("portable_infobox_fields", bool(portable))) if present],
        "content_selector": selector,
        "generator_literals": [value[:2000] for value in generators[:10]],
        "source_metadata_observations": metadata,
        "observed_title": _text(title_nodes[0])[:2000] if len(title_nodes) == 1 else None,
        "portable_infoboxes_converted": converted,
        "wiki_chrome_elements_removed": removed_chrome,
        "active_elements_removed": active_removed,
        "tables_retained": len(content.xpath('.//table')),
    }
    warnings = ["위키 구조를 바탕으로 본문과 참고문헌을 보존했습니다. 내용의 사실 여부와 기여자·날짜는 검증하지 않았습니다."]
    if converted:
        warnings.append("portable infobox의 명시적 항목·값은 표로 보존하고, 그 밖의 묶음은 순서를 유지한 넓은 셀에 보존했습니다.")
    return {"content": content, "representation": "html-mediawiki",
            "source_kind_hint": "wiki_mediawiki", "warnings": warnings,
            "observations": observations}
