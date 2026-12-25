"""One way from an address to its final response, and one way from a response to a page.

`acquire` follows the immediate refreshes of a page, which are navigation like a redirect. `represent` reads the bytes
with the reader that fits them. Neither knows the archive, the browser or who is asking; what differs between callers
comes in as a function: `get` makes one request with the caller's own scope, policy and budget.
"""

from __future__ import annotations

import inspect
import re
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass

from trafilatura.utils import decode_file

from ._parser_workers import run_parser
from .docc import is_docc_url, parse_docc
from .document_types import document_suffix, reject_unsupported_binary
from .document_base import DocumentParseError, PdfOptions
from .document_formats import MIME_NAMES
from .errors import CrawlerError
from .extraction import extract_html_page
from .heritage_api import is_heritage_record_url, parse_heritage_record
from .html_encoding import declared_codec, html_options
from .jats import detect_xml_feed_kind, extract_jats, is_article_xml
from .markdown_source import parse_markdown_source
from .network import FetchResult, require_complete_result
from .page_source import ParsedPage
from .pdf_reading import TEXT_ONLY, read_document
from .pmc_fulltext import extract_pmc_efetch
from .site_navigation import immediate_hop
from .source_public_text import extract_official_plain_text
from .source_text import parse_source_text, source_language

MAX_REFRESHES = 3
_HTML = frozenset(("text/html", "application/xhtml+xml"))
_MARKDOWN = frozenset(("text/markdown", "text/x-markdown"))
_XML = frozenset(("application/xml", "text/xml", "application/jats+xml"))
_CHARSET = re.compile(r"charset\s*=\s*[\"']?([\w.:-]{1,40})", re.I)


@dataclass(slots=True)
class Acquired:
    """The final response for one address, and how it was reached."""

    response: FetchResult
    receipt: object                 # what `received()` said when this response arrived, before it waited for a parser
    navigation: list[dict]          # the refreshes that were followed: {"from", "to", "source"}
    suffix: str | None              # ".pdf", ".docx", … when the bytes are a document
    mime: str                       # lower case, without parameters
    remaining: int                  # bytes left of the allowance for this page
    page: ParsedPage                # decoded and parsed at most once, by the first reader that asks

    @property
    def is_html(self) -> bool:
        return self.suffix is None and self.mime in _HTML


async def acquire(url: str, get: Callable[[str, int], Awaitable[FetchResult]], *, max_bytes: int, slot,
                  check: Callable[[str], None] | None = None, received: Callable[[], object] = lambda: None,
                  seen: Iterable[str] = (), follow: bool = True) -> Acquired:
    """The response for `url` after at most three immediate refreshes, all under one allowance of bytes.

    `get(address, limit)` makes one request; every refresh is a fresh one, with robots.txt, address and redirect checks.
    `check(address)` refuses what this caller may not read. It sees every refresh target and every final address.
    An address in `seen` counts as visited: coming back to it is a loop. The answer of an official API is final:
    with follow=False its text is never searched for a refresh.
    """
    visited, navigation, used, target = {url, *seen}, [], 0, url
    while True:
        if used >= max_bytes:
            raise CrawlerError("HTML refresh aggregate download limit; no page was saved.", code="too_large")
        response = as_fetch_result(await get(target, max_bytes - used))
        receipt = received()
        if check:
            check(response.url)
        content, mime = response.content, response.content_type.split(";", 1)[0].strip().lower()
        reject_unsupported_binary(content, response.content_type, response.url, response.headers)
        used += response.download_charge_bytes or response.downloaded_bytes or len(content)
        if navigation:
            if response.url != target and response.url in visited:
                raise CrawlerError("HTML refresh loop; no page was saved.", code="redirect_error")
            if used > max_bytes:
                raise CrawlerError("HTML refresh aggregate download limit; no page was saved.", code="too_large")
        visited.add(response.url)
        got = Acquired(response, receipt, navigation,
                       document_suffix(response.url, response.content_type, content, response.headers), mime,
                       max_bytes - used, ParsedPage(content, response.url, response.content_type))
        if not (follow and got.is_html):
            return got
        hop = await run_parser(slot, immediate_hop, content, response.url,
                               content_type=response.content_type, page=got.page, size=len(content))
        if hop is None:
            return got
        onward = hop["url"]
        if len(navigation) == MAX_REFRESHES:
            raise CrawlerError("HTML refresh hop limit; no page was saved.", code="redirect_error")
        if onward in visited:
            raise CrawlerError("HTML refresh loop; no page was saved.", code="redirect_error")
        if check:
            check(onward)
        navigation.append({"from": response.url, "to": onward, "source": hop["source"]})
        visited.add(onward)
        target = onward


def as_fetch_result(value) -> FetchResult:
    """A complete response. Injected fetchers may leave out the optional fields."""
    require_complete_result(value, None)
    if isinstance(value, FetchResult):
        return value
    return FetchResult(value.url, value.content, value.content_type, value.status_code,
                       getattr(value, "headers", None) or {}, getattr(value, "downloaded_bytes", None),
                       getattr(value, "download_charge_bytes", None))


