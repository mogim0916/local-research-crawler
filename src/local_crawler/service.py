"""Shared application logic. MCP decorators never wrap internal calls."""

from __future__ import annotations

import asyncio
import heapq
import importlib
import re
import time
from itertools import zip_longest
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from defusedxml import ElementTree
from trafilatura.utils import decode_file

from .archive import Archive
from .citations_export import CitationExporter
from .browser import (AUTO_MIN_GAIN_CHARS, BrowserRenderer, JS_SHELL_WARNING, RenderedPage,
                      annotate_rendered_page, js_shell_candidate)
from .config import MIB, Settings
from .documents import parse_document_bytes, parse_page_spec, resolve_page_window
from .longdoc import (ARCHIVE_MAX_DOC_CHARS, RawCache, covers, merge_window, page_chunks, sha256_hex,
                      stored_ranges, window_view)
from .extraction import extract_html_page as _html_page
from .network import FetchResult, SafeFetcher, normalize_url, url_in_scope
from .news import NewsSearch
from .news_monitor import NewsMonitor
from .primary_sources import PrimarySources, internet_archive_item
from .research import ArxivSearch
from .scholarly import ScholarlySearch, normalize_identifier
from .jats import extract_jats
from .discovery import WebDiscovery
from .filings import SecFilings
from .pmc_fulltext import (pmc_fulltext_url, pmcid_from_fulltext_url,
                           fetch_pmc_fulltext, extract_pmc_efetch, normalize_pmcid,
                           europepmc_fulltext_url, pmc_html_url, pmc_dataset_list_url,
                           pmc_dataset_versions, pmc_dataset_object_url)
from .scholarly_landing import assess_fulltext_body
from .public_documents import WorldBankDocuments, FederalRegister
from .source_public_text import extract_official_plain_text
from .sources import list_sources
from .review_registry import annotate_reviewed_page
from .response_projection import project_archive_response


def _document_suffix(url: str, content_type: str, content: bytes) -> str | None:
    mime = content_type.split(";", 1)[0].lower()
    if content.startswith(b"%PDF-") or (mime == "application/pdf" and not _html_body("", content)):
        return ".pdf"
    if mime == "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
        return ".docx"
    # An EPUB's first ZIP entry is the uncompressed "mimetype" file.
    if mime == "application/epub+zip" or content[30:58] == b"mimetypeapplication/epub+zip":
        return ".epub"
    suffix = Path(urlsplit(url).path).suffix.lower()
    if suffix not in {".pdf", ".docx", ".epub"} or _html_body(mime, content):
        # A ".pdf" URL that answers with HTML (a viewer, landing or bot-check page) is read as HTML.
        return None
    return suffix


def _html_body(mime: str, content: bytes) -> bool:
    head = content[:1024].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    return mime in {"text/html", "application/xhtml+xml"} or head.startswith((b"<!doctype html", b"<html"))


def _named_document(url: str) -> str | None:
    """The document type a URL's file name promises ("pdf", "docx", "epub"), if any."""
    suffix = Path(urlsplit(url).path).suffix.lower()
    return suffix[1:] if suffix in {".pdf", ".docx", ".epub"} else None


_PAGES_IGNORED = "pages applies only to PDF documents; this source is not a PDF, so the whole text was read."
_ARCHIVE_REASONS = {
    "source_changed": "The PDF at this URL differs from the stored windows (different SHA-256), so this "
                      "window was not merged. Read with ttl_hours=0 to replace the stored capture.",
    "source_unverified": "A recent capture of this URL has no source digest to compare, so this window was "
                         "not merged. Read with ttl_hours=0 to replace the stored capture.",
    "archive_doc_limit": "The merged document would exceed the archive's per-document size limit; "
                         "this window was returned but not archived.",
    "archive_conflict": "Another read changed this archive record at the same time; this window was "
                        "returned but not archived. Read it again to store it.",
}


def _page_fields(page: dict) -> dict:
    """Page-window position of a PDF read, repeated at the top of read_paper results."""
    if page.get("engine") != "pypdf" or not page.get("page_window"):
        return {}
    return {key: page[key] for key in ("page_count", "page_window", "next_pages") if key in page}


def _pages_ignored(page: dict) -> dict:
    page = dict(page)
    page["warnings"] = list(dict.fromkeys([*page.get("warnings", []), _PAGES_IGNORED]))
    return page


def _window_result(page: dict, archived: bool, reason: str | None, record: dict | None) -> dict:
    """A freshly read window plus where it stands in the archive."""
    result = dict(page)
    status = {"archived": archived}
    if reason:
        status["reason"] = reason
        result["warnings"] = [*page.get("warnings", []), _ARCHIVE_REASONS[reason]]
    if record:
        status.update(stored_pages=record.get("stored_pages"),
                      next_unread_pages=record.get("next_pages"))
    result["archive"] = status
    return result


def _bounded_page(page: dict, max_chars: int = 60000) -> dict:
    result = {k: v for k, v in page.items() if k != "links"}
    text = result.get("markdown", "")
    result.update(markdown=text[:max_chars], content_chars=len(text), truncated=len(text) > max_chars)
    return result


_EUROPE_PMC_FULLTEXT = re.compile(
    r"https://www\.ebi\.ac\.uk/europepmc/webservices/rest/PMC[1-9][0-9]*/fullTextXML")


def is_official_api_scope(url: str) -> str | None:
    """Return the documented official API prefix that ``url`` falls under, else None.

    Only an in-code allowlist qualifies: the Europe PMC full-text API plus the prefixes in
    ``fulltext_sources.OFFICIAL_API_SCOPES`` (https only). Such a URL is read as an API
    (robots exemption limited to that prefix); user input never adds a scope.
    """
    if not isinstance(url, str):
        return None
    if _EUROPE_PMC_FULLTEXT.fullmatch(url):
        return url
    module = _fulltext_sources_module()
    scopes = getattr(module, "OFFICIAL_API_SCOPES", ()) or ()
    for prefix in scopes.values() if isinstance(scopes, dict) else scopes:
        if (isinstance(prefix, str) and prefix.startswith("https://") and url.startswith("https://")
                and url_in_scope(url, prefix)):
            return prefix
    return None


def _official_jats_scope(url: str) -> str | None:  # kept for existing callers
    return url if _EUROPE_PMC_FULLTEXT.fullmatch(url) else None


def _fulltext_sources_module():
    """W3b's official-API candidate module, if present (optional import)."""
    try:
        return importlib.import_module(".fulltext_sources", __package__)
    except ImportError:
        return None


# --- read_paper candidate policy -------------------------------------------------------------
# Up to six distinct candidates are attempted, never past a wall-clock budget. Time spent waiting
# for robots.txt Crawl-delay is bounded by SafeFetcher and is not given an allowance of its own;
# the budget is only checked between attempts, so one slow fetch can overrun it by its own limit.
READ_MAX_ATTEMPTS = 6
READ_BUDGET_SECONDS = 75.0
# Asking an official-source module for extra candidates must not stall reading.
OFFICIAL_CANDIDATES_TIMEOUT_SECONDS = 20.0

_TIER_REQUESTED, _TIER_OFFICIAL, _TIER_REPOSITORY, _TIER_PUBLISHER_PDF = -1, 0, 1, 2
_TIER_HTML, _TIER_LANDING = 3, 4
_TIER_NAMES = {-1: "requested", 0: "official_api", 1: "repository_pdf", 2: "publisher_pdf",
               3: "html", 4: "doi_landing"}
_DOI_HOSTS = {"doi.org", "dx.doi.org", "www.doi.org"}
_REPOSITORY_HOST_PARTS = (
    "arxiv.org", "rxiv.org", "osf.io", "zenodo.org", "hal.science", "hal.archives-ouvertes.fr",
    "europepmc.org", "ncbi.nlm.nih.gov", "files.eric.ed.gov", "core.ac.uk", "figshare.com",
    "repositor", "dspace", "eprints", "escholarship", "scholarworks", "digitalcommons", "ssoar.info",
    "hdl.handle.net", "oapen.org", "opus.", "pure.", "archive.org", "philarchive.org", "pmc-oa-opendata",
)
_BLOCKED_STATUSES = {401, 403, 429}
_VERSION_RANK = {"publishedversion": 0, "acceptedversion": 1, "submittedversion": 2}


def _canonical_http_url(url: str) -> str:
    """normalize_url plus https for DOI hosts (doi.org only, never dx.doi.org over http)."""
    clean = normalize_url(url)
    parts = urlsplit(clean)
    if (parts.hostname or "").lower() in _DOI_HOSTS:
        clean = urlunsplit(("https", "doi.org", parts.path, parts.query, ""))
    return clean


