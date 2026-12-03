"""Shared application logic. MCP decorators never wrap internal calls."""

from __future__ import annotations

import asyncio
import heapq
import re
from collections import deque
from itertools import zip_longest
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from defusedxml import ElementTree
from trafilatura.utils import decode_file

from .archive import Archive
from .browser import (AUTO_MIN_GAIN_CHARS, BrowserRenderer, JS_SHELL_WARNING, RenderedPage,
                      annotate_rendered_page, js_shell_candidate)
from .config import MIB, Settings
from .documents import parse_document_bytes
from .extraction import extract_html_page as _html_page
from .network import FetchResult, SafeFetcher, normalize_url, url_in_scope
from .news import NewsSearch
from .news_monitor import NewsMonitor
from .research import ArxivSearch
from .scholarly import ScholarlySearch, normalize_identifier
from .jats import extract_jats
from .discovery import WebDiscovery
from .filings import SecFilings
from .pmc_fulltext import (pmc_fulltext_url, pmcid_from_fulltext_url,
                           fetch_pmc_fulltext, extract_pmc_efetch)
from .public_documents import WorldBankDocuments, FederalRegister
from .source_public_text import extract_official_plain_text
from .sources import list_sources
from .review_registry import annotate_reviewed_page
from .response_projection import project_archive_response


def _document_suffix(url: str, content_type: str, content: bytes) -> str | None:
    mime = content_type.split(";", 1)[0].lower()
    if mime == "application/pdf" or content.startswith(b"%PDF-"):
        return ".pdf"
    if mime == "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
        return ".docx"
    suffix = Path(urlsplit(url).path).suffix.lower()
    return suffix if suffix in {".pdf", ".docx"} else None


def _bounded_page(page: dict, max_chars: int = 60000) -> dict:
    result = {k: v for k, v in page.items() if k != "links"}
    text = result.get("markdown", "")
    result.update(markdown=text[:max_chars], content_chars=len(text), truncated=len(text) > max_chars)
    return result


def _official_jats_scope(url: str) -> str | None:
    """The documented Europe PMC OA full-text API, not a generic robots exception."""
    if re.fullmatch(
        r"https://www\.ebi\.ac\.uk/europepmc/webservices/rest/PMC[1-9][0-9]*/fullTextXML", url
    ):
        return url
    return None


