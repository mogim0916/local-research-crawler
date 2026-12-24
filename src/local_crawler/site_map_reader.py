"""List the pages a site announces in its sitemaps, or else in /llms.txt, without reading the pages.

Both are untrusted input: no DTD or entities, bounded bytes (also after gzip), files, nesting,
entries and time. Whatever was read before a problem is kept, with a warning and truncated=True.
The caller's fetch() owns address, robots and size checks on the network.
"""

from __future__ import annotations

import asyncio
import codecs
from collections import deque
from collections.abc import Awaitable, Callable, Iterator, Sequence
from dataclasses import dataclass
import inspect
import re
from typing import Any
from urllib.parse import urlsplit
from xml.parsers import expat
import zlib

from .crawl_contract import CrawlScope
from .errors import CrawlerError, error_code
from .network import normalize_url
from .urls import absolute_url, ascii_host, host_relation, site_port

__all__ = ["MAX_LLMS_BYTES", "SitemapEntry", "SitemapListing", "llms_links", "read_sitemaps"]

GUESSES = ("/sitemap.xml", "/sitemap_index.xml", "/sitemap-index.xml", "/sitemap.xml.gz",
           "/sitemap/sitemap.xml", "/sitemap/", "/sitemap.txt")
# Looking for a file nobody announced may take this part of the whole time, and never more than the maximum.
_GUESS_SHARE, _MAX_GUESS_SECONDS = 0.2, 20.0
MAX_INDEX_DEPTH = 3                  # index files may be nested this deep; their urlsets are still read
MAX_FILE_BYTES = 50 * 1024 * 1024    # the protocol's own limit for one uncompressed file
MAX_TOTAL_BYTES = 256 * 1024 * 1024
MAX_LLMS_BYTES = 1024 * 1024
_MAX_ELEMENT_DEPTH = 64
_MAX_TEXT = 8192
_MAX_ALTERNATES = 50
_MAX_WARNINGS = 100
_MAX_CHILDREN = 10_000
_MAX_GZIP_MEMBERS = 1000          # each new member copies a chunk, so tiny members would cost minutes
_CHUNK = 64 * 1024
_SPACE = re.compile(r"\s")
_DECLARATION = re.compile(r"^<\?xml\s[^>]{0,500}?\?>")
_CDATA, _CDATA_END = "<![CDATA[", "]]>"
_NOT_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
# An "&" that begins none of the five entities XML knows, with the number of a character reference.
_AMPERSAND = re.compile(r"&(?!(?:amp|lt|gt|quot|apos);)(?:#(?:([0-9]{1,7})|x([0-9A-Fa-f]{1,6}));)?")
_MAX_REPAIRS = 200_000             # megabytes of "&" are no sitemap, and each one costs time
_LONGEST_TOKEN = 12               # "<![CDATA[" and every reference above are shorter
_LLMS_LINK = re.compile(r"(?<!!)\[([^\[\]\n]{1,500})\]\(((?:[^\s()]|\([^\s()]{0,500}\)){1,2000})\)"
                        r"(?:[ \t]*:[ \t]*([^\n\[]{0,1000}))?")
_ENCODING = re.compile(rb"<\?xml\s[^>]{0,200}?encoding\s*=\s*[\"']([A-Za-z0-9._-]{1,40})[\"']")


@dataclass(frozen=True)
class SitemapEntry:
    url: str
    lastmod: str | None = None                        # as written; recrawl.parse_date understands it
    flags: tuple[str, ...] = ()                       # "scheme", "www", "subdomain": differs from the start URL
    alternates: tuple[tuple[str, str], ...] = ()      # (hreflang, url), same site only
    title: str = ""                                   # only /llms.txt has titles
    description: str = ""


@dataclass(frozen=True)
class SitemapListing:
    entries: tuple[SitemapEntry, ...]
    warnings: tuple[str, ...]
    truncated: bool                                   # something announced may be missing
    failures: tuple[tuple[str, str], ...] = ()        # (file, error code)
    limits: tuple[str, ...] = ()                      # reached: addresses, children, depth, files, bytes, time
    from_llms: bool = False                           # the entries come from /llms.txt


class _NotSitemap(CrawlerError):
    code = "unsupported"


class _Stop(Exception):
    pass


class _TimeUp(CrawlerError):
    code = "timeout"


