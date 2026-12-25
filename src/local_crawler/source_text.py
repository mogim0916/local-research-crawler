"""Data and source files served as text: shown exactly as sent, in one code block."""
from __future__ import annotations

import codecs
from pathlib import PurePosixPath
import re
from urllib.parse import unquote, urlsplit

from .errors import CrawlerError
from .html_encoding import declared_codec

_LANGUAGES = {
    "application/json": "json", "application/xml": "xml", "text/xml": "xml", "text/csv": "csv",
    "text/tab-separated-values": "tsv", "text/css": "css", "text/javascript": "javascript",
    "application/javascript": "javascript", "application/x-javascript": "javascript",
    "application/yaml": "yaml", "application/x-yaml": "yaml", "text/yaml": "yaml",
    "application/toml": "toml", "application/x-ndjson": "json", "application/sql": "sql",
}
_CHARSET = re.compile(r"charset\s*=\s*[\"']?([\w.:-]{1,40})", re.I)
_XML_ENCODING = re.compile(rb"\A\s*<\?xml[^>]{0,200}?encoding\s*=\s*[\"']([\w.:-]{1,40})[\"']")


def source_language(mime: str) -> str | None:
    """The code-block label for a readable data type, or None when the type is not plain data."""
    mime = mime.split(";", 1)[0].strip().lower()
    if mime in _LANGUAGES:
        return _LANGUAGES[mime]
    if mime.startswith("application/") and mime.endswith("+json"):
        return "json"
    if mime.startswith("application/") and mime.endswith("+xml") and mime != "application/xhtml+xml":
        return "xml"
    if mime.startswith("text/") and mime not in {"text/html", "text/plain", "text/markdown", "text/x-markdown"}:
        return ""
    return None


def _decode(content: bytes, content_type: str) -> str:
    for bom, name in ((codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF32_LE, "utf-32"), (codecs.BOM_UTF32_BE, "utf-32"),
                      (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16")):
        if content.startswith(bom):
            return content.decode(name)
    declared = _CHARSET.search(content_type)
    inside = _XML_ENCODING.match(content[:400])
    names = [declared_codec(label) for label in (declared and declared[1], inside and inside[1].decode("ascii")) if label]
    for name in filter(None, (*names, "utf-8", "cp949")):
        try:
            return content.decode(name)
        except UnicodeError:
            continue
    raise CrawlerError("Document bytes cannot be decoded as text.", code="decode_error")


def parse_source_text(content: bytes, content_type: str, url: str) -> dict:
    """Keep every character: numbers and key order are never reformatted."""
    text = _decode(content, content_type).replace("\r\n", "\n").strip("\n")
    if not text.strip():
        raise CrawlerError("The file contains no text.", code="empty")
    longest = max((len(run) for run in re.findall(r"`{3,}", text)), default=2)
    fence = "`" * (longest + 1)
    return {
        "title": unquote(PurePosixPath(urlsplit(url).path).name) or url,
        "markdown": f"{fence}{source_language(content_type) or ''}\n{text}\n{fence}",
        "engine": "source-text", "published_at": None, "authors": [], "links": [],
        "warnings": ["데이터 파일의 원문을 그대로 표시했습니다. 값의 의미는 해석하지 않았습니다."],
    }
