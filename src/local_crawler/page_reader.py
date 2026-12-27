"""Read one URL for a site crawl through the ordinary safe pipeline of `CrawlerService`.

robots, address checks, rendering, documents and the archive are the service's. This module adds
what a crawl needs on top: the job's scope on every hop, links from the whole final document,
declared robots rules, validators for a cheap later check, and failures with stable codes.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import math
import re
import socket
import sqlite3
import time
from collections.abc import Mapping
from datetime import datetime
from urllib.parse import urlsplit

from lxml import etree, html as lxml_html

from ._parser_workers import run_parser
from ._pdf_access import COPYING_FORBIDDEN
from .archive import NewerCapturePreserved
from .browser import BrowserUnavailable
from .crawl_contract import (MAX_LINKS_PER_PAGE, MAX_RESULT_BYTES, CrawlScope, PageRead, ReadOptions,
                             ReadProblem, Validators, is_private)
from .devdocs import CachedHTMLScopeUnavailable
from .document_base import PdfOptions
from .document_formats import BY_ENGINE, KNOWN, LINK_SUFFIXES as DOCUMENT_SUFFIXES, is_pdf_extraction, why_unsupported
from .errors import CrawlerError, error_code
from .html_encoding import decode_html
from .html_facts import collect_links, meta_entries
from .html_visibility import restricted_metadata
from .network import ROBOT_AGENT, CrawlerNetworkError, normalize_url
from .page_source import ParsedPage
from .page_scrape import OCR_UNAVAILABLE, UNWANTED_FORMAT
from .pdf_reading import empty_pdf_message, ocr_notice, ocr_state, pdf_facts
from .render_contract import RenderOptions
from .request_policy import CRAWL_PARALLEL, RequestPolicy
from .urls import absolute_url, retry_after_seconds

MAX_TIMEOUT_SECONDS = 300.0
MAX_RETRY_AFTER_SECONDS = 3600.0
MAX_LINK_CHARS = 1024 * 1024        # all links of one page together; they are stored with the saved copy
MAX_IMAGE_LINKS = 1000
MAX_VALUE_CHARS = 2000
MAX_METADATA_KEYS = 64
MAX_METADATA_BYTES = 32 * 1024
_HTML_TYPES = {"text/html", "application/xhtml+xml"}
_DIRECTIVE = re.compile(r"[a-z][a-z_-]{0,39}")
_VALUED_DIRECTIVES = {"max-snippet", "max-image-preview", "max-video-preview", "unavailable_after"}

_MESSAGES = {
    "robots_denied": "robots.txt 규칙 때문에 이 주소는 읽지 않습니다.",
    "not_public": "공개 인터넷 주소가 아니어서 접속하지 않았습니다.",
    "dns": "호스트 이름의 주소를 찾지 못했습니다.",
    "tls": "TLS 인증서를 확인하지 못해 접속을 중단했습니다.",
    "timeout": "제한 시간 안에 페이지를 읽지 못했습니다.",
    "network": "네트워크 문제로 페이지를 읽지 못했습니다.",
    "http_error": "서버가 오류 상태를 돌려주었습니다.",
    "too_large": "페이지가 크기 한도를 넘습니다.",
    "unsupported": "지원하지 않는 형식이거나 해석할 수 없는 내용입니다.",
    "login": "로그인이나 결제가 필요한 페이지라 읽지 않습니다.",
    "challenge": "봇 확인·차단 페이지라 중단했습니다. 확인 절차를 풀거나 우회하지 않습니다.",
    "empty": "추출할 본문이 없습니다.",
    "out_of_scope": "주소 또는 리디렉션이 크롤 범위를 벗어났습니다.",
    "internal": "페이지를 처리하는 중 내부 오류가 났습니다.",
}


def _problem(code: str, *, status: int | None = None, retryable: bool = False,
             retry_after: float | None = None, detail: str = "") -> ReadProblem:
    message = _MESSAGES[code] + (f" (HTTP {status})" if status else "") + (f" {detail}" if detail else "")
    return ReadProblem(message, code=code, status_code=status, retryable=retryable, retry_after=retry_after)


def parse_retry_after(value: object, *, now: float | None = None) -> float | None:
    return retry_after_seconds(value, now=now, cap=MAX_RETRY_AFTER_SECONDS)


def _transient_status(status: int | None) -> bool:
    return status is not None and (status in {408, 425, 429} or 500 <= status <= 599)


def _from_network(exc: CrawlerNetworkError) -> ReadProblem:
    code, status = exc.code, exc.status_code
    after = parse_retry_after(exc.retry_after)
    if code == "dns_error":
        # "Try again" from the resolver may pass; a name that does not exist will not.
        cause = exc.__cause__
        return _problem("dns", retryable=isinstance(cause, socket.gaierror) and cause.errno == socket.EAI_AGAIN)
    if code == "non_public_destination":
        return _problem("not_public")
    if code == "invalid_public_url":
        return _problem("unsupported", detail="올바른 http(s) 주소가 아닙니다.")
    if code == "redirect_out_of_scope":
        return _problem("out_of_scope")
    if code == "robots_disallowed":
        return _problem("robots_denied")
    if code == "robots_unavailable":
        # Unknown rules mean no reading now; a busy server may answer later.
        return _problem("robots_denied", status=status, retryable=_transient_status(status), retry_after=after,
                        detail="robots.txt를 확인할 수 없었습니다.")
    if code == "robots_pacing_limit":
        return _problem("timeout", retryable=True, retry_after=after,
                        detail="robots.txt의 요청 간격이 깁니다.")
    if code == "timeout":
        return _problem("timeout", retryable=True)
    if code == "tls_error":
        return _problem("tls")
    if code in {"network_error", "partial_response"}:
        return _problem("network", status=status if _transient_status(status) else None, retryable=True)
    if code in {"too_large", "download_byte_limit"}:
        return _problem("too_large", status=status)
    if code in {"redirect_error", "decode_error"}:
        return _problem("network")
    if status is not None:
        if status in {401, 402, 407}:
            return _problem("login", status=status)
        return _problem("http_error", status=status, retryable=_transient_status(status), retry_after=after)
    return _problem("internal")


_BROWSER_FAILED = "브라우저 렌더링에 실패했습니다."
# What a failure that is not the network's own means for a page, by code: (reason, retryable, detail).
# Every code that is not listed is "unsupported".
_REASONS = {
    "challenge": ("challenge", False, ""),
    "login_required": ("login", False, ""),
    "empty": ("empty", False, ""),
    "pdf_no_extracted_text": ("empty", False, ""),
    "rejection_page": ("empty", False, ""),
    "too_large": ("too_large", False, ""),
    "download_byte_limit": ("too_large", False, ""),
    "redirect_out_of_scope": ("out_of_scope", False, ""),
    "robots_disallowed": ("robots_denied", False, ""),
    "robots_unavailable": ("robots_denied", False, ""),
    "robots_pacing_limit": ("robots_denied", False, ""),
    "non_public_destination": ("not_public", False, ""),
    "timeout": ("timeout", True, ""),
    "redirect_error": ("network", False, "HTML 새로고침이 반복됩니다."),
    "browser_error": ("network", True, _BROWSER_FAILED),
    "partial_response": ("network", True, _BROWSER_FAILED),
    "navigation_refused": ("network", False, _BROWSER_FAILED),
    "browser_disconnected": ("internal", True, "브라우저 연결이 끊어졌습니다."),
    "browser_unavailable": ("unsupported", False, "브라우저를 사용할 수 없습니다."),
    "encrypted_document": ("unsupported", False, "암호로 보호된 문서입니다."),
    "parser_limit": ("unsupported", False, "문서가 처리 한도를 넘습니다."),
    "newer_capture_preserved": ("internal", True, ""),
}


def _from_code(exc: CrawlerError) -> ReadProblem:
    code = error_code(exc)
    if code == "http_error" and (status := getattr(exc, "status_code", None)) is not None:
        if status in {401, 402, 407}:
            return _problem("login", status=status)
        return _problem("http_error", status=status, retryable=_transient_status(status))
    reason, retryable, detail = _REASONS.get(code, ("unsupported", False, ""))
    token, _, kind = exc.diagnostic.partition(":")
    if token == "unsupported_document_format" and kind in KNOWN:
        detail = why_unsupported("." + kind)
    elif token == UNWANTED_FORMAT:
        detail = "요청이 이 파일 형식을 읽지 않도록 했습니다."
    elif token == OCR_UNAVAILABLE:
        detail = ocr_state()["reason"]
    elif token == COPYING_FORBIDDEN:
        detail = "작성자가 글자 복사를 금지한 PDF입니다."
    return _problem(reason, retryable=retryable, detail=detail)


def _classify(exc: BaseException, refused: list[str]) -> ReadProblem:
    """The stable code of a pipeline failure. It is decided by type and code; exception text is never read."""
    # A driver can abort on the gate refusal before returning a navigation result.
    if refused and error_code(exc) in ("navigation_refused", "browser_error"):
        return _problem("out_of_scope")
    current: BaseException | None = exc
    for _ in range(6):
        if current is None:
            break
        if isinstance(current, ReadProblem):
            return current
        if isinstance(current, CrawlerNetworkError):
            return _from_network(current)
        if isinstance(current, CrawlerError):
            return _from_code(current)
        if isinstance(current, TimeoutError):
            return _problem("timeout", retryable=True)
        if isinstance(current, (sqlite3.Error, OSError)):
            return _problem("internal", retryable=True)
        current = current.__cause__
    return _problem("unsupported" if isinstance(exc, ValueError) else "internal")


# ---- What the final document declares ------------------------------------------------------

def _clean_text(value: object, limit: int = MAX_VALUE_CHARS) -> str:
    text = " ".join(str(value or "")[:limit * 2].split())[:limit]
    return text.encode("utf-8", "replace").decode("utf-8")      # lone surrogates cannot be stored


def _absolute(raw: str, base: str) -> str | None:
    raw = raw.strip()                             # an empty link or a bare fragment names no other page
    return absolute_url(raw, base) if raw and not raw.startswith("#") else None


def robots_directives(values: list[str], *, header: bool = False) -> set[str]:
    """Directives of meta robots contents, or of X-Robots-Tag where a name may limit them to one agent."""
    found: set[str] = set()
    for value in values:
        ours = True
        for part in value[:MAX_VALUE_CHARS].lower().split(","):
            name, colon, rest = part.strip().partition(":")
            name = name.strip()
            if colon and name in _VALUED_DIRECTIVES:
                continue
            if colon and header:
                # "otherbot: noindex, nofollow" addresses the rest of the list to that agent.
                ours = name in {"robots", ROBOT_AGENT.lower()}
                name = rest.strip()
            if ours and _DIRECTIVE.fullmatch(name) and len(found) < 32:
                found.update({"noindex", "nofollow"} if name == "none" else {name})
    return found


def _parsed(page: ParsedPage):
    """The page's shared tree, failing loudly where nothing can be read."""
    page.text       # binary and document bytes raise their own ValueError
    if page.root is None:
        raise etree.ParserError("Document is empty")
    return page.root