class _Site:
    """The start URL's site. Without a scope, entries may not point anywhere else."""

    def __init__(self, start_url: str):
        parts = urlsplit(start_url)
        self.scheme, self.port = parts.scheme, site_port(parts.scheme, parts.port)
        self.host = ascii_host(parts.hostname or "") or ""

    def flags(self, url: str) -> tuple[str, ...] | None:
        """How url differs from the start site, or None if it is another site."""
        parts = urlsplit(url)
        host = ascii_host(parts.hostname or "")
        if host is None or site_port(parts.scheme, parts.port) != self.port:
            return None
        relation = host_relation(host, self.host)
        if relation == "external":
            return None
        flags = ["scheme"] if parts.scheme != self.scheme else []
        if host != self.host:
            flags.append("www" if relation == "same" else "subdomain")
        return tuple(flags)


def _clean(raw: str, base: str) -> str | None:
    """A sitemap entry: an absolute http(s) address or a root-relative path, nothing looser."""
    text = raw.strip()
    if not text or len(text) > _MAX_TEXT or _SPACE.search(text):
        return None
    if text.startswith("/"):
        return absolute_url(text, base)
    if not text[:8].lower().startswith(("http://", "https://")):
        return None
    try:
        return normalize_url(text)           # not absolute_url: joining would give "https:///x" the base's host
    except ValueError:
        return None


class _Collector:
    def __init__(self, site: _Site, scope: CrawlScope | None, limit: int,
                 enough: Callable[[str], bool] | None = None):
        self.site, self.scope, self.limit, self.enough = site, scope, limit, enough
        self.entries: dict[str, SitemapEntry] = {}
        self.warnings: list[str] = []
        self.failures: dict[str, str] = {}
        self.limits: dict[str, None] = {}
        self.from_llms = False
        self.dropped = 0
        self.truncated = False
        self.full = False
        self.foreign = self.invalid = self.outside = 0

    def warn(self, message: str, *, incomplete: bool = True, limit: str | None = None) -> None:
        self.truncated |= incomplete
        if limit is not None:
            self.limits[limit] = None
        if len(self.warnings) < _MAX_WARNINGS:
            self.warnings.append(message)
        else:
            self.dropped += 1

    def fail(self, url: str, exc: BaseException) -> None:
        if len(self.failures) < _MAX_WARNINGS:
            self.failures[url] = error_code(exc)
        self.warn(f"{url}: 사이트맵을 읽지 못했습니다 ({_reason(exc)}).")

    def add(self, raw: str, base: str, lastmod: str | None = None, alternates: Sequence[tuple[str, str]] = (),
            title: str = "", description: str = "") -> None:
        url = _clean(raw, base)
        if url is None:
            self.invalid += 1
            return
        flags = self.site.flags(url)
        if self.scope is not None:
            if self.scope.reason(url) is not None:
                self.outside += 1
                return
        elif flags is None:
            self.foreign += 1
            return
        if url in self.entries:
            return
        if len(self.entries) >= self.limit:
            self.full = True
            self.warn(f"사이트맵 주소가 상한 {self.limit}개를 넘어 나머지는 넣지 않았습니다.",
                      limit="addresses")
            raise _Stop
        others = []
        for language, href in alternates:
            other = _clean(href, base)
            if other is not None and self.site.flags(other) is not None:
                others.append((language[:35], other))
        lastmod = (lastmod or "").strip()
        self.entries[url] = SitemapEntry(url, lastmod if 0 < len(lastmod) <= 64 else None,
                                         ("external",) if flags is None else flags, tuple(others), title, description)
        if self.enough is not None and self.enough(url):
            self.full = self.truncated = True
            raise _Stop

    def listing(self) -> SitemapListing:
        for count, text in ((self.foreign, "다른 사이트를 가리키는 주소"), (self.invalid, "올바르지 않은 주소")):
            if count:
                self.warnings.append(f"{text} {count}개를 뺐습니다.")
        if self.outside:
            self.warnings.append(f"수집 범위 밖 주소 {self.outside}개를 뺐습니다.")
        if self.dropped:
            self.warnings.append(f"그 밖의 경고 {self.dropped}개는 생략했습니다.")
        return SitemapListing(tuple(self.entries.values()), tuple(self.warnings), self.truncated,
                              tuple(self.failures.items()), tuple(self.limits), self.from_llms)