class CrawlerService:
    def __init__(self, settings: Settings, *, allow_local_files: bool = True, fetcher=None,
                 browser_driver_factory=None):
        self.settings = settings
        self.allow_local_files = allow_local_files
        self.archive = Archive(settings.db_path)
        self.fetcher = fetcher or SafeFetcher(max_bytes=settings.max_download_bytes,
                                              concurrency=6 if settings.profile == "lite" else 12,
                                              sec_contact_email=settings.sec_contact_email)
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
                      fallback_title_provenance: str | None = None) -> dict:
        if mode not in {"auto", "static", "dynamic"}:
            raise ValueError("mode must be auto, static or dynamic.")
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
            if document_only and cached.get("engine") not in {"pypdf", "python-docx"}:
                raise ValueError("URL is not a supported PDF or DOCX document.")
            if scope_prefix and not url_in_scope(cached.get("final_url", clean), scope_prefix):
                raise ValueError("Cached redirect is outside the requested crawl scope.")
            return cached
        api_scope = _official_jats_scope(clean)
        pmc_id = pmcid_from_fulltext_url(clean)
        rendered = None
        if dynamic:
            api_scope = pmc_id = None  # official XML routes are API reads, never browser renders
            rendered = await self.browser.render(clean)
            response = FetchResult(rendered.final_url, rendered.html, "text/html; charset=utf-8", 200)
        elif pmc_id:
            response = await fetch_pmc_fulltext(self.fetcher, clean)
        elif api_scope:
            # Official API access follows its API policy. A redirect cannot leave
            # this endpoint and inherit that exception on an ordinary website.
            response = await self.fetcher.fetch(clean, respect_robots=False, scope_prefix=api_scope)
        else:
            response = await self.fetcher.fetch(clean, scope_prefix=scope_prefix)
        fetched_at = datetime.now(timezone.utc)
        suffix = None if dynamic else _document_suffix(response.url, response.content_type, response.content)
        if document_only and not suffix:
            raise ValueError("URL is not a supported PDF or DOCX document.")
        html_page = False
        if suffix:
            async with self._document_sem:
                page = await asyncio.to_thread(parse_document_bytes, response.content, suffix,
                                               max_input_bytes=self.settings.max_download_bytes)
            page.setdefault("published_at", None)
            page.setdefault("authors", [])
        else:
            async with self._text_sem:
                mime = response.content_type.split(";", 1)[0].lower()
                if mime in {"application/xml", "text/xml", "application/jats+xml"} or api_scope or pmc_id:
                    parser = extract_pmc_efetch if pmc_id else extract_jats
                    page = await asyncio.to_thread(parser, response.content, response.url)
                    if not page.get("full_text"):
                        raise ValueError("This XML contains metadata or an abstract, not a full article body.")
                elif mime and mime not in {"text/html", "application/xhtml+xml", "text/plain"}:
                    raise ValueError(f"Unsupported content type: {mime}")
                elif mime == "text/plain":
                    page = await asyncio.to_thread(extract_official_plain_text, response.content, response.url)
                    if page is None:
                        page = {"title": response.url, "markdown": decode_file(response.content),
                                "engine": "text", "published_at": None, "authors": [],
                                "links": [], "warnings": []}
                else:
                    page = await asyncio.to_thread(_html_page, response.content, response.url)
                    html_page = True
        if html_page:
            page, response = await self._browser_stage(page, response, clean, mode, scope_prefix, rendered)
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
        self.archive.save(page, fetched_at=fetched_at.timestamp())
        return page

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
                         ttl_hours: int = 24) -> dict:
        """Read a public article, web page or PDF; save full text locally with its source.

        Returns up to 60,000 characters. Use read_archive for further sections.
        mode=dynamic renders JavaScript pages in headless Chromium and works only when the
        operator enabled CRAWLER_BROWSER; auto retries a near-empty JavaScript shell once.
        ttl_hours=0 refreshes the source.
        """
        return _bounded_page(await self._scrape(url, mode, ttl_hours))

    async def parse_document(self, url_or_path: str) -> dict:
        """Read PDF/DOCX from a public URL or the local inbox; archive the extracted text.

        Local paths work only through local CLI/stdio. HTTP accepts public URLs only.
        Scanned PDFs require OCR, which is not included in this Lite release.
        """
        if urlsplit(url_or_path).scheme.lower() in {"http", "https"}:
            return _bounded_page(await self._scrape(url_or_path, "static", 24, document_only=True))
        if not self.allow_local_files:
            raise ValueError("HTTP에서는 로컬 파일 경로를 읽을 수 없습니다. 공개 문서 URL을 사용하세요.")
        root = self.settings.document_root.resolve()
        candidate = Path(url_or_path).expanduser()
        if not candidate.is_absolute():
            candidate = root / candidate
        path = candidate.resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError("문서를 CRAWLER_DOCUMENT_ROOT(inbox) 안에 넣고 파일명을 지정하세요.")
        if path.suffix.lower() not in {".pdf", ".docx"}:
            raise ValueError("Only PDF and DOCX files are supported.")
        with path.open("rb") as stream:
            data = stream.read(self.settings.max_download_bytes + 1)
        if len(data) > self.settings.max_download_bytes:
            raise ValueError(f"Document exceeds the {self.settings.max_download_bytes / MIB:g} MiB input limit.")
        async with self._document_sem:
            page = await asyncio.to_thread(parse_document_bytes, data, path.suffix.lower(),
                                           max_input_bytes=self.settings.max_download_bytes)
        if not page.get("markdown", "").strip():
            raise ValueError("추출할 텍스트가 없습니다. 스캔 PDF에는 OCR이 필요합니다.")
        fetched_at = datetime.now(timezone.utc)
        page.update(url=path.as_uri(), title=page.get("title") or path.name,
                    published_at=None, cached=False, fetched_at=fetched_at.isoformat())
        page = annotate_reviewed_page(page)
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
        detail: Literal["compact", "full"] = "compact",
    ) -> dict:
        """Find scholarly evidence across academic indexes for a research question.

        Choose concise search terms (usually English) from the user's question;
        users need not name a source. Default routing searches several indexes.
        Split a broad question into several queries and compare findings; this
        tool has no hidden language model or automatic translation. Sources are
        arxiv, pubmed, europepmc, crossref, openalex. Results are metadata, not
        proof that full text was read. Per-source failures and routing are shown.
        Use resolve_paper/read_paper for a selected identifier or full-text URL.
        Successful metadata can be reused for five minutes within this session;
        refresh=True requests a fresh lookup. Failed sources remain explicit.
        Every source supplies a larger candidate pool (plus OpenAlex's most-cited
        matches); versions of one work (preprint and journal article) are merged,
        and the pool is re-ranked by title/abstract term match, citations and
        agreement between sources. The routing line states what was done.
        detail="compact" (default) returns per result: title, authors, year, venue,
        ids, cited_by, one best full-text URL, abstract snippet and sources;
        detail="full" returns every provider field and the evidence behind it.
        """
        return await self.scholarly.search(
            query, sources=sources, limit=limit, year_from=year_from, year_to=year_to,
            open_access_only=open_access_only, discipline=discipline, refresh=refresh,
            detail=detail,
        )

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
        refresh: bool = False,
    ) -> dict:
        """Read and archive a selected scholarly identifier or public full-text URL.

        Identifiers are resolved through official indexes. Up to three distinct
        full-text candidates are attempted, preferring structured JATS to PDF.
        Returned metadata, actually read document and failed attempts remain
        separate. Access restrictions are reported; abstracts are not full text.
        Long documents stay complete in the archive; use read_archive for chunks.
        refresh bypasses metadata cache; ttl_hours=0 also refetches document bytes.
        """
        if not isinstance(identifier, str) or not 1 <= len(identifier.strip()) <= 4096:
            raise ValueError("identifier must contain 1 to 4096 characters.")
        if isinstance(ttl_hours, bool) or not isinstance(ttl_hours, int) or not 0 <= ttl_hours <= 720:
            raise ValueError("ttl_hours must be between 0 and 720.")
        identifier = identifier.strip()
        candidates = []
        resolved = None
        resolve_fallback = False

        def from_resolution(resolution):
            found = []
            for paper in (resolution or {}).get("results", []):
                if pmcid := (paper.get("identifiers") or {}).get("pmcid"):
                    found.append(({"url": pmc_fulltext_url(pmcid), "format": "jats"}, paper))
                for candidate in paper.get("fulltext_urls", []):
                    if isinstance(candidate, dict) and candidate.get("url"):
                        found.append((candidate, paper))
            priority = {"jats": 0, "xml": 0, "jats_xml": 0, "pdf": 1, "html": 2}
            found.sort(key=lambda item: priority.get(item[0].get("format", ""), 3))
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
        if direct_url or _official_jats_scope(identifier):
            candidates.append(({"url": identifier, "format": "unknown"}, None))
        else:
            normalized = normalize_identifier(identifier)
            if normalized.startswith("pmcid:"):
                # The full-text API includes the article's actual metadata;
                # direct PMCID reads need not wait for discovery indexes first.
                candidates.append(({"url": pmc_fulltext_url(normalized.split(":", 1)[1]),
                                    "format": "jats"}, None))
                # Some PMC records (letters, scans) have no XML body; resolve only if needed.
                resolve_fallback = True
            else:
                resolved = await self.resolve_paper(identifier, sources=sources, refresh=refresh)
                candidates.extend(from_resolution(resolved))
        attempts, seen, warnings_extra = [], set(), []
        pending = deque(candidates)
        while True:
            if not pending and resolve_fallback and len(attempts) < 3:
                resolve_fallback = False
                try:
                    resolved = await self.resolve_paper(identifier, sources=sources, refresh=refresh)
                    pending.extend(from_resolution(resolved))
                except Exception as exc:
                    warnings_extra.append("Metadata resolution fallback failed "
                                          f"({type(exc).__name__}); no further candidates were found.")
            if not pending or len(attempts) >= 3:
                break
            candidate, paper = pending.popleft()
            try:
                url = normalize_url(candidate["url"])
                if url in seen:
                    continue
                seen.add(url)
                extra = {}
                if isinstance(title := (paper or {}).get("title"), str) and title.strip():
                    # The archive's FTS weights titles, so a titleless PDF should carry the
                    # resolved bibliographic title instead of its file name.
                    names = [n for n in ((paper.get("sources") or [paper.get("source_engine")]))
                             if isinstance(n, str) and n]
                    extra = {"fallback_title": title.strip(),
                             "fallback_title_provenance": "Resolved scholarly metadata"
                             + (f" ({', '.join(names)})" if names else "")}
                page = await self._scrape(url, "static", ttl_hours, **extra)
                if page.get("full_text") is False or (page.get("quality") or {}).get("body_usable") is False:
                    metadata_only = page.get("content_scope") in {
                        "abstract_metadata_or_references", "cover_metadata_only",
                    }
                    attempts.append({"url": url, "status": "metadata_only" if metadata_only else "needs_review",
                                     "engine": page.get("engine"),
                                     "content_scope": page.get("content_scope"),
                                     "body_usable_reasons": (page.get("quality") or {}).get("body_usable_reasons", []),
                                     "warnings": list(page.get("warnings", []))})
                    # Only source-adapter-validated links for this exact article
                    # are eligible, never arbitrary page links or search results.
                    # Every follow-up still uses normal URL/robots/fetch limits.
                    links = (page.get("scholarly_landing") or {}).get("full_text_links", [])
                    for target in reversed(links[:3]):
                        if isinstance(target, str):
                            pending.appendleft(({"url": target, "format": "pdf"}, paper))
                    continue
                attempts.append({"url": url, "status": "read", "engine": page.get("engine")})
                warnings = list(page.get("warnings", []))
                body_presence = "structured_article_body" if page.get("full_text") is True else "unverified"
                if body_presence == "unverified":
                    warnings.append("Document text was read; completeness of the article body is not structurally verified.")
                return {"status": "read", "paper": paper, "document": _bounded_page(page),
                        "attempts": attempts, "resolution": resolved,
                        "body_presence": body_presence, "warnings": warnings}
            except (ValueError, OSError) as exc:
                attempts.append({"url": candidate["url"], "status": "unavailable", "error": str(exc)})
        return {"status": "unavailable", "paper": None, "document": None,
                "resolution": resolved, "attempts": attempts, "body_presence": "not_read",
                "warnings": ["No usable full article body was read. Metadata, abstracts and unusable extractions are not full text.",
                             *warnings_extra]}

    def search_archive(self, query: str, limit: int = 10) -> list[dict]:
        """Search saved text offline with FTS5; return source links, excerpts and extraction warnings.

        Whole-word matches come first, then prefix matches that tolerate Korean particles and
        endings; each result is marked `match`. Substrings inside compound words are not matched.
        """
        return self.archive.search(query, limit)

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
                     field: str | None = None) -> dict:
        """Read saved Markdown offline with compact citation, quality and warning metadata.

        Use the URL from search_archive. Omitted metadata paths are listed in metadata_fields.
        Set field='tables' or a JSON Pointer such as '/tables/0' to read stored metadata;
        field='' selects the complete archived object. Field views return value_json text:
        concatenate its pages, then JSON-decode to recover the exact value.
        Offsets count characters; follow next_offset. Each compact structured result is
        at most 48 KiB, so UTF-8-heavy excerpts may contain fewer than max_chars characters.
        The transport may serialize that result more than once. Saved data is unchanged.
        """
        if offset < 0 or not 100 <= max_chars <= 40000:
            raise ValueError("offset must be >=0; max_chars must be between 100 and 40000.")
        key = normalize_url(url) if urlsplit(url).scheme in {"http", "https"} else url
        page = self.archive.get(key, 10**12)
        if not page:
            raise ValueError("이 URL은 보관함에 없습니다. 먼저 scrape_url 또는 parse_document로 저장하세요.")
        return project_archive_response(page, offset, max_chars, field=field)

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