def _document_facts(page: ParsedPage) -> dict:
    """Links, images, canonical, meta robots and metadata of one whole HTML document."""
    root = _parsed(page)
    base = page.base_url
    links, links_cut = collect_links((node.get("href", "") for node in root.iter("a", "area")),
                                     lambda href: _absolute(href, base),
                                     limit=MAX_LINKS_PER_PAGE, char_limit=MAX_LINK_CHARS)
    images: dict[str, None] = {}
    canonical, robots, favicon = None, [], None
    metadata: dict = {}
    for node in root.iter("img", "meta", "link", "title"):
        if node.tag == "img":
            source = node.get("src", "")
            if not source or source.startswith("data:"):
                source = node.get("data-src") or node.get("data-original") or ""
            target = _absolute(source, base)
            if target and len(images) < MAX_IMAGE_LINKS:
                images[target] = None
        elif node.tag == "link":
            rel = node.get("rel", "").lower().split()
            target = _absolute(node.get("href", ""), base)
            if "canonical" in rel and canonical is None and any(p.tag == "head" for p in node.iterancestors()):
                canonical = target
            if "icon" in rel and favicon is None:
                favicon = target
        elif node.tag == "meta":
            key, content = next(meta_entries((node,), ("name", "property")))
            key, value = key.strip(), _clean_text(content)
            if not value or len(key) > 100:
                continue
            if key in {"robots", ROBOT_AGENT.lower()}:
                robots.append(value)
            elif key in {"description", "keywords"} or key.startswith(("og:", "article:")):
                if restricted_metadata(node):
                    continue
                if key == "article:tag":
                    tags = metadata.setdefault(key, [])
                    if len(tags) < 20:
                        tags.append(value[:200])
                elif len(metadata) < MAX_METADATA_KEYS:
                    metadata.setdefault(key, value)
        elif "title" not in metadata and any(p.tag == "head" for p in node.iterancestors()):
            if value := _clean_text(node.text_content()):
                metadata["title"] = value
    if language := _clean_text(root.get("lang") or root.get("{http://www.w3.org/XML/1998/namespace}lang"), 35):
        metadata["language"] = language
    if favicon:
        metadata["favicon"] = favicon
    while len(json.dumps(metadata, ensure_ascii=False).encode("utf-8")) > MAX_METADATA_BYTES:
        metadata.popitem()
    return {"links": links, "links_truncated": links_cut, "images": list(images),
            "canonical_url": canonical, "robots": sorted(robots_directives(robots)), "metadata": metadata}