class _Body:
    """The expanded bytes of one response, in small pieces, never more than `limit`."""

    def __init__(self, content: bytes, limit: int):
        self.content, self.limit = content, limit
        self.size = 0
        self.problem: str | None = None

    def __iter__(self) -> Iterator[bytes]:
        data = self.content
        pieces = self._inflate(data) if data[:2] == b"\x1f\x8b" else (
            data[i:i + _CHUNK] for i in range(0, len(data), _CHUNK))
        for piece in pieces:
            room = self.limit - self.size
            if len(piece) > room:
                self.problem = "크기 상한"
                piece = piece[:room]
            self.size += len(piece)
            if piece:
                yield piece
            if self.problem == "크기 상한":
                return

    def _inflate(self, data: bytes) -> Iterator[bytes]:
        view, position, decoder, pending = memoryview(data), 0, zlib.decompressobj(31), b""
        members = 1
        try:
            while True:
                if not pending:
                    # Hold the 8-byte trailer back, so a bad checksum does not discard the text before it.
                    end = position + _CHUNK
                    if position < len(data) - 8:
                        end = min(end, len(data) - 8)
                    pending = bytes(view[position:end])
                    position += len(pending)
                    if not pending:
                        break
                output = decoder.decompress(pending, _CHUNK)
                pending = decoder.unconsumed_tail
                if output:
                    yield output
                if decoder.eof:
                    pending = decoder.unused_data or bytes(view[position:position + 2])
                    if not decoder.unused_data:
                        position += len(pending)
                    if not pending.startswith(b"\x1f\x8b"):
                        return              # trailing padding after the last member
                    members += 1
                    if members > _MAX_GZIP_MEMBERS:
                        self.problem = "압축 조각이 너무 많음"
                        return
                    decoder = zlib.decompressobj(31)
            while not decoder.eof:
                output = decoder.decompress(b"", _CHUNK)
                if not output:
                    self.problem = "압축 데이터가 중간에 끊김"
                    return
                yield output
        except zlib.error:
            self.problem = "압축 데이터 손상"


def _choose_encoding(head: bytes) -> tuple[str, bool]:
    """(codec, True if it contradicts what the document declares or implies)."""
    if head.startswith(codecs.BOM_UTF8):
        return "utf-8-sig", False
    if head.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "utf-16", False
    if head[:2] in (b"<\x00", b"\x00<"):
        return ("utf-16-le" if head[:1] == b"<" else "utf-16-be"), False
    match = _ENCODING.search(head[:512])
    declared, wrong = "utf-8", False
    if match:
        try:
            info = codecs.lookup(match.group(1).decode("ascii"))
            # Refuse byte transforms (base64, zlib) and codecs that make no sense for a file read as ASCII so far.
            if not getattr(info, "_is_text_encoding", True) or info.name.startswith(("utf-16", "utf-32", "utf-7")):
                raise LookupError
            declared = "cp949" if info.name == "euc_kr" else info.name
        except LookupError:
            wrong = True

    def fits(codec: str) -> bool:
        try:
            codecs.getincrementaldecoder(codec)().decode(head, False)
            return True
        except (UnicodeError, ValueError):
            return False

    if declared != "utf-8" and not head.isascii() and fits("utf-8"):
        return "utf-8", True
    if fits(declared):
        return declared, wrong
    for codec in ("utf-8", "cp949", "cp1252"):
        if fits(codec):
            return codec, True
    return "utf-8", True


def _texts(body: _Body, flags: dict[str, bool]) -> Iterator[str]:
    decoder = None
    for piece in body:
        if decoder is None:
            codec, flags["wrong_encoding"] = _choose_encoding(piece)
            decoder = codecs.getincrementaldecoder(codec)(errors="replace")
        text = decoder.decode(piece)
        flags["replaced"] = flags.get("replaced", False) or "\ufffd" in text
        if text:
            yield text
    if decoder is not None and body.problem is None:
        tail = decoder.decode(b"", True)
        if tail:
            yield tail