def _dedupe_key(url: str) -> str:
    """Scheme-insensitive key so http/https twins and arXiv .pdf/versionless forms collapse."""
    parts = urlsplit(_canonical_http_url(url))
    host = (parts.hostname or "").lower()
    path = parts.path.rstrip("/")
    if host.endswith("arxiv.org") and path.startswith("/pdf/"):
        path = re.sub(r"\.pdf$", "", path)
        path = re.sub(r"v[0-9]+$", "", path)
    return f"{host}{path}?{parts.query}"


def _url_variants(url: str) -> list[str]:
    """DOI links always use https://doi.org; other http URLs try https first, then http once."""
    clean = _canonical_http_url(url)
    parts = urlsplit(clean)
    if parts.scheme == "http" and (parts.hostname or "").lower() not in _DOI_HOSTS:
        upgraded = urlunsplit(("https", parts.netloc.removesuffix(":80"), parts.path, parts.query, ""))
        return [normalize_url(upgraded), clean]
    return [clean]


def _arxiv_pdf_from_abs(url: str) -> str:
    parts = urlsplit(url)
    if (parts.hostname or "").lower() in {"arxiv.org", "www.arxiv.org"} and parts.path.startswith("/abs/"):
        return urlunsplit(("https", "arxiv.org", "/pdf/" + parts.path[5:], "", ""))
    return url


def _is_repository_host(host: str) -> bool:
    return any(part in host for part in _REPOSITORY_HOST_PARTS)


