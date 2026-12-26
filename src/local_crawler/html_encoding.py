"""One bounded HTML decoding decision for text, navigation and original replay."""
from __future__ import annotations

import codecs
from encodings.aliases import aliases
import inspect
import re
import unicodedata
from urllib.parse import urlsplit

from charset_normalizer import from_bytes
from lxml import etree, html

from .errors import CrawlerError
from .document_types import document_suffix, reject_unsupported_binary

HTML_ENCODING_HOLD = "html_encoding_unverified"
_HEAD_LIMIT = 20_000
_BOMS = (
    (codecs.BOM_UTF32_BE, "utf-32-be"), (codecs.BOM_UTF32_LE, "utf-32-le"),
    (codecs.BOM_UTF16_BE, "utf-16-be"), (codecs.BOM_UTF16_LE, "utf-16-le"),
    (codecs.BOM_UTF8, "utf-8"),
)
# Never dispatch an untrusted name to Python's codec registry. In particular,
# byte transforms and escape codecs must not manufacture HTML markup.
_TEXT_CODECS = {
    "utf_8", "cp949", "euc_kr", "cp932", "shift_jis", "euc_jp", "gbk", "gb18030",
    "big5", "big5hkscs", "koi8_r", "koi8_u", "mac_roman", "cp874",
    *(f"cp125{i}" for i in range(9)),
    *(f"iso8859_{i}" for i in range(2, 17) if i != 12),
}
_WEB_ALIASES = {
    "utf8": "utf_8", "windows_949": "cp949", "x_windows_949": "cp949",
    "x_uhc": "cp949", "iso_ir_149": "euc_kr", "cseuckr": "euc_kr",
    "gb2312": "gbk", "windows_31j": "cp932",
}
_PARAM = re.compile(
    r""";[ \t]*([a-zA-Z0-9!#$%&'*+.^_\x60|~-]+)[ \t]*=[ \t]*"""
    r"""("(?:[^"\\]|\\.)*"|[a-zA-Z0-9!#$%&'*+.^_\x60|~-]+)[ \t]*"""
)
_XML = re.compile(
    br"""^<\?xml\s+version\s*=\s*["']1\.[01]["']\s+encoding\s*=\s*["']([\w.-]+)["']"""
    br"""(?:\s+standalone\s*=\s*["'](?:yes|no)["'])?\s*\?>""", re.I,
)
_NUMERIC_REF = re.compile(r"&#(?:[xX]([0-9a-fA-F]+)|([0-9]+));?")
# A single pair of bytes can be a perfectly ordinary CP949 syllable. Require
# two adjacent UTF-8 triplets. For a single-byte Western encoding also
# check individual 3/4 byte symbols (e.g. a mathematical sign).
_UTF8_IN_KOREAN = re.compile(br"(?:[\xe0-\xef][\x80-\xbf]{2}){2}")
_UTF8_IN_WESTERN = re.compile(br"(?:[\xe0-\xef][\x80-\xbf]{2}){1,2}|[\xf0-\xf4][\x80-\xbf]{3}")


def _codec(label: str) -> str:
    key = label.strip().lower().replace("-", "_")
    key = _WEB_ALIASES.get(key, aliases.get(key, key))
    if key in {"ascii", "latin_1", "iso8859_1"}:
        key = "cp1252"
    if key not in _TEXT_CODECS:
        return "unsupported"
    return {"cp1252": "windows-1252", "euc_kr": "euc-kr", "utf_8": "utf-8"}.get(key, key)


def declared_codec(label: str) -> str | None:
    """The codec of the character set that a server or a file names, or None if it is no usual one.

    Every declared name goes through here: Python also knows codecs that need hours for a few megabytes (punycode).
    UTF-16 is told by its first bytes; a name that could be read as ASCII is wrong about it.
    """
    name = _codec(label)
    return None if name == "unsupported" else name


def _mime_charset(content_type: str) -> str | None:
    """Accept one complete charset parameter on an HTML MIME type only."""
    if not content_type or len(content_type) > 4096 or re.search(r"[^\x20-\x7e\t]", content_type):
        return "invalid" if content_type else None
    mime, _, rest = content_type.partition(";")
    if mime.strip().lower() not in {"text/html", "application/xhtml+xml"}:
        return None
    name = None
    params = ";" + rest if rest else ""
    while params:
        if params.rstrip(" \t") == ";":
            break
        match = _PARAM.match(params)
        if not match:
            return "invalid"
        if match[1].lower() == "charset":
            if name is not None:
                return "invalid"
            name = _codec(match[2].strip('"'))
        params = params[match.end():]
    return name