class _Repair:
    """Make the usual slips of hand-made sitemaps readable: bare "&", unknown entities, control characters.

    One pass over the text, whatever its pieces. No entity gets a meaning here: an unknown one stays the text it is.
    """

    def __init__(self) -> None:
        self.count = 0
        self._held = ""
        self._cdata = False

    def feed(self, text: str, final: bool = False) -> str:
        text, removed = _NOT_XML.subn("", text)
        self.count += removed
        text, self._held = self._held + text, ""
        if not final:                       # a token may go on in the next piece
            tail = max(0, len(text) - _LONGEST_TOKEN)
            starts = [at for char in "&<]" if (at := text.find(char, tail)) >= 0]
            if starts:
                text, self._held = text[:min(starts)], text[min(starts):]
        done, position = [], 0
        while position < len(text):
            mark = _CDATA_END if self._cdata else _CDATA
            end = text.find(mark, position)
            stop = len(text) if end < 0 else end + len(mark)
            piece = text[position:stop]
            done.append(piece if self._cdata else _AMPERSAND.sub(self._reference, piece))
            self._cdata ^= end >= 0
            position = stop
        return "".join(done)

    def _reference(self, match: re.Match[str]) -> str:
        number = int(match[1]) if match[1] else int(match[2], 16) if match[2] else None
        if number is not None and (number in (9, 10, 13) or 32 <= number < 0xD800 or 0xE000 <= number < 0xFFFE
                                   or 0x10000 <= number <= 0x10FFFF):
            return match[0]
        self.count += 1
        return "&amp;" if number is None else ""


class _XML:
    """Streaming sitemap, sitemap index, RSS and Atom reader. Prefixes are matched by local name."""

    def __init__(self, collector: _Collector, base: str):
        self.collector, self.base = collector, base
        self.kind = ""
        self.stack: list[tuple[str, str]] = []
        self.children: list[str] = []
        self.too_many_children = False
        self.record: dict[str, Any] | None = None
        self.record_depth = 0
        self.field: str | None = None
        self.text: list[str] = []
        self.length = 0
        self.repair = _Repair()
        self.parser = expat.ParserCreate("utf-8")
        self.parser.buffer_text = True
        self.parser.StartDoctypeDeclHandler = self._doctype
        self.parser.EntityDeclHandler = self._doctype
        self.parser.ExternalEntityRefHandler = self._doctype
        self.parser.StartElementHandler = self._start
        self.parser.EndElementHandler = self._end
        self.parser.CharacterDataHandler = self._data

    def feed(self, text: str, final: bool = False) -> None:
        self.parser.Parse(self.repair.feed(text, final).encode("utf-8"), final)
        if self.repair.count > _MAX_REPAIRS:
            raise _NotSitemap("잘못 쓴 XML 문자가 너무 많습니다")

    def _doctype(self, *args: object) -> None:
        raise _NotSitemap("DTD가 있는 문서는 읽지 않습니다")

    def _start(self, name: str, attributes: dict[str, str]) -> None:
        prefix, _, local = name.rpartition(":")
        depth = len(self.stack)
        if depth >= _MAX_ELEMENT_DEPTH:
            raise _NotSitemap("XML 중첩이 너무 깊습니다")
        self.stack.append((prefix, local))
        if not depth:
            self.kind = local.lower()
            if self.kind not in ("urlset", "sitemapindex", "rss", "feed", "rdf"):
                raise _NotSitemap("사이트맵 형식이 아닙니다")
            return
        if self.record is None:
            wanted = {"urlset": "url", "sitemapindex": "sitemap", "feed": "entry"}.get(self.kind, "item")
            if local == wanted:
                self.record, self.record_depth = {"alternates": []}, depth + 1
            return
        if depth != self.record_depth:
            return                          # image:, video:, news: and other nested extensions
        record_prefix = self.stack[self.record_depth - 1][0]
        if local == "link":
            href, rel = attributes.get("href"), attributes.get("rel", "").lower()
            if self.kind == "urlset":
                if href and rel == "alternate" and len(self.record["alternates"]) < _MAX_ALTERNATES:
                    self.record["alternates"].append((attributes.get("hreflang", ""), href))
                return
            if href is not None:            # Atom
                if rel in ("", "alternate"):
                    self.record.setdefault("link", href)
                return
        sitemap = self.kind in ("urlset", "sitemapindex")
        if sitemap and prefix == record_prefix and local in ("loc", "lastmod"):
            self.field = "link" if local == "loc" else "lastmod"
        elif not sitemap and local == "link" and prefix == record_prefix:
            self.field = "link"
        elif not sitemap and local in ("updated", "pubDate", "date"):
            self.field = "lastmod"
        else:
            return
        self.text, self.length = [], 0

    def _data(self, data: str) -> None:
        if self.field and len(self.stack) == self.record_depth + 1 and self.length <= _MAX_TEXT:
            self.text.append(data)
            self.length += len(data)

    def _end(self, name: str) -> None:
        depth = len(self.stack)
        self.stack.pop()
        if self.record is None:
            return
        if self.field and depth == self.record_depth + 1:
            if self.length <= _MAX_TEXT:
                self.record.setdefault(self.field, "".join(self.text).strip())
            else:
                self.record.setdefault(self.field, "\x00")   # counted as invalid
            self.field, self.text = None, []
        elif depth == self.record_depth:
            record, self.record = self.record, None
            link = record.get("link")
            if link is None:
                return
            if self.kind == "sitemapindex":
                if len(self.children) < _MAX_CHILDREN:
                    self.children.append(link)
                else:
                    self.too_many_children = True
            else:
                self.collector.add(link, self.base, record.get("lastmod"), record["alternates"])