def _document_type(page: dict, mime: str) -> str:
    """By the reader that opened it: servers name many documents wrongly. One reader opens all kinds of pictures."""
    known = BY_ENGINE[page["engine"]].mimes
    return mime if mime in known else known[0]


def _clean_html(page: ParsedPage) -> str:
    """The body without scripts, hidden blocks and handlers, with absolute addresses."""
    root = copy.deepcopy(_parsed(page))
    drop = root.xpath("//script|//style|//noscript|//template|//iframe|//object|//embed|//meta|//link|//base"
                      "|//*[@hidden]|//*[contains(translate(@style,' ',''),'display:none')]")
    for node in drop:
        if node.getparent() is not None:
            node.drop_tree()
    for node in root.iter(etree.Element):
        for name in list(node.attrib):
            if name.lower().startswith("on") or name.lower() == "style":
                del node.attrib[name]
        for name in ("href", "src"):
            if (value := node.get(name)) is not None:
                target = _absolute(value, page.url)
                if target:
                    node.set(name, target)
                elif not value.startswith("#"):
                    del node.attrib[name]
    content = root.find("body")
    return lxml_html.tostring(content if content is not None else root, encoding="unicode")


def _page_facts(page: ParsedPage) -> dict:
    try:
        return _document_facts(page)
    except (ValueError, etree.LxmlError, RecursionError):
        return {"failed": True}


