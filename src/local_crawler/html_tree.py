"""Build HTML trees from the shared decoded source, without binary expansion."""

import re

from lxml import etree, html

from .document_types import document_suffix, reject_unsupported_binary


_MARKUP_START = re.compile(r"\s*<(?:!doctype\s+html|html|head|body)\b", re.I)


def parse_decoded_html(decoded: str) -> html.HtmlElement | None:
    """Return a bounded HTML tree or None for empty/invalid decoded input.

    The explicit UTF-8 parser consumes UTF-8 bytes rather than a Unicode string.
    An XML encoding declaration therefore cannot trigger lxml's Unicode-input
    rejection or reinterpret an already decoded Korean literal URL.
    """
    if not isinstance(decoded, str) or not decoded.strip():
        return None
    if "\x00" in decoded:
        # A few stray NULs in real markup are dropped, as browsers do. Binary data stays refused.
        if decoded.count("\x00") > len(decoded) // 1000 or not _MARKUP_START.match(decoded):
            return None
        decoded = decoded.replace("\x00", "")
    try:
        parser = html.HTMLParser(encoding="utf-8", no_network=True, recover=True,
                                 remove_comments=True, huge_tree=False)
        return html.document_fromstring(decoded.encode("utf-8"), parser=parser)
    except (etree.LxmlError, ValueError, TypeError):
        return None


def parse_html_tree(raw: bytes, url: str, *, content_type: str = "") -> html.HtmlElement | None:
    """Decode HTML consistently with extraction; never decompress binary input."""
    if not isinstance(raw, bytes) or not raw:
        return None
    try:
        # Inspect bytes only: a .pdf-shaped URL can still serve an HTML landing
        # page. Reject compressed/opaque downloads before any decoding,
        # and leave recognized documents to their parsers.
        reject_unsupported_binary(raw, "")
        if document_suffix("", "", raw) is not None:
            return None
        # Lazy to keep extraction's shared parser helper free of import cycles.
        from .html_encoding import decode_html as _decode_html

        decoded, _, _ = _decode_html(raw, url, content_type)
    except (ValueError, TypeError, LookupError):
        return None
    return parse_decoded_html(decoded)
