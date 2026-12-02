"""Source evidence for World Bank text and a verified Federal Register wrapper."""

from __future__ import annotations

import re
from codecs import BOM_UTF8
from datetime import date
from html import unescape
from io import StringIO
from urllib.parse import urlsplit


_FR_PATH = re.compile(r"/documents/full_text/text/(\d{4})/(\d{2})/(\d{2})/(\d{4}-\d{4,6})\.txt")
_WB_PATH = re.compile(r"/curated/[a-z-]+/\d+/(?:txt|text)/[^/]+\.txt")
_WB_HOSTS = {"documents.worldbank.org", "documents1.worldbank.org"}
_WRAPPER_OPEN = re.compile(
    rb"[ \t\r\n]*<html>\s*<head>\s*<title>([^<>\r\n]+)</title>\s*</head>\s*<body>\s*<pre>", re.I)
_WRAPPER_CLOSE = re.compile(
    rb"\s*(<script data-cfasync=\"false\" src=\"/cdn-cgi/scripts/[a-f\d]+/cloudflare-static/"
    rb"email-decode\.min\.js\"(?: defer)?></script>)?\s*</body>\s*</html>\s*", re.I)
_PRE_TAG = re.compile(rb"</?pre\b", re.I)
_ISSUE_TITLE = re.compile(r"Federal Register, Volume (\d+) Issue (\d+) \(([^()\r\n]+)\)")
_ISSUE_BODY = re.compile(r"^\s*\[Federal Register Volume (\d+), Number (\d+) \(([^()\r\n]+)\)\]", re.ASCII)
_DOCUMENT_NO = re.compile(r"^\[FR Doc No: (\d{4}-\d{4,6})\][ \t\r]*$", re.M)
_ISSUE_DATE = re.compile(r"([A-Za-z]+), ([A-Za-z]+) (\d{1,2}), (\d{4})")
_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August",
           "September", "October", "November", "December")
_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_ANCHOR = re.compile(r'<a href="([^"<>\x00]+)"(?: class="__cf_email__" data-cfemail="[a-f\d]+")?>(.*?)</a>', re.I | re.S)
_EMAIL_SPAN = re.compile(r'<span class="__cf_email__" data-cfemail="[a-f\d]+">([^<>]*)</span>', re.I)
_ENTITY = re.compile(r"&(?:#[0-9]+|#[xX][0-9A-Fa-f]+|[A-Za-z][A-Za-z0-9]+);")
_INVALID_UTF8 = re.compile(r"[\udc80-\udcff]+")
_CESU8_PAIR = re.compile(rb"\xed[\xa0-\xaf][\x80-\xbf]\xed[\xb0-\xbf][\x80-\xbf]")
_PAIR_REVIEW_REASON = "world_bank_cesu8_pairs_require_source_review"
_NUL = re.compile(r"\x00+")
_SPAN_LIMIT = 64
_LINK_LIMIT = 100


def _official_text_path(url, hosts):
    try:
        parts = urlsplit(url)
        if (parts.scheme == "https" and parts.hostname in hosts and parts.port in {None, 443}
                and parts.username is None and parts.password is None and not parts.query and not parts.fragment):
            return parts.path
    except ValueError:
        pass
    return ""


def _replace_source_spans(text, pattern, initial_byte_offset, *, marker="\ufffd"):
    """Render one marker per invalid byte/control and retain its raw offset."""
    spans = []
    count = 0
    byte_offset, prev_end = initial_byte_offset, 0
    for match in pattern.finditer(text):
        count += match.end() - match.start()
        if len(spans) < _SPAN_LIMIT:
            byte_offset += len(text[prev_end:match.start()].encode("utf-8"))
            spans.append({"byte_offset": byte_offset, "decoded_char_offset": match.start(), "byte_count": len(match[0])})
            byte_offset += len(match[0])
            prev_end = match.end()
    replaced = pattern.sub(lambda match: marker * len(match[0]), text) if count else text
    return replaced, {"byte_count": count, "spans": spans,
                      "spans_truncated": sum(span["byte_count"] for span in spans) < count}


def _issue_publication_date(raw, route):
    if not (match := _ISSUE_DATE.fullmatch(raw)):
        return None
    weekday, month, day, year = match.groups()
    if month not in _MONTHS:
        return None
    try:
        observed = date(int(year), _MONTHS.index(month) + 1, int(day))
    except ValueError:
        return None
    if weekday == _WEEKDAYS[observed.weekday()] and observed.isoformat() == "-".join(route.groups()[:3]):
        return observed.isoformat()
    return None