def _parse(content: bytes, base: str, collector: _Collector, limit: int) -> tuple[bool, list[str], int]:
    """(it was a sitemap, child sitemap URLs, expanded bytes). Entries go straight to the collector."""
    body = _Body(content, limit)
    flags: dict[str, bool] = {}
    xml: _XML | None = None
    is_text: bool | None = None
    found = False
    broken = None
    pending = ""
    seen_line = False

    def line(value: str) -> None:
        nonlocal seen_line, found
        value = value.strip()
        if not value:
            return
        if not seen_line:
            seen_line = True
            if _clean(value, base) is None or value.startswith("/"):
                raise _NotSitemap("사이트맵 형식이 아닙니다")
            found = True
        if value.startswith("/"):
            collector.invalid += 1
        else:
            collector.add(value, base, None, ())

    try:
        for text in _texts(body, flags):
            if is_text is None:
                pending += text
                text = pending.lstrip()
                if len(text) < 600 and len(pending) < _CHUNK:
                    continue                # wait until the declaration is complete
                if not text:
                    pending = ""
                    continue
                is_text = not text.startswith("<")
                pending = ""
                if not is_text:
                    xml = _XML(collector, base)
                    text = _DECLARATION.sub("", text, count=1)
            if xml is not None:
                xml.feed(text)
            else:
                lines = (pending + text).split("\n")
                pending = lines.pop()
                if len(pending) > _MAX_TEXT:
                    raise _NotSitemap("줄이 너무 깁니다")
                for value in lines:
                    line(value)
        if is_text is None and pending.strip():    # a short or cut-off document
            text = pending.lstrip()
            is_text, pending = not text.startswith("<"), ""
            if is_text:
                *lines, pending = text.split("\n")
                for value in lines:
                    line(value)
            else:
                xml = _XML(collector, base)
                xml.feed(_DECLARATION.sub("", text, count=1))
        if xml is not None:
            xml.feed("", final=True)
        elif is_text:
            # A cut-off last line would be a wrong address.
            if body.problem is None:
                line(pending)
    except _Stop:
        found = True
    except _NotSitemap as exc:
        if not found and not (xml and xml.kind in ("urlset", "sitemapindex")):
            raise
        broken = str(exc)
    except expat.ExpatError:
        broken = "XML이 끊겼거나 잘못됨"
    if xml is not None:
        found = xml.kind in ("urlset", "sitemapindex", "rss", "feed", "rdf")
    if not found:
        raise _NotSitemap(body.problem or broken or "빈 문서이거나 사이트맵이 아닙니다")
    problem = body.problem or broken
    if problem and not collector.full:
        collector.warn(f"{base}: {problem}. 그 앞까지만 읽었습니다.")
    if xml is not None and xml.repair.count:
        collector.warn(f"{base}: 잘못 쓴 XML 문자 {xml.repair.count}개를 고쳐 읽었습니다.", incomplete=False)
    if flags.get("wrong_encoding") or flags.get("replaced"):
        collector.warn(f"{base}: 문자 인코딩이 선언과 다르거나 깨진 글자가 있습니다.", incomplete=False)
    if xml is not None and xml.too_many_children:
        collector.warn(f"{base}: 하위 사이트맵이 너무 많아 일부만 따라갑니다.", limit="children")
    return True, xml.children if xml is not None else [], body.size


def _reason(exc: BaseException) -> str:
    return str(exc)[:200] if isinstance(exc, ValueError) and str(exc) else type(exc).__name__


