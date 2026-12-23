"""Pictures of a page: addresses, labels, captions and embedded bytes."""

from __future__ import annotations

import base64
import binascii
import copy
import re
from hashlib import sha256

from .html_body import _prune_generic_body
from .html_dom import MAX_IMAGES, _HEADING_TAG, _IMAGE_SOURCE_ATTRS, _SPACE, _absolute_url, _classes, _first, _text
from .html_visibility import _body_visible, _collapsed_disclosure
from .source_springer_html import figure_caption_nodes

_EMBEDDED_IMAGE_MAX_BYTES = 1024 * 1024
_EMBEDDED_IMAGE_TOTAL_BYTES = 4 * _EMBEDDED_IMAGE_MAX_BYTES
_EMBEDDED_RASTER = {
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/gif": (b"GIF87a", b"GIF89a"),
}
_SEP_FIGURE_ALT_LIMIT = 4096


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