def _head_charsets(prefix: bytes) -> list[str]:
    if b"charset" not in prefix.lower():
        return []
    # Parse literal head children with an ASCII-compatible, fixed decoder.
    # Text in scripts, comments, attribute values or body tags is not a declaration.
    parser = html.HTMLParser(encoding="iso-8859-1", no_network=True, recover=True, huge_tree=False)
    try:
        tree = html.document_fromstring(prefix[:prefix.rfind(b">") + 1], parser=parser)
    except (etree.LxmlError, ValueError):
        return []
    names = []
    for node in tree.xpath("/html/head/meta"):
        if "charset" in node.attrib:
            name = _codec(node.get("charset", ""))
        elif node.get("http-equiv", "").strip().lower() == "content-type":
            name = _mime_charset(node.get("content", ""))
        else:
            continue
        if name and name not in names:
            names.append(name)
            if len(names) == 2:
                break
    return names


def browser_charset(text: str) -> str:
    """Select only a supported, literal declaration when serializing rendered text."""
    names = _head_charsets(text[:_HEAD_LIMIT].encode("utf-8")[:_HEAD_LIMIT])
    return names[0] if names and names[0] not in {"invalid", "unsupported"} else "utf-8"


def html_options(reader, content_type: str) -> dict:
    """Preserve two-argument callbacks without retrying an extractor on TypeError."""
    if ";" in content_type:
        try:
            parameter = inspect.signature(reader).parameters.get("content_type")
        except (ValueError, TypeError):
            return {}
        if parameter and parameter.kind in {inspect.Parameter.KEYWORD_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD}:
            return {"content_type": content_type}
    return {}


def _strict(raw: bytes, name: str) -> tuple[str, str] | None:
    if name in {"invalid", "unsupported"}:
        return None
    try:
        return raw.decode(name), name
    except UnicodeDecodeError:
        # Python EUC-KR also recognizes genuine 8-byte Hangul sequences.
        # Only fall back to the Korean web extension if strict EUC-KR fails.
        if name == "euc-kr":
            return _strict(raw, "cp949")
        return None


def _despite_damage(raw: bytes, declared: dict) -> tuple[str, str, str] | None:
    """As browsers do: a few broken bytes, often a comment in another encoding, do not refute what the page declares."""
    for source, label in declared.items():
        if label not in {"unsupported", "invalid"}:
            name = "cp949" if label == "euc-kr" else label
            text = raw.decode(name, errors="replace")
            first, *rest = text.split("<!--")
            shown = first + "".join(part.partition("-->")[2] for part in rest)
            if 20 * shown.count("\ufffd") <= len(shown) - len(shown.encode("ascii", "ignore")):
                return text, name, source
    return None


def _legacy_preview(raw: bytes) -> tuple[str, str]:
    # Disable signature searches inside arbitrary text (including fake metas).
    # A strict decoding of a statistical guess is still inspection-only.
    for candidate in from_bytes(raw[:10_000], cp_isolation=sorted(_TEXT_CODECS), preemptive_behaviour=False):
        decoded = _strict(raw, _codec(candidate.encoding))
        if decoded:
            return decoded
    return raw.decode("utf-8", errors="replace"), "utf-8"


