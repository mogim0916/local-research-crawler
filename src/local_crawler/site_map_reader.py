"""List the pages a site announces in its sitemaps, without reading the pages.

Sitemaps are untrusted input: no DTD or entities, bounded bytes (also after gzip), files, nesting,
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
import ipaddress
import re
from typing import Any
from urllib.parse import urljoin, urlsplit
from xml.parsers import expat
import zlib

from .crawl_contract import CrawlScope
from .network import normalize_url

__all__ = ["SitemapEntry", "SitemapListing", "read_sitemaps"]

GUESSES = ("/sitemap.xml", "/sitemap_index.xml", "/sitemap-index.xml", "/sitemap.xml.gz",
           "/sitemap/sitemap.xml", "/sitemap/", "/sitemap.txt")
MAX_INDEX_DEPTH = 3                  # index files may be nested this deep; their urlsets are still read
MAX_FILE_BYTES = 50 * 1024 * 1024    # the protocol's own limit for one uncompressed file
MAX_TOTAL_BYTES = 256 * 1024 * 1024
_MAX_ELEMENT_DEPTH = 64
_MAX_TEXT = 8192
_MAX_ALTERNATES = 50
_MAX_WARNINGS = 100
_MAX_CHILDREN = 10_000
_MAX_GZIP_MEMBERS = 1000          # each new member copies a chunk, so tiny members would cost minutes
_CHUNK = 64 * 1024
_SPACE = re.compile(r"\s")
_DECLARATION = re.compile(r"^<\?xml\s[^>]{0,500}?\?>")
_ENCODING = re.compile(rb"<\?xml\s[^>]{0,200}?encoding\s*=\s*[\"']([A-Za-z0-9._-]{1,40})[\"']")


@dataclass(frozen=True)
class SitemapEntry:
    url: str
    lastmod: str | None = None                        # as written; recrawl.parse_date understands it
    flags: tuple[str, ...] = ()                       # "scheme", "www", "subdomain": differs from the start URL
    alternates: tuple[tuple[str, str], ...] = ()      # (hreflang, url), same site only


@dataclass(frozen=True)
class SitemapListing:
    entries: tuple[SitemapEntry, ...]
    warnings: tuple[str, ...]
    truncated: bool                                   # something announced may be missing


class _NotSitemap(Exception):
    pass


class _Stop(Exception):
    pass


class _Site:
    """The start URL's site. Entries may not point anywhere else."""

    def __init__(self, start_url: str):
        parts = urlsplit(start_url)
        self.scheme, self.host, self.port = parts.scheme, (parts.hostname or "").rstrip("."), parts.port
        self.base = self.host.removeprefix("www.")
        try:
            ipaddress.ip_address(self.base)
            self.is_ip = True
        except ValueError:
            self.is_ip = False

    def flags(self, url: str) -> tuple[str, ...] | None:
        """How url differs from the start site, or None if it is another site."""
        parts = urlsplit(url)
        host = (parts.hostname or "").rstrip(".")
        default = {"http": 80, "https": 443}
        if (parts.port not in (None, default[parts.scheme])
                or self.port not in (None, default[self.scheme])) and parts.port != self.port:
            return None
        flags = ["scheme"] if parts.scheme != self.scheme else []
        if host != self.host:
            if host.removeprefix("www.") == self.base:
                flags.append("www")
            elif not self.is_ip and "." in self.base and host.endswith("." + self.base):
                flags.append("subdomain")
            else:
                return None
        return tuple(flags)


def _clean(raw: str, base: str) -> str | None:
    text = raw.strip()
    if not text or len(text) > _MAX_TEXT or _SPACE.search(text):
        return None
    try:
        if text.startswith("/"):
            text = urljoin(base, text)
        if not text[:8].lower().startswith(("http://", "https://")):
            return None
        url = normalize_url(text)
        urlsplit(url).port  # noqa: B018 - raises for a malformed port
        return url
    except (ValueError, UnicodeError):
        return None


class _Collector:
    def __init__(self, site: _Site, scope: CrawlScope | None, limit: int,
                 enough: Callable[[str], bool] | None = None):
        self.site, self.scope, self.limit, self.enough = site, scope, limit, enough
        self.entries: dict[str, SitemapEntry] = {}
        self.warnings: list[str] = []
        self.dropped = 0
        self.truncated = False
        self.full = False
        self.foreign = self.invalid = self.outside = 0

    def warn(self, message: str, *, incomplete: bool = True) -> None:
        self.truncated |= incomplete
        if len(self.warnings) < _MAX_WARNINGS:
            self.warnings.append(message)
        else:
            self.dropped += 1

    def add(self, raw: str, base: str, lastmod: str | None, alternates: Sequence[tuple[str, str]]) -> None:
        url = _clean(raw, base)
        if url is None:
            self.invalid += 1
            return
        flags = self.site.flags(url)
        if flags is None:
            self.foreign += 1
            return
        if self.scope is not None and self.scope.reason(url) is not None:
            self.outside += 1
            return
        if url in self.entries:
            return
        if len(self.entries) >= self.limit:
            self.full = True
            self.warn(f"사이트맵 주소가 상한 {self.limit}개를 넘어 나머지는 넣지 않았습니다.")
            raise _Stop
        others = []
        for language, href in alternates:
            other = _clean(href, base)
            if other is not None and self.site.flags(other) is not None:
                others.append((language[:35], other))
        lastmod = (lastmod or "").strip()
        self.entries[url] = SitemapEntry(url, lastmod if 0 < len(lastmod) <= 64 else None, flags, tuple(others))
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
        return SitemapListing(tuple(self.entries.values()), tuple(self.warnings), self.truncated)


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
        self.parser = expat.ParserCreate("utf-8")
        self.parser.buffer_text = True
        self.parser.StartDoctypeDeclHandler = self._doctype
        self.parser.EntityDeclHandler = self._doctype
        self.parser.ExternalEntityRefHandler = self._doctype
        self.parser.StartElementHandler = self._start
        self.parser.EndElementHandler = self._end
        self.parser.CharacterDataHandler = self._data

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
                xml.parser.Parse(text.encode("utf-8"), False)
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
                xml.parser.Parse(_DECLARATION.sub("", text, count=1).encode("utf-8"), False)
        if xml is not None:
            xml.parser.Parse(b"", True)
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
    if flags.get("wrong_encoding") or flags.get("replaced"):
        collector.warn(f"{base}: 문자 인코딩이 선언과 다르거나 깨진 글자가 있습니다.", incomplete=False)
    if xml is not None and xml.too_many_children:
        collector.warn(f"{base}: 하위 사이트맵이 너무 많아 일부만 따라갑니다.")
    return True, xml.children if xml is not None else [], body.size


