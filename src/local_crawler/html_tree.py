"""Build HTML trees from the shared decoded source, without binary expansion."""

import re

from lxml import etree, html

_MARKUP_START = re.compile(r"\s*<(?:!doctype\s+html|html|head|body)\b", re.I)
# Characters that XML cannot hold, as they stand and as numeric references.
_CONTROLS = re.compile("[\x00-\x08\x0b\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_CONTROL_REFERENCES = re.compile(
    r"&#(?:0*(?:[0-8]|1[1-24-9]|2\d|3[01]|55(?:29[6-9]|[3-9]\d\d)|56\d{3}|57(?:[0-2]\d\d|3[0-3]\d|34[0-3])|6553[45])(?!\d)"
    r"|x0*(?:[0-8bcef]|1[0-9a-f]|d[89a-f][0-9a-f]{2}|fff[ef])(?![0-9a-f]));?", re.I)


def without_controls(text: str) -> str:
    """A browser shows nothing for these. Newer versions of libxml2 keep them, and lxml then refuses to move their text."""
    text = _CONTROLS.sub("", text.replace("\x0c", " "))
    return _CONTROL_REFERENCES.sub("", text) if "&#" in text else text


def parse_decoded_html(decoded: str, *, comments: bool = False) -> html.HtmlElement | None:
    """Return a bounded HTML tree or None for empty/invalid decoded input. Whole pages go through `parse_page`.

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
                                 remove_comments=not comments, huge_tree=False)
        return html.document_fromstring(without_controls(decoded).encode("utf-8"), parser=parser)
    except (etree.LxmlError, ValueError, TypeError):
        return None


def parse_html_tree(raw: bytes, url: str, *, content_type: str = "") -> html.HtmlElement | None:
    """Decode HTML consistently with extraction; never decompress binary input."""
    # Lazy: page_source parses with the function above.
    from .page_source import ParsedPage

    return ParsedPage(raw, url, content_type).root