# ---- From bytes to a page ----

def kind_of(got: Acquired, *, article: Callable | None = None, markdown_hint: bool = False) -> str:
    """Which reader fits: document, heritage, docc, markdown, article, feed, source, text or html.

    `article` is the reader of an official full-text API that was asked. `markdown_hint` says that something besides
    the type marks plain text as Markdown, such as an address ending in .md.
    """
    url, mime = got.response.url, got.mime
    if got.suffix:
        return "document"
    if is_heritage_record_url(url):
        return "heritage"
    if is_docc_url(url):
        return "docc"
    if mime in _MARKDOWN or mime == "text/plain" and markdown_hint:
        return "markdown"
    if article is extract_pmc_efetch or article and mime not in {*_HTML, "text/plain"}:
        return "article"
    if mime in _XML:
        if detect_xml_feed_kind(got.response.content) is not None:
            return "feed"
        return "article" if is_article_xml(got.response.content) else "source"
    if mime in _HTML or not mime:
        return "html"
    if mime == "text/plain":
        return "text"
    if source_language(mime) is not None:
        return "source"
    if mime in MIME_NAMES:       # not that document by its bytes, else it would have a suffix: a page served as one
        return "html"
    raise CrawlerError(f"Unsupported content type: {mime}", code="unsupported_format")


async def represent(got: Acquired, kind: str, *, text_slot, document_slot, max_bytes: int, article: Callable | None = None,
                    pages: str | None = None, chapters: str | None = None, pdf: PdfOptions = TEXT_ONLY,
                    deadline: float | None = None, extract_html: Callable = extract_html_page) -> dict:
    """The page record that the reader for `kind` makes of the bytes. The record is the caller's to complete.

    `deadline` (time.monotonic) bounds the reading of a document.
    """
    size = len(got.response.content)
    if kind == "document":
        try:
            return await read_document(document_slot, got.response.content, got.suffix, max_input_bytes=max_bytes,
                                       pages=pages, chapters=chapters, pdf=pdf, deadline=deadline)
        except DocumentParseError as exc:
            if exc.code != "not_a_table":
                raise
            kind = "source"      # an address ending in .csv whose text has no columns
    if kind == "html":
        return await run_parser(text_slot, _read_html, got, extract_html, size=size)
    if kind == "article":
        return await run_parser(text_slot, _read_article, got, article or extract_jats, size=size)
    return await run_parser(text_slot, _READERS[kind], got, size=size)


def _read_html(got: Acquired, extract: Callable) -> dict:
    options = html_options(extract, got.response.content_type)
    if "page" in inspect.signature(extract).parameters:
        options["page"] = got.page
    return extract(got.response.content, got.response.url, **options)


def _read_article(got: Acquired, parse: Callable) -> dict:
    page = parse(got.response.content, got.response.url)
    if not page.get("full_text"):
        raise CrawlerError("This XML contains metadata or an abstract, not a full article body.", code="empty")
    return page


def _read_docc(got: Acquired) -> dict:
    page = parse_docc(got.response.content, got.response.url)
    links = page.get("links", [])
    page.update(source_links=links, links=[row["url"] for row in links], representation="docc-json-extracted")
    return page


def _refuse_feed(got: Acquired) -> dict:
    kind = detect_xml_feed_kind(got.response.content)
    raise CrawlerError(f"this XML is an {kind.upper()} feed, not a JATS article.", code="unsupported_format",
                       diagnostic=f"unsupported_document_format:{kind}_feed")


def _read_text(got: Acquired) -> dict:
    page = extract_official_plain_text(got.response.content, got.response.url)
    return page or {
        "title": None, "authors": [], "published_at": None, "markdown": _decode_text(got.response),
        "engine": "plain-text", "representation": "text-original", "content_kind": "plain_text", "links": [],
        "quality": {"status": "extracted", "text_fidelity_verified": False, "source_completeness_verified": False,
                    "encoding_inferred": True},
        "warnings": ["Plain text was decoded without inferring author, publication date or claim validity."]}


def _decode_text(response: FetchResult) -> str:
    """By the charset the server declares, else UTF-8, else the best guess."""
    declared = _CHARSET.search(response.content_type)
    for name in (declared_codec(declared[1]) if declared else None, "utf-8-sig"):
        try:
            if name:
                return response.content.decode(name)
        except UnicodeError:
            continue
    return decode_file(response.content)


def _read_source(got: Acquired) -> dict:
    return parse_source_text(got.response.content, got.response.content_type, got.response.url)


_READERS: dict[str, Callable[[Acquired], dict]] = {
    "heritage": lambda got: parse_heritage_record(got.response.content, got.response.url),
    "docc": _read_docc,
    "markdown": lambda got: parse_markdown_source(got.response.content, got.response.content_type, got.response.url),
    "feed": _refuse_feed,
    "source": _read_source,
    "text": _read_text,
}