def _classify_candidate(url: str, fmt: str, *, api_scope: str | None = None,
                        host_type: str | None = None) -> int:
    """Tier: official structured API < repository PDF < publisher PDF < HTML < DOI landing page."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    fmt = (fmt or "").lower()
    if api_scope or fmt in {"jats", "jats_xml"}:
        return _TIER_OFFICIAL
    if host in _DOI_HOSTS:
        return _TIER_LANDING
    is_pdf = fmt == "pdf" or parts.path.lower().endswith(".pdf") or (
        host.endswith("arxiv.org") and parts.path.startswith("/pdf/"))
    if is_pdf:
        return _TIER_REPOSITORY if (host_type == "repository" or _is_repository_host(host)) \
            else _TIER_PUBLISHER_PDF
    return _TIER_HTML


def _candidate(url: str, fmt: str, *, paper=None, route: str, tier: int | None = None, sub: int = 0,
               access: str | None = None, license_name=None, version: str | None = None,
               host_type: str | None = None, official: dict | None = None) -> dict | None:
    """Candidate record. Official-API status comes only from our own allowlist, never from the caller."""
    try:
        clean = _canonical_http_url(_arxiv_pdf_from_abs(normalize_url(url)))
    except ValueError:
        return None
    if urlsplit(clean).scheme not in {"http", "https"}:
        return None
    legacy = re.fullmatch(r"https://(?:www\.)?ncbi\.nlm\.nih\.gov/pmc/articles/(?:PMC)?([1-9][0-9]{0,11})/?", clean)
    if legacy:
        # The legacy NCBI path is disallowed by robots.txt; the same article lives on the PMC host.
        clean = pmc_html_url(legacy[1])
    scope = is_official_api_scope(clean)
    if fmt == "pdf" or urlsplit(clean).path.lower().endswith(".pdf"):
        fmt = "pdf"
    return {"url": clean, "format": fmt or "unknown", "paper": paper, "route": route, "sub": sub,
            "official": official,
            "tier": _classify_candidate(clean, fmt, api_scope=scope, host_type=host_type)
            if tier is None else tier,
            "open": access == "open", "licensed": bool(license_name),
            "version_rank": _VERSION_RANK.get((version or "").lower(), 3)}


def _candidate_order(candidate: dict, position: int) -> tuple:
    return (candidate["tier"], candidate["sub"], not candidate["open"], not candidate["licensed"],
            candidate["version_rank"], position)


def _pmc_routes(pmcid: str, paper=None) -> list[dict]:
    """Official PMC routes in the order tried: EFetch, Europe PMC, PMC datasets, then article HTML."""
    pmcid = normalize_pmcid(pmcid)
    europe = europepmc_fulltext_url(pmcid)
    found = [
        _candidate(pmc_fulltext_url(pmcid), "jats", paper=paper, route="pmc_efetch", sub=0),
        _candidate(europe, "jats", paper=paper, route="europepmc_fulltext", sub=1),
        _candidate(pmc_dataset_list_url(pmcid), "jats", paper=paper, route="pmc_dataset", sub=2),
        _candidate(pmc_html_url(pmcid), "html", paper=paper, route="pmc_html", sub=-1),
    ]
    found[2]["pmcid"] = pmcid
    found[2]["expand"] = "pmc_dataset"
    return [item for item in found if item]


class _OfficialFetchError(ValueError):
    """Sanitized failure of an official-source fetch (no URL, key or upstream text)."""

    def __init__(self, code: str, status_code: int | None = None):
        super().__init__(f"Official source request failed ({code}).")
        self.code, self.status_code, self.url = code, status_code, ""


_OFFICIAL_BLOCK_CODES = {"forbidden", "unauthorized", "rate_limited", "invalid_key"}


def _failure_reason(exc: BaseException) -> str:
    if isinstance(exc, _OfficialFetchError):
        return "blocked" if exc.code in _OFFICIAL_BLOCK_CODES else exc.code
    text = str(exc).lower()
    code = getattr(exc, "status_code", None)
    if "robots" in text and code is None:
        return "robots_disallowed" if "disallow" in text else "robots_unavailable"
    if code in _BLOCKED_STATUSES or re.search(r"http (401|403|429)\b", text) \
            or "bot challenge" in text or "access-denied" in text or "verification page" in text:
        return "blocked"
    if code in {404, 410} or re.search(r"http (404|410)\b", text):
        return "not_found"
    if "time limit" in text or "timed out" in text or "pacing" in text:
        return "timeout"
    if "metadata or an abstract" in text or "no full article body" in text:
        return "no_body_in_source"
    return "unavailable"


def _monotonic() -> float:
    return time.monotonic()


def _attempt_summary(attempts: list[dict]) -> str:
    counts: dict[str, int] = {}
    for attempt in attempts:
        label = attempt.get("reason") or attempt.get("status")
        counts[label] = counts.get(label, 0) + 1
    return ", ".join(f"{count} {label}" for label, count in counts.items())


class CrawlerService:
    def __init__(self, settings: Settings, *, allow_local_files: bool = True, fetcher=None,
                 browser_driver_factory=None, ocr_engine=None):
        self.settings = settings
        # Optional OCR (CRAWLER_OCR=on); created on first use. Tests may inject an engine.
        self._ocr_engine = ocr_engine
        self._ocr_error: str | None = None
        self.allow_local_files = allow_local_files
        self.archive = Archive(settings.db_path)
        self.fetcher = fetcher or SafeFetcher(max_bytes=settings.max_download_bytes,
                                              concurrency=6 if settings.profile == "lite" else 12,
                                              sec_contact_email=settings.sec_contact_email,
                                              operator_contact=settings.crawler_contact,
                                              pdf_max_bytes=settings.max_pdf_download_bytes)
        # Long PDFs: bytes kept between page windows (a regenerable cache, not evidence).
        self.raw_cache = RawCache(settings.raw_cache_path, settings.raw_cache_mb * MIB,
                                  settings.raw_cache_ttl_hours * 3600)
        self._window_lock = asyncio.Lock()
        # Separate gates: a slow PDF/DOCX parse must not stall HTML/XML/text extraction.
        self._document_sem = asyncio.Semaphore(1)
        self._text_sem = asyncio.Semaphore(1)
        # Optional headless Chromium (off unless CRAWLER_BROWSER=on); started lazily on first use.
        self.browser = BrowserRenderer(settings, self.fetcher, driver_factory=browser_driver_factory)
        self.news = NewsSearch(self.fetcher, self.scrape_url, profile=settings.profile,
                               searxng_url=settings.searxng_url, rss_urls=settings.rss_urls)
        self.news_monitor = NewsMonitor(
            self.fetcher, lambda url: self._scrape(url, "static", 168),
            self.archive.path, rss_urls=settings.rss_urls)
        self.arxiv = ArxivSearch(self.fetcher)
        self.scholarly = ScholarlySearch(self.fetcher, settings)
        self.primary = PrimarySources(self.fetcher, settings)
        self.discovery = WebDiscovery(self.fetcher, profile=settings.profile,
                                      searxng_url=settings.searxng_url)
        self.filings = SecFilings(self.fetcher, contact_email=settings.sec_contact_email)
        self.public_documents = {"worldbank": WorldBankDocuments(self.fetcher),
                                 "federalregister": FederalRegister(self.fetcher)}

    async def aclose(self):
        try:
            await self.scholarly.aclose()
        finally:
            try:
                await self.browser.aclose()
            finally:
                await self.fetcher.aclose()

    async def _scrape(self, url: str, mode: str, ttl_hours: int, scope_prefix: str | None = None,
                      document_only: bool = False, *, fallback_title: str | None = None,
                      fallback_title_provenance: str | None = None, fetch_override=None,
                      pages: str | None = None) -> dict:
        if mode not in {"auto", "static", "dynamic"}:
            raise ValueError("mode must be auto, static or dynamic.")
        spec = parse_page_spec(pages)
        dynamic = mode == "dynamic"
        if dynamic:
            self.browser.require_enabled()
            if scope_prefix or document_only:
                raise ValueError("mode=dynamic does not support crawl scopes or document-only reads.")
        if not 0 <= ttl_hours <= 720:
            raise ValueError("ttl_hours must be between 0 and 720.")
        clean = normalize_url(url)
        if scope_prefix and not url_in_scope(clean, scope_prefix):
            raise ValueError("URL is outside the requested crawl scope.")
        cached = self.archive.get(clean, ttl_hours * 3600)
        # A static capture does not answer an explicit request for the rendered page.
        if cached and (not dynamic or cached.get("rendering") == "browser"):
            if document_only and cached.get("engine") not in {"pypdf", "python-docx", "epub"}:
                raise ValueError("URL is not a supported PDF, DOCX or EPUB document.")
            if scope_prefix and not url_in_scope(cached.get("final_url", clean), scope_prefix):
                raise ValueError("Cached redirect is outside the requested crawl scope.")
            if cached.get("engine") != "pypdf":
                return _pages_ignored(cached) if spec is not None else cached
            if spec is None and not cached.get("stored_ranges"):
                return cached  # a whole-document capture, unchanged behavior
            view = self._stored_window(cached, spec)
            if view is not None:
                return view
            # The requested pages are not stored yet: read that window from the PDF.
        api_scope = is_official_api_scope(clean)
        pmc_id = pmcid_from_fulltext_url(clean)
        rendered = None
        raw_cached = (None if dynamic or ttl_hours == 0 or scope_prefix
                      else await asyncio.to_thread(self.raw_cache.get, clean))
        if raw_cached is not None:
            # Bytes of a long PDF downloaded for an earlier window (digest verified on read).
            content, meta = raw_cached
            response = FetchResult(meta.get("final_url") or clean, content,
                                   meta.get("content_type") or "application/pdf", 200)
        elif dynamic:
            api_scope = pmc_id = None  # official XML routes are API reads, never browser renders
            rendered = await self.browser.render(clean)
            response = FetchResult(rendered.final_url, rendered.html, "text/html; charset=utf-8", 200)
        elif fetch_override is not None:
            # Official-source candidates (Springer OA, OSF, CORE) are fetched by their own module,
            # which adds keys and follows only its documented redirects. Parsing is unchanged.
            response = await fetch_override()
        elif pmc_id:
            response = await fetch_pmc_fulltext(self.fetcher, clean)
        elif api_scope:
            # Official API access follows its API policy. A redirect cannot leave
            # this endpoint and inherit that exception on an ordinary website.
            response = await self.fetcher.fetch(clean, respect_robots=False, scope_prefix=api_scope)
        else:
            response = await self.fetcher.fetch(clean, scope_prefix=scope_prefix)
        fetched_at = (datetime.fromtimestamp(float(raw_cached[1]["fetched_at"]), timezone.utc)
                      if raw_cached is not None else datetime.now(timezone.utc))
        suffix = None if dynamic else _document_suffix(response.url, response.content_type, response.content)
        promised = None if dynamic or suffix else _named_document(response.url)
        if document_only and not suffix:
            if promised:
                raise ValueError(f"URL is not a supported PDF, DOCX or EPUB document: the {promised.upper()} "
                                 "link answered with an HTML page (a viewer, landing or bot-check page). "
                                 "Read it with scrape_url to see what the page is.")
            raise ValueError("URL is not a supported PDF, DOCX or EPUB document.")
        html_page = False
        if suffix:
            async with self._document_sem:
                page = await asyncio.to_thread(parse_document_bytes, response.content, suffix,
                                               **self._document_options(suffix, spec))
            if suffix == ".pdf" and self._ocr_error:
                page["warnings"] = [*page.get("warnings", []),
                                    f"CRAWLER_OCR=on, but OCR is unavailable: {self._ocr_error}"]
            page.setdefault("published_at", None)
            page.setdefault("authors", [])
        else:
            async with self._text_sem:
                mime = response.content_type.split(";", 1)[0].lower()
                if (mime in {"application/xml", "text/xml", "application/jats+xml"} or pmc_id
                        or (api_scope and mime not in {"text/html", "application/xhtml+xml", "text/plain"})):
                    parser = extract_pmc_efetch if pmc_id else extract_jats
                    page = await asyncio.to_thread(parser, response.content, response.url)
                    if not page.get("full_text"):
                        raise ValueError("This XML contains metadata or an abstract, not a full article body.")
                elif (mime and mime not in {"text/html", "application/xhtml+xml", "text/plain"}
                      and not (promised and _html_body("", response.content))):
                    raise ValueError(f"Unsupported content type: {mime}")
                elif mime == "text/plain" and not (promised and _html_body("", response.content)):
                    page = await asyncio.to_thread(extract_official_plain_text, response.content, response.url)
                    if page is None:
                        # An empty title lets fallback_title (e.g. Internet Archive metadata) apply.
                        page = {"title": "" if fallback_title else response.url,
                                "markdown": decode_file(response.content),
                                "engine": "text", "published_at": None, "authors": [],
                                "links": [], "warnings": []}
                else:
                    page = await asyncio.to_thread(_html_page, response.content, response.url)
                    html_page = True
        if html_page:
            page, response = await self._browser_stage(page, response, clean, mode, scope_prefix, rendered)
            if promised:
                page["fallback"] = f"html_instead_of_{promised}"
                page["warnings"] = [*page.get("warnings", []),
                                    f"The URL names a {promised.upper()} file, but the server returned an HTML "
                                    "page; that page was read instead. Check that it is the article itself."]
        if not page.get("markdown", "").strip():
            raise ValueError("추출할 본문이 없습니다. 빈 문서는 저장하지 않았습니다."
                             + (" " + JS_SHELL_WARNING if JS_SHELL_WARNING in page.get("warnings", []) else ""))
        page.update(url=clean, final_url=response.url, cached=False,
                    fetched_at=fetched_at.isoformat())
        if not page.get("title"):
            if fallback_title:
                # Only when the document has no title of its own; never overrides one.
                page["title"] = fallback_title
                page["title_provenance"] = fallback_title_provenance
            else:
                page["title"] = Path(urlsplit(response.url).path).name or response.url
        page = annotate_reviewed_page(page)
        if suffix == ".pdf":
            return await self._archive_pdf(clean, page, response, fetched_at.timestamp(), ttl_hours,
                                           spec, from_raw_cache=raw_cached is not None)
        self.archive.save(page, fetched_at=fetched_at.timestamp())
        return _pages_ignored(page) if spec is not None else page

    def _window_pages(self) -> int:
        return getattr(self.settings, "pdf_window_pages", 300)

    def _document_options(self, suffix: str, spec) -> dict:
        if suffix != ".pdf":
            return {"max_input_bytes": self.settings.max_download_bytes}
        settings = self.settings
        return {"max_input_bytes": getattr(settings, "max_pdf_download_bytes", settings.max_download_bytes),
                "pages": None if spec is None else f"{spec[0]}-{spec[1] or ''}",
                "window_pages": self._window_pages(),
                "max_pages": getattr(settings, "max_pdf_pages", None),
                "window_seconds": getattr(settings, "pdf_window_seconds", None),
                "ocr": self._ocr_options()}

    def _ocr_options(self) -> dict | None:
        if not getattr(self.settings, "ocr", False):
            return None
        if self._ocr_engine is None and self._ocr_error is None:
            from .ocr import OcrUnavailable, TesseractEngine

            try:
                self._ocr_engine = TesseractEngine(getattr(self.settings, "tesseract_path", ""))
            except OcrUnavailable as exc:
                self._ocr_error = str(exc)
        if self._ocr_engine is None:
            return None
        return {"engine": self._ocr_engine, "langs": self.settings.ocr_langs,
                "max_pages": self.settings.ocr_max_pages, "dpi": self.settings.ocr_dpi}

    def _stored_window(self, record: dict, spec) -> dict | None:
        """The requested pages of an archived PDF when every one of them is stored."""
        page_count = int(record.get("page_count") or 0)
        if not page_count:
            return None
        start, end = resolve_page_window(spec, page_count, self._window_pages())
        if not covers(stored_ranges(record), start, end):
            return None
        view = window_view(record, start, end, self._window_pages())
        view["cached"] = True
        return view

    async def _archive_pdf(self, url: str, page: dict, response: FetchResult, fetched_at: float,
                           ttl_hours: int, spec, *, from_raw_cache: bool) -> dict:
        """Save a PDF read; windows of a long PDF are merged into one record per URL."""
        window_pages = self._window_pages()
        long_document = int(page.get("page_count") or 0) > window_pages
        source = sha256_hex(response.content)
        if long_document and not from_raw_cache:
            await asyncio.to_thread(self.raw_cache.put, url, final_url=response.url,
                                    content_type=response.content_type, content=response.content,
                                    fetched_at=fetched_at)
        async with self._window_lock:
            for _ in range(2):
                found = await asyncio.to_thread(self.archive.get_record, url)
                existing, digest, stored_at = found if found else (None, None, 0.0)
                windowed = bool(existing and existing.get("pdf_windows"))
                if spec is None and not long_document and not windowed:
                    self.archive.save(page, fetched_at=fetched_at)  # whole short PDF: unchanged path
                    return page
                same = bool(existing) and existing.get("source_sha256") == source
                fresh = bool(existing) and ttl_hours > 0 and time.time() - stored_at < ttl_hours * 3600
                if existing and not same and fresh:
                    reason = "source_changed" if existing.get("source_sha256") else "source_unverified"
                    return _window_result(page, False, reason, existing)
                merged = merge_window(existing if same else None, page, source_sha256=source,
                                      fetched_at=page["fetched_at"], window_pages=window_pages)
                if len(merged["markdown"]) > ARCHIVE_MAX_DOC_CHARS:
                    return _window_result(page, False, "archive_doc_limit", existing if same else None)
                merged = annotate_reviewed_page(merged)
                saved = await asyncio.to_thread(
                    self.archive.save_if_unchanged, merged,
                    fetched_at=max(fetched_at, stored_at) if same else fetched_at,
                    expected_previous_payload_sha256=digest)
                if saved:
                    return _window_result(page, True, None, merged)
        return _window_result(page, False, "archive_conflict", None)

    async def _browser_stage(self, page: dict, response: FetchResult, clean: str, mode: str,
                             scope_prefix: str | None, rendered: RenderedPage | None):
        """Mark a rendered page; in auto mode retry a JavaScript shell once with the browser.

        The browser is never used after an HTTP error, robots refusal or bot challenge: those
        raise before this point. Crawl scopes (bulk crawling) never start a browser.
        """
        if rendered is not None:
            return annotate_rendered_page(page, rendered), response
        if mode != "auto" or scope_prefix:
            return page, response
        static_chars = len(page.get("markdown", "").strip())
        if not js_shell_candidate(page.get("markdown", ""), response.content):
            return page, response
        if not self.browser.enabled:
            page["warnings"] = list(dict.fromkeys([*page.get("warnings", []), JS_SHELL_WARNING]))
            return page, response
        note = None
        try:
            rendered = await self.browser.render(clean)
            async with self._text_sem:
                candidate = await asyncio.to_thread(_html_page, rendered.html, rendered.final_url)
            if len(candidate.get("markdown", "").strip()) >= static_chars + AUTO_MIN_GAIN_CHARS:
                candidate = annotate_rendered_page(candidate, rendered, static_chars=static_chars)
                return candidate, FetchResult(rendered.final_url, rendered.html,
                                              "text/html; charset=utf-8", 200)
            note = "브라우저로 다시 렌더링했지만 본문이 늘지 않아 정적 추출을 유지했습니다."
        except ValueError as exc:
            note = f"브라우저 렌더링 재시도에 실패해 정적 추출을 유지했습니다: {exc}"
        page["rendering"] = "static"
        page["warnings"] = list(dict.fromkeys([*page.get("warnings", []), note]))
        return page, response

    async def scrape_url(self, url: str, mode: Literal["auto", "static", "dynamic"] = "auto",
                         ttl_hours: int = 24, pages: str | None = None) -> dict:
        """Read a public article, web page or PDF; save full text locally with its source.

        Returns up to 60,000 characters. Use read_archive for further sections.
        mode=dynamic renders JavaScript pages in headless Chromium and works only when the
        operator enabled CRAWLER_BROWSER; auto retries a near-empty JavaScript shell once.
        ttl_hours=0 refreshes the source. A PDF is read up to 300 pages at a time: pages
        such as "301-600" picks the window (default the first); follow next_pages. Windows
        of one PDF are stored together, so read_archive(url, page=N) jumps to page N.
        """
        item = internet_archive_item(url)
        if item is not None:
            return _bounded_page(await self._scrape_archive_item(item, mode, ttl_hours, pages))
        return _bounded_page(await self._scrape(url, mode, ttl_hours, pages=pages))

    async def _scrape_archive_item(self, identifier: str, mode: str, ttl_hours: int, pages: str | None) -> dict:
        """archive.org/details/<id>: read the item's best open file (see primary_sources)."""
        if mode == "dynamic":
            raise ValueError("Internet Archive items are read from their files; use mode auto or static.")
        target = await self.primary.archive_read_target(identifier, prefer_pdf=pages is not None)
        page = dict(await self._scrape(target["url"], "static", ttl_hours, pages=pages,
                                       fallback_title=target["title"],
                                       fallback_title_provenance="internet_archive_metadata"))
        page["item_url"] = target["item_url"]
        page["source_file"] = {"name": target["name"], "format": target["format"], "derived": target["derived"]}
        for key in ("rights", "license_url"):
            if target.get(key):
                page[key] = target[key]
        if target["derived"]:
            page["warnings"] = [*page.get("warnings", []),
                                "Text derived by the Internet Archive (usually OCR); it is not proofread."]
        return page

    async def parse_document(self, url_or_path: str, pages: str | None = None) -> dict:
        """Read PDF/DOCX/EPUB from a public URL or the local inbox; archive the extracted text.

        Local paths work only through local CLI/stdio. HTTP accepts public URLs only.
        Scanned PDFs require OCR, which is not included in this Lite release.
        Long PDFs are read in page windows: pages="301-600"; follow next_pages.
        """
        if urlsplit(url_or_path).scheme.lower() in {"http", "https"}:
            return _bounded_page(await self._scrape(url_or_path, "static", 24, document_only=True,
                                                    pages=pages))
        spec = parse_page_spec(pages)
        if not self.allow_local_files:
            raise ValueError("HTTP에서는 로컬 파일 경로를 읽을 수 없습니다. 공개 문서 URL을 사용하세요.")
        root = self.settings.document_root.resolve()
        candidate = Path(url_or_path).expanduser()
        if not candidate.is_absolute():
            candidate = root / candidate
        path = candidate.resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError("문서를 CRAWLER_DOCUMENT_ROOT(inbox) 안에 넣고 파일명을 지정하세요.")
        suffix = path.suffix.lower()
        if suffix not in {".pdf", ".docx", ".epub"}:
            raise ValueError("Only PDF, DOCX and EPUB files are supported.")
        if spec is not None and suffix != ".pdf":
            raise ValueError("pages applies only to PDF documents.")
        options = self._document_options(suffix, spec)
        limit = options["max_input_bytes"]
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError(f"Document exceeds the {limit / MIB:g} MiB input limit.")
        async with self._document_sem:
            page = await asyncio.to_thread(parse_document_bytes, data, suffix, **options)
        if not page.get("markdown", "").strip():
            raise ValueError("추출할 텍스트가 없습니다. 스캔 PDF에는 OCR이 필요합니다.")
        fetched_at = datetime.now(timezone.utc)
        page.update(url=path.as_uri(), title=page.get("title") or path.name,
                    published_at=None, cached=False, fetched_at=fetched_at.isoformat())
        page = annotate_reviewed_page(page)
        if suffix == ".pdf":
            # The local file is read again for each window; no raw cache is needed.
            local = FetchResult(path.as_uri(), data, "application/pdf", 200)
            # ttl 0: a changed local file replaces the stored capture instead of being refused.
            return _bounded_page(await self._archive_pdf(path.as_uri(), page, local, fetched_at.timestamp(),
                                                         0, spec, from_raw_cache=True))
        self.archive.save(page, fetched_at=fetched_at.timestamp())
        return _bounded_page(page)

    async def search_news(self, query: str, time_range: Literal["day", "week", "month"] = "day",
                          limit: int = 8, fetch_body: bool = True) -> dict:
        """Find current news articles using search and configured RSS; optionally archive bodies.

        status and sources tell a failed engine apart from an empty result.
        """
        return await self.news.search(query, time_range, limit, fetch_body)

    async def monitor_news(
        self, outlets: list[str] | None = None, query: str = "", since_hours: int | None = None,
        limit_per_outlet: int = 10, fetch_bodies: bool = True,
    ) -> dict:
        """Check chosen science/academic news feeds and return only NEW items since the last check.

        Default outlets: all enabled in list_news_outlets plus your own feeds (news_feeds.json,
        CRAWLER_RSS_URLS). Feeds are read politely (robots, pacing) and items are remembered in the
        local database, so a repeat call returns only unseen items, newest first. since_hours instead
        returns stored items from that window, with a `new` flag. query filters titles/summaries
        (all terms, whole word or prefix, so Korean particles match). Each outlet has a status
        (ok, unchanged, robots_disallowed, robots_unavailable, http_error, network_error,
        parse_error): a failed feed is NOT "no news". Items are metadata: title, link, short summary,
        date (date_source says if it is the feed's date rather than the item's). Article bodies are
        archived only for outlets whose terms allow it (body_policy archive_allowed; at most 10 per
        call, readable with read_archive); metadata_only outlets are never fetched automatically,
        so read one article with scrape_url after checking its terms_note.
        """
        return await self.news_monitor.monitor(outlets, query, since_hours, limit_per_outlet, fetch_bodies)

    def list_news_outlets(self, language: str | None = None, category: str | None = None) -> dict:
        """List monitored news outlets with feed URL, language, category, enabled state and terms.

        body_policy says whether article text may be archived (archive_allowed) or only titles,
        links and summaries are kept (metadata_only); terms_note summarizes why. Includes feeds
        from news_feeds.json and CRAWLER_RSS_URLS (metadata_only). Filter by language (en, ko)
        or category (science_news, research_commentary, university_news, government_science,
        korean_science).

        When reporting outlet counts, cite the counts in summary. It covers the filtered rows,
        including enabled state, language, category, archiving permission and last check status.
        """
        return self.news_monitor.list_outlets(language, category)

    async def search_web(
        self, query: str, limit: int = 10, domains: list[str] | None = None,
        category: Literal["all", "university", "government", "news"] = "all",
    ) -> dict:
        """Discover public sources beyond scholarly indexes: universities, government and news.

        Category presets are transparent starting points, not a complete index.
        domains optionally restricts result hosts (for example stanford.edu,
        ocw.mit.edu, yale.edu, sec.gov or a newspaper). If a multi-site search
        fails, narrow the question or use a single domain. Returns search
        metadata only; read a selected URL with scrape_url. Paywalls, robots
        restrictions and unavailable full text must be kept explicit.
        """
        return await self.discovery.search(query, limit=limit, domains=domains, category=category)

    async def search_filings(
        self, company: str, forms: list[str] | None = None, limit: int = 10,
        year_from: int | None = None, year_to: int | None = None,
    ) -> dict:
        """Find SEC filings for a company, ticker or CIK through official public APIs.

        Requires an operator contact in SEC_CONTACT_EMAIL. This is company
        filing discovery, not all-EDGAR topic search. Year filters use filing
        date, not financial reporting period. Ambiguous companies and bounded
        historical coverage are explicit. Select primary_document_url and use
        scrape_url to read the actual filing; metadata alone is not its body.
        """
        return await self.filings.search(company, forms=forms, limit=limit,
                                         year_from=year_from, year_to=year_to)

    async def search_public_documents(
        self, query: str, sources: list[str] | None = None, limit: int = 10,
        year_from: int | None = None, year_to: int | None = None,
    ) -> dict:
        """Find public institutional reports and US Federal Register documents through official APIs.

        Sources: worldbank and federalregister. This is bounded metadata discovery;
        read a selected fulltext_urls entry with scrape_url. Source document dates
        have provider-specific meanings, and repository identity need not be the
        author or publisher. Government status is not a scientific-quality rating.
        Use search_web for other institutions and search_filings for SEC companies.
        """
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 500:
            raise ValueError("query must contain 1 to 500 characters.")
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("limit must be an integer from 1 to 20.")
        if sources is not None and (not isinstance(sources, list) or not sources
                                    or any(source not in self.public_documents for source in sources)):
            raise ValueError("sources must contain worldbank and/or federalregister.")
        for year in (year_from, year_to):
            if year is not None and (type(year) is not int or not 1000 <= year <= 2100):
                raise ValueError("year bounds must be between 1000 and 2100.")
        if year_from is not None and year_to is not None and year_from > year_to:
            raise ValueError("year_from must not exceed year_to.")
        selected = list(dict.fromkeys(sources or self.public_documents))
        responses = await asyncio.gather(*(
            self.public_documents[name].search(query, limit=limit, year_from=year_from, year_to=year_to)
            for name in selected
        ), return_exceptions=True)
        groups, statuses, warnings = [], [], []
        for name, response in zip(selected, responses):
            if isinstance(response, Exception):
                statuses.append({"source": name, "status": "error", "error_type": type(response).__name__})
                warnings.append(f"{name}: request failed; not a valid empty result.")
                groups.append([])
            else:
                rows = response.get("results", [])
                groups.append(rows)
                statuses.append({"source": name, "status": response.get("status", "ok"),
                                 "result_count": len(rows), "errors": response.get("errors", []),
                                 "total_reported": response.get("total_reported")})
                warnings.extend(f"{name}: {warning}" for warning in response.get("warnings", []))
        results, seen = [], set()
        for row_group in zip_longest(*groups):
            for record in row_group:
                if not record:
                    continue
                key = record.get("landing_url") or (record.get("source_engine"), record.get("id"))
                if key not in seen:
                    results.append(record)
                    seen.add(key)
        failed = any(status["status"] in {"error", "unavailable", "partial"} for status in statuses)
        return {"results": results[:limit], "sources": statuses, "warnings": warnings,
                "status": "partial" if failed and results else "error" if failed else "ok",
                "metadata_only": True, "full_text_read": False,
                "coverage": "First bounded page per selected source, not an exhaustive public-record search."}

    async def search_papers(self, query: str, limit: int = 5,
                            sort_by: Literal["submittedDate", "lastUpdatedDate", "relevance"] = "submittedDate") -> dict:
        """Search arXiv metadata: title, authors, abstract, dates and PDF links.

        Use scrape_url with a selected pdf_url to read and archive a full paper.
        Supports arXiv field queries such as ti:transformer AND cat:cs.CL.
        """
        return await self.arxiv.search(query, limit, sort_by)

    async def search_literature(
        self, query: str, sources: list[str] | None = None, limit: int = 10,
        year_from: int | None = None, year_to: int | None = None,
        open_access_only: bool = False, discipline: str = "auto", refresh: bool = False,
        detail: Literal["compact", "full"] = "compact", foundational: bool | None = None,
    ) -> dict:
        """Find scholarly evidence across academic indexes for a research question.

        Use concise search terms; users need not name a source.
        For Korean topics, run two separate calls, one with Korean search terms and one
        with their English translation. Synthesize both result sets. Without a KCI API
        key, coverage of Korean journals is limited. Check KCI's status in the top-level
        sources field. Likewise search original-language and English terms separately
        when a topic's main scholarship is in another language (e.g. Chinese, German).
        Find classics by title and author rather than topic words. discipline is an
        optional hint (e.g. history, psychology); unknown fields search broadly (auto).

        Sources: arxiv, pubmed, europepmc, crossref, openalex, semanticscholar, eric, kci.
        Default routing picks several by discipline and query; explicit sources always win.
        Korean (Hangul) queries go to KCI first, then Crossref/OpenAlex, skipping Semantic
        Scholar and ERIC. A Semantic Scholar key helps with rate limits. Results are relevance-ranked,
        deduplicated metadata, not proof that full text was read. By default (detail
        "compact") each has title, authors, year, venue, ids, cited_by, one best
        full-text URL, an abstract snippet and sources; detail="full" returns
        everything. Failures are reported per source (never as empty results) with the
        routing reason. Use resolve_paper/read_paper for a chosen identifier. Metadata
        is cached five minutes; refresh=True looks up again. foundational=True adds a
        separate list of up to 5 works co-cited by the top OpenAlex results (two extra
        requests; empty with foundational_status when reference lists are too sparse).
        book_review marks a likely book review (metadata signals only).
        """
        return await self.scholarly.search(
            query, sources=sources, limit=limit, year_from=year_from, year_to=year_to,
            open_access_only=open_access_only, discipline=discipline, refresh=refresh,
            detail=detail, foundational=foundational,
        )

    async def explore_citations(
        self, identifier: str, direction: Literal["references", "cited_by", "both"] = "both",
        limit: int = 20, sort: Literal["cited_by_count", "year"] = "cited_by_count",
        year_from: int | None = None, year_to: int | None = None,
    ) -> dict:
        """List one paper's references and the works citing it, from OpenAlex.

        identifier is a DOI, OpenAlex W id, arXiv id, PMID/PMCID or an exact title; an
        unclear title returns status "ambiguous" with candidates to choose from. limit
        applies per direction (1-50); sort by cited_by_count or year. total_available
        gives the full counts. status "not_indexed" means OpenAlex has no such work, and
        references_status "none_listed" means it lists no references (common for books),
        not a failure. Records use the compact search format. Citation links are as
        indexed by OpenAlex and may be incomplete; full texts were not read.
        """
        return await self.scholarly.explore_citations(
            identifier, direction=direction, limit=limit, sort=sort, year_from=year_from, year_to=year_to)

    async def export_citations(
        self, identifiers: list[str],
        format: Literal["bibtex", "ris", "csl-json", "apa"] = "bibtex",  # noqa: A002 - tool argument name
    ) -> dict:
        """Format 1-50 references as BibTeX, RIS, CSL-JSON or APA 7.

        identifiers are DOIs, arXiv ids, PMIDs/PMCIDs, OpenAlex ids or URLs already in the
        archive. DOIs (including arXiv's) are formatted by their registration agency
        through DOI content negotiation; other records, or DOIs the agency could not
        answer, are generated locally from stored metadata and marked generated_locally
        (check volume, issue, pages and capitalization). Likely book reviews get a
        warning. combined_text joins every successful entry; failures list their reason.
        """
        return await CitationExporter(self.fetcher, self.scholarly, self.archive).export(identifiers, format)

    async def search_primary_sources(
        self, query: str, sources: list[str] | None = None, language: str | None = None,
        year_from: int | None = None, year_to: int | None = None, limit: int = 10,
    ) -> dict:
        """Find primary sources and classic texts: Wikisource transcriptions and Internet Archive texts.

        Separate from search_literature (scholarship about a text). sources: wikisource,
        internet_archive (default both). language picks the Wikisource edition (zh, en, ko, ja,
        de, fr, la, mul ...); without it the query's script decides (Han zh, Hangul ko, kana ja,
        otherwise en) and notes say so. year_from/year_to filter Internet Archive only. limit is
        per source (1-30). Read a result with scrape_url(read_url). Lending-only Archive books
        are marked unavailable; rights are shown as each source gives them; Archive text is
        often uncorrected OCR. A per-source status (rate_limited, cooling_down ...) is not
        "no results".
        """
        return await self.primary.search(query, sources, language, year_from, year_to, limit)

    async def resolve_paper(self, identifier: str, sources: list[str] | None = None,
                            refresh: bool = False) -> dict:
        """Resolve a DOI, PMID, PMCID, arXiv or OpenAlex identifier and discover full-text links.

        Returns source-reported bibliographic metadata and access provenance.
        An available link is not a guarantee of successful extraction; read it
        with read_paper and retain any access or extraction warnings.
        Set refresh=True to bypass this session's successful metadata cache.
        """
        return await self.scholarly.resolve(identifier, sources=sources, refresh=refresh)

    async def read_paper(
        self, identifier: str, sources: list[str] | None = None, ttl_hours: int = 24,
        refresh: bool = False, pages: str | None = None,
    ) -> dict:
        """Read and archive a selected scholarly identifier or public full-text URL.

        Tries legal copies in tiers (official PMC/Europe PMC structured text, then
        repository PDFs, publisher PDFs, publisher HTML, DOI landing pages last), up to
        6 attempts or about 75 seconds. Status "read" only with body evidence: a
        structured article, a multi-page PDF with enough text, or article-shaped HTML.
        "needs_review" means borderline text (e.g. a short letter or unstructured
        page) to check yourself; "unavailable" means nothing qualified (abstracts and
        landing pages never count). Each attempt and its reason are listed. robots.txt,
        paywalls, challenges and HTTP 403/429 are respected, never bypassed. Long
        documents stay complete in the archive; use read_archive for chunks. refresh
        bypasses the metadata cache; ttl_hours=0 also refetches document bytes.
        A PDF is read up to 300 pages at a time: pages="301-600" picks the window and
        next_pages names the following one; the status judges the window that was read.
        """
        if not isinstance(identifier, str) or not 1 <= len(identifier.strip()) <= 4096:
            raise ValueError("identifier must contain 1 to 4096 characters.")
        parse_page_spec(pages)
        if isinstance(ttl_hours, bool) or not isinstance(ttl_hours, int) or not 0 <= ttl_hours <= 720:
            raise ValueError("ttl_hours must be between 0 and 720.")
        identifier = identifier.strip()
        started = _monotonic()
        resolved = None
        resolve_fallback = False
        pending: list[dict] = []
        queued: set[str] = set()
        warnings_extra: list[str] = []
        official_sources: list[dict] = []
        counter = iter(range(10**9))

        def add(found) -> None:
            for candidate in found:
                if not candidate:
                    continue
                key = _dedupe_key(candidate["url"])
                if key in queued:
                    continue
                queued.add(key)
                candidate["position"] = next(counter)
                pending.append(candidate)
            pending.sort(key=lambda item: _candidate_order(item, item["position"]))

        def from_resolution(resolution) -> list[dict]:
            found = []
            for paper in (resolution or {}).get("results", []):
                if not isinstance(paper, dict):
                    continue
                ids = paper.get("identifiers") if isinstance(paper.get("identifiers"), dict) else {}
                aliases = paper.get("identifier_aliases") if isinstance(
                    paper.get("identifier_aliases"), dict) else {}
                for kind in ("pmcid", "arxiv"):
                    values = [ids.get(kind), *(aliases.get(kind) if isinstance(aliases.get(kind), list) else [])]
                    for value in list(dict.fromkeys(v for v in values if isinstance(v, str) and v))[:2]:
                        try:
                            if kind == "pmcid":
                                found.extend(_pmc_routes(value, paper))
                            elif re.fullmatch(r"[A-Za-z0-9./-]{4,40}", value):
                                found.append(_candidate(f"https://arxiv.org/pdf/{value}", "pdf", paper=paper,
                                                        route="arxiv", access="open"))
                        except ValueError:
                            continue
                for location in paper.get("fulltext_urls") or []:
                    if isinstance(location, dict) and isinstance(location.get("url"), str):
                        found.append(_candidate(
                            location["url"], str(location.get("format") or ""), paper=paper,
                            route=str(location.get("source") or "resolved")[:40],
                            access=location.get("access"), license_name=location.get("license"),
                            version=location.get("version"), host_type=location.get("host_type")))
                if paper.get("open_access") is not False:
                    # A landing page is the last resort and only counts if it shows an article body.
                    doi = paper.get("doi") or ids.get("doi")
                    if isinstance(doi, str) and doi.startswith("10."):
                        found.append(_candidate("https://doi.org/" + doi, "html", paper=paper,
                                                route="doi_landing"))
                    elif isinstance(paper.get("landing_url"), str):
                        found.append(_candidate(paper["landing_url"], "html", paper=paper,
                                                route="landing_url"))
            return found

        async def official_candidates(resolution) -> list[dict]:
            module = _fulltext_sources_module()
            lookup = getattr(module, "official_fulltext_lookup", None)
            legacy = getattr(module, "official_fulltext_candidates", None)
            if lookup is None and legacy is None:
                return []
            found = []
            for paper in [p for p in (resolution or {}).get("results", []) if isinstance(p, dict)][:3]:
                try:
                    if lookup is not None:
                        outcome = await asyncio.wait_for(lookup(self.fetcher, self.settings, paper),
                                                         OFFICIAL_CANDIDATES_TIMEOUT_SECONDS)
                        rows = outcome.get("candidates") or []
                        official_sources.extend(r for r in outcome.get("sources") or [] if isinstance(r, dict))
                    else:
                        rows = await asyncio.wait_for(legacy(self.fetcher, self.settings, paper),
                                                      OFFICIAL_CANDIDATES_TIMEOUT_SECONDS)
                except Exception as exc:
                    warnings_extra.append("Official full-text source lookup failed "
                                          f"({type(exc).__name__}); other candidates were still tried.")
                    continue
                for row in rows if isinstance(rows, list) else []:
                    if isinstance(row, dict) and isinstance(row.get("url"), str):
                        found.append(_candidate(
                            row["url"], str(row.get("format") or ""), paper=paper,
                            route=str(row.get("provider") or "official_source")[:40], access="open",
                            license_name=row.get("license"), official=row))
            return found

        # Recognized identifier URLs should be resolved before reading a landing
        # page which might contain only an abstract. Other URLs are explicit reads.
        parts = urlsplit(identifier)
        direct_url = parts.scheme.lower() in {"http", "https"}
        if direct_url:
            try:
                normalize_identifier(identifier)
                direct_url = False
            except ValueError:
                pass
        if direct_url or is_official_api_scope(identifier):
            add([_candidate(identifier, "unknown", route="requested_url", tier=_TIER_REQUESTED)])
        else:
            normalized = normalize_identifier(identifier)
            if normalized.startswith("pmcid:"):
                # The full-text API includes the article's actual metadata;
                # direct PMCID reads need not wait for discovery indexes first.
                add(_pmc_routes(normalized.split(":", 1)[1]))
                # Letters and scans may have no XML body anywhere official; resolve only if needed.
                resolve_fallback = True
            else:
                resolved = await self.resolve_paper(identifier, sources=sources, refresh=refresh)
                add(from_resolution(resolved))
                add(await official_candidates(resolved))
        attempts: list[dict] = []
        reviewable: list[tuple] = []
        blocked_hosts: set[str] = set()
        tried = 0
        stopped = None
        while True:
            if tried >= READ_MAX_ATTEMPTS:
                stopped = "attempt_cap" if pending or resolve_fallback else None
                break
            if resolve_fallback and (not pending or pending[0]["tier"] >= _TIER_REPOSITORY):
                resolve_fallback = False
                try:
                    resolved = await self.resolve_paper(identifier, sources=sources, refresh=refresh)
                    add(from_resolution(resolved))
                    add(await official_candidates(resolved))
                except Exception as exc:
                    warnings_extra.append("Metadata resolution fallback failed "
                                          f"({type(exc).__name__}); no further candidates were found.")
            if not pending:
                break
            if _monotonic() - started >= READ_BUDGET_SECONDS:
                stopped = "time_budget"
                break
            candidate = pending.pop(0)
            paper = candidate.get("paper")
            tier_name = _TIER_NAMES[candidate["tier"]]

            def record(url, status, **fields):
                entry = {"url": url[:400], "status": status, "tier": tier_name, "route": candidate["route"]}
                entry.update({key: value for key, value in fields.items() if value not in (None, [], "")})
                attempts.append(entry)

            host = (urlsplit(candidate["url"]).hostname or "").lower()
            if host in blocked_hosts:
                record(candidate["url"], "unavailable", reason="host_blocked_earlier",
                       error="Skipped: this host already refused automated access during this read.")
                continue
            if candidate.get("expand") == "pmc_dataset":
                tried += 1
                try:
                    listing = await self.fetcher.fetch(candidate["url"])
                    versions = pmc_dataset_versions(listing.content, candidate["pmcid"])
                except (ValueError, OSError) as exc:
                    reason = _failure_reason(exc)
                    record(candidate["url"], "unavailable", reason=reason, error=str(exc)[:300])
                    if reason == "blocked":
                        blocked_hosts.add(host)
                    continue
                if not versions:
                    record(candidate["url"], "unavailable", reason="not_in_pmc_dataset",
                           error="The PMC article datasets list no version of this PMCID "
                                 "(not in the open-access or author-manuscript sets).")
                    continue
                tried -= 1  # a successful listing is a lookup, not a read attempt
                for version in versions[:2]:
                    add([_candidate(pmc_dataset_object_url(candidate["pmcid"], version, "xml"), "jats",
                                    paper=paper, route="pmc_dataset_xml", sub=3),
                         _candidate(pmc_dataset_object_url(candidate["pmcid"], version, "pdf"), "pdf",
                                    paper=paper, route="pmc_dataset_pdf", tier=_TIER_REPOSITORY, sub=-5)])
                continue
            tried += 1
            extra = {}
            if isinstance(title := (paper or {}).get("title"), str) and title.strip():
                # The archive's FTS weights titles, so a titleless PDF should carry the
                # resolved bibliographic title instead of its file name.
                names = [n for n in ((paper.get("sources") or [paper.get("source_engine")]))
                         if isinstance(n, str) and n]
                extra = {"fallback_title": title.strip(),
                         "fallback_title_provenance": "Resolved scholarly metadata"
                         + (f" ({', '.join(names)})" if names else "")}
            page = used = None
            module = _fulltext_sources_module() if candidate.get("official") else None
            fetch_official = getattr(module, "fetch_official_candidate", None)
            if fetch_official is not None:
                async def fetch_override(row=candidate["official"]):
                    try:
                        return await fetch_official(self.fetcher, self.settings, row)
                    except Exception as exc:  # OfficialSourceError: sanitized code only
                        code = getattr(exc, "code", None)
                        raise _OfficialFetchError(code if isinstance(code, str) else "network_error",
                                                  getattr(exc, "status_code", None)) from None

                extra["fetch_override"] = fetch_override
            for variant in _url_variants(candidate["url"]):
                try:
                    if pages is not None:
                        extra["pages"] = pages
                    page = await self._scrape(variant, "static", ttl_hours, **extra)
                    used = variant
                    break
                except (ValueError, OSError) as exc:
                    reason = _failure_reason(exc)
                    record(variant, "unavailable", reason=reason, error=str(exc)[:300])
                    if reason in {"blocked", "robots_disallowed", "robots_unavailable"}:
                        # Never retry a refusing host another way; a 403/429 also ends this host.
                        if reason == "blocked":
                            # The refusing host is where a redirect ended (e.g. the publisher
                            # behind doi.org), not necessarily the host we asked.
                            blocked_hosts.add((urlsplit(getattr(exc, "url", "") or variant).hostname
                                               or host).lower())
                        break
            if page is None:
                continue
            verdict = assess_fulltext_body(page)
            if not verdict["accepted"]:
                if verdict["reason"] == "bot_challenge_page":
                    blocked_hosts.add((urlsplit(used).hostname or host).lower())
                record(used, "metadata_only" if verdict["kind"] == "metadata_only" else "needs_review",
                       engine=page.get("engine"), content_scope=page.get("content_scope"),
                       reason=verdict["reason"], chars=verdict["chars"],
                       body_usable_reasons=(page.get("quality") or {}).get("body_usable_reasons", []),
                       warnings=list(page.get("warnings", [])))
                if verdict["reviewable"] and verdict["reason"] == "insufficient_body_evidence":
                    reviewable.append((verdict["chars"], page, verdict, candidate))
                # Only source-adapter-validated links for this exact article
                # are eligible, never arbitrary page links or search results.
                # Every follow-up still uses normal URL/robots/fetch limits.
                links = (page.get("scholarly_landing") or {}).get("full_text_links", [])
                add([_candidate(target, "pdf", paper=paper, route="validated_landing_link",
                                tier=_TIER_REPOSITORY, sub=-10)
                     for target in links[:3] if isinstance(target, str)])
                continue
            record(used, "read", engine=page.get("engine"), chars=verdict["chars"])
            warnings = list(page.get("warnings", []))
            body_presence = "structured_article_body" if verdict["kind"] == "structured" else "unverified"
            if body_presence == "unverified":
                warnings.append("Document text was read; completeness of the article body is not structurally verified.")
            return {"status": "read", "paper": paper, "document": _bounded_page(page),
                    "attempts": attempts, "resolution": resolved,
                    "body_presence": body_presence, "body_evidence": verdict["evidence"],
                    "route": candidate["route"], "tier": tier_name, "warnings": warnings,
                    **_page_fields(page)}
        if resolved is not None and not resolved.get("results"):
            warnings_extra.append("Identifier resolution returned no records "
                                  f"(status: {str(resolved.get('status') or 'unknown')[:20]}); a provider failure "
                                  "or an unindexed identifier left no full-text candidates.")
        summary = _attempt_summary(attempts)
        if stopped == "attempt_cap":
            warnings_extra.append(f"Stopped after {READ_MAX_ATTEMPTS} attempts; untried candidates remain.")
        elif stopped == "time_budget":
            warnings_extra.append(f"Stopped after the {READ_BUDGET_SECONDS:g}-second read budget; "
                                  "untried candidates remain.")
        if summary:
            warnings_extra.append("Attempts: " + summary + ".")
        official_notes = [
            f"{row.get('source')}: {row.get('status')}"
            + (f" ({row['reason']})" if row.get("reason") and row.get("status") in {"unconfigured", "rate_limited"}
               else "")
            for row in official_sources if row.get("status") not in {"candidate", "skipped"}][:6]
        if official_notes:
            warnings_extra.append("Official open-access sources: " + "; ".join(official_notes) + ".")
        if reviewable:
            chars, page, verdict, candidate = max(reviewable, key=lambda item: item[0])
            return {"status": "needs_review", "paper": candidate.get("paper"), "document": _bounded_page(page),
                    "attempts": attempts, "resolution": resolved, "body_presence": "insufficient_evidence",
                    "route": candidate["route"], "tier": _TIER_NAMES[candidate["tier"]], **_page_fields(page),
                    "warnings": [
                        f"Text was extracted ({chars} characters, {len(verdict['sections'])} article-section "
                        "headings) but is too short or unstructured to confirm as the full article. It may be a "
                        "short letter or commentary, a partial page or a landing page. It is archived for "
                        "inspection (read_archive) and is NOT reported as a read full text.", *warnings_extra]}
        return {"status": "unavailable", "paper": None, "document": None,
                "resolution": resolved, "attempts": attempts, "body_presence": "not_read",
                "warnings": ["No usable full article body was read. Metadata, abstracts and unusable extractions are not full text.",
                             *warnings_extra]}

    def search_archive(self, query: str, limit: int = 10,
                       mode: Literal["keyword", "hybrid"] = "keyword") -> list[dict] | dict:
        """Search saved text offline; return source links, excerpts and extraction warnings.

        Keyword results list exact words, followed by prefix matches. If neither returns a hit,
        try English plural stems or an installed CJK trigram index. Hybrid mode combines keyword
        and local vector ranks and reports the effective mode, results and fallback notes.
        """
        if mode == "keyword":
            return self.archive.search(query, limit)
        if mode != "hybrid":
            raise ValueError("mode must be keyword or hybrid.")
        from .archive_semantic import hybrid_search

        return hybrid_search(self.archive, query, limit, enabled=self.settings.semantic,
                             model_dir=self.settings.semantic_model)

    def list_sources(self, topic: str = "", limit: int = 20, offset: int = 0) -> dict:
        """Find source presets matching study interests, with evidence and tested access limitations."""
        return list_sources(topic, limit, offset)

    async def discover_resources(self, url: str, offset: int = 0, limit: int = 50) -> dict:
        """List lecture, PDF, transcript, video and figure references without downloading every file.

        Select a resource URL to read with scrape_url; videos and ZIP downloads are not parsed.
        """
        if offset < 0 or not 1 <= limit <= 100:
            raise ValueError("offset must be >=0 and limit must be 1..100.")
        page = await self._scrape(url, "static", 24)
        resources = page.get("resources", [])
        end = offset + limit
        return {"url": page["url"], "title": page["title"], "resources": resources[offset:end],
                "next_offset": end if end < len(resources) else None,
                "resource_count": page.get("resource_count", len(resources)),
                "resources_truncated": page.get("resources_truncated", False),
                "images": page.get("images", []), "quality": page.get("quality"),
                "warnings": page.get("warnings", []), "cached": page["cached"]}

    def read_archive(self, url: str, offset: int = 0, max_chars: int = 12000,
                     field: str | None = None, page: int | None = None) -> dict:
        """Read saved Markdown offline with compact citation, quality and warning metadata.

        Use the URL from search_archive. Omitted metadata paths are listed in metadata_fields.
        Set field='tables' or a JSON Pointer such as '/tables/0' to read stored metadata;
        field='' selects the complete archived object. Field views return value_json text:
        concatenate its pages, then JSON-decode to recover the exact value.
        Offsets count characters; follow next_offset. Each compact structured result is
        at most 48 KiB, so UTF-8-heavy excerpts may contain fewer than max_chars characters.
        The transport may serialize that result more than once. Saved data is unchanged.
        For a PDF, page=N starts at the `## Page N` heading instead of offset.
        """
        if offset < 0 or not 100 <= max_chars <= 40000:
            raise ValueError("offset must be >=0; max_chars must be between 100 and 40000.")
        key = normalize_url(url) if urlsplit(url).scheme in {"http", "https"} else url
        record = self.archive.get(key, 10**12)
        if not record:
            raise ValueError("이 URL은 보관함에 없습니다. 먼저 scrape_url 또는 parse_document로 저장하세요.")
        if page is None:
            return project_archive_response(record, offset, max_chars, field=field)
        if isinstance(page, bool) or not isinstance(page, int) or page < 1:
            raise ValueError("page must be a positive integer.")
        if field is not None or record.get("engine") != "pypdf":
            raise ValueError("page applies only to the text of an archived PDF.")
        ranges = stored_ranges(record)
        page_count = int(record.get("page_count") or 0)
        hint = {"page_count": page_count, "stored_ranges": ranges,
                "next_unread_pages": record.get("next_pages")}
        offsets = {number: start for number, start in (record.get("page_offsets") or [])}
        if not offsets:
            chunks = page_chunks(record)
            markdown = record["markdown"]
            offsets = {number: markdown.index(chunk) for number, chunk in chunks.items()}
        if page not in offsets:
            if page_count and page > page_count:
                raise ValueError(f"page {page} is beyond this PDF's {page_count} pages.")
            if covers(ranges, page, page):
                raise ValueError(f"PDF page {page} was read but had no extractable text "
                                 "(see empty_text_pages and failed_pages).")
            last = min(page + self._window_pages() - 1, page_count or page)
            raise ValueError(f"PDF page {page} is not archived yet; read it with "
                             f'pages="{page}-{last}" (scrape_url, parse_document or read_paper).')
        result = project_archive_response(record, offsets[page], max_chars)
        result["page_hint"] = hint
        return result

    async def crawl_docs(self, start_url: str, url_prefix: str = "", max_pages: int = 15,
                         max_depth: int = 2) -> dict:
        """Collect a bounded documentation subtree, honoring robots and inspecting one sitemap.

        Returns source titles and excerpts; full text stays in the local archive.
        """
        if not 1 <= max_pages <= 50 or not 0 <= max_depth <= 5:
            raise ValueError("max_pages must be 1..50 and max_depth 0..5.")
        root = normalize_url(start_url)
        prefix = normalize_url(url_prefix or root)
        if not url_in_scope(root, prefix):
            raise ValueError("start_url must be inside url_prefix (same origin and path boundary).")
        queue = [(0, root)]
        queued = {root: 0}
        visited: set[str] = set()
        results: list[dict] = []
        warnings: list[str] = []
        if max_depth > 0:
            parts = urlsplit(root)
            sitemap = urlunsplit((parts.scheme, parts.netloc, "/sitemap.xml", "", ""))
            try:
                response = await self.fetcher.fetch(sitemap)
                tree = ElementTree.fromstring(response.content)
                if tree.tag.rsplit("}", 1)[-1] == "urlset":
                    for loc in tree.iter():
                        if loc.tag.rsplit("}", 1)[-1] != "loc" or not loc.text:
                            continue
                        try:
                            candidate = normalize_url(loc.text.strip())
                        except ValueError:
                            continue
                        if candidate not in queued and url_in_scope(candidate, prefix):
                            # Sitemap seeds count as a hop, and cannot bypass path depth limits.
                            relative = urlsplit(candidate).path[len(urlsplit(prefix).path.rstrip("/")):]
                            depth = max(1, len([p for p in relative.split("/") if p]))
                            if depth <= max_depth:
                                heapq.heappush(queue, (depth, candidate))
                                queued[candidate] = depth
                        if len(queued) >= max_pages * 10:
                            break
                else:
                    warnings.append("Sitemap index traversal is deferred; following page links instead.")
            except Exception as exc:
                warnings.append(f"Sitemap unavailable: {exc}")
        while queue and len(visited) < max_pages:
            depth, current = heapq.heappop(queue)
            if current in visited or depth != queued[current]:
                continue
            visited.add(current)
            try:
                page = await self._scrape(current, "auto", 24, scope_prefix=prefix)
                if not url_in_scope(page.get("final_url", current), prefix):
                    results.append({"url": current, "error": "Redirect left the requested crawl scope."})
                    continue
                results.append({k: page.get(k) for k in ("url", "title", "engine", "cached")}
                               | {"excerpt": page["markdown"][:500]})
                if depth < max_depth:
                    for candidate in page.get("links", []):
                        if (len(queued) < max_pages * 10 and depth + 1 < queued.get(candidate, 99)
                                and url_in_scope(candidate, prefix)):
                            heapq.heappush(queue, (depth + 1, candidate))
                            queued[candidate] = depth + 1
            except Exception as exc:
                results.append({"url": current, "error": str(exc)})
        return {"results": results, "warnings": warnings, "attempted": len(visited),
                "saved": sum("error" not in r for r in results)}