def _reason(exc: BaseException) -> str:
    return str(exc)[:200] if isinstance(exc, (ValueError, _NotSitemap)) and str(exc) else type(exc).__name__


async def read_sitemaps(
    fetch: Callable[[str], Awaitable[Any]], start_url: str, *, robots_sitemaps: Sequence[str] = (),
    scope: CrawlScope | None = None, limit: int = 100_000, max_files: int = 200,
    max_bytes: int = MAX_FILE_BYTES, concurrency: int = 4, max_total_bytes: int = MAX_TOTAL_BYTES,
    timeout_seconds: float = 300.0, enough: Callable[[str], bool] | None = None,
) -> SitemapListing:
    """Read robots-declared sitemaps, else the first usual location that works, following index files.

    fetch(url) returns an object with .url, .content and .content_type, or raises. The content type
    is not trusted; the bytes decide. max_bytes bounds one file after decompression. enough(url) is
    asked about every listed address; after it returns True, nothing more is read. Raises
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

    def take(url: str, depth: int, task: asyncio.Future[Any], *, quiet: bool) -> tuple[bytes, str] | None:
        """(body, final URL) of a finished or abandoned request; None after a warning."""
        try:
            if task.cancelled():
                raise ValueError("시간 초과")
            response = task.result()
            content = response.content
            if not isinstance(content, (bytes, bytearray)):
                raise ValueError("본문이 없습니다")
            if total >= max_total_bytes:
                raise ValueError("전체 크기 상한")
            return bytes(content), _clean(str(response.url), url) or url
        except Exception as exc:
            if not quiet or depth > 1:
                collector.warn(f"{url}: 사이트맵을 읽지 못했습니다 ({_reason(exc)}).")
            return None

    async def run(queue: deque[tuple[str, int]], *, quiet: bool) -> bool:
        """Read a queue of (url, index depth) breadth first. True if any file was a sitemap.

        Up to `concurrency` files are in flight; they are parsed in queue order, so the result does not depend
        on which answer arrives first. Once the list is full, the rest is abandoned.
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
                if not task.done():
                    await asyncio.wait([task], timeout=max(0.0, deadline - loop.time()))
                    if not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
                window.popleft()
                if success and loop.time() >= deadline + grace:
                    collector.warn("사이트맵 시간 상한에 도달해 남은 파일은 읽지 않았습니다.")
                    queue.clear()
                    break
                answer = take(url, depth, task, quiet=quiet)
                task = None                                  # free each body after parsing
                if answer is None:
                    continue
                content, final = answer
                try:
                    _, children, size = await asyncio.to_thread(
                        _parse, content, final, collector, min(max_bytes, max_total_bytes - total))
                except Exception as exc:
                    if not quiet or depth > 1:
                        collector.warn(f"{url}: 사이트맵을 읽지 못했습니다 ({_reason(exc)}).")
                    continue
                total += size
                success = True
                visited.add(final)
                if children and depth > MAX_INDEX_DEPTH:
                    collector.warn(f"{final}: 색인이 {MAX_INDEX_DEPTH}단계보다 깊어 더 따라가지 않습니다.")
                    continue
                own_host = urlsplit(final).hostname
                for raw in children:
                    child = _clean(raw, final)
                    if child is None or (site.flags(child) is None and urlsplit(child).hostname != own_host):
                        collector.warn("색인의 하위 사이트맵 주소가 올바르지 않거나 다른 사이트라 건너뜁니다.")
                        continue
                    if child in visited:
                        continue             # a loop or a repeated listing
                    if len(visited) >= max_files * 2:
                        collector.warn("사이트맵 파일 수 상한을 넘는 하위 파일은 건너뜁니다.")
                        break
                    visited.add(child)
                    queue.append((child, depth + 1))
        finally:
            for _, _, pending in window:
                pending.cancel()
            await asyncio.gather(*(pending for _, _, pending in window), return_exceptions=True)
        if queue and not collector.full:
            what = "파일 수" if requests >= max_files else "전체 크기" if total >= max_total_bytes else "시간"
            collector.warn(f"사이트맵 {what} 상한에 도달해 남은 파일은 읽지 않았습니다.")
            queue.clear()
        if queue or window:
            collector.truncated = True
        return success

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
    success = await run(declared, quiet=False)
    if not success:
        for path in GUESSES:
            url = _clean(path, start)
            if url is None or url in visited:
                continue
            if requests >= max_files or loop.time() >= deadline:
                collector.warn("상한에 도달해 사이트맵 위치를 모두 확인하지 못했습니다.")
                break
            visited.add(url)
            if await run(deque([(url, 1)]), quiet=True):
                success = True
                break
    if not success:
        collector.warn("사이트맵을 찾지 못했습니다.", incomplete=False)
    return collector.listing()