def _bounded(text: str | None, limit: int) -> str | None:
    return text if text is None or len(text.encode("utf-8", "replace")) <= limit else None


def _strings(value: object, limit: int) -> tuple[str, ...]:
    """Archived lists are data: keep strings, or the address of a link/image record."""
    result: dict[str, None] = {}
    for item in value if isinstance(value, list) else []:
        if isinstance(item, Mapping):
            item = item.get("url") or item.get("src")
        if isinstance(item, str) and item.startswith(("http://", "https://")) and len(result) < limit:
            result[item] = None
    return tuple(result)


class ServicePageReader:
    """`PageReader` on top of one `CrawlerService`; safe to share between concurrent tasks."""

    def __init__(self, service, *, crawl_interval: float | None = None):
        # Seconds between requests to one host when the reads belong to a crawl; None: the ordinary pace.
        # The scheduler of the crawl bounds the requests per host then.
        self.service = service
        self.pace = {} if crawl_interval is None else {"interval": crawl_interval, "parallel": CRAWL_PARALLEL}

    async def crawl_delay(self, url: str) -> float | None:
        rules = getattr(self.service.fetcher, "robots_rules", None)
        if rules is None:
            return None
        try:
            delay, _ = await rules(url)
        except Exception as exc:
            raise _classify(exc, []) from None
        if delay is None or math.isnan(delay):
            return None
        return min(delay, 86400.0)

    async def read(self, url: str, options: ReadOptions, *, scope: CrawlScope | None = None,
                   validators: Validators | None = None) -> PageRead:
        refused: list[str] = []

        def check(target: str) -> None:
            if scope is None:
                return
            try:
                reason = scope.reason(target)
            except Exception:
                reason = "scope_error"      # an undecided address is not in the job
            if reason is not None:
                refused.append(target)
                raise CrawlerNetworkError("URL left the crawl scope.", url=target, code="redirect_out_of_scope")

        seconds = options.timeout_seconds
        seconds = min(seconds, MAX_TIMEOUT_SECONDS) if seconds > 0 else 0.0   # NaN ends at once
        deadline = None
        ends = time.monotonic() + seconds
        try:
            try:
                clean = normalize_url(url)
            except ValueError:
                raise _problem("unsupported", detail="주소 형식이 올바르지 않습니다.") from None
            check(clean)
            async with asyncio.timeout(seconds) as deadline:
                return await self._read(clean, options, validators, check, ends)
        except ReadProblem:
            raise
        except Exception as exc:        # CancelledError is not an Exception and passes through
            if deadline is not None and deadline.expired():
                raise _problem("timeout", retryable=True) from None
            problem = _classify(exc, refused)
            if error_code(exc) == "pdf_no_extracted_text":
                problem = _problem("empty", detail=await asyncio.to_thread(empty_pdf_message, options.pdf_mode))
            if problem.code == "empty":
                await self._add_links(problem, getattr(exc, "crawl_capture", None), check)
            raise problem from None

    async def _add_links(self, problem: ReadProblem, capture, check) -> None:
        """A menu, frameset or image page has no text to keep, but its links still lead on."""
        document = getattr(capture, "document", None)
        if document is None:
            return
        mime = capture.content_type.split(";", 1)[0].strip().lower()
        try:
            check(capture.final_url)
            facts = {}
            if not mime or mime in _HTML_TYPES:
                facts = await run_parser(self.service._text_sem, _page_facts, document)
        except Exception:
            return
        header = {str(key).lower(): value for key, value in capture.headers.items()}.get("x-robots-tag", "")
        problem.links, problem.final_url = tuple(facts.get("links", ())), capture.final_url
        problem.robots_directives = frozenset(facts.get("robots", ())) | robots_directives([header], header=True)

    async def _read(self, url: str, options: ReadOptions, validators: Validators | None, check, ends: float) -> PageRead:
        service, warnings = self.service, []
        mode, max_age = options.mode, max(int(options.max_age_seconds), 0)
        render = None
        is_document = urlsplit(url).path.lower().endswith(DOCUMENT_SUFFIXES)
        if is_document and mode == "dynamic":
            mode = "auto"
        if (options.wait_for_selector is not None or options.wait_ms or options.mobile or options.screenshot
                or (mode == "dynamic" and not options.include_frames)):
            try:
                render = RenderOptions(wait_for_selector=options.wait_for_selector, wait_ms=options.wait_ms,
                                       mobile=options.mobile, screenshot=options.screenshot,
                                       include_frames=options.include_frames)
            except (ValueError, TypeError):
                raise _problem("unsupported", detail="렌더링 옵션이 올바르지 않습니다.") from None
        if render is not None and (mode == "static" or is_document):
            render = None
            warnings.append("정적 읽기나 문서에는 화면 옵션(대기·모바일·스크린샷)을 적용하지 않았습니다.")
        if render is not None:
            try:
                service._require_browser_available()
            except BrowserUnavailable:
                if mode == "dynamic":
                    raise
                render = None
                warnings.append("브라우저를 사용할 수 없어 화면 옵션 없이 읽었습니다.")
        conditional = {}
        if validators is not None:
            conditional = {name: value for name, value in (("etag", validators.etag),
                                                           ("last_modified", validators.last_modified)) if value}
        if options.raw_html or options.html or options.screenshot or options.pdf_blocks or options.keep_tree:
            max_age = 0         # these are not kept in the saved copy
        extra: dict = {}
        pdf = PdfOptions(options.pdf_mode, options.pdf_blocks, options.pdf_seconds)
        refuse = frozenset(name for name, wanted in (("pdf", options.read_pdf), ("image", options.read_images)) if not wanted)

        async def finalize(page: dict, capture) -> None:
            check(capture.final_url)        # before anything from outside the job is saved
            rendered = page.get("rendering") == "browser"
            mime = capture.content_type.split(";", 1)[0].strip().lower()
            document = page.get("engine") in BY_ENGINE
            is_html = not document and (rendered or mime in _HTML_TYPES)
            facts = await run_parser(service._text_sem, _page_facts, capture.document) if is_html else {}
            if not is_html or facts.get("failed"):
                if facts.get("failed"):
                    extra["warning"] = "HTML 구조를 다시 읽지 못해 링크 목록이 불완전할 수 있습니다."
                facts = {"links": list(_strings(page.get("links"), MAX_LINKS_PER_PAGE)),
                         "images": list(_strings(page.get("images"), MAX_IMAGE_LINKS)),
                         "canonical_url": None, "robots": [], "metadata": {}}
            headers = {str(key).lower(): value for key, value in capture.headers.items()}
            facts["robots"] = sorted(set(facts["robots"])
                                     | robots_directives([headers.get("x-robots-tag", "")], header=True))
            if "language" not in facts["metadata"] and headers.get("content-language"):
                facts["metadata"]["language"] = _clean_text(headers["content-language"], 35)
            # A 304 of the server's shell says nothing about a rendered page or an HTML refresh target.
            checkable = not rendered and not capture.navigated and capture.status_code == 200
            facts.update(status_code=capture.status_code, rendered=rendered,
                         content_type=_document_type(page, mime) if document else "text/html" if rendered else mime,
                         etag=_clean_text(headers.get("etag"), 1024) or None if checkable else None,
                         last_modified=_clean_text(headers.get("last-modified"), 200) or None if checkable else None)
            if validators is not None and validators.sitemap_lastmod:
                facts["sitemap_lastmod"] = _clean_text(validators.sitemap_lastmod, 64)
            page["crawl_read"] = facts
            for name in ("blocks", "page_sizes"):
                extra[name] = page.pop(name, None)      # for this answer only, never saved
            if options.keep_tree and is_html:
                extra["document"] = capture.document
            if not document:
                if options.raw_html:
                    source = capture.source_body if capture.source_body is not None else capture.document.raw
                    extra["raw_html"] = (await asyncio.to_thread(decode_html, source, capture.final_url))[0]
                if options.html and is_html:
                    extra["html"] = await run_parser(service._text_sem, _clean_html, capture.document)

        async def capture_once(age: int):
            return await service.capture_for_crawl(url, mode=mode, max_age_seconds=age, render_options=render,
                                                   conditional=conditional, finalize=finalize,
                                                   policy=RequestPolicy(check_page=check, **self.pace),
                                                   store=options.store, pdf=pdf, deadline=ends,
                                                   first_pages=options.pdf_max_pages, refuse=refuse)

        try:
            capture = await capture_once(max_age)
        except CachedHTMLScopeUnavailable:
            capture = await capture_once(0)
        except NewerCapturePreserved:
            capture = await capture_once(0)     # another read of this URL saved first
        page = capture.page
        # A copy saved by an ordinary scrape kept no menu links: read the site again.
        if page and page.get("cached") and (not isinstance(page.get("crawl_read"), dict)
                                            and page.get("engine") not in BY_ENGINE):
            capture = await capture_once(0)
            page = capture.page

        if capture.not_modified:
            check(capture.final_url)
            headers = {str(key).lower(): value for key, value in capture.headers.items()}
            return PageRead(
                url=url, final_url=capture.final_url, status_code=304, not_modified=True,
                robots_directives=frozenset(robots_directives([headers.get("x-robots-tag", "")], header=True)),
                validators=Validators(etag=headers.get("etag") or validators.etag,
                                      last_modified=headers.get("last-modified") or validators.last_modified,
                                      sitemap_lastmod=validators.sitemap_lastmod,
                                      content_sha256=validators.content_sha256, fetched_at=time.time()),
                content_sha256=validators.content_sha256 or "", bytes_downloaded=capture.bytes_downloaded,
                warnings=tuple(warnings))
        check(page.get("final_url") or url)     # a saved copy may have been redirected elsewhere
        return await asyncio.to_thread(self._page_read, url, options, capture, extra, warnings)

    def _page_read(self, url, options, capture, extra, warnings) -> PageRead:
        page = capture.page
        if is_private(page):
            raise _problem("login")
        final_url = page.get("final_url") or url
        facts = page.get("crawl_read") if isinstance(page.get("crawl_read"), dict) else {}
        warnings += [_clean_text(item) for item in (page.get("warnings") or [])[:20]]
        if "warning" in extra:
            warnings.append(extra["warning"])
        if facts.get("links_truncated"):
            warnings.append("링크가 너무 많아 일부만 담았습니다.")
        markdown = page.get("markdown", "")
        encoded = markdown.encode("utf-8", "replace")
        digest = hashlib.sha256(encoded).hexdigest()
        if len(encoded) > MAX_RESULT_BYTES:
            markdown = encoded[:MAX_RESULT_BYTES].decode("utf-8", "ignore")
            warnings.append("본문이 저장 한도를 넘어 앞부분만 담았습니다.")
        if page.get("next_pages") or page.get("next_chapters"):
            warnings.append("긴 문서의 앞부분만 추출했습니다.")
        metadata = dict(facts.get("metadata") or {})
        if page.get("full_text") is False:
            metadata["full_text"] = False
        if is_pdf_extraction(page):
            warnings.append(ocr_notice(page))
            metadata |= pdf_facts(page | {"markdown": markdown}, most=options.pdf_max_pages, spans=options.pdf_pages)
            if options.pdf_blocks:
                metadata["pdfBlocks"] = {"items": extra.get("blocks") or [], "sizes": {
                    str(number): size for number, size in (extra.get("page_sizes") or {}).items()}}
        for name, key in (("published_at", "published_at"), ("authors", "authors"), ("title", "title")):
            value = page.get(name)
            if isinstance(value, str) and value:
                metadata.setdefault(key, _clean_text(value))
            elif isinstance(value, list) and value:
                metadata.setdefault(key, [_clean_text(item, 200) for item in value[:20]])

        limited = {}
        for name in ("raw_html", "html"):
            wanted = getattr(options, name)
            limited[name] = _bounded(extra.get(name), MAX_RESULT_BYTES) if wanted else None
            if wanted and limited[name] is None:
                warnings.append(f"{'원본' if name == 'raw_html' else '정리한'} HTML은 제공할 수 없습니다"
                                "(문서 형식이거나 크기 한도 초과).")
        screenshot = None
        if options.screenshot:
            png = getattr(capture.screenshot, "png", None)
            if isinstance(png, (bytes, bytearray)) and 0 < len(png) <= MAX_RESULT_BYTES:
                screenshot = bytes(png)
            else:
                warnings.append("스크린샷을 만들지 못했거나 크기 한도를 넘었습니다.")
        fetched_at = None
        try:
            fetched_at = datetime.fromisoformat(page["fetched_at"]).timestamp()
        except (KeyError, TypeError, ValueError):
            pass
        engine = page.get("engine")
        return PageRead(
            url=url, final_url=final_url, status_code=facts.get("status_code", 200),
            title=_clean_text(page.get("title")), markdown=markdown,
            links=_strings(facts.get("links", page.get("links")), MAX_LINKS_PER_PAGE),
            images=_strings(facts.get("images", page.get("images")), MAX_IMAGE_LINKS),
            metadata=metadata, canonical_url=facts.get("canonical_url"),
            robots_directives=frozenset(facts.get("robots") or ()),
            content_type=facts.get("content_type") or (BY_ENGINE[engine].mimes[0] if engine in BY_ENGINE else "text/html"),
            rendered=page.get("rendering") == "browser",
            html=limited["html"], raw_html=limited["raw_html"], screenshot_png=screenshot,
            document=extra.get("document"),
            validators=Validators(etag=facts.get("etag"), last_modified=facts.get("last_modified"),
                                  content_sha256=digest, fetched_at=fetched_at),
            warnings=tuple(dict.fromkeys(item for item in warnings if item)),
            content_sha256=digest, bytes_downloaded=0 if page.get("cached") else capture.bytes_downloaded)