def decode_html(raw: bytes, url: str, content_type: str = "") -> tuple[str, dict, list[str]]:
    reject_unsupported_binary(raw, "")
    if document_suffix("", "", raw) is not None:
        raise CrawlerError("Document bytes cannot be decoded as HTML.", code="decode_error")
    bom = next(((mark, name) for mark, name in _BOMS if raw.startswith(mark)), None)
    declared = {}
    issues, warnings = [], []
    if http := _mime_charset(content_type):
        declared["http"] = http
    if bom:
        mark, name = bom
        payload = raw[len(mark):]
        try:
            text = payload.decode(name)
        except UnicodeDecodeError:
            text = payload.decode(name, errors="replace")
            issues.append("replacement_decode")
        prefix = text[:_HEAD_LIMIT].encode("utf-8")[:_HEAD_LIMIT]
    else:
        prefix = raw[:_HEAD_LIMIT]
    if xml := _XML.match(prefix):
        declared["xml"] = _codec(xml[1].decode("ascii"))
    meta = _head_charsets(prefix)
    if meta:
        declared["meta"] = meta[0]

    labels = set(declared.values()) | set(meta)
    if labels == {"cp949", "euc-kr"} and not bom:
        # The two Korean web labels normally yield identical text. True EUC-KR
        # Hangul filler sequences can differ, so check before treating them alike.
        euc, cp = _strict(raw, "euc-kr"), _strict(raw, "cp949")
        if euc and cp and euc[0] == cp[0]:
            labels = {"cp949"}
    if len(labels) > 1:
        issues.append("conflicting_declarations")
    if labels & {"unsupported", "invalid"}:
        issues.append("invalid_declaration")
    if bom:
        source = "bom"
        if any(label != name for label in declared.values()):
            issues.append("bom_overrides_declaration")
    else:
        utf8 = _strict(raw, "utf-8")
        for source, label in declared.items():
            result = utf8 if label == "utf-8" else _strict(raw, label)
            if result:
                text, name = result
                if utf8 and utf8[0] != text:
                    issues.append("multiple_decodings")
                break
            if label not in {"unsupported", "invalid"} and "declaration_decode_failed" not in issues:
                issues.append("declaration_decode_failed")
        else:
            location = urlsplit(url)
            if utf8:
                (text, name), source = utf8, "valid byte sequence"
            elif (not declared and location.hostname == "see.stanford.edu"
                  and "/transcripts/" in location.path.lower()):
                text, name = raw.decode("cp1252", errors="replace"), "windows-1252"
                source = "Stanford SEE legacy transcript fallback"
                if "\ufffd" in text:
                    issues.append("replacement_decode")
                warnings.append("문자셋이 없는 Stanford SEE 구형 대본은 UTF-8 검증 실패 후 Windows-1252로 해석했습니다.")
            elif damaged := _despite_damage(raw, declared):
                text, name, source = damaged
                issues.append("replacement_decode")
            else:
                (text, name), source = _legacy_preview(raw), "detector"
                issues.append("unconfirmed_encoding")
                if name == "utf-8":
                    source = "replacement"
                    issues.append("replacement_decode")

    if "bom_overrides_declaration" in issues:
        warnings.append("HTML 문자셋 선언과 달라 원본의 바이트 순서 표식(BOM)을 우선했습니다.")
    elif "conflicting_declarations" in issues:
        warnings.append("HTML 문자셋 선언이 서로 다릅니다.")
    if "invalid_declaration" in issues:
        warnings.append("형식이 잘못됐거나 지원하지 않는 HTML 문자셋 선언을 제외했습니다.")
    if "declaration_decode_failed" in issues:
        warnings.append("선언한 문자셋으로 원본 바이트 전체를 읽을 수 없습니다.")
    if "multiple_decodings" in issues:
        warnings.append("원본 바이트를 UTF-8로도 읽을 수 있어 선언한 문자셋과 다른 문구가 될 수 있습니다.")
    if "unconfirmed_encoding" in issues:
        warnings.append("유효한 문자셋 선언이 없어 문자 해석을 확인하지 못했습니다.")
    replacements = text.count("\ufffd")
    if replacements:
        issues.append("replacement_character")
        warnings.append(f"HTML 해석 결과에 대체 문자(�)가 {replacements}개 있습니다.")
    uncertain = bool(replacements or (issues and not bom and ("unsupported" in labels or not raw.isascii())))
    if uncertain:
        warnings.append("원문 문자셋을 확정하지 못해 자동 인용을 보류했습니다. 저장된 문구와 수치를 원본에서 확인하세요.")
    info = {"name": name, "source": source, "uncertain": uncertain}
    if declared:
        info["declarations"] = declared
    if len(meta) > 1:
        info["other_meta_charset"] = meta[1]
    if issues:
        info["issues"] = issues
    if replacements:
        info["replacement_count"] = replacements
    return text, info, warnings