def _document_heading(text):
    # The GPO document headline is the final unindented paragraph before AGENCY.
    # Some official genres lack this section; use a document-number display label.
    agency = re.search(r"\r?\n[ \t]*\r?\nAGENCY:[ \t]", text[:8192])
    if not agency:
        return None
    paragraphs = re.split(r"\r?\n[ \t]*\r?\n", text[:agency.start()].rstrip())
    candidate = paragraphs[-1].lstrip("\r\n")
    title = " ".join(candidate.split())
    if (not 10 <= len(title) <= 350 or candidate[:1].isspace() or title.isupper()
            or any(token in title for token in ("[", "]", "<", ">", "\ufffd", "\u2400"))
            or title.upper().startswith(("RIN ", "BILLING CODE ", "SUMMARY:", "ACTION:", "DATES:"))
            or re.match(r"\d+\s+CFR\b", title, re.I)):
        return None
    return title


def _visible_pre_text(text):
    links = []
    seen = set()

    def anchor(match):
        href = unescape(match[1])
        if href.startswith(("http://", "https://")) and len(links) < _LINK_LIMIT and href not in seen:
            links.append(href)
            seen.add(href)
        # Keep the visible contact placeholder without decoding obfuscation.
        return _EMAIL_SPAN.sub(r"\1", match[2])

    rendered = _ANCHOR.sub(anchor, text)
    return _ENTITY.sub(lambda match: unescape(match[0]), rendered), links


def _federal_register_text(content, url):
    route = _FR_PATH.fullmatch(_official_text_path(url, {"www.federalregister.gov"}))
    if not route or not (opening := _WRAPPER_OPEN.match(content)):
        return None
    close = content.lower().rfind(b"</pre>")
    if close < opening.end() or not (tail := _WRAPPER_CLOSE.fullmatch(content[close + len(b"</pre>"):])):
        return None
    pre_bytes = content[opening.end():close]
    if _PRE_TAG.search(pre_bytes):
        return None
    try:
        pre = pre_bytes.decode("utf-8")
        issue_title = opening[1].decode("ascii")
    except UnicodeDecodeError:
        return None
    printed = _ISSUE_BODY.match(pre)
    titled = _ISSUE_TITLE.fullmatch(issue_title)
    document_no = list(_DOCUMENT_NO.finditer(pre[:1200]))
    if (not printed or not titled or printed.groups() != titled.groups()
            or len(document_no) != 1 or document_no[0][1] != route[4]
            or "From the Federal Register Online via the Government Publishing Office" not in pre[:1200]):
        return None
    # Render the known source control using its Unicode control picture.
    safe_pre, controls = _replace_source_spans(pre, _NUL, opening.end(), marker="\u2400")
    markdown, links = _visible_pre_text(safe_pre)
    if not markdown.strip():
        return None
    title = _document_heading(markdown)
    published = _issue_publication_date(printed[3], route)
    warnings = ([] if not controls["byte_count"] else
                ["Federal Register source contains NUL controls within the document text. "
                 "Each is represented by the visible NULL symbol; original byte offsets are recorded."])
    return {
        "title": title or f"Federal Register document {route[4]}",
        "title_provenance": "gpo_pre_heading_before_agency" if title else "document_number_display_label",
        "published_at": published,
        "date_provenance": ({"source": "gpo_visible_issue_header", "raw": printed[3],
                             "corroboration": "html_issue_title_and_url_date"} if published else None),
        "authors": [], "engine": "text:federal-register-pre", "markdown": markdown, "links": links,
        "warnings": warnings,
        "source_provenance": {"document_number": route[4], "issue_title": issue_title,
                              "observed_issue_date": printed[3],
                              "body_byte_start": opening.end(), "body_byte_end_exclusive": close,
                              "known_email_script_removed": tail[1] is not None},
        "quality": {"method": "federal_register_verified_pre_wrapper",
                    "status": "needs_review" if warnings else "ok",
                    "source_nul_controls": controls | {"decoded_offsets_scope": "source_pre_before_markup_handling"}},
    }


