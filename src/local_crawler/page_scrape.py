"""One page or document from one address: from the archive if it is there, else fetched, read, described and saved.

`ScrapeRequest` says what is wanted and refuses what does not go together. `PageScrape` takes the steps, in the
order in which they stand here. Getting the response and reading its bytes are the shared steps of `acquire`.
Archive, files, hashes and parsing run in threads; the event loop only passes results on.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from ._capture_io import run_write
from ._parser_workers import run_parser
from .acquire import Acquired, acquire, kind_of, represent
from .admissions import admissions_context
from .archive import _archive_values, _legacy_nature_cache, _require_public
from .bibliography import inject_bibliographic_field
from .browser import JS_SHELL_WARNING
from .crawl_paths import CrawlPaths
from .devdocs import CachedHTMLScopeUnavailable
from .document_base import PdfOptions
from .document_formats import BY_ENGINE, BY_SUFFIX, FORMAT_TEXT, LINK_SUFFIXES as DOCUMENT_SUFFIXES, is_pdf_extraction
from .document_types import attachment_filename
from .documents import MAX_PDF_PAGES, EmptyPDFTextError, document_index, parse_range
from .errors import CrawlerError, error_code
from .network import FetchResult, allow_large_documents, normalize_url, url_in_scope
from .page_source import ParsedPage
from .pdf_reading import BEST_EFFORT, answers, ocr_state, read_document
from .render_contract import RenderDecision, RenderOptions
from .render_decision import decide_render
from .rendered_page import (compare_rendered_vs_static, describe_rendering, flatten, is_final_error,
                            render_options_match, worth_a_second_look)
from .request_policy import RequestPolicy
from .review_registry import annotate_reviewed_page



UNWANTED_FORMAT, OCR_UNAVAILABLE = "unwanted_document_format", "ocr_unavailable"

# ---- What is asked ----

@dataclass
class CrawlCapture:
    """What one crawl read saw, beside the ordinary page dictionary."""
    conditional: dict = field(default_factory=dict)     # etag / last_modified to ask the server about
    finalize: Callable | None = None                    # async (page, capture), before the page is saved
    page: dict | None = None
    status_code: int = 200
    headers: dict = field(default_factory=dict)         # of the first page response
    source_body: bytes | None = None                    # as the server sent it
    document: ParsedPage | None = None                  # the document the text came from, already parsed if it is HTML
    content_type: str = ""                              # of `document`
    final_url: str = ""
    bytes_downloaded: int = 0
    navigated: bool = False                             # an HTML refresh led elsewhere
    screenshot: object = None
    not_modified: bool = False

    async def fetch(self, fetcher, url: str, **options) -> FetchResult:
        if self.conditional:
            options["validators"] = self.conditional
        response = await fetcher.fetch(url, **options)
        self.status_code, self.final_url = response.status_code, response.url
        self.headers = dict(getattr(response, "headers", None) or {})
        self.bytes_downloaded = getattr(response, "downloaded_bytes", None) or len(response.content)
        if response.status_code == 304 and self.conditional:
            self.not_modified = True
            raise NotModified
        self.source_body = response.content
        return response


class NotModified(Exception):
    """A 304: nothing to parse or save."""


@dataclass(frozen=True, slots=True)
class ScrapeRequest:
    url: str
    mode: str                                           # auto, static or dynamic
    ttl_hours: int                                      # how old a saved copy may be
    scope_prefix: str | None = None
    document_only: bool = False
    fallback_title: str | None = None                   # only for a document without a title of its own
    fallback_title_provenance: str | None = None
    fetch_override: Callable[[], Awaitable[FetchResult]] | None = None
    bibliographic_record: dict | None = None
    pages: str | None = None
    chapters: str | None = None
    pdf: PdfOptions = BEST_EFFORT
    deadline: float | None = None                       # time.monotonic; a PDF gives what it has before that
    least_seconds: float = 0.0                          # for the reading, however long the site took to answer
    first_pages: int | None = None                      # of a PDF, when `pages` names none
    refuse: frozenset[str] = frozenset()                # names of document formats that the caller does not want
    include_source_images: bool = False
    crawl_paths: CrawlPaths | None = None
    capture_only_fetcher: object = None                 # a metered fetcher of the caller, who also saves the result
    allow_visual_only: bool = False
    render_options: RenderOptions | None = None
    crawl: CrawlCapture | None = None
    policy: RequestPolicy | None = None                 # holds for every request of this read, the browser's included
    store: bool = True                                  # False: this read leaves nothing behind

    @property
    def dynamic(self) -> bool:
        return self.mode == "dynamic"

    @property
    def needs_html(self) -> bool:
        """Rendering was asked for. A crawl meets documents among pages: there it simply does not apply to them."""
        return self.crawl is None and (self.dynamic or self.render_options is not None)

    def checked_url(self, service) -> str:
        """The normalized address, unless the arguments do not go together."""
        check_ranges(self.pages, self.chapters)
        windowed = self.pages is not None or self.chapters is not None
        capture_only = self.capture_only_fetcher is not None
        if self.allow_visual_only:
            from .visual_source import public_archive_url

            if (not self.document_only or self.mode != "static" or capture_only or self.fetch_override is not None
                    or self.chapters is not None or not service.originals.enabled):
                raise ValueError("allow_visual_only requires a public PDF URL and original retention.")
            public_archive_url(self.url)
        if self.mode not in {"auto", "static", "dynamic"}:
            raise ValueError("mode must be auto, static or dynamic.")
        if self.render_options is not None:
            if not isinstance(self.render_options, RenderOptions):
                raise ValueError("render_options must be a RenderOptions instance.")
            if self.render_options.sign_in is not None or self.render_options.actions or self.render_options.allow_writes:
                raise ValueError("일반 수집에 로그인 상태나 브라우저 작업을 사용할 수 없습니다.")
            if (self.mode == "static" or self.scope_prefix or self.document_only or windowed
                    or self.include_source_images or capture_only or self.allow_visual_only):
                raise ValueError(
                    "렌더링 옵션은 mode=static, 문서/pages, include_source_images, 크롤 범위와 함께 쓸 수 없습니다."
                )
        if self.dynamic or self.render_options is not None:
            service._require_browser_available()
        if self.dynamic and (self.scope_prefix or self.document_only or windowed):
            raise ValueError("mode=dynamic does not support crawl scopes or document-only reads.")
        if not 0 <= self.ttl_hours <= 720:
            raise ValueError("ttl_hours must be between 0 and 720.")
        clean = normalize_url(self.url)
        if self.needs_html and urlsplit(clean).path.lower().endswith(DOCUMENT_SUFFIXES):
            raise ValueError(f"렌더링 및 렌더링 옵션은 문서 파일({FORMAT_TEXT})에 사용할 수 없습니다.")
        if self.scope_prefix and not url_in_scope(clean, self.scope_prefix):
            raise CrawlerError("URL is outside the requested crawl scope.", code="redirect_out_of_scope")
        if self.crawl_paths:
            self.crawl_paths.require(clean)
        if capture_only and (self.mode != "static" or self.fetch_override is not None or self.include_source_images):
            raise ValueError("Capture-only reads require static public fetching.")
        return clean


def check_ranges(pages=None, chapters=None) -> None:
    if pages is not None and chapters is not None:
        raise ValueError("Choose pages or chapters, not both.")
    for value in (pages, chapters):
        if value is not None:
            parse_range(value, 3000)


# ---- How it is read ----

class PageScrape:
    """One read. `page()` answers it; `capture()` alone makes a page that the caller saves."""

    def __init__(self, service, request: ScrapeRequest, extract_html: Callable):
        self.service, self.request, self.extract_html = service, request, extract_html
        self.url = request.checked_url(service)
        self.pages, self.chapters = request.pages, request.chapters
        self.record, self.link_status = service._bibliography_for_url(request.url)
        if self.link_status != "ambiguous_url" and request.bibliographic_record:
            self.record, self.link_status = request.bibliographic_record, "resolved_identifier"
        self.keeps_images = (request.include_source_images and service.originals.enabled and not request.dynamic
                             and request.pages is None and request.store)
        self.got: Acquired | None = None                # the response the page is read from
        self._room = False                              # whether a large document of this read holds its place
        self.policy = {} if request.policy is None else {"policy": request.policy}

    async def page(self) -> dict:
        saved = await self.from_archive()
        if saved is not None:
            return saved
        try:
            page, got = await self.capture()
        except EmptyPDFTextError as exc:
            if not self.request.allow_visual_only:
                raise
            return await self.visual_only({
                "url": self.url, "final_url": self.got.response.url, "fetched_at": self.got.receipt[1].isoformat(),
                "page_count": exc.page_count}, self.got.response)
        if not self.request.store:
            return page
        return await run_write(self.service._save_capture, page, fetched_at=got.receipt[1].timestamp())

    async def capture(self) -> tuple[dict, Acquired]:
        """The page as it is now, complete but for saving it."""
        try:
            return await self._capture()
        finally:
            if self._room:
                self._room = False
                self.service._large_sem.release()

    async def _capture(self) -> tuple[dict, Acquired]:
        page = await (self.read_rendered() if self.request.dynamic else self.read_fetched())
        _require_public(page)
        got, crawl = self.got, self.request.crawl
        self._show_crawl()
        if not page.get("markdown", "").strip():
            warnings = page.get("warnings") or []
            reason = JS_SHELL_WARNING if JS_SHELL_WARNING in warnings else str(warnings[-1]) if warnings else ""
            raise CrawlerError(f"추출할 본문이 없습니다. 빈 문서는 저장하지 않았습니다. {reason}".rstrip(), code="empty")
        await asyncio.to_thread(self.describe, page)
        await self.keep_original(page)
        page = await asyncio.to_thread(self.link_and_name, page)
        if crawl and crawl.finalize:
            await crawl.finalize(page, crawl)
        return got.receipt[0].bind(await asyncio.to_thread(annotate_reviewed_page, page)), got

    def _show_crawl(self) -> None:
        if crawl := self.request.crawl:
            crawl.document, crawl.content_type = self.got.page, self.got.response.content_type
            crawl.final_url, crawl.navigated = self.got.response.url, bool(self.got.navigation)

    # ---- From the archive ----

    async def from_archive(self) -> dict | None:
        request, service = self.request, self.service
        if request.capture_only_fetcher is not None:
            return None
        cached = await asyncio.to_thread(service.archive.get_for_cache, self.url, request.ttl_hours * 3600)
        if not cached:
            return None
        if request.crawl_paths:
            request.crawl_paths.check_cache(cached)
        if request.needs_html and cached.get("engine") in BY_ENGINE:
            raise ValueError("렌더링 및 렌더링 옵션은 HTML 웹 페이지에만 사용할 수 있습니다(문서 미지원).")
        stale = service.archive.stale_html_contract(cached)
        if self.keeps_images and not stale and "original" not in cached and not cached.get("visual_status"):
            # Only upgrade a normal static scrape. Never retry a rejected capture or
            # silently repair a damaged original by replacing the acquisition.
            from .visual_source import static_png_candidate

            if static_png_candidate(cached):
                return None
        self._default_window(cached)
        # A static capture or a browser capture rendered with different options cannot answer.
        if not render_options_match(cached, request.render_options, mode=request.mode,
                                    explicit=request.render_options is not None):
            return None
        if request.allow_visual_only and not is_pdf_extraction(cached):
            raise ValueError("allow_visual_only requires a public PDF URL.")
        if cached.get("engine") in BY_ENGINE:
            self._check_wanted(BY_ENGINE[cached["engine"]].name)
        if request.document_only and cached.get("engine") not in BY_ENGINE:
            raise ValueError(f"URL is not a supported document ({FORMAT_TEXT}).")
        if request.scope_prefix and not url_in_scope(cached.get("final_url", self.url), request.scope_prefix):
            raise CrawlerError("Cached redirect is outside the requested crawl scope.", code="redirect_out_of_scope")
        if _legacy_nature_cache(cached):
            return None
        if stale:
            try:
                page = await run_parser(service._text_sem, service.archive.current_html_source, cached)
            except CachedHTMLScopeUnavailable as exc:
                exc.cached = cached     # for a caller that may show it as what it is, an old extraction
                raise
            return await asyncio.to_thread(service._citation_registry.link, page, self.record, self.link_status)
        if request.allow_visual_only:
            return await self._saved_pdf(cached)
        if self.record or self.link_status == "ambiguous_url" or cached.get("final_url") != self.url:
            cached = await run_write(self._relink)
        return await self._extended(cached)

    async def _extended(self, cached: dict) -> dict | None:
        return await extend_document(self.service, cached, pages=self.pages, chapters=self.chapters,
                                     pdf=self.request.pdf, deadline=self.request.deadline, named=self.request.pages is not None)

    def _default_window(self, cached: dict) -> None:
        """A long document is continued in the windows in which it was saved."""
        if self.pages is not None or self.chapters is not None:
            return
        if is_pdf_extraction(cached) and self.request.first_pages:
            self.pages = f"1-{min(MAX_PDF_PAGES, self.request.first_pages)}"
        elif (is_pdf_extraction(cached) and cached.get("page_count")
                and (cached["page_count"] > 300 or "page_index" in cached or cached.get("page_window"))):
            self.pages = f"1-{min(300, cached['page_count'])}"
        elif cached.get("engine") == "epub" and cached.get("chapter_count"):
            self.chapters = f"1-{min(300, cached['chapter_count'])}"

    def _relink(self) -> dict:
        """Link the latest payload under one writer lock; its timestamp stays."""
        archive = self.service.archive
        with archive._write() as connection:
            row = connection.execute("SELECT payload, fetched_at FROM archive_pages WHERE url = ?",
                                     (self.url,)).fetchone()
            page = json.loads(row["payload"])
            if self.request.crawl_paths:
                self.request.crawl_paths.check_cache(page)
            linked = self.service._citation_registry.link(page, self.record, self.link_status)
            if linked != page and self.request.store:
                archive._store(connection, _archive_values(linked, row["fetched_at"]), False)
        linked["cached"] = True
        return annotate_reviewed_page(linked)

    async def _saved_pdf(self, cached: dict) -> dict | None:
        """The selected pages of a saved PDF, or a visual hint when they hold no text."""
        try:
            page = await self._extended(cached)
        except EmptyPDFTextError as exc:
            if exc.page_count != cached.get("page_count"):
                raise
            return await self.visual_only(cached)
        if page is not None and self.pages:
            # An indexed empty page may have a generated Markdown heading.
            first, last, *_ = parse_range(self.pages, page["page_count"])
            empty = (page.get("quality") or {}).get("empty_text_pages", [])
            if all(number in empty for number in range(first, last + 1)):
                return await self.visual_only(page)
        return page

    async def visual_only(self, capture: dict, response: FetchResult | None = None) -> dict:
        from .pdf_page import visual_only_response

        service = self.service
        return await run_parser(service._document_sem, visual_only_response, service.archive, service.originals,
                                service.settings.max_document_bytes, self.url, capture, self.pages, response=response)

    # ---- From the web ----

    async def fetch(self) -> tuple[Acquired, Callable | None]:
        """The final response, and the reader of the official full-text API if one was asked."""
        request, service = self.request, self.service
        official = article = None
        if request.capture_only_fetcher is None and not request.crawl:
            # A crawl reads websites under robots.txt; it is never rerouted to an official API.
            official, article = service._official_text(self.url)
        # Official-source candidates (Springer OA, OSF, CORE) are fetched by their own module, which adds keys
        # and follows only its documented redirects.
        official = request.fetch_override or official
        fetcher = request.capture_only_fetcher or service.fetcher
        options = self.policy | ({} if request.crawl else {"scope_prefix": request.scope_prefix})

        async def get(address: str, limit: int):
            if address != self.url:
                return await fetcher.fetch(address, max_bytes=limit, **options)
            if official:
                return await official()
            if request.crawl:
                return await request.crawl.fetch(fetcher, address, **options)
            return await fetcher.fetch(address, **options)

        with allow_large_documents(self._room_for_large):
            got = await acquire(self.url, get, max_bytes=service.settings.max_download_bytes, slot=service._text_sem,
                                check=self._check_address, received=lambda: service._receipt(self.url),
                                follow=official is None)
        return got, article

    async def _room_for_large(self) -> int:
        """Few large documents are in memory at once: this one keeps its place until it is read."""
        if not self._room:
            await self.service._large_sem.acquire()
            self._room = True
        return self.service.settings.max_document_bytes

    def _check_address(self, address: str) -> None:
        if self.request.scope_prefix and not url_in_scope(address, self.request.scope_prefix):
            raise CrawlerError("The page led outside the requested crawl scope.", code="redirect_out_of_scope")
        if self.request.crawl_paths:
            self.request.crawl_paths.require(address)

    async def read_fetched(self) -> dict:
        request, service = self.request, self.service
        self.got, article = await self.fetch()
        self._show_crawl()      # a page without text may still have links
        got, error = self.got, None
        self._check_format(got.suffix)
        if got.suffix and BY_SUFFIX[got.suffix[1:]].name == "image" and not (state := await asyncio.to_thread(ocr_state))["ready"]:
            raise CrawlerError(state["reason"], code="unsupported_format", diagnostic=OCR_UNAVAILABLE)
        if got.suffix == ".pdf" and self.pages is None and request.first_pages:
            self.pages = f"1-{min(MAX_PDF_PAGES, request.first_pages)}"
        deadline = request.deadline and max(request.deadline, time.monotonic() + request.least_seconds)
        # Telling XML formats apart reads the whole body.
        kind = await asyncio.to_thread(kind_of, got, article=article)
        if kind != "html" and request.render_options is not None and not request.crawl:
            raise ValueError("렌더링 옵션은 HTML 웹 페이지에만 사용할 수 있습니다(비HTML 응답 미지원).")
        try:
            page = await represent(got, kind, text_slot=service._text_sem, document_slot=service._document_sem,
                                   max_bytes=service.settings.max_document_bytes, article=article,
                                   pages=self.pages, chapters=self.chapters, pdf=request.pdf, deadline=deadline,
                                   extract_html=self.extract_html)
        except ValueError as exc:
            if kind != "html" or not self._may_render or is_final_error(exc):
                raise
            page, error = {"markdown": "", "warnings": [], "engine": "html"}, exc
        if kind == "document":
            page.setdefault("published_at", None)
            page.setdefault("authors", [])
        return await self.maybe_render(page, error) if kind == "html" and self._may_render else page

    def _check_wanted(self, name: str) -> None:
        if name in self.request.refuse:
            raise CrawlerError("요청이 이 파일 형식을 읽지 않도록 했습니다.", code="unsupported_format",
                               diagnostic=UNWANTED_FORMAT)

    def _check_format(self, suffix: str | None) -> None:
        request = self.request
        if suffix:
            self._check_wanted(BY_SUFFIX[suffix[1:]].name)
        if request.allow_visual_only and suffix != ".pdf":
            raise ValueError("allow_visual_only requires a public PDF URL.")
        if request.document_only and not suffix:
            raise ValueError(f"URL is not a supported document ({FORMAT_TEXT}).")
        if self.pages is not None and suffix != ".pdf" or self.chapters is not None and suffix != ".epub":
            raise ValueError("pages requires PDF; chapters requires EPUB.")
        if request.needs_html and suffix:
            raise ValueError("렌더링 옵션은 HTML 웹 페이지에만 사용할 수 있습니다(문서 미지원).")

    # ---- In the browser ----

    @property
    def _may_render(self) -> bool:
        return self.request.mode == "auto" and not self.request.scope_prefix

    async def maybe_render(self, page: dict, error: ValueError | None) -> dict:
        """The static page, or the rendered one where it says more. `error`: why the static page could not be read.

        The browser is never used after an HTTP error, robots refusal or bot challenge: those raise before this
        point. Crawl scopes (bulk crawling) never start a browser.
        """
        service, markdown = self.service, page.get("markdown", "")
        if self.request.render_options is not None:
            service._require_browser_available()
            return await self.read_rendered(static_chars=len(markdown.strip()))
        try:
            decision, short = await run_parser(service._text_sem, self._look_again, markdown)
        except Exception:
            if error is not None:
                raise error from None
            return _warned(page, "동적 렌더링 필요 여부 판별에 실패해 정적 추출을 유지했습니다.")
        available, unavailable = service._browser_available_for_mode()
        short = short and available
        if error is not None and not (decision.render and decision.strong or short):
            raise error
        if not decision.render and not short:
            return page
        if not available:
            if not decision.strong:
                reasons = ", ".join(decision.reasons[:6])
                return _warned(page, "정적 추출에 약한 JS 렌더링 단서" + (f"({reasons})" if reasons else "")
                               + "가 있으나 자동 재시도하지 않았습니다. 필요하면 mode=dynamic을 사용하세요.")
            notes = [JS_SHELL_WARNING]
            if service.settings.browser_mode == "auto" and unavailable:
                notes.insert(0, unavailable)
            if error is not None:
                raise CrawlerError(f"{error} ({' '.join(notes)})", code=error_code(error)) from error
            return _warned(page, *notes)
        static = self.got
        try:
            async with asyncio.timeout(None if error is not None or decision.strong else self._time_to_render()) as limit:
                candidate = await self.read_rendered(static_chars=len(markdown.strip()), decision=decision)
                accepted, _, note = await asyncio.to_thread(compare_rendered_vs_static, page, candidate)
            if accepted:
                return candidate
        except TimeoutError:
            if not limit.expired():
                raise
            note = "시간이 모자라 브라우저 렌더링을 마치지 못했고 정적 추출을 유지했습니다."
        except ValueError as exc:
            if not markdown.strip() and error_code(exc) in ("challenge", "login_required"):
                raise                                   # this is why there is no text, not that the page is empty
            note = f"브라우저 렌더링 재시도에 실패해 정적 추출을 유지했습니다: {exc}"
        self.got = static
        if error is not None:
            raise CrawlerError(f"{error} ({note})", code=error_code(error)) from error
        page["rendering"] = "static"
        return _warned(page, note)

    def _time_to_render(self) -> float | None:
        """For the caller who gave the whole read a time limit: rendering must not cost the text that is already here."""
        if self.request.crawl is None or self.request.deadline is None:
            return None
        left = self.request.deadline - time.monotonic()
        return left - min(3.0, 0.2 * left)

    def _look_again(self, markdown: str) -> tuple[RenderDecision, bool]:
        response = self.got.response
        decision = decide_render(response.content, markdown, url=response.url, content_type=response.content_type,
                                 page=self.got.page)
        return decision, worth_a_second_look(response.content, markdown, decision.reasons)

    async def read_rendered(self, *, static_chars: int | None = None, decision: RenderDecision | None = None) -> dict:
        """The page as the browser shows it. It becomes the response that is described and saved."""
        request, service, crawl = self.request, self.service, self.request.crawl
        if request.dynamic and crawl and crawl.conditional:
            await crawl.fetch(service.fetcher, self.url, **self.policy)
        rendered = await service.browser.render(self.url, request.render_options, **self.policy)
        if getattr(rendered, "sign_in", None) is not None:
            raise CrawlerError("로그인한 페이지는 일반 수집에 사용할 수 없습니다.", code="login_required")
        receipt = service._receipt(self.url)
        if crawl:
            crawl.screenshot = getattr(rendered, "screenshot", None)
            crawl.bytes_downloaded += rendered.bytes_received
        flattened, body = await run_parser(service._text_sem, flatten, rendered)
        if len(body) > service.settings.max_download_bytes:
            raise CrawlerError("렌더링된 HTML이 크기 한도를 넘습니다.", code="too_large")
        if request.dynamic and crawl:
            crawl.source_body = body
        got = Acquired(FetchResult(rendered.final_url, body, "text/html", 200), receipt,
                       self.got.navigation if self.got else [], None, "text/html", 0,
                       ParsedPage(body, rendered.final_url))
        page = await represent(got, "html", text_slot=service._text_sem, document_slot=service._document_sem,
                               max_bytes=service.settings.max_download_bytes, extract_html=self.extract_html)
        self.got = got
        return describe_rendering(page, rendered, flattened, options=request.render_options,
                                  static_chars=static_chars, decision=decision)

    # ---- What is known about it ----

    def describe(self, page: dict) -> None:
        got = self.got
        page.update(url=self.url, final_url=got.response.url, cached=False, fetched_at=got.receipt[1].isoformat())
        if (context := admissions_context(page, got.response.url)) is not None:
            page["admissions_context"] = context
        if got.navigation:
            page["navigation"] = got.navigation

    async def keep_original(self, page: dict) -> None:
        """The bytes of a document, and of a page whose embedded pictures were asked for."""
        got = self.got
        if got.suffix:
            if self.request.capture_only_fetcher is None and self.request.store:
                await asyncio.to_thread(self._save_original, page, got.suffix)
            return
        if not (self.keeps_images and page.get("embedded_images")):
            return
        from .visual_source import supports_png_capture

        if not await run_parser(self.service._text_sem, supports_png_capture, page, got.response):
            page["visual_status"] = "visual_unavailable"
            return
        try:
            await asyncio.to_thread(self._save_original, page, ".bin")
        except OSError:
            raise CrawlerError("Could not preserve the HTML original for image verification.",
                               code="unsupported") from None
        page["representation"] = "html-extracted"
        page["devdocs"] = {
            "representation": page["representation"], "retrieved_at": page["fetched_at"],
            "response_url": got.response.url, "canonical_url": got.response.url,
            "raw_sha256": page["original"]["sha256"],
            "content_sha256": await asyncio.to_thread(_text_sha256, page["markdown"]),
            "anchors": {}, "version_label": {"kind": "unknown", "value": None},
        }

    def _save_original(self, page: dict, suffix: str) -> None:
        save_original(self.service.originals, page, self.got, suffix)

    def link_and_name(self, page: dict) -> dict:
        """The bibliography of a preceding search, and a title for a page that has none."""
        request, headers = self.request, self.got.response.headers
        own_title = page.get("title")
        page = self.service._citation_registry.link(page, self.record, self.link_status)
        title, fallback, provenance = page.get("title"), request.fallback_title, request.fallback_title_provenance
        if fallback and title == fallback and not own_title and isinstance(page.get("title_provenance"), dict):
            # Keep the machine-readable source used for later withdrawal.
            page["title_provenance"]["description"] = provenance
        if title:
            return page
        if fallback and page.get("bibliographic_link", {}).get("status") not in {"identity_conflict", "ambiguous_url"}:
            inject_bibliographic_field(page, "title", fallback, provenance)
            return page
        final_url, attachment = self.got.response.url, attachment_filename(headers)
        page["title"] = attachment or Path(urlsplit(final_url).path).name or final_url
        page["title_provenance"] = "content_disposition_filename_hint" if attachment else "url_filename_fallback"
        return page


def _warned(page: dict, *notes: str) -> dict:
    page["warnings"] = list(dict.fromkeys([*page.get("warnings", []), *notes]))
    return page


def _text_sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


# ---- Writing ----

def save_original(originals, page: dict, got: Acquired, suffix: str) -> None:
    response = got.response
    page["original"] = originals.save(
        response.content, suffix, url=page["url"], final_url=response.url, mime=response.content_type,
        fetched_at=got.receipt[1].timestamp(), headers=response.headers)


async def extend_document(service, cached: dict, *, pages: str | None = None, chapters: str | None = None,
                          pdf: PdfOptions = BEST_EFFORT, deadline: float | None = None, named: bool = True) -> dict | None:
    """Return a stored window, extract from a verified original, or None: it has to be fetched again.

    `named`: the caller chose these pages, so OCR goes on with those that it could not read before.
    """
    if pages is None and chapters is None:
        if not is_pdf_extraction(cached) or await asyncio.to_thread(answers, cached, pdf, None):
            return cached
        if not cached.get("page_count"):
            return None
        pages, named = f"1-{min(MAX_PDF_PAGES, cached['page_count'])}", False
    count, suffix = ("page_count", ".pdf") if pages is not None else ("chapter_count", ".epub")
    if BY_ENGINE.get(cached.get("engine")) is not BY_SUFFIX[suffix[1:]]:
        raise ValueError("pages requires PDF; chapters requires EPUB.")
    first, last, _, _ = parse_range(pages if pages is not None else chapters, cached[count])
    index, wanted = document_index(cached, chapters=chapters is not None), range(first, last + 1)
    if all(str(number) in index for number in wanted):
        if chapters is not None or await asyncio.to_thread(answers, cached, pdf, wanted if named else None):
            return cached
    try:
        data = await asyncio.to_thread(service.originals.read, cached.get("original"))
    except (ValueError, OSError):
        data = None
    if data is None:
        return None
    parsed = await read_document(service._document_sem, data, suffix, pdf=pdf, deadline=deadline,
                                 max_input_bytes=service.settings.max_document_bytes, pages=pages, chapters=chapters)
    return await run_write(_merge_window, service.archive, cached, parsed)


def _merge_window(archive, cached: dict, parsed: dict) -> dict:
    # How the pages of this window were read says the parser alone; the archive joins it with the other pages.
    page = {key: copy.deepcopy(value) for key, value in cached.items() if key not in {"ocr", "pdf_modes"}}
    # Same bytes: preserve established bibliography when the parser has no
    # intrinsic value, including its injection/withdrawal provenance.
    keep = set()
    for name, provenance in (("title", "title_provenance"), ("authors", "author_provenance"),
                             ("published_at", "date_provenance")):
        if not parsed.get(name) and cached.get(name):
            keep.update((name, provenance))
    page.update({key: value for key, value in parsed.items() if key not in keep})
    page.update(cached=True, reprocessed_at=datetime.now(timezone.utc).isoformat())
    merged = annotate_reviewed_page(archive.merge_document_window(page))
    merged["cached"] = True
    return merged
