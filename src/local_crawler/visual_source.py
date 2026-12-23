"""Bounded access to PNG bytes embedded in a current, saved HTML acquisition."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
import ipaddress
import json
import os
import re
import stat
import struct
from urllib.parse import urlsplit
import zlib

from .errors import CrawlerError
from .fs_paths import path_for_io
from .network import _is_public, normalize_url
from .originals import OriginalStore, _is_link

MAX_IMAGE_BYTES = 192 * 1024
MAX_IMAGE_WIRE_BYTES = 256 * 1024
MAX_IMAGE_BASE64 = 4 * ((MAX_IMAGE_BYTES + 2) // 3)
MAX_CAPTURE_BYTES = 4 * 1024 * 1024
MAX_CAPTURE_ENTRIES = 4096
MAX_INVENTORY_ROWS = 3
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
SHA256_PATTERN = r"^[0-9a-f]{64}$"
_DIGEST = re.compile(SHA256_PATTERN)
_HTML_TYPES = {"text/html", "application/xhtml+xml"}
_PNG_DEPTHS = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}
_PNG_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
_ADAM7 = ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4),
          (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2))
_FIXED_CHUNKS = {b"gAMA": 4, b"cHRM": 32, b"pHYs": 9, b"sRGB": 1}
_CSS_HIDE = re.compile(
    r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*(?:hidden|collapse)|"
    r"content-visibility\s*:\s*hidden)\b", re.I,
)
_CSS_ZERO_OPACITY = re.compile(r"(?:^|;)\s*opacity\s*:\s*0(?:\.0*)?(?![.\d])\b", re.I)
_CSS_COMMENT_MARKER = re.compile(r"/\*|\*/")
_CSS_HIDE_CANDIDATE = re.compile(r"(?:display|visibility|opacity)\s*:|blur\(", re.I)
_CSS_COMBINATORS = {">": "/", "+": "/following-sibling::*[1]/self::", "~": "/following-sibling::"}
_CSS_SIMPLE = re.compile(r"(?P<tag>[a-z][\w-]*|\*)?(?P<qualifiers>(?:[.#][\w-]+|\[[\w-]+\])*)", re.I)
_CSS_KEYFRAMES = re.compile(r"@(?:-webkit-)?keyframes\s+\S", re.I)
_RESTRICTED_HINTS = re.compile(
    r"(?:^|[\s_\-])(?:spoiler|blur(?:red)?|paywall|private|subscription|"
    r"restricted|concealed|collapsed|locked|hide|hidden)(?:$|[\s_\-])", re.I,
)


class VisualUnavailable(CrawlerError):
    """A fixed client-facing reason without archive content or paths."""

    code = "unsupported"


@dataclass(frozen=True)
class SourceImage:
    metadata: dict
    _png: bytes | None = field(default=None, repr=False)

    def mcp_content(self):
        from fastmcp.tools.tool import ToolResult
        from mcp.types import ImageContent, TextContent

        text = TextContent(type="text", text=json.dumps(self.metadata, ensure_ascii=False, separators=(",", ":")))
        content = [text]
        if self._png is not None:
            content.append(ImageContent(type="image", mimeType="image/png",
                                        data=base64.b64encode(self._png).decode("ascii")))
        return ToolResult(content=content, structured_content=self.metadata)


def unavailable(reason: str) -> SourceImage:
    return SourceImage({"visual_status": "visual_unavailable", "reason": reason,
                        "pixels_delivered": False, "source_text_verified": False})


def public_archive_url(value) -> str:
    if not isinstance(value, str) or len(value) > 4096:
        raise VisualUnavailable("invalid_archive_url")
    try:
        url = normalize_url(value)
        host = urlsplit(url).hostname.rstrip(".").lower()
        try:
            ipaddress.ip_address(host)
        except ValueError:
            if ("." not in host or host.endswith((".local", ".localhost", ".internal", ".home.arpa"))
                    or all(re.fullmatch(r"(?:0x[0-9a-f]+|[0-9]+)", label) for label in host.split("."))):
                raise VisualUnavailable("invalid_archive_url") from None
        else:
            if not _is_public(host):
                raise VisualUnavailable("invalid_archive_url")
        return url
    except (ValueError, AttributeError) as exc:
        if isinstance(exc, VisualUnavailable):
            raise
        raise VisualUnavailable("invalid_archive_url") from None


def _read_regular(path, maximum: int) -> bytes:
    if any(_is_link(node) for node in (path, path.parent, path.parent.parent)):
        raise VisualUnavailable("raw_unavailable")
    io_path = path_for_io(path)
    first = io_path.lstat()
    if not stat.S_ISREG(first.st_mode) or first.st_nlink != 1 or first.st_size > maximum:
        raise VisualUnavailable("raw_unavailable")
    with io_path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        if ((opened.st_dev, opened.st_ino) != (first.st_dev, first.st_ino)
                or not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1 or opened.st_size > maximum):
            raise VisualUnavailable("raw_unavailable")
        data = stream.read(maximum + 1)
    if len(data) > maximum:
        raise VisualUnavailable("raw_unavailable")
    return data


def _capture(page: dict, originals: OriginalStore):
    requested, final = page.get("url"), page.get("final_url")
    public_archive_url(requested)
    public_archive_url(final)
    ref = page.get("original") or {}
    source = page.get("devdocs") or {}
    timestamp = page.get("fetched_at")
    if (ref.get("stored") is not True or ref.get("ext") != "bin"
            or type(ref.get("size")) is not int or not 0 < ref["size"] <= MAX_CAPTURE_BYTES
            or not isinstance(ref.get("sha256"), str) or not _DIGEST.fullmatch(ref["sha256"])):
        raise VisualUnavailable("raw_unavailable")
    if (page.get("representation") != "html-extracted" or source.get("raw_sha256") != ref["sha256"]
            or source.get("response_url") != final or source.get("retrieved_at") != timestamp
            or not isinstance(timestamp, str)):
        raise VisualUnavailable("unverified_capture")
    path = originals._path(ref["sha256"], "bin")
    if path.parent.parent != originals.root or any(_is_link(node) for node in (originals.root, path.parent)):
        raise VisualUnavailable("raw_unavailable")
    try:
        raw = _read_regular(path, min(MAX_CAPTURE_BYTES, ref["size"]))
    except OSError:
        raise VisualUnavailable("raw_unavailable") from None
    if len(raw) != ref["size"] or sha256(raw).hexdigest() != ref["sha256"]:
        raise VisualUnavailable("capture_integrity_failed")
    mime = verified_html_mime(page, originals)
    if not mime:
        raise VisualUnavailable("unverified_capture")
    return raw, {"requested_url": requested, "final_url": final,
                 "captured_at": timestamp, "raw_sha256": ref["sha256"]}, mime


def verified_html_mime(page, originals):
    """Find the HTML MIME for these already verified bytes and this acquisition."""
    match = verified_acquisition(page, originals, "bin", _HTML_TYPES)
    return match[0] if match else None


def verified_acquisition(page, originals, ext, mime_types):
    """Match public acquisition metadata and its own digest to the archived reference."""
    ref = page["original"]
    path = originals._path(ref["sha256"], ext)
    requested, final = page["url"], page.get("final_url") or page["url"]
    captured_at = page.get("fetched_at")
    if not isinstance(captured_at, str):
        return None
    obtained = datetime.fromisoformat(captured_at)
    if obtained.tzinfo is None:
        return None
    # The legacy convenience sidecar can describe a different acquisition of
    # the same bytes. Match the immutable acquisition sidecar instead.
    prefix = path.name + ".capture-"
    mime = digest = None
    with os.scandir(path_for_io(path.parent)) as entries:
        for index, entry in enumerate(entries):
            if index >= MAX_CAPTURE_ENTRIES:
                return None
            match = re.fullmatch(r"([0-9a-f]{64})\.json", entry.name.removeprefix(prefix))
            if not entry.name.startswith(prefix) or match is None:
                continue
            try:
                encoded = _read_regular(path.with_name(entry.name), 16 * 1024)
                if sha256(encoded).hexdigest() != match[1]:
                    continue
                record = json.loads(encoded)
            except (OSError, ValueError, RecursionError):
                continue
            if (isinstance(record, dict) and record.get("url") == requested
                    and record.get("final_url") == final and type(record.get("fetched_at")) in (int, float)
                    and record["fetched_at"] == obtained.timestamp()
                    and record.get("sha256") == ref["sha256"] and type(record.get("size")) is int
                    and record["size"] == ref["size"]):
                candidate = record.get("mime")
                observed = record.get("headers", {})
                if (not isinstance(candidate, str)
                        or candidate.partition(";")[0].strip().lower() not in mime_types
                        or not isinstance(observed, dict)
                        or observed.get("content-type", candidate) != candidate
                        or (mime and mime != candidate)):
                    return None
                if ext == "pdf" and digest and digest != match[1]:
                    return None  # Ambiguous acquisition, even if both report the same MIME.
                mime, digest = candidate, match[1]
    return (mime, digest) if mime else None


def _asset_id(parent: dict, row: dict) -> str:
    source = row["source"]
    identity = (parent["requested_url"], parent["final_url"], parent["captured_at"],
                parent["raw_sha256"], source["img_ordinal"], source["line"],
                source["attribute"], row["sha256"])
    return sha256(json.dumps(identity, ensure_ascii=True, separators=(",", ":")).encode("ascii")).hexdigest()


def _style_blocks(fragments):
    depth = 0
    for previous, body in zip(fragments, fragments[1:]):
        depth = max(0, depth - previous.count("}"))
        yield previous.rsplit("}", 1)[-1], body.partition("}")[0], depth
        depth += 1


def _static_hide_rules(tree, *, unconditional=False):
    from .html_visibility import _body_blurred

    retained = 0
    rules = []
    for style in tree.iter("style"):
        if (style.get("type", "text/css").strip().lower() not in {"", "text/css"}
                or (unconditional and style.get("media", "").strip().lower() not in {"", "all"})
                or any(node.tag in {"code", "pre", "math", "template", "noscript", "textarea"}
                       for node in style.iterancestors())):
            continue
        css = style.text or ""
        if unconditional and not _CSS_HIDE_CANDIDATE.search(css):
            continue
        retained += len(css)
        if retained > (4 * 1024 * 1024 if unconditional else 256 * 1024):
            raise VisualUnavailable("unverified_source_scope")
        clean = []
        cursor, commenting = 0, False
        for marker in _CSS_COMMENT_MARKER.finditer(css):
            if not commenting and marker[0] == "/*":
                clean.append(css[cursor:marker.start()])
                commenting = True
            elif commenting and marker[0] == "*/":
                cursor = marker.end()
                commenting = False
        if commenting:
            if not unconditional:
                raise VisualUnavailable("unverified_source_scope")
        else:   # CSS ends an unclosed comment at the end of the sheet, so nothing follows it.
            clean.append(css[cursor:])
        keyframe_depth = None
        for selector, declarations, depth in _style_blocks("".join(clean).split("{")):
            if keyframe_depth is not None and depth <= keyframe_depth:
                keyframe_depth = None
            if _CSS_KEYFRAMES.match(selector.lstrip()):
                keyframe_depth = depth
            if keyframe_depth is not None:
                continue  # Keyframe steps are animation offsets, never element selectors.
            if not unconditional or depth == 0:
                if (_CSS_HIDE.search(declarations) or _body_blurred(declarations)
                        or _CSS_ZERO_OPACITY.search(declarations)):
                    rules.extend(selector.split(","))
                    if len(rules) > (8192 if unconditional else 512):
                        raise VisualUnavailable("unverified_source_scope")
    return rules


def _static_selector_path(selector):
    if len(selector) > 1024:
        return None
    subjects = re.split(r"\s*([>+~])\s*|\s+", selector.strip())
    if len(subjects) > 32:
        return None
    path = "//"
    for subject in filter(None, subjects):
        if subject in _CSS_COMBINATORS:
            if path.endswith(("/", "::")):
                return None
            path += _CSS_COMBINATORS[subject]
            continue
        match = _CSS_SIMPLE.fullmatch(subject)
        if match is None or not subject.isascii():
            return None
        if not path.endswith(("/", "::")):
            path += "//"
        path += (match["tag"] or "*").lower()
        for term in re.findall(r"[.#][\w-]+|\[[\w-]+\]", match["qualifiers"]):
            if term.startswith("."):
                path += f"[contains(concat(' ', normalize-space(@class), ' '), ' {term[1:]} ')]"
            elif term.startswith("#"):
                path += f"[@id='{term[1:]}']"
            else:
                path += f"[@*[name()='{term[1:-1]}']]"
    return None if path.endswith(("/", "::")) else path


_SELECTOR_TERM = re.compile(r"[.#][\w-]+")


def _static_hidden_html_nodes(tree, *, uncertain=None):
    """Locate supported unconditional hide selectors in the original tree.

    Attribute-presence tests and combinators use the original relationships.
    Pseudo selectors, declaration overrides and external rules need computed
    style. Captured CSS animations provide no observation of a visible frame.
    """
    hidden = set()
    present = None
    for selector in dict.fromkeys(_static_hide_rules(tree, unconditional=uncertain is None)):
        if path := _static_selector_path(selector):
            # Most rules of a framework stylesheet name classes the page never uses.
            if present is None:
                present = set()
                for node in tree.iter("*"):
                    present.update("." + token for token in node.get("class", "").split())
                    if "id" in node.attrib:
                        present.add("#" + node.get("id"))
            if all(term in present for term in _SELECTOR_TERM.findall(selector)):
                hidden.update(tree.xpath(path))
        elif uncertain is not None:
            uncertain.append(selector)
    return hidden


def static_png_candidate(page):
    rows = page.get("embedded_images")
    return (page.get("rendering", "static") == "static" and page.get("quote_eligible") is not False
            and isinstance(rows, list) and any(
                isinstance(row, dict) and row.get("media_type") == "image/png"
                and type(row.get("size_bytes")) is int and 0 < row["size_bytes"] <= MAX_IMAGE_BYTES
                and isinstance(row.get("source"), dict) and row["source"].get("attribute") == "src"
                for row in rows[:MAX_INVENTORY_ROWS]))


def supports_png_capture(page, response):
    """Check the fresh extraction before retaining any HTML for visual review."""
    if (not static_png_candidate(page) or response.status_code != 200
            or response.content_type.partition(";")[0].strip().lower() not in _HTML_TYPES
            or len(response.content) > MAX_CAPTURE_BYTES
            or any(key.lower() == "content-range" or
                   (key.lower() == "content-type" and value != response.content_type)
                   for key, value in (response.headers or {}).items())):
        return False
    try:
        parent = {"requested_url": public_archive_url(page["url"]),
                  "final_url": public_archive_url(page["final_url"]),
                  "captured_at": page["fetched_at"], "raw_sha256": sha256(response.content).hexdigest()}
        _, tree, hidden, uncertain = _image_tree(response.content, parent, response.content_type, page)
        for row in page["embedded_images"][:MAX_INVENTORY_ROWS]:
            if row["media_type"] != "image/png":
                continue
            try:
                png = _read_asset(tree, hidden, uncertain, row)
                _checked_result(parent, _asset_id(parent, row), row, png, pixels=False)
                return True
            except VisualUnavailable:
                continue
    except (ValueError, KeyError, TypeError):
        return False
    return False


def _locator(raw: bytes, parent: dict, mime: str):
    from .extraction import extract_html_page

    extracted = extract_html_page(raw, parent["final_url"], content_type=mime)
    return _image_tree(raw, parent, mime, extracted)


def _image_tree(raw, parent, mime, extracted):
    from .html_tree import parse_html_tree

    tree = parse_html_tree(raw, parent["final_url"], content_type=mime)
    if tree is None or extracted.get("quote_eligible") is False:
        raise VisualUnavailable("unverified_source_scope")
    uncertain = []
    hidden = _static_hidden_html_nodes(tree, uncertain=uncertain)
    return extracted.get("embedded_images", []), tree, hidden, uncertain


def _png_dimensions(data: bytes) -> tuple[int, int]:
    if len(data) > MAX_IMAGE_BYTES:
        raise VisualUnavailable("image_byte_limit")
    if not data.startswith(PNG_SIGNATURE):
        raise VisualUnavailable("invalid_png")
    view = memoryview(data)
    offset, header, palette, closed = len(PNG_SIGNATURE), None, None, False
    idat = bytearray()
    seen = set()
    while offset + 12 <= len(data):
        size, kind = struct.unpack_from(">I4s", view, offset)
        end = offset + 8 + size
        if end + 4 > len(data):
            break
        chunk = view[offset + 8:end]
        if zlib.crc32(view[offset + 4:end]) != struct.unpack_from(">I", view, end)[0]:
            break
        offset = end + 4
        if kind == b"IHDR" and header is None and not seen and size == 13:
            header = struct.unpack(">IIBBBBB", chunk)
            width, height, depth, color, compression, filtering, interlace = header
            if not (0 < width <= 4096 and 0 < height <= 4096 and width * height <= 4_000_000):
                raise VisualUnavailable("image_pixel_limit")
            if depth not in _PNG_DEPTHS.get(color, ()) or compression or filtering or interlace not in (0, 1):
                break
        elif header is None:
            break
        elif kind == b"IDAT":
            if color == 3 and palette is None:
                break
            idat.extend(chunk)
        elif kind == b"IEND" and size == 0 and offset == len(data) and idat:
            closed = True
            break
        elif b"IDAT" in seen or kind in seen:
            break
        elif kind == b"PLTE" and color in (2, 3, 6) and 0 < size <= 768 and size % 3 == 0:
            palette = size // 3
            if color == 3 and palette > 2**depth:
                break
        elif kind == b"tRNS" and ((color == 0 and size == 2) or (color == 2 and size == 6)
                                  or (color == 3 and palette is not None and 0 < size <= palette)):
            pass
        elif kind in _FIXED_CHUNKS and size == _FIXED_CHUNKS[kind]:
            pass
        elif kind in {b"acTL", b"fcTL", b"fdAT"}:
            raise VisualUnavailable("unsupported_apng")
        else:
            # Keep metadata and parser surface small. In particular, reject
            # independent compressed profiles/text rather than expanding them.
            raise VisualUnavailable("unsupported_png_chunk")
        seen.add(kind)
    if not closed:
        raise VisualUnavailable("invalid_png")

    passes = []
    for x, y, dx, dy in (_ADAM7 if interlace else ((0, 0, 1, 1),)):
        columns, rows = (width - x + dx - 1) // dx, (height - y + dy - 1) // dy
        if columns > 0 and rows > 0:
            passes.append((1 + (columns * depth * _PNG_CHANNELS[color] + 7) // 8, rows))
    expected = sum(stride * rows for stride, rows in passes)
    try:
        inflater = zlib.decompressobj()
        decoded = inflater.decompress(idat, expected + 1)
    except zlib.error:
        raise VisualUnavailable("invalid_png") from None
    if len(decoded) != expected or not inflater.eof or inflater.unused_data or inflater.unconsumed_tail:
        raise VisualUnavailable("invalid_png")
    offset = 0
    for stride, rows in passes:
        end = offset + stride * rows
        if any(value > 4 for value in decoded[offset:end:stride]):
            raise VisualUnavailable("invalid_png")
        offset = end
    return width, height


def _style_can_hide(ancestry, selectors) -> bool:
    """Reject potential static hide rules on the image or an ancestor.

    Match the rule's subject conservatively. The captured HTML provides no
    computed style, so a possible match is enough to withhold that asset.
    """
    for selector in selectors:
        subject = re.split(r"[\s>+~]+", selector.strip())[-1]
        # Attribute expressions and pseudo-classes can further narrow a match.
        # Keep the simple subject before them as an upper bound.
        subject = re.sub(r"\[([\w-]+)[^\]]*\]", r"[\1]", subject.split(":", 1)[0])
        match = _CSS_SIMPLE.fullmatch(subject)
        if match is None or not subject:
            return True
        tag = (match["tag"] or "*").lower()
        for node in ancestry:
            classes = node.get("class", "").split()
            if tag not in ("*", node.tag):
                continue
            if all((term[0] == "." and term[1:] in classes)
                   or (term[0] == "#" and term[1:] == node.get("id"))
                   or (term[0] == "[" and term[1:-1] in node.attrib)
                   for term in re.findall(r"[.#][\w-]+|\[[\w-]+\]", match["qualifiers"])):
                return True
    return False


def _disclosure_image_eligible(ancestry) -> bool:
    from .html_visibility import _disclosure_restricted

    return (
        not any(_disclosure_restricted(node) for node in ancestry)
        and not any(_RESTRICTED_HINTS.search(node.get(attr, "")) for node in ancestry
                    for attr in ("class", "id") if node.tag != "details")
    )


def _read_asset(tree, hidden, uncertain, row: dict) -> bytes:
    from .html_visibility import _body_visible, _collapsed_disclosure

    source = row["source"]
    ordinal = source["img_ordinal"]
    node = next((node for index, node in enumerate(tree.iter("img"), 1) if index == ordinal), None)
    if node is None or node.sourceline != source["line"]:
        raise VisualUnavailable("unverified_source_scope")
    collapsed = _collapsed_disclosure(node) is not None
    if (collapsed != (source.get("disclosure_state") == "collapsed_by_default")
            or not _body_visible(node, include_public_details=collapsed)):
        raise VisualUnavailable("unverified_source_scope")
    ancestry = (node, *node.iterancestors())
    if any(ancestor in hidden for ancestor in ancestry) or _style_can_hide(ancestry, uncertain):
        raise VisualUnavailable("unverified_source_scope")
    if collapsed:
        if not _disclosure_image_eligible(ancestry):
            raise VisualUnavailable("unverified_source_scope")
    else:
        for ancestor in ancestry:
            if (ancestor.get("aria-hidden", "").strip().lower() == "true"
                    or any(_RESTRICTED_HINTS.search(ancestor.get(attr, "")) for attr in ("class", "id"))
                    or any(attr in ancestor.attrib for attr in ("data-spoiler", "data-paywall", "data-private"))
                    or ancestor.get("aria-expanded", "").strip().lower() == "false"):
                raise VisualUnavailable("unverified_source_scope")
    # A responsive alternative can make the embedded attribute only a fallback.
    if (source["attribute"] != "src" or node.get("srcset") or node.get("data-srcset")
            or next(node.iterancestors("picture"), None) is not None):
        raise VisualUnavailable("unverified_source_scope")
    data_url = node.get("src", "")
    header, sep, data = data_url.strip().partition(",")
    if not sep or header.lower() != "data:image/png;base64":
        raise VisualUnavailable("unsupported_image_mime")
    if len(data) > MAX_IMAGE_BASE64:
        raise VisualUnavailable("image_byte_limit")
    try:
        png = base64.b64decode(data, validate=True)
    except ValueError:
        raise VisualUnavailable("invalid_image_base64") from None
    if base64.b64encode(png).decode("ascii") != data:
        raise VisualUnavailable("invalid_image_base64")
    if len(png) != row["size_bytes"] or sha256(png).hexdigest() != row["sha256"]:
        raise VisualUnavailable("asset_integrity_failed")
    return png


def _describe(parent: dict, asset_id: str, row: dict, png: bytes) -> dict:
    width, height = _png_dimensions(png)
    return {"asset_id": asset_id, "parent": parent, "mime_type": "image/png",
            "image_sha256": row["sha256"], "image_bytes": len(png), "width": width, "height": height,
            "locator": {key: row["source"][key] for key in ("img_ordinal", "line", "attribute")},
            **({"disclosure_state": row["source"]["disclosure_state"]}
               if "disclosure_state" in row["source"] else {}),
            "heading_path": row["heading_path"], "declared_alt": row["declared_alt"],
            "declared_caption": row["caption"], "source_text_verified": False,
            "pixels_delivered": True, "visual_status": "delivered_for_review", "pixel_delivery": "mcp_only"}


def _checked_result(parent, asset_id, row, png, *, pixels):
    return checked_image(_describe(parent, asset_id, row, png), png, pixels=pixels)


def checked_image(metadata, png, *, pixels):
    """Bound the complete MCP result, including the duplicated metadata and base64 pixels."""
    text = json.dumps(metadata, ensure_ascii=False, separators=(",", ":"))
    overhead = len(json.dumps({"structuredContent": metadata, "content": [{"text": text}]}, ensure_ascii=True))
    if overhead + 4 * ((len(png) + 2) // 3) + 1024 > MAX_IMAGE_WIRE_BYTES:
        raise VisualUnavailable("image_wire_limit")
    if not pixels:
        metadata.update(visual_status="metadata_only", pixels_delivered=False)
    return SourceImage(metadata, png if pixels else None)


def _registered(page, parent):
    return {_asset_id(parent, row): row for row in page.get("embedded_images", [])}


def read_source_image(page, originals, capture_sha256, asset_id, *, pixels) -> SourceImage:
    if not isinstance(capture_sha256, str) or not _DIGEST.fullmatch(capture_sha256):
        return unavailable("invalid_capture_sha256")
    if not isinstance(asset_id, str) or not _DIGEST.fullmatch(asset_id):
        return unavailable("invalid_asset_id")
    if not page:
        return unavailable("capture_not_found")
    if (page.get("original") or {}).get("sha256") != capture_sha256:
        return unavailable("capture_sha256_mismatch")
    try:
        raw, parent, mime = _capture(page, originals)
        row = _registered(page, parent).get(asset_id)
        if row is None:
            raise VisualUnavailable("asset_not_registered")
        if row["media_type"] != "image/png":
            raise VisualUnavailable("unsupported_image_mime")
        rows, tree, hidden, uncertain = _locator(raw, parent, mime)
        if row not in rows:
            raise VisualUnavailable("asset_manifest_mismatch")
        return _checked_result(parent, asset_id, row, _read_asset(tree, hidden, uncertain, row), pixels=pixels)
    except VisualUnavailable as exc:
        return unavailable(str(exc))
    except (OSError, ValueError, KeyError, TypeError):
        return unavailable("raw_or_manifest_unavailable")


def image_inventory(page, originals, *, archive_saved) -> dict:
    """Project only callable, checked hints, with known coverage gaps."""
    total = page.get("embedded_image_count", 0)
    if not total:
        return {}
    result = {"visual_unread": True, "embedded_image_count": total,
              "embedded_images": [], "embedded_images_omitted": total}
    if not archive_saved:
        return {**result, "visual_status": "visual_unavailable", "visual_reason": "capture_not_saved"}
    try:
        raw, parent, mime = _capture(page, originals)
        rows, tree, hidden, uncertain = _locator(raw, parent, mime)
        for asset_id, row in list(_registered(page, parent).items())[:MAX_INVENTORY_ROWS]:
            summary = {"media_type": row["media_type"], "image_sha256": row["sha256"],
                       "size_bytes": row["size_bytes"], "img_ordinal": row["source"]["img_ordinal"]}
            try:
                if row["media_type"] != "image/png":
                    raise VisualUnavailable("unsupported_image_mime")
                if row not in rows:
                    raise VisualUnavailable("asset_manifest_mismatch")
                checked = _checked_result(
                    parent, asset_id, row, _read_asset(tree, hidden, uncertain, row), pixels=False,
                ).metadata
                args = {"url": parent["requested_url"], "capture_sha256": parent["raw_sha256"], "asset_id": asset_id}
                summary.update(visual_status="visual_unread", declared_alt=checked["declared_alt"],
                               read_source_image_hint={"tool": "read_source_image", "arguments": args})
                if "disclosure_state" in checked:
                    summary["disclosure_state"] = checked["disclosure_state"]
            except VisualUnavailable as exc:
                summary.update(visual_status="visual_unavailable", reason=str(exc))
            result["embedded_images"].append(summary)
    except VisualUnavailable as exc:
        return {**result, "visual_status": "visual_unavailable", "visual_reason": str(exc)}
    except (OSError, ValueError, KeyError, TypeError):
        return {**result, "visual_status": "visual_unavailable", "visual_reason": "raw_or_manifest_unavailable"}
    available = any("read_source_image_hint" in row for row in result["embedded_images"])
    result.update(embedded_images_omitted=total - len(result["embedded_images"]),
                  visual_status="visual_unread" if available else "visual_unavailable")
    return result