def ambiguous_without_http(raw: bytes, encoding: dict) -> bool:
    """Only for replays lacking a verified response Content-Type."""
    if raw.isascii() or encoding["source"] == "bom":
        return False
    if encoding["source"] == "valid byte sequence":
        return True
    if encoding["source"] in {"meta", "xml"} and encoding["name"] == "utf-8":
        # A declaration in the document cannot rule out a conflicting HTTP
        # Korean charset. The opposite case is already checked by decode_html.
        other = _strict(raw, "cp949")
        return other is not None and other[0] != raw.decode("utf-8")
    return False


def invalid_reference_probe(decoded: str) -> str | None:
    """Mark numeric references libxml may silently discard, for a visibility check only."""
    if "&#" not in decoded:
        return None

    parts = []
    start = 0
    for match in _NUMERIC_REF.finditer(decoded):
        digits = (match[1] or match[2]).lstrip("0")
        # Bound integer conversion even for adversarially long references.
        value = int(digits, 16 if match[1] else 10) if 0 < len(digits) <= 7 else 0
        if (value < 32 and value not in {9, 10, 13} or 0xd800 <= value <= 0xdfff
                or value in {0xfffe, 0xffff} or value > 0x10ffff):
            parts.append(decoded[start:match.start()])
            start = match.end()
    if not parts:
        return None
    parts.append(decoded[start:])
    return "\ufffd".join(parts)


def _possible_mixed_encoding(raw: bytes, visible: tuple[str, str], encoding: dict) -> bool:
    if encoding["source"] not in {"http", "xml", "meta"}:
        return False
    name = encoding["name"]
    if name in {"cp949", "euc-kr"}:
        pattern = _UTF8_IN_KOREAN
    elif name == "windows-1252":
        pattern = _UTF8_IN_WESTERN
    else:
        return False
    # Require the source fragment's legacy reading in the selected public
    # text. Some extractors normalize compatibility ideographs or NBSP.
    # Bound text rescans, ignoring repeated fragments in hidden material.
    checked = set()
    for match in pattern.finditer(raw):
        fragment = match[0]
        if fragment in checked:
            continue
        utf8 = _strict(fragment, "utf-8")
        if not utf8 or (len(utf8[0]) == 1 and not unicodedata.category(utf8[0]).startswith("S")):
            continue
        legacy = _strict(fragment, name)
        if not legacy or legacy[0] == utf8[0]:
            continue
        token = legacy[0]
        normalized = unicodedata.normalize("NFC", token).replace("\xa0", " ")
        if any(token in text or normalized in text for text in visible):
            return True
        checked.add(fragment)
        if len(checked) >= 32:
            break
    return False


def mark_encoding_limits(page: dict, *, raw: bytes | None = None, lost_reference: bool = False) -> dict:
    encoding = page["encoding"]
    if not encoding["uncertain"]:
        visible = (page.get("title") or "", page.get("markdown") or "")
        issue = None
        # libxml versions differ: some drop an invalid numeric reference and
        # others render U+FFFD. Name the source cause in both cases.
        if lost_reference:
            issue = "invalid_character_reference"
            warning = "잘못된 HTML 문자 참조 때문에 추출한 문구에서 글자가 빠졌거나 대체 문자(�)로 바뀌었을 수 있습니다."
        elif any("\ufffd" in text for text in visible):
            issue = "rendered_replacement_character"
            warning = "HTML에서 추출한 문구에 대체 문자(�)가 있습니다."
        elif raw is not None and _possible_mixed_encoding(raw, visible, encoding):
            issue = "possible_mixed_encoding"
            warning = "선언한 문자셋으로 읽은 문구에 UTF-8 바이트가 섞였을 수 있습니다."
        if issue:
            encoding["uncertain"] = True
            encoding.setdefault("issues", []).append(issue)
            page["warnings"].append(warning + " 자동 인용을 보류했습니다. 저장한 원본에서 문구를 확인하세요.")
    if encoding["uncertain"]:
        page.update(quote_eligible=False, quote_omission_reason=HTML_ENCODING_HOLD,
                    extraction_status="encoding_unverified")
        quality = page["quality"]
        quality.update(encoding_uncertain=True, body_usable=False)
        if quality.get("status") == "extracted":
            quality["status"] = "needs_review"
    return page


def encoding_held(page: dict) -> bool:
    return (page.get("quality") or {}).get("encoding_uncertain") is True