def _decode_world_bank_pairs(content, prefix):
    """Restore adjacent high/low surrogate triples and map offsets to the source."""
    invalid_spans, pair_spans = [], []
    cursor, source_char_offset, pair_count = prefix, 0, 0
    invalid_byte_count, original_replacements = 0, 0
    output = StringIO()

    def write_chunk(end):
        nonlocal source_char_offset, invalid_byte_count, original_replacements
        if end == cursor:
            return
        text = content[cursor:end].decode("utf-8", errors="surrogateescape")
        decoded, invalid = _replace_source_spans(text, _INVALID_UTF8, cursor)
        output.write(decoded)
        invalid_byte_count += invalid["byte_count"]
        original_replacements += text.count("\ufffd")
        invalid_spans.extend(
            span | {"decoded_char_offset": span["decoded_char_offset"] + source_char_offset}
            for span in invalid["spans"][:_SPAN_LIMIT - len(invalid_spans)]
        )
        source_char_offset += len(text)

    for pair in _CESU8_PAIR.finditer(content, prefix):
        write_chunk(pair.start())
        # The byte pattern admits only a high surrogate followed by a low
        # surrogate. The pair determines a single supplementary scalar.
        high, low = map(ord, pair[0].decode("utf-8", errors="surrogatepass"))
        scalar = 0x10000 + ((high - 0xD800) << 10) + low - 0xDC00
        if len(pair_spans) < _SPAN_LIMIT:
            pair_spans.append({"byte_offset": pair.start(), "byte_count": len(pair[0]),
                               "decoded_char_offset": source_char_offset,
                               "output_char_offset": source_char_offset - 5 * pair_count,
                               "raw_hex": pair[0].hex(), "scalar": f"U+{scalar:04X}"})
        output.write(chr(scalar))
        pair_count += 1
        source_char_offset += len(pair[0])
        cursor = pair.end()
    write_chunk(len(content))
    invalid = {"byte_count": invalid_byte_count, "spans": invalid_spans,
               "spans_truncated": sum(span["byte_count"] for span in invalid_spans) < invalid_byte_count}
    repairs = {"pair_count": pair_count, "byte_count": pair_count * 6, "spans": pair_spans,
               "spans_truncated": pair_count > len(pair_spans)}
    return output.getvalue(), invalid, repairs, original_replacements


def _world_bank_text(content, url):
    prefix = len(BOM_UTF8) if content.startswith(BOM_UTF8) else 0
    repairs = None
    if _CESU8_PAIR.search(content, prefix):
        markdown, invalid, repairs, original_replacements = _decode_world_bank_pairs(content, prefix)
        if not prefix and invalid["byte_count"]:
            return None
    elif prefix:
        text = content[prefix:].decode("utf-8", errors="surrogateescape")
        original_replacements = text.count("\ufffd")
        markdown, invalid = _replace_source_spans(text, _INVALID_UTF8, prefix)
    else:
        return None
    warnings = ([] if not invalid["byte_count"] else
                ["World Bank source declares UTF-8 via its BOM but contains invalid UTF-8 bytes. "
                 "Undecodable bytes are represented as replacement characters at the recorded source positions."])
    offset_scope = "source_text_after_bom"
    if repairs:
        warnings.append("Adjacent CESU-8 surrogate pairs were restored to Unicode scalars at the recorded "
                        "source byte positions. Review the original rendition before relying on the formulas.")
        offset_scope = "source_surrogateescape_text_before_pair_repair_excluding_bom"
    return {
        "title": url, "published_at": None, "authors": [], "engine": "text", "markdown": markdown, "links": [],
        "warnings": warnings,
        **({"full_text": False, "content_scope": "suspect_text_extraction"} if repairs else {}),
        "quality": {"method": "world_bank_bom_anchored_utf8" if prefix else "world_bank_utf8_with_cesu8_pairs",
                    "status": "needs_review" if warnings else "ok",
                    **({"body_usable": False, "body_usable_reasons": [_PAIR_REVIEW_REASON]} if repairs else {}),
                    "text_decoding": {"encoding": "utf-8",
                                      "evidence": "source_bom" if prefix else "valid_utf8_except_adjacent_cesu8_pairs",
                                      "prefix_bom_bytes": prefix,
                                      "invalid_utf8": invalid | {"decoded_offsets_scope": offset_scope},
                                      "original_replacement_characters": original_replacements,
                                      **({"cesu8_surrogate_pairs": repairs | {"decoded_offsets_scope": offset_scope},
                                          "source_invalid_utf8_byte_count": invalid["byte_count"] + repairs["byte_count"]}
                                         if repairs else {})}},
    }


def extract_official_plain_text(content, url):
    """Return a page only for supported text evidence from an official source."""
    if _WB_PATH.fullmatch(_official_text_path(url, _WB_HOSTS)):
        return _world_bank_text(content, url)
    return _federal_register_text(content, url)