def llms_links(content: bytes, base: str) -> Iterator[tuple[str, str, str]]:
    """(URL, title, description) of each Markdown link in an llms.txt. ValueError if it is a web page or binary."""
    text = content[:MAX_LLMS_BYTES].decode("utf-8-sig", errors="replace")
    if text.lstrip()[:1] == "<" or "\x00" in text:
        raise _NotSitemap("llms.txt가 텍스트가 아닙니다")
    for match in _LLMS_LINK.finditer(text):
        url = absolute_url(match[2].strip("<>"), base)
        if url is not None and url != base:             # else a mail address, or a place in this file
            yield url, match[1].strip(), (match[3] or "").strip()


async def read_sitemaps(
    fetch: Callable[[str], Awaitable[Any]], start_url: str, *, robots_sitemaps: Sequence[str] = (),
    scope: CrawlScope | None = None, limit: int = 100_000, max_files: int = 200,
    max_bytes: int = MAX_FILE_BYTES, concurrency: int = 4, max_total_bytes: int = MAX_TOTAL_BYTES,
    timeout_seconds: float = 300.0, enough: Callable[[str], bool] | None = None, delay: float = 0.0,
    max_depth: int = MAX_INDEX_DEPTH, follow: Callable[[str], bool] | None = None, llms: bool = True,
) -> SitemapListing:
    """Read robots-declared sitemaps, else the first usual location that works, following index files.

    Without a usable sitemap, the links of /llms.txt are the answer (unless llms is False). Files nobody announced
    are looked for only within a small part of the time, at the pace the site asks for (delay, in seconds).

    fetch(url) returns an object with .url, .content and .content_type, or raises. The content type
    is not trusted; the bytes decide. max_bytes bounds one file after decompression. enough(url) is
    asked about every listed address; after it returns True, nothing more is read. scope decides alone which
    addresses are listed (default: the start URL's site), follow(url) which files of an index are read. Raises
    ValueError only for an unusable start_url; other problems become warnings.
    """
    start = _clean(start_url, start_url)
    if start is None:
        raise ValueError("시작 주소가 올바르지 않습니다.")
    site = _Site(start)
    collector = _Collector(site, scope, max(0, limit), enough)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_seconds
    grace = min(3.0, timeout_seconds / 10)   # for parsing what has arrived: large files take seconds each
    visited: set[str] = set()
    requests = total = 0

    async def get(url: str) -> Any:
        result = fetch(url)
        return await result if inspect.isawaitable(result) else result

    def take(url: str, task: asyncio.Future[Any], *, quiet: bool) -> tuple[bytes, str] | None:
        """(body, final URL) of a finished or abandoned request; None after a warning."""
        try:
            if task.cancelled():
                raise _TimeUp("시간 초과")
            response = task.result()
            content = response.content
            if not isinstance(content, (bytes, bytearray)):
                raise ValueError("본문이 없습니다")
            if total >= max_total_bytes:
                raise ValueError("전체 크기 상한")
            return bytes(content), _clean(str(response.url), url) or url
        except Exception as exc:
            if not quiet:
                collector.fail(url, exc)
            return None

    async def run(queue: deque[tuple[str, int]], *, guess_until: float | None = None) -> bool:
        """Read a queue of (url, index depth) breadth first. True if any file was a sitemap.

        Up to `concurrency` files are in flight; they are parsed in queue order, so the result does not depend
        on which answer arrives first. Once the list is full, the rest is abandoned. A guess has to answer
        before guess_until and may fail silently; the files it leads to are read like any other.
        """
        nonlocal requests, total
        success = False
        window: deque[tuple[str, int, asyncio.Future[Any]]] = deque()
        try:
            while not collector.full:
                while (queue and len(window) < max(1, concurrency) and requests < max_files
                       and total < max_total_bytes and loop.time() < deadline):
                    url, depth = queue.popleft()
                    requests += 1
                    window.append((url, depth, asyncio.ensure_future(get(url))))
                if not window:
                    break
                url, depth, task = window[0]
                quiet = guess_until is not None and depth == 1
                if not task.done():
                    await asyncio.wait([task], timeout=max(0.0, (guess_until if quiet else deadline) - loop.time()))
                    if not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
                window.popleft()
                if success and loop.time() >= deadline + grace:
                    collector.warn("사이트맵 시간 상한에 도달해 남은 파일은 읽지 않았습니다.", limit="time")
                    queue.clear()
                    break
                answer = take(url, task, quiet=quiet)
                task = None                                  # free each body after parsing
                if answer is None:
                    continue
                content, final = answer
                try:
                    _, children, size = await asyncio.to_thread(
                        _parse, content, final, collector, min(max_bytes, max_total_bytes - total))
                except Exception as exc:
                    if not quiet:
                        collector.fail(url, exc)
                    continue
                total += size
                success = True
                visited.add(final)
                if children and depth > max_depth:
                    collector.warn(f"{final}: 색인이 {max_depth}단계보다 깊어 더 따라가지 않습니다.", limit="depth")
                    continue
                own_host = urlsplit(final).hostname
                for raw in children:
                    child = _clean(raw, final)
                    if child is None or (site.flags(child) is None and urlsplit(child).hostname != own_host):
                        collector.warn("색인의 하위 사이트맵 주소가 올바르지 않거나 다른 사이트라 건너뜁니다.")
                        continue
                    if child in visited or follow is not None and not follow(child):
                        continue             # a loop, a repeated listing or none the caller wants
                    if len(visited) >= max_files * 2:
                        collector.warn("사이트맵 파일 수 상한을 넘는 하위 파일은 건너뜁니다.", limit="files")
                        break
                    visited.add(child)
                    queue.append((child, depth + 1))
        finally:
            for _, _, pending in window:
                pending.cancel()
            await asyncio.gather(*(pending for _, _, pending in window), return_exceptions=True)
        if queue and not collector.full:
            what, limit = (("파일 수", "files") if requests >= max_files else
                           ("전체 크기", "bytes") if total >= max_total_bytes else ("시간", "time"))
            collector.warn(f"사이트맵 {what} 상한에 도달해 남은 파일은 읽지 않았습니다.", limit=limit)
            queue.clear()
        if queue or window:
            collector.truncated = True
        return success

    async def read_llms(until: float) -> bool:
        """List the links of the site's /llms.txt. True if there are any."""
        url = _clean("/llms.txt", start)
        if requests >= max_files or loop.time() + delay >= until:
            collector.warn("시간이나 파일 수 상한 때문에 /llms.txt는 확인하지 못했습니다.")
            return False
        try:
            async with asyncio.timeout_at(until):
                response = await get(url)
            base, content = _clean(str(response.url), url) or url, bytes(response.content)
            for link, title, description in await asyncio.to_thread(lambda: list(llms_links(content, base))):
                collector.add(link, base, title=title, description=description)
        except _Stop:
            pass
        except Exception:
            return False                    # as with every guess: most sites have none
        if len(content) > MAX_LLMS_BYTES:
            collector.warn(f"{url}: 크기 상한. 그 앞까지만 읽었습니다.", limit="bytes")
        collector.from_llms = bool(collector.entries)
        return collector.from_llms

    declared: deque[tuple[str, int]] = deque()
    for raw in robots_sitemaps:
        # robots.txt may name a sitemap on another host (a CDN); its entries are still checked.
        url = _clean(raw, start)
        if url is None:
            collector.warn("robots.txt의 사이트맵 주소가 올바르지 않습니다.")
        elif url not in visited:
            if len(declared) >= max_files:
                collector.warn("robots.txt의 사이트맵이 너무 많아 일부만 읽습니다.")
                break
            visited.add(url)
            declared.append((url, 1))
    if await run(declared) or collector.full:
        return collector.listing()

    allowance = min(timeout_seconds * _GUESS_SHARE, _MAX_GUESS_SECONDS)
    until = min(deadline, loop.time() + allowance)
    # What robots.txt names is the site's own answer: other places are not worth asking for then.
    guesses = [] if visited else [url for path in GUESSES if (url := _clean(path, start)) is not None]
    for position, url in enumerate(guesses):
        # The first request waits for the site's pace too: robots.txt was read just before.
        if requests < max_files and loop.time() + delay < until:
            if await run(deque([(url, 1)]), guess_until=until):
                return collector.listing()
            if loop.time() < until:
                continue
        untried = ", ".join(urlsplit(address).path for address in guesses[position:])
        collector.warn(f"사이트맵 위치를 추측해 볼 시간이 모자라 확인하지 못한 곳: {untried}", limit="time")
        break

    if llms and await read_llms(min(deadline, loop.time() + allowance / 2)):
        collector.warn("사이트맵을 찾지 못해 사이트의 llms.txt에 적힌 링크를 사용했습니다.", incomplete=False)
    else:
        collector.warn("사이트맵을 찾지 못했습니다.", incomplete=False)
    return collector.listing()
