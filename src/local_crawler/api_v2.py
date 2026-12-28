"""Firecrawl v2 compatible FastAPI router backed by the local crawler.

Documented contract comes from Firecrawl's public v2 OpenAPI specification only.
No Firecrawl source code is referenced or copied.

Intentional default differences from Firecrawl Cloud:
- ``blockAds``: Firecrawl defaults to ``True`` with network-level ad/cookie
  blocking. Locally ``True`` is accepted because extraction/flattening strips
  known ad, chrome and cookie-banner markup (not EasyList network filtering);
  ``blockAds: False`` is refused because cleaning cannot be disabled per request.
- ``parsers``: as documented (default ``["pdf", "image"]``), except that ``[]`` (a PDF as base64) and ``maxPages``
  above 300 return HTTP 400. OCR is an optional installation: ``["image"]`` and PDF ``mode: "ocr"`` return HTTP 400
  without it, and ``auto`` tells in ``warning`` and ``metadata.ocr`` which pages of a scan it could not read.
- ``waitFor``: Firecrawl allows 0..60,000 ms; local rendering caps waits at
  ``render_contract.MAX_WAIT_MS`` (30,000 ms).
- ``maxAge``: Defaults to 172,800,000 ms (2 days), silently capped at 7 days
  (604,800,000 ms) to match Firecrawl's documented soft limit. Positive values
  below 1000 ms round up to 1 second so they do not silently bypass cache.
  A saved copy keeps only Markdown, so pages read with their HTML are remembered in memory for ``maxAge``.
- ``storeInCache: False``: honoured by ``/scrape`` and ``/search``; a crawl or batch refuses it, because its
  results are kept by design.
- Selectors (``includeTags``, ``excludeTags``, ``attributes``) are tags, ``.classes``, ``#ids`` and
  ``[attributes]`` with their combinators and commas, ``:not()``, ``:is()``, ``:empty`` and the pseudo-classes of
  the kind ``:nth-child()``; any other, such as ``:has()`` or ``:hover``, returns HTTP 400.
- ``creditsUsed`` is always ``0``; ``/team/credit-usage`` and
  ``/team/token-usage`` report honest local zeros.
- ``highlights`` on ``/search``: default ``True`` is accepted using provider
  snippets as ``description`` (no LLM rewrite); object overrides return 400.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import math
import re
import tempfile
import threading
import time
import uuid
from collections import Counter, OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.exceptions import HTTPException, RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute
from python_multipart.exceptions import MultipartParseError
from python_multipart.multipart import MultipartParser, parse_options_header

from ._parser_workers import ParserSlot
from .agent_runs import EFFORTS, Run, research_url
from .api_v2_pdf import block_list, join_pages, page_list, page_texts
from .config import DEFAULT_DOCUMENT_MB, MIB, Settings
from .crawl_contract import (
    ACTIVE,
    MAX_DISCOVERY_DEPTH,
    MAX_JOB_PAGES,
    MAX_RESULT_BYTES,
    CrawlManager,
    CrawlRequest,
    JobKind,
    JobRecord,
    PageRead,
    PageReader,
    ReadOptions,
    ReadProblem,
    is_private,
)
from .document_base import PDF_MODES, PdfOptions
from .document_formats import FORMAT_TEXT, KNOWN, LINK_SUFFIXES, is_pdf_extraction
from .document_types import document_suffix, reject_unsupported_binary
from .documents import EmptyPDFTextError, MAX_PDF_PAGES
from .errors import CrawlerError
from .extraction import extract_html_page
from .extraction_formats import (
    BUDGET_NOTICE, MODEL_FORMATS, Format, JobExtraction, add_answers, add_warning, check_enabled, parse_format,
)
from .extraction_job import MAX_EXTRACT_PAGES, client_answer, extract_request
from .model_provider import ModelProblem
from .monitor_routes import install_monitor_routes
from .html_dom import ExtractionError
from .network import CrawlerNetworkError, normalize_url
from .page_formats import PageOptions, link_texts, parse_selector, read_attributes, write_page
from .page_interaction import PageProblem, bounded, fields, options, safe_errors, url_of
from .page_privacy import redact_links
from .page_source import ParsedPage
from .page_tools import pages
from .page_tracking import Tracking, eligible, fresh, parse_tracking, require_public, track
from .pdf_reading import empty_pdf_message, ocr_notice, ocr_state, pdf_facts, read_document
from .render_contract import MAX_SELECTOR_CHARS, MAX_WAIT_MS
from .request_json import parse_json
from .source_text import parse_source_text
from .webhooks import (
    WebhookConfig,
    WebhookDispatcher,
    validate_webhook_config,
    validate_webhook_destination,
)
from .urls import ascii_host, host_matches, is_internal_host

DEFAULT_BODY_LIMIT = 65_536
BATCH_BODY_LIMIT = 4 * MIB
MULTIPART_OVERHEAD_BYTES = MIB
MAX_PARSE_OPTIONS_BYTES = 64 * 1024
MAX_PARSE_PARTS = 10
MAX_URL_CHARS = 4096
MAX_BATCH_URLS = 10_000
MAX_PAGE_RESPONSE_BYTES = 10 * MIB
MAX_DEFAULT_AGE_MS = 172_800_000  # 2 days
MAX_AGE_CAP_MS = 7 * 24 * 3600 * 1000  # 7 days
MAX_TIMEOUT_MS = 300_000
MIN_TIMEOUT_MS = 1000
JOB_PDF_SECONDS = 20.0
MAX_PATTERNS = 64
MAX_PATTERN_CHARS = 500
MAX_TAG_SELECTORS = 50
MAX_TAG_SELECTOR_CHARS = 200
MAX_ATTR_SELECTORS = 50
MAX_REMEMBERED_CHARS = 64 * MIB
MAX_SEARCH_LIMIT = 100
LOCAL_SEARCH_MAX_LIMIT = 20
MAX_SEARCH_DOMAINS = 10
MAX_EXCLUDE_DOMAINS = 50
MAX_SEARCH_SCRAPE_CONCURRENCY = 3
MAX_WEBHOOK_OBSERVERS = 64
MAX_SKIP = 10_000_000
MAX_MAP_LIMIT = 100_000
MAX_HINT_CHARS = 128

_HTML_UPLOAD_EXTENSIONS = frozenset({".html", ".htm", ".xhtml"})
_HTML_UPLOAD_TYPES = frozenset({"text/html", "application/xhtml+xml"})
_UPLOAD_BASE = "https://upload.invalid/"        # an uploaded page has no address; its relative links stay relative
_HOSTNAME_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_ATTR_NAME_RE = re.compile(r"^[A-Za-z_:][A-Za-z0-9_.:-]{0,127}$")
# Linear-time patterns for Markdown post-processing (no nested quantifiers).
_BASE64_IMG_RE = re.compile(
    r"!\[([^\]]{0,500})\]\(\s*data:image/[a-z0-9.+-]{1,40};base64,[A-Za-z0-9+/=_\s-]+\)",
    re.IGNORECASE,
)
_MD_IMG_RE = re.compile(r"!\[((?:[^\]\\]|\\.){0,1000})\]\([^)\s]{1,4096}(?:\s+\"[^\"]{0,500}\")?\)")
_MD_LINK_RE = re.compile(r"(?<![!\\])\[((?:[^\[\]\\]|\\.|!\[(?:[^\[\]\\]|\\.){0,1000}\]\([^)\s]{1,4096}\)){0,1000})\]"
                         r"\([^)\s]{1,4096}(?:\s+\"[^\"]{0,500}\")?\)")
_HTML_IMG_RE = re.compile(r"<img\b[^<>]{0,8192}>")
_WORD_RE = re.compile(r"\w+")
_UNSAFE_URL_PATH_CHARS = ("%", "..", "\\")


def body_limit(path: str, *, settings: Settings | None = None) -> int:
    """Return the maximum HTTP request body size (bytes) for a v2 route.

    Integrators should pass the incoming request path to this helper before
    applying the default 64 KiB middleware cap so ``/v2/batch/scrape`` and
    ``/v2/parse`` can accept larger payloads while keeping every route bounded.
    ``/v2/parse`` checks its limit itself while it writes the upload to disk.
    """
    if not isinstance(path, str) or any(tok in path for tok in _UNSAFE_URL_PATH_CHARS):
        return DEFAULT_BODY_LIMIT
    if any(ord(ch) <= 32 or ord(ch) == 127 for ch in path):
        return DEFAULT_BODY_LIMIT
    clean = path.rstrip("/") if path != "/" else "/"
    if clean == "/v2/parse":
        return (settings.max_document_bytes if settings else DEFAULT_DOCUMENT_MB * MIB) + MULTIPART_OVERHEAD_BYTES
    if clean == "/v2/batch/scrape":
        return BATCH_BODY_LIMIT
    return DEFAULT_BODY_LIMIT


# ---------------------------------------------------------------------------
# Errors & custom APIRoute (turns FastAPI 422 responses into Firecrawl 400)
# ---------------------------------------------------------------------------

class _V2APIError(Exception):
    def __init__(self, status_code: int, message: str, *, code: str | None = None,
                 headers: dict[str, str] | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.code = code
        self.headers = headers


def _error_response(status_code: int, message: str, *, code: str | None = None,
                    headers: dict[str, str] | None = None) -> JSONResponse:
    body: dict[str, Any] = {"success": False, "error": message}
    if code is not None:
        body["code"] = code
    return JSONResponse(body, status_code=status_code, headers=headers)


def _read_problem_response(exc: ReadProblem) -> JSONResponse:
    headers: dict[str, str] | None = None
    if exc.retry_after is not None and math.isfinite(exc.retry_after) and exc.retry_after > 0:
        headers = {"Retry-After": str(max(1, math.ceil(exc.retry_after)))}
    message = str(exc) or "페이지를 읽지 못했습니다."
    mapping: dict[str, tuple[int, str]] = {
        "timeout": (408, "SCRAPE_TIMEOUT"),
        "too_large": (413, "PAYLOAD_TOO_LARGE"),
        "robots_denied": (403, "ROBOTS_DENIED"),
        "not_public": (403, "URL_NOT_ALLOWED"),
        "restricted": (403, "ACCESS_DENIED"),
        "incomplete": (400, "INCOMPLETE_PAGE"),
        "login": (401, "AUTH_REQUIRED"),
        "challenge": (403, "BOT_CHALLENGE"),
        "out_of_scope": (400, "BAD_REQUEST"),
        "unsupported": (400, "UNSUPPORTED_CONTENT_TYPE"),
    }
    if exc.code == "http_error" and exc.status_code in {401, 403, 404, 408, 413, 429}:
        code_map = {
            401: "AUTH_REQUIRED",
            403: "ACCESS_DENIED",
            404: "NOT_FOUND",
            408: "SCRAPE_TIMEOUT",
            413: "PAYLOAD_TOO_LARGE",
            429: "RATE_LIMITED",
        }
        return _error_response(exc.status_code, message, code=code_map[exc.status_code], headers=headers)
    status_code, err_code = mapping.get(exc.code, (500, "SCRAPE_FAILED"))
    return _error_response(status_code, message, code=err_code, headers=headers)


class _V2Route(APIRoute):
    """Wrap every v2 endpoint so errors follow Firecrawl's JSON contract (no 422)."""

    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        original = super().get_route_handler()

        async def handler(request: Request) -> Response:
            try:
                return await original(request)
            except _V2APIError as exc:
                return _error_response(exc.status_code, exc.message, code=exc.code, headers=exc.headers)
            except RequestValidationError as exc:
                first = exc.errors()[0] if exc.errors() else {}
                loc = ".".join(str(part) for part in first.get("loc", ()) if part != "body")
                msg = first.get("msg", "Invalid request.")
                detail = f"잘못된 요청입니다 ({loc}): {msg}" if loc else f"잘못된 요청입니다: {msg}"
                return _error_response(400, detail, code="BAD_REQUEST")
            except HTTPException as exc:
                status = 400 if exc.status_code == 422 else exc.status_code
                detail = exc.detail if isinstance(exc.detail, str) else "요청을 처리하지 못했습니다."
                code = {400: "BAD_REQUEST", 401: "UNAUTHORIZED", 404: "NOT_FOUND",
                        408: "TIMEOUT", 413: "PAYLOAD_TOO_LARGE", 429: "RATE_LIMITED"}.get(status)
                return _error_response(status, detail, code=code, headers=exc.headers)
            except ReadProblem as exc:
                return _read_problem_response(exc)
            except ModelProblem as exc:
                code = "MODEL_TIMEOUT" if exc.code == "timeout" else exc.code.upper()
                status = {"MODEL_OFF": 400, "MODEL_BUDGET": 429, "MODEL_TIMEOUT": 408, "MODEL_REFUSED": 422}
                return _error_response(status.get(code, 502), str(exc), code=code)
            except (TimeoutError, asyncio.TimeoutError):
                return _error_response(408, "요청 제한 시간을 초과했습니다.", code="SCRAPE_TIMEOUT")
            except PageProblem as exc:
                if exc.code in ("challenge", "robots_denied", "robots_disallowed", "login", "login_required"):
                    code = {"robots_disallowed": "robots_denied", "login_required": "login"}.get(exc.code, exc.code)
                    return _read_problem_response(ReadProblem(str(exc), code=code))
                return _error_response(400, str(exc), code="BAD_REQUEST")
            except ValueError as exc:
                return _error_response(400, str(exc), code="BAD_REQUEST")
            except Exception:
                return _error_response(500, "서버 내부 오류가 발생했습니다.", code="UNKNOWN_ERROR")

        return handler


# ---------------------------------------------------------------------------
# Declarative option compatibility tables (single place to extend later)
# ---------------------------------------------------------------------------

OptionStatus = Literal["supported", "default_only", "hint", "unsupported"]


@dataclass(frozen=True)
class _OptionRule:
    status: OptionStatus
    default: Any = None
    has_default: bool = False
    note: str = ""


def _supported() -> _OptionRule:
    return _OptionRule("supported")


def _hint() -> _OptionRule:
    return _OptionRule("hint")


def _default_only(default: Any, note: str) -> _OptionRule:
    return _OptionRule("default_only", default=default, has_default=True, note=note)


def _unsupported(note: str, *, default: Any = None, has_default: bool = False) -> _OptionRule:
    return _OptionRule("unsupported", default=default, has_default=has_default, note=note)


_COMMON_HINTS: dict[str, _OptionRule] = {
    "origin": _hint(),
    "integration": _hint(),
    "auditMetadata": _hint(),
}

# Sent by the official SDKs with every call, though the public description of the API leaves them out.
_SDK_SCRAPE_FIELDS: dict[str, _OptionRule] = {
    "fastMode": _hint(),        # asks for speed; a read here is never cut short for it
    "useMock": _unsupported("시험용 응답(useMock)은 지원하지 않습니다."),
}

SCRAPE_OPTION_RULES: dict[str, _OptionRule] = {
    # Supported locally
    "formats": _supported(),
    "onlyMainContent": _supported(),
    "includeTags": _supported(),
    "excludeTags": _supported(),
    "maxAge": _supported(),
    "minAge": _supported(),
    "waitFor": _supported(),
    "mobile": _supported(),
    "includeFrames": _supported(),
    "timeout": _supported(),
    "parsers": _supported(),
    "removeBase64Images": _supported(),
    "blockAds": _supported(),
    "storeInCache": _supported(),
    # Accepted only when equal to the documented safe default
    "onlyCleanContent": _default_only(False, "LLM 기반 본문 정제(onlyCleanContent)는 지원하지 않습니다."),
    "skipTlsVerification": _default_only(False, "TLS 인증서 검증 생략(skipTlsVerification)은 보안상 허용되지 않습니다."),
    "timeoutBehavior": _default_only("fail", "return-partial timeoutBehavior는 아직 지원하지 않습니다."),
    "proxy": _default_only(("auto", "basic"), "enhanced 프록시 모드는 지원하지 않습니다."),
    "lockdown": _default_only(False, "lockdown 모드는 지원하지 않습니다."),
    "webBotAuth": _default_only(False, "Web Bot Auth 서명은 지원하지 않습니다."),
    "checkPromptInjection": _default_only(False, "프롬프트 인젝션 검사는 지원하지 않습니다."),
    "redactPII": _default_only(False, "PII 가림 처리는 지원하지 않습니다."),
    "zeroDataRetention": _default_only(False, "zeroDataRetention 모드는 지원하지 않습니다."),
    "dismissCookies": _default_only(False, "쿠키 배너 동작 제어(dismissCookies)는 지원하지 않습니다."),
    "dismissPopups": _default_only(False, "팝업 닫기 동작 제어(dismissPopups)는 지원하지 않습니다."),
    # Unsupported (accepted only when None/empty)
    "headers": _unsupported("임의 요청 헤더(headers) 전송은 보안상 지원하지 않습니다."),
    "viewport": _unsupported("사용자 지정 viewport 설정은 아직 지원하지 않습니다."),
    "colorScheme": _unsupported("colorScheme 에뮬레이션은 아직 지원하지 않습니다."),
    "actions": _unsupported("actions는 단일 페이지 /v2/scrape에서만 사용할 수 있습니다."),
    "location": _unsupported("프록시 location 지정은 지원하지 않습니다."),
    "profile": _unsupported("영구 브라우저 profile은 지원하지 않습니다."),
    "threatProtection": _unsupported("threatProtection 재정의는 지원하지 않습니다."),
    **_SDK_SCRAPE_FIELDS,
    **_COMMON_HINTS,
}

SCRAPE_ENDPOINT_RULES: dict[str, _OptionRule] = {
    "url": _supported(),
    **SCRAPE_OPTION_RULES,
    "actions": _supported(),
    "allowWrites": _supported(),
    "keepSession": _supported(),
    "alexandria": _unsupported("Alexandria 외부 도구 호출은 지원하지 않습니다."),
    "domainTools": _default_only(False, "domainTools 매칭은 지원하지 않습니다."),
    "toolDetail": _default_only(None, "toolDetail은 domainTools 미지원으로 사용할 수 없습니다."),
}

CRAWL_OPTION_RULES: dict[str, _OptionRule] = {
    "url": _supported(),
    "prompt": _unsupported("자연어 prompt 기반 옵션 생성은 지원하지 않습니다. 명시적 옵션을 지정하세요."),
    "excludePaths": _supported(),
    "includePaths": _supported(),
    "maxDiscoveryDepth": _supported(),
    "sitemap": _supported(),
    "ignoreQueryParameters": _supported(),
    "deduplicateSimilarURLs": _supported(),
    "regexOnFullURL": _supported(),
    "limit": _supported(),
    "crawlEntireDomain": _supported(),
    "allowExternalLinks": _supported(),
    "allowSubdomains": _supported(),
    "ignoreRobotsTxt": _default_only(False, "robots.txt 무시(ignoreRobotsTxt)는 허용되지 않습니다."),
    "robotsUserAgent": _unsupported("robots.txt User-Agent 변경은 허용되지 않습니다."),
    "delay": _supported(),
    "maxConcurrency": _supported(),
    "webhook": _supported(),
    "scrapeOptions": _supported(),
    "zeroDataRetention": _default_only(False, "zeroDataRetention 모드는 지원하지 않습니다."),
    **_COMMON_HINTS,
}

BATCH_OPTION_RULES: dict[str, _OptionRule] = {
    "urls": _supported(),
    "webhook": _supported(),
    "maxConcurrency": _supported(),
    "ignoreInvalidURLs": _supported(),
    **SCRAPE_OPTION_RULES,
}

MAP_OPTION_RULES: dict[str, _OptionRule] = {
    "url": _supported(),
    "search": _supported(),
    "sitemap": _supported(),
    "includeSubdomains": _supported(),
    "ignoreQueryParameters": _supported(),
    "ignoreCache": _supported(),
    "limit": _supported(),
    "timeout": _supported(),
    "location": _unsupported("프록시 location 지정은 지원하지 않습니다."),
    "threatProtection": _unsupported("threatProtection 재정의는 지원하지 않습니다."),
    **_COMMON_HINTS,
}

SEARCH_OPTION_RULES: dict[str, _OptionRule] = {
    "query": _supported(),
    "limit": _supported(),
    "sources": _supported(),
    "lane": _default_only("instant", "ultra 검색 레인은 지원하지 않습니다."),
    "domainTools": _default_only(False, "domainTools 매칭은 지원하지 않습니다."),
    "toolDetail": _default_only("compact", "toolDetail 변경은 지원하지 않습니다."),
    "categories": _unsupported("categories 필터는 아직 지원하지 않습니다."),
    "includeDomains": _supported(),
    "excludeDomains": _supported(),
    "date": _unsupported("date 범위 필터는 아직 지원하지 않습니다."),
    "tbs": _unsupported("tbs 시간 필터는 아직 지원하지 않습니다."),
    "location": _unsupported("location 지역 지정은 아직 지원하지 않습니다."),
    "country": _default_only("US", "country 지역 지정은 기본값('US') 외에 아직 지원하지 않습니다."),
    "safe": _unsupported("safe 검색 필터는 아직 지원하지 않습니다."),
    "timeout": _supported(),
    "ignoreInvalidURLs": _supported(),
    "highlights": _supported(),
    "enterprise": _unsupported("enterprise(ZDR) 옵션은 지원하지 않습니다."),
    "enrichment": _unsupported("검색 결과 보강(enrichment)은 지원하지 않습니다."),
    "scrapeOptions": _supported(),
    "threatProtection": _unsupported("threatProtection 재정의는 지원하지 않습니다."),
    **_COMMON_HINTS,
}

PARSE_OPTION_RULES: dict[str, _OptionRule] = {
    "formats": _supported(),
    "onlyMainContent": _default_only(True, "문서 파싱에서는 onlyMainContent=false를 지원하지 않습니다."),
    "includeTags": _unsupported("문서 파싱에서는 includeTags를 지원하지 않습니다."),
    "excludeTags": _unsupported("문서 파싱에서는 excludeTags를 지원하지 않습니다."),
    "headers": _unsupported("임의 요청 헤더(headers)는 지원하지 않습니다."),
    "timeout": _supported(),
    "parsers": _supported(),
    "skipTlsVerification": _default_only(False, "skipTlsVerification=true는 허용되지 않습니다."),
    "removeBase64Images": _supported(),
    "blockAds": _default_only(True, "blockAds=false는 지원하지 않습니다."),
    "checkPromptInjection": _default_only(False, "프롬프트 인젝션 검사는 지원하지 않습니다."),
    "redactPII": _default_only(False, "PII 가림 처리는 지원하지 않습니다."),
    "proxy": _default_only(("auto", "basic"), "proxy 옵션 변경은 지원하지 않습니다."),
    "zeroDataRetention": _default_only(False, "zeroDataRetention 모드는 지원하지 않습니다."),
    # An uploaded file is not opened in a browser. The SDK still sends the defaults of a scrape.
    "mobile": _default_only(False, "문서 파싱에서는 mobile 렌더링을 지원하지 않습니다."),
    "waitFor": _default_only(0, "문서 파싱에서는 waitFor를 지원하지 않습니다."),
    "dismissCookies": _default_only(False, "문서 파싱에서는 dismissCookies를 지원하지 않습니다."),
    "dismissPopups": _default_only(False, "문서 파싱에서는 dismissPopups를 지원하지 않습니다."),
    **{name: _unsupported(f"문서 파싱에서는 {name}를 지원하지 않습니다.") for name in (
        "actions", "location", "viewport", "colorScheme", "includeFrames", "profile", "threatProtection")},
    **_SDK_SCRAPE_FIELDS,
    **_COMMON_HINTS,
}

EXTRACT_OPTION_RULES = {
    **{k: _supported() for k in ("urls", "schema", "prompt", "systemPrompt", "showSources", "allowExternalLinks",
                                   "scrapeOptions", "ignoreInvalidURLs")},
    "enableWebSearch": _supported(),
    "agent": _unsupported("agent는 지원하지 않습니다."),
    "threatProtection": _unsupported("threatProtection 재정의는 지원하지 않습니다."),
    **_COMMON_HINTS,
}

AGENT_OPTION_RULES = {
    **_COMMON_HINTS,
    **{key: _supported() for key in ("prompt", "schema", "urls", "strictConstrainToURLs", "model", "effort",
                                     "maxCredits")},
    "mode": _default_only("extract", "채팅은 지원하지 않습니다. 새 조사로 시작해 주세요."),
    "zeroDataRetention": _default_only(False, "조사 결과는 이 PC에 일정 기간 저장됩니다."),
    "webhook": _default_only(None, "에이전트 알림 전송은 지원하지 않습니다. 조사 번호로 상태를 확인해 주세요."),
    **{key: _default_only(None, "에이전트 조사에서 지원하지 않습니다.")
       for key in ("threadId", "exchange", "location", "threatProtection")},
}

OPTION_TABLES: dict[str, dict[str, _OptionRule]] = {
    "scrape": SCRAPE_ENDPOINT_RULES,
    "scrapeOptions": SCRAPE_OPTION_RULES,
    "crawl": CRAWL_OPTION_RULES,
    "batch": BATCH_OPTION_RULES,
    "map": MAP_OPTION_RULES,
    "search": SEARCH_OPTION_RULES,
    "parse": PARSE_OPTION_RULES,
    "extract": EXTRACT_OPTION_RULES,
    "agent": AGENT_OPTION_RULES,
}

# Every documented v2 (method, path) pair from the public OpenAPI spec that is
# not yet implemented locally; registered explicitly so each responds with 501.
DOCUMENTED_UNIMPLEMENTED_ROUTES: tuple[tuple[str, str, str], ...] = (
    ("POST", "/crawl/params-preview",
     "자연어 prompt 기반 크롤 옵션 미리보기는 지원하지 않습니다. 명시적 /v2/crawl 옵션을 사용하세요."),
    ("GET", "/scrape/{jobId}", "NOT_SUPPORTED_YET"),
    ("GET", "/agent/{jobId}/trace", "NOT_SUPPORTED_YET"),
    ("GET", "/agent/{jobId}/snapshots/{snapshotId}", "NOT_SUPPORTED_YET"),
    ("GET", "/browser/profiles", "NOT_SUPPORTED_YET"),
    ("POST", "/search/{jobId}/feedback", "NOT_SUPPORTED_YET"),
    ("GET", "/search/developer", "NOT_SUPPORTED_YET"),
    ("POST", "/search/developer", "NOT_SUPPORTED_YET"),
    ("GET", "/search/gov", "NOT_SUPPORTED_YET"),
    ("POST", "/search/gov", "NOT_SUPPORTED_YET"),
    ("GET", "/search/research/papers", "NOT_SUPPORTED_YET"),
    ("GET", "/search/research/papers/{id}", "NOT_SUPPORTED_YET"),
    ("GET", "/search/research/papers/{id}/similar", "NOT_SUPPORTED_YET"),
    ("GET", "/search/research/proteins", "NOT_SUPPORTED_YET"),
    ("POST", "/support/ask", "NOT_SUPPORTED_YET"),
    ("POST", "/feedback", "NOT_SUPPORTED_YET"),
    ("GET", "/team/activity", "NOT_SUPPORTED_YET"),
    ("GET", "/team/credit-usage/historical", "NOT_SUPPORTED_YET"),
    ("GET", "/team/token-usage/historical", "NOT_SUPPORTED_YET"),
    ("GET", "/team/threat-protection", "NOT_SUPPORTED_YET"),
    ("PUT", "/team/threat-protection", "NOT_SUPPORTED_YET"),
    ("GET", "/team/web-bot-auth", "NOT_SUPPORTED_YET"),
    ("PUT", "/team/web-bot-auth", "NOT_SUPPORTED_YET"),
    ("DELETE", "/team/web-bot-auth", "NOT_SUPPORTED_YET"),
    ("POST", "/team/web-bot-auth/verify", "NOT_SUPPORTED_YET"),
)

_SUPPORTED_FORMATS = MODEL_FORMATS | frozenset({"markdown", "html", "rawHtml", "links", "images", "screenshot", "attributes"})
_PARSE_SUPPORTED_FORMATS = MODEL_FORMATS | frozenset({"markdown"})


# ---------------------------------------------------------------------------
# Strict JSON / primitive validation helpers
# ---------------------------------------------------------------------------

def _is_int(value: Any) -> bool:
    return type(value) is int


def _is_bool(value: Any) -> bool:
    return type(value) is bool


def _decode_json_object(raw: bytes, *, context: str = "request") -> dict[str, Any]:
    if not raw or not raw.strip():
        raise _V2APIError(400, f"빈 {context} 본문입니다.", code="BAD_REQUEST")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise _V2APIError(400, "요청 본문은 올바른 UTF-8이어야 합니다.", code="BAD_REQUEST") from None
    try:
        data = parse_json(text)
    except ValueError:
        raise _V2APIError(400, "올바르지 않은 JSON입니다.", code="BAD_REQUEST") from None
    if not isinstance(data, dict):
        raise _V2APIError(400, "요청 JSON 최상위 값은 객체여야 합니다.", code="BAD_REQUEST")
    return data


async def _read_json_body(request: Request, *, max_bytes: int) -> dict[str, Any]:
    content_type = request.headers.get("content-type", "")
    media_type = content_type.split(";", 1)[0].strip().lower()
    if media_type and media_type != "application/json" and not media_type.endswith("+json"):
        raise _V2APIError(400, "Content-Type은 application/json이어야 합니다.", code="BAD_REQUEST")
    declared = request.headers.get("content-length", "").strip()
    if declared.isascii() and declared.isdecimal():
        digits = declared.lstrip("0") or "0"
        if len(digits) > len(str(max_bytes)) or int(digits) > max_bytes:
            raise _V2APIError(413, "요청 본문이 허용 크기를 초과했습니다.", code="PAYLOAD_TOO_LARGE")
    buf = bytearray()
    async for chunk in request.stream():
        if len(buf) + len(chunk) > max_bytes:
            raise _V2APIError(413, "요청 본문이 허용 크기를 초과했습니다.", code="PAYLOAD_TOO_LARGE")
        buf.extend(chunk)
    return _decode_json_object(bytes(buf))


def _validate_uuid(value: str) -> str:
    if not isinstance(value, str) or len(value) > 64:
        raise _V2APIError(400, "유효한 UUID 작업 ID가 필요합니다.", code="BAD_REQUEST")
    try:
        parsed = uuid.UUID(value)
    except ValueError:
        raise _V2APIError(400, "유효한 UUID 작업 ID가 필요합니다.", code="BAD_REQUEST") from None
    if str(parsed) != value.lower():
        raise _V2APIError(400, "유효한 UUID 작업 ID가 필요합니다.", code="BAD_REQUEST")
    return str(parsed)


def _validate_hint(name: str, value: Any) -> None:
    if value is None:
        return
    if name in {"origin", "integration"}:
        if not isinstance(value, str) or len(value) > MAX_HINT_CHARS or any(ord(c) < 32 for c in value):
            raise _V2APIError(400, f"'{name}' 값은 {MAX_HINT_CHARS}자 이하 문자열이어야 합니다.", code="BAD_REQUEST")
    elif name == "fastMode":
        if not _is_bool(value):
            raise _V2APIError(400, "'fastMode'는 boolean이어야 합니다.", code="BAD_REQUEST")
    elif name == "auditMetadata":
        if not isinstance(value, dict):
            raise _V2APIError(400, "'auditMetadata'는 객체여야 합니다.", code="BAD_REQUEST")
        extra = set(value.keys()) - {"username"}
        if extra:
            raise _V2APIError(400, f"'auditMetadata'에 알 수 없는 필드가 있습니다: {', '.join(sorted(extra))}",
                              code="BAD_REQUEST")
        username = value.get("username")
        if not isinstance(username, str) or not username or len(username) > 1024:
            raise _V2APIError(400, "'auditMetadata.username'은 1..1024자 문자열이어야 합니다.", code="BAD_REQUEST")


def _exact_match(value: Any, allowed: Any) -> bool:
    if isinstance(allowed, tuple):
        return any(_exact_match(value, item) for item in allowed)
    # Distinguish bool from int (True == 1 in Python).
    if type(value) is not type(allowed):
        return False
    return value == allowed


def _validate_against_rules(body: Mapping[str, Any], rules: Mapping[str, _OptionRule], *, prefix: str = "") -> None:
    for key, value in body.items():
        full_name = f"{prefix}{key}"
        rule = rules.get(key)
        if rule is None:
            raise _V2APIError(400, f"지원하지 않거나 알 수 없는 필드입니다: '{full_name}'.", code="BAD_REQUEST")
        if rule.status == "supported":
            continue
        if rule.status == "hint":
            _validate_hint(key, value)
            continue
        if rule.status == "default_only":
            if value is None:
                continue
            if not _exact_match(value, rule.default):
                raise _V2APIError(400, f"지원하지 않는 옵션입니다 ('{full_name}'): {rule.note}", code="BAD_REQUEST")
            continue
        # unsupported
        if value is None or value == [] or value == {}:
            continue
        raise _V2APIError(400, f"지원하지 않는 옵션입니다 ('{full_name}'): {rule.note}", code="BAD_REQUEST")


def _validate_public_url(raw: Any, field_name: str = "url") -> str:
    if not isinstance(raw, str) or not raw.strip() or len(raw) > MAX_URL_CHARS:
        raise _V2APIError(400, f"'{field_name}'은 유효한 http(s) URL이어야 합니다.", code="BAD_REQUEST")
    try:
        clean = normalize_url(raw)
    except CrawlerNetworkError as exc:
        raise _V2APIError(400, f"'{field_name}'이(가) 올바르지 않습니다: {exc}", code="BAD_REQUEST") from None
    host = (urlsplit(clean).hostname or "").rstrip(".")
    if host == "localhost" or host.endswith(".localhost"):
        raise _V2APIError(400, f"'{field_name}'에 내부 주소는 허용되지 않습니다.", code="BAD_REQUEST")
    if is_internal_host(host):
        raise _V2APIError(400, f"'{field_name}'에 비공인 IP 주소는 허용되지 않습니다.", code="BAD_REQUEST")
    return clean


def _validate_hostname_list(raw: Any, field_name: str, *, max_items: int) -> list[str]:
    if not isinstance(raw, list) or len(raw) > max_items:
        raise _V2APIError(400, f"'{field_name}'은 최대 {max_items}개의 호스트명 배열이어야 합니다.", code="BAD_REQUEST")
    result: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise _V2APIError(400, f"'{field_name}' 항목은 문자열이어야 합니다.", code="BAD_REQUEST")
        host = item.strip().lower().rstrip(".")
        if (not host or len(host) > 253 or "://" in host or "/" in host or "@" in host or ":" in host
                or any(c.isspace() for c in host)):
            raise _V2APIError(400, f"'{field_name}'에 올바르지 않은 호스트명이 있습니다.", code="BAD_REQUEST")
        if host.startswith(".") or ".." in host:
            raise _V2APIError(400, f"'{field_name}'에 올바르지 않은 호스트명이 있습니다.", code="BAD_REQUEST")
        encoded = ascii_host(host)
        if encoded is None or not all(_HOSTNAME_LABEL_RE.fullmatch(label) for label in encoded.split(".")):
            raise _V2APIError(400, f"'{field_name}'에 올바르지 않은 호스트명이 있습니다.", code="BAD_REQUEST")
        if host not in result:
            result.append(host)
    return result


def _validate_regex_list(raw: Any, field_name: str) -> tuple[str, ...]:
    if not isinstance(raw, list) or len(raw) > MAX_PATTERNS:
        raise _V2APIError(400, f"'{field_name}'은 최대 {MAX_PATTERNS}개의 정규식 배열이어야 합니다.", code="BAD_REQUEST")
    patterns: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item or len(item) > MAX_PATTERN_CHARS:
            raise _V2APIError(400, f"'{field_name}' 항목은 1..{MAX_PATTERN_CHARS}자 문자열이어야 합니다.", code="BAD_REQUEST")
        try:
            re.compile(item)
        except re.error as exc:
            raise _V2APIError(400, f"'{field_name}' 정규식이 올바르지 않습니다: {exc}", code="BAD_REQUEST") from None
        patterns.append(item)
    return tuple(patterns)


def _validate_tag_selectors(raw: Any, field_name: str) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or len(raw) > MAX_TAG_SELECTORS:
        raise _V2APIError(400, f"'{field_name}'은 최대 {MAX_TAG_SELECTORS}개의 선택자 배열이어야 합니다.", code="BAD_REQUEST")
    selectors: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip() or len(item) > MAX_TAG_SELECTOR_CHARS:
            raise _V2APIError(400, f"'{field_name}' 항목은 1..{MAX_TAG_SELECTOR_CHARS}자 선택자여야 합니다.",
                              code="BAD_REQUEST")
        sel = item.strip()
        try:
            parse_selector(sel)
        except ValueError as exc:
            raise _V2APIError(400, f"'{field_name}' CSS 선택자가 올바르지 않습니다: {exc}", code="BAD_REQUEST") from None
        selectors.append(sel)
    return tuple(selectors)


def _ms_to_seconds_ceil(ms: int) -> int:
    if ms <= 0:
        return 0
    return max(1, (ms + 999) // 1000)


def _absolute_url(request: Request, *, path: str | None = None, query: str = "") -> str:
    """Build an absolute URL strictly from the request's accepted origin (never X-Forwarded-*)."""
    url = request.url.replace(query=query, fragment="")
    if path is not None:
        url = url.replace(path=path)
    text = str(url)
    if any(ord(ch) <= 32 or ord(ch) == 127 for ch in text):
        raise _V2APIError(400, "유효하지 않은 요청 URL입니다.", code="BAD_REQUEST")
    return text


def _iso_utc(ts: float | None) -> str | None:
    if ts is None or not math.isfinite(ts):
        return None
    dt = datetime.fromtimestamp(ts, tz=UTC)
    return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")


# ---------------------------------------------------------------------------
# Parsed option specs
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class _FormatSpec:
    names: tuple[str, ...]
    include_links: bool = True
    include_images: bool = True
    links_with_text: bool = False
    screenshot_mode: Literal["viewport", "full"] | None = None
    attributes: tuple[tuple[str, str], ...] = ()
    extraction: tuple[Format, ...] = ()
    tracking: Tracking | None = None


@dataclass(frozen=True)
class _ParserSpec:
    mode: str = "auto"
    pages: bool = False
    page_markers: bool = False
    blocks: bool = False
    max_pages: int | None = None
    read_pdf: bool = True
    read_images: bool = True


@dataclass(frozen=True)
class _ParsedScrapeOptions:
    formats: _FormatSpec
    parsers: _ParserSpec
    page: PageOptions
    max_age_ms: int
    max_age_explicit: bool
    min_age_ms: int | None
    timeout_seconds: float
    remove_base64_images: bool
    store: bool
    read: ReadOptions
    selection: Mapping[str, Any]

    def clean(self, text: str) -> str:
        return _postprocess_markdown(text, remove_base64_images=self.remove_base64_images,
                                     include_links=self.formats.include_links, include_images=self.formats.include_images)

    @property
    def needs_document(self) -> bool:
        """Whether the answer is made from the page's tree and not from the reader's own text."""
        return self.page.narrows or bool(self.formats.attributes) or self.formats.links_with_text


def _parse_formats(raw: Any, *, allowed: frozenset[str], prefix: str = "formats") -> _FormatSpec:
    if raw is None:
        return _FormatSpec(names=("markdown",))
    if not isinstance(raw, list) or not raw:
        raise _V2APIError(400, f"'{prefix}'는 비어 있지 않은 배열이어야 합니다.", code="BAD_REQUEST")
    if len(raw) > 16:
        raise _V2APIError(400, f"'{prefix}' 항목이 너무 많습니다.", code="BAD_REQUEST")

    names: list[str] = []
    seen: set[str] = set()
    include_links = True
    include_images = True
    links_with_text = False
    screenshot_mode: Literal["viewport", "full"] | None = None
    attributes: list[tuple[str, str]] = []
    extraction: list[Format] = []
    tracking = None

    for entry in raw:
        if isinstance(entry, str):
            fmt_type = entry
            opts: Mapping[str, Any] = {}
        elif isinstance(entry, dict):
            fmt_type = entry.get("type")
            if not isinstance(fmt_type, str):
                raise _V2APIError(400, f"'{prefix}' 객체 항목에 문자열 'type'이 필요합니다.", code="BAD_REQUEST")
            opts = entry
        else:
            raise _V2APIError(400, f"'{prefix}' 항목은 문자열 또는 객체여야 합니다.", code="BAD_REQUEST")

        if fmt_type == "change_tracking":
            fmt_type = "changeTracking"
        if fmt_type not in allowed:
            raise _V2APIError(400, f"지원하지 않는 format입니다 ('{prefix}.{fmt_type}').", code="BAD_REQUEST")
        if fmt_type in seen:
            raise _V2APIError(400, f"'{prefix}'에 중복 format '{fmt_type}'이(가) 있습니다.", code="BAD_REQUEST")
        seen.add(fmt_type)
        names.append(fmt_type)

        if fmt_type == "changeTracking":
            tracking = parse_tracking(opts)
        elif fmt_type in MODEL_FORMATS:
            fmt = parse_format(fmt_type, opts)
            if any(other.key == fmt.key for other in extraction):
                raise ValueError("question과 query는 같은 answer 필드를 사용해 함께 요청할 수 없습니다.")
            extraction.append(fmt)
        elif fmt_type == "markdown":
            extra = set(opts.keys()) - {"type", "includeLinks", "includeImages", "sourcePreference"}
            if extra:
                raise _V2APIError(400, f"'{prefix}.markdown'에 알 수 없는 필드: {', '.join(sorted(extra))}",
                                  code="BAD_REQUEST")
            if "includeLinks" in opts:
                if not _is_bool(opts["includeLinks"]):
                    raise _V2APIError(400, f"'{prefix}.markdown.includeLinks'는 boolean이어야 합니다.", code="BAD_REQUEST")
                include_links = opts["includeLinks"]
            if "includeImages" in opts:
                if not _is_bool(opts["includeImages"]):
                    raise _V2APIError(400, f"'{prefix}.markdown.includeImages'는 boolean이어야 합니다.", code="BAD_REQUEST")
                include_images = opts["includeImages"]
            if "sourcePreference" in opts and opts["sourcePreference"] is not None:
                pref = opts["sourcePreference"]
                if pref != ["html-conversion"]:
                    raise _V2APIError(
                        400,
                        f"지원하지 않는 옵션입니다 ('{prefix}.markdown.sourcePreference'): html-conversion만 지원합니다.",
                        code="BAD_REQUEST",
                    )
        elif fmt_type in {"html", "rawHtml"}:
            extra = set(opts.keys()) - {"type"}
            if extra:
                raise _V2APIError(400, f"'{prefix}.{fmt_type}'에 알 수 없는 필드: {', '.join(sorted(extra))}",
                                  code="BAD_REQUEST")
        elif fmt_type == "links":
            extra = set(opts.keys()) - {"type", "includeText"}
            if extra:
                raise _V2APIError(400, f"'{prefix}.links'에 알 수 없는 필드: {', '.join(sorted(extra))}",
                                  code="BAD_REQUEST")
            if "includeText" in opts:
                if not _is_bool(opts["includeText"]):
                    raise _V2APIError(400, f"'{prefix}.links.includeText'는 boolean이어야 합니다.", code="BAD_REQUEST")
                links_with_text = opts["includeText"]
        elif fmt_type == "images":
            extra = set(opts.keys()) - {"type", "detailed", "enrich", "dedupe"}
            if extra:
                raise _V2APIError(400, f"'{prefix}.images'에 알 수 없는 필드: {', '.join(sorted(extra))}",
                                  code="BAD_REQUEST")
            if opts.get("detailed") not in (None, False):
                raise _V2APIError(400, f"지원하지 않는 옵션입니다 ('{prefix}.images.detailed').", code="BAD_REQUEST")
            if opts.get("enrich") not in (None, []):
                raise _V2APIError(400, f"지원하지 않는 옵션입니다 ('{prefix}.images.enrich').", code="BAD_REQUEST")
            if opts.get("dedupe") not in (None, "none"):
                raise _V2APIError(400, f"지원하지 않는 옵션입니다 ('{prefix}.images.dedupe').", code="BAD_REQUEST")
        elif fmt_type == "screenshot":
            extra = set(opts.keys()) - {"type", "fullPage", "quality", "viewport", "selector",
                                        "clip", "format", "settleAnimations"}
            if extra:
                raise _V2APIError(400, f"'{prefix}.screenshot'에 알 수 없는 필드: {', '.join(sorted(extra))}",
                                  code="BAD_REQUEST")
            full_page = opts.get("fullPage", False)
            if not _is_bool(full_page):
                raise _V2APIError(400, f"'{prefix}.screenshot.fullPage'는 boolean이어야 합니다.", code="BAD_REQUEST")
            for unsupported_key in ("quality", "viewport", "selector", "clip"):
                if opts.get(unsupported_key) is not None:
                    raise _V2APIError(400, f"지원하지 않는 옵션입니다 ('{prefix}.screenshot.{unsupported_key}').",
                                      code="BAD_REQUEST")
            if opts.get("format") not in (None, "png"):
                raise _V2APIError(400, f"지원하지 않는 옵션입니다 ('{prefix}.screenshot.format'): png만 지원합니다.",
                                  code="BAD_REQUEST")
            if opts.get("settleAnimations") not in (None, True):
                raise _V2APIError(400, f"지원하지 않는 옵션입니다 ('{prefix}.screenshot.settleAnimations').",
                                  code="BAD_REQUEST")
            screenshot_mode = "full" if full_page else "viewport"
        elif fmt_type == "attributes":
            extra = set(opts.keys()) - {"type", "selectors"}
            if extra:
                raise _V2APIError(400, f"'{prefix}.attributes'에 알 수 없는 필드: {', '.join(sorted(extra))}",
                                  code="BAD_REQUEST")
            raw_sels = opts.get("selectors")
            if not isinstance(raw_sels, list) or not raw_sels or len(raw_sels) > MAX_ATTR_SELECTORS:
                raise _V2APIError(400, f"'{prefix}.attributes.selectors'는 1..{MAX_ATTR_SELECTORS}개 배열이어야 합니다.",
                                  code="BAD_REQUEST")
            for item in raw_sels:
                if not isinstance(item, dict) or set(item.keys()) != {"selector", "attribute"}:
                    raise _V2APIError(400, f"'{prefix}.attributes.selectors' 항목은 selector와 attribute만 가져야 합니다.",
                                      code="BAD_REQUEST")
                sel, attr = item["selector"], item["attribute"]
                if not isinstance(sel, str) or not sel.strip() or len(sel) > MAX_TAG_SELECTOR_CHARS:
                    raise _V2APIError(400, f"'{prefix}.attributes.selectors.selector'가 올바르지 않습니다.",
                                      code="BAD_REQUEST")
                if not isinstance(attr, str) or not _ATTR_NAME_RE.fullmatch(attr):
                    raise _V2APIError(400, f"'{prefix}.attributes.selectors.attribute'가 올바르지 않습니다.",
                                      code="BAD_REQUEST")
                try:
                    parse_selector(sel)
                except ValueError as exc:
                    raise _V2APIError(400, f"'{prefix}.attributes' CSS 선택자가 올바르지 않습니다: {exc}",
                                      code="BAD_REQUEST") from None
                attributes.append((sel.strip(), attr))

    return _FormatSpec(
        names=tuple(names),
        include_links=include_links,
        include_images=include_images,
        links_with_text=links_with_text,
        screenshot_mode=screenshot_mode,
        attributes=tuple(attributes),
        extraction=tuple(extraction), tracking=tracking,
    )


def _parse_parsers(raw: Any, *, prefix: str = "parsers") -> _ParserSpec:
    if raw is None:
        return _ParserSpec()
    if not isinstance(raw, list):
        raise _V2APIError(400, f"'{prefix}'는 배열이어야 합니다.", code="BAD_REQUEST")
    if not raw:
        raise _V2APIError(400, f"지원하지 않는 옵션입니다 ('{prefix}': []): 문서를 base64로 돌려주지 않습니다.", code="BAD_REQUEST")
    if len(raw) > 4:
        raise _V2APIError(400, f"'{prefix}' 항목이 너무 많습니다.", code="BAD_REQUEST")

    named, pdf = set(), {}
    for entry in raw:
        options = {"type": entry} if isinstance(entry, str) else entry
        if not isinstance(options, dict) or not isinstance(kind := options.get("type"), str):
            raise _V2APIError(400, f"'{prefix}' 항목은 문자열 또는 문자열 'type'이 있는 객체여야 합니다.", code="BAD_REQUEST")
        if kind not in {"pdf", "image"}:
            raise _V2APIError(400, f"지원하지 않는 parser입니다 ('{prefix}.{kind}').", code="BAD_REQUEST")
        known = {"type", "mode", "maxPages", "pages", "blocks", "pageMarkers"} if kind == "pdf" else {"type"}
        if extra := set(options) - known:
            raise _V2APIError(400, f"'{prefix}.{kind}'에 알 수 없는 필드: {', '.join(sorted(extra))}", code="BAD_REQUEST")
        named.add(kind)
        if kind == "pdf":
            pdf = {name: value for name, value in options.items() if value is not None}

    mode, most = pdf.get("mode", "auto"), pdf.get("maxPages")
    if mode not in PDF_MODES:
        raise _V2APIError(400, f"'{prefix}.pdf.mode'는 {', '.join(PDF_MODES)} 중 하나여야 합니다.", code="BAD_REQUEST")
    for name in ("pages", "blocks", "pageMarkers"):
        if not _is_bool(pdf.get(name, False)):
            raise _V2APIError(400, f"'{prefix}.pdf.{name}'는 boolean이어야 합니다.", code="BAD_REQUEST")
    if most is not None and (not _is_int(most) or not 1 <= most <= MAX_PDF_PAGES):
        raise _V2APIError(400, f"'{prefix}.pdf.maxPages'는 1..{MAX_PDF_PAGES} 정수여야 합니다(로컬 한도).", code="BAD_REQUEST")
    return _ParserSpec(mode=mode, pages=pdf.get("pages", False), page_markers=pdf.get("pageMarkers", False),
                       blocks=pdf.get("blocks", False), max_pages=most, read_pdf="pdf" in named,
                       read_images="image" in named)


async def _check_ocr(parsers: _ParserSpec, *, prefix: str = "parsers") -> None:
    """Refuse a request that asks for OCR by name where OCR is not installed."""
    asked = "pdf.mode" if parsers.mode == "ocr" else "image" if not parsers.read_pdf else None
    if asked and not (ocr := await asyncio.to_thread(ocr_state))["ready"]:
        raise _V2APIError(400, f"지금은 쓸 수 없는 옵션입니다 ('{prefix}.{asked}'): {ocr['reason']}", code="OCR_UNAVAILABLE")


def _parse_scrape_options(
    body: Mapping[str, Any],
    *,
    rules: Mapping[str, _OptionRule],
    for_job: bool,
    prefix: str = "",
) -> _ParsedScrapeOptions:
    if rules is not SCRAPE_ENDPOINT_RULES and "actions" in body:
        raise PageProblem("actions는 단일 페이지 /v2/scrape에서만 사용할 수 있습니다.")
    _validate_against_rules(body, rules, prefix=prefix)

    allowed = _SUPPORTED_FORMATS | {"changeTracking"} if rules is SCRAPE_ENDPOINT_RULES else _SUPPORTED_FORMATS
    formats = _parse_formats(body.get("formats"), allowed=allowed, prefix=f"{prefix}formats")
    parsers = _parse_parsers(body.get("parsers"), prefix=f"{prefix}parsers")

    only_main = body.get("onlyMainContent", True)
    if not _is_bool(only_main):
        raise _V2APIError(400, f"'{prefix}onlyMainContent'는 boolean이어야 합니다.", code="BAD_REQUEST")

    include_tags = _validate_tag_selectors(body.get("includeTags"), f"{prefix}includeTags")
    exclude_tags = _validate_tag_selectors(body.get("excludeTags"), f"{prefix}excludeTags")

    max_age_explicit = "maxAge" in body and body["maxAge"] is not None
    raw_max_age = body.get("maxAge", MAX_DEFAULT_AGE_MS)
    if raw_max_age is None:
        raw_max_age = MAX_DEFAULT_AGE_MS
    if not _is_int(raw_max_age) or raw_max_age < 0:
        raise _V2APIError(400, f"'{prefix}maxAge'는 0 이상 정수(ms)여야 합니다.", code="BAD_REQUEST")
    max_age_ms = min(raw_max_age, MAX_AGE_CAP_MS)

    min_age_ms: int | None = None
    if "minAge" in body and body["minAge"] is not None:
        raw_min_age = body["minAge"]
        if not _is_int(raw_min_age) or raw_min_age < 0:
            raise _V2APIError(400, f"'{prefix}minAge'는 0 이상 정수(ms)여야 합니다.", code="BAD_REQUEST")
        if for_job:
            raise _V2APIError(
                400,
                f"지원하지 않는 옵션입니다 ('{prefix}minAge'): 캐시 전용 조회는 /v2/scrape 및 /v2/search에서만 지원합니다.",
                code="BAD_REQUEST",
            )
        min_age_ms = raw_min_age

    raw_wait = body.get("waitFor", 0)
    wait_ms = 0
    wait_for_selector: str | None = None
    if raw_wait is None:
        pass
    elif _is_int(raw_wait):
        if not 0 <= raw_wait <= MAX_WAIT_MS:
            raise _V2APIError(
                400,
                f"'{prefix}waitFor' 대기 시간은 0..{MAX_WAIT_MS}ms 범위여야 합니다.",
                code="BAD_REQUEST",
            )
        wait_ms = raw_wait
    elif isinstance(raw_wait, str):
        sel = raw_wait.strip()
        if not sel or len(sel) > MAX_SELECTOR_CHARS:
            raise _V2APIError(
                400,
                f"'{prefix}waitFor' CSS 선택자는 1..{MAX_SELECTOR_CHARS}자여야 합니다.",
                code="BAD_REQUEST",
            )
        wait_for_selector = sel
    else:
        raise _V2APIError(400, f"'{prefix}waitFor'는 정수(ms) 또는 CSS 선택자 문자열이어야 합니다.", code="BAD_REQUEST")

    mobile = body.get("mobile", False)
    if not _is_bool(mobile):
        raise _V2APIError(400, f"'{prefix}mobile'는 boolean이어야 합니다.", code="BAD_REQUEST")

    frames = body.get("includeFrames")
    if not (frames is None or frames == "auto" or _is_bool(frames)):
        raise _V2APIError(400, f"'{prefix}includeFrames'는 'auto' 또는 boolean이어야 합니다.", code="BAD_REQUEST")

    raw_timeout = body.get("timeout", 60_000)
    if raw_timeout is None:
        raw_timeout = 60_000
    if not _is_int(raw_timeout) or not MIN_TIMEOUT_MS <= raw_timeout <= MAX_TIMEOUT_MS:
        raise _V2APIError(400, f"'{prefix}timeout'은 {MIN_TIMEOUT_MS}..{MAX_TIMEOUT_MS}ms 정수여야 합니다.",
                          code="BAD_REQUEST")
    timeout_seconds = raw_timeout / 1000.0

    remove_b64 = body.get("removeBase64Images", True)
    if not _is_bool(remove_b64):
        raise _V2APIError(400, f"'{prefix}removeBase64Images'는 boolean이어야 합니다.", code="BAD_REQUEST")

    block_ads = body.get("blockAds", True)
    if not _is_bool(block_ads):
        raise _V2APIError(400, f"'{prefix}blockAds'는 boolean이어야 합니다.", code="BAD_REQUEST")
    if not block_ads:
        raise _V2APIError(
            400,
            f"지원하지 않는 옵션입니다 ('{prefix}blockAds'): 로컬 정제 파이프라인에서 광고·배너 제거는 끌 수 없습니다.",
            code="BAD_REQUEST",
        )

    store_in_cache = body.get("storeInCache", True)
    if not _is_bool(store_in_cache):
        raise _V2APIError(400, f"'{prefix}storeInCache'는 boolean이어야 합니다.", code="BAD_REQUEST")
    if not store_in_cache and for_job:
        raise _V2APIError(
            400,
            f"지원하지 않는 옵션입니다 ('{prefix}storeInCache'): 크롤·일괄 작업은 결과를 저장합니다. /v2/scrape에서 사용하세요.",
            code="BAD_REQUEST",
        )

    page = PageOptions(only_main=only_main, include=include_tags, exclude=exclude_tags, frames=frames is not False,
                       pictures=formats.include_images, embedded_pictures=not remove_b64)
    need_tree = page.narrows or bool(formats.attributes) or formats.links_with_text
    # A job keeps the reader's text: writing the pictures of every page would triple what it stores.
    need_pictures = "markdown" in formats.names and formats.include_images and not for_job
    read = ReadOptions(
        mode="dynamic" if (wait_ms > 0 or wait_for_selector or formats.screenshot_mode or mobile) else "auto",
        max_age_seconds=_ms_to_seconds_ceil(max_age_ms),
        wait_for_selector=wait_for_selector,
        wait_ms=wait_ms,
        mobile=mobile,
        include_frames=page.frames,
        screenshot=formats.screenshot_mode,
        raw_html="rawHtml" in formats.names or (need_tree and not formats.extraction) or need_pictures,
        html="html" in formats.names or need_pictures,
        timeout_seconds=timeout_seconds,
        store=store_in_cache,
        pdf_mode=parsers.mode,
        # A job reads many pages: only who asks for OCR waits as long as the page may take.
        pdf_seconds=JOB_PDF_SECONDS if for_job and parsers.mode != "ocr" else timeout_seconds,
        pdf_max_pages=parsers.max_pages,
        pdf_pages=True,
        pdf_blocks=parsers.blocks,
        read_pdf=parsers.read_pdf,
        read_images=parsers.read_images,
        keep_tree=bool(formats.extraction),
    )
    return _ParsedScrapeOptions(
        formats=formats,
        parsers=parsers,
        page=page,
        max_age_ms=max_age_ms,
        max_age_explicit=max_age_explicit,
        min_age_ms=min_age_ms,
        timeout_seconds=timeout_seconds,
        remove_base64_images=remove_b64,
        store=store_in_cache,
        read=read,
        selection={k: body[k] for k in ("onlyMainContent", "includeTags", "excludeTags", "includeFrames") if k in body},
    )


# ---------------------------------------------------------------------------
# Firecrawl document formatting
# ---------------------------------------------------------------------------

def _postprocess_markdown(
    text: str,
    *,
    remove_base64_images: bool,
    include_links: bool,
    include_images: bool,
) -> str:
    if not text:
        return text
    if not include_images:
        text = _MD_IMG_RE.sub("", text)
    elif remove_base64_images:
        text = _BASE64_IMG_RE.sub(lambda m: f"![{m.group(1)}](<base64 image removed>)", text)
    if not include_links:
        text = _MD_LINK_RE.sub(lambda m: m.group(1), text)
    return text


def _build_metadata(page: PageRead) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    if isinstance(page.metadata, Mapping):
        for key, value in page.metadata.items():
            if isinstance(key, str) and value is not None:
                meta[key] = value
    meta["title"] = page.title or meta.get("title", "")
    meta["sourceURL"] = page.url
    meta["url"] = page.final_url
    meta["statusCode"] = page.status_code
    meta["contentType"] = page.content_type
    if page.canonical_url:
        meta["canonicalUrl"] = page.canonical_url
    if page.validators.etag:
        meta["etag"] = page.validators.etag
    return meta


def _document_of(page: PageRead, *, shell: bool, choose: bool) -> ParsedPage | None:
    """The document that the visitor's browser showed, as far as this read holds it.

    `shell`: the raw HTML is what the server sent before a browser filled it. The clean HTML has lost the inline styles
    that hide text: it may place pictures in a known text, but nobody may `choose` text from it."""
    if page.content_type.partition(";")[0].strip().lower() not in {"", *_HTML_UPLOAD_TYPES}:
        return None
    if page.document is not None:
        return page.document
    source = page.raw_html if not shell else None if choose else page.html
    raw = (source or "").encode("utf-8", "replace")
    if not raw or len(raw) > MAX_RESULT_BYTES:
        return None
    return ParsedPage(raw, page.final_url, "text/html; charset=utf-8" if "xhtml" not in page.content_type else
                      "application/xhtml+xml; charset=utf-8")


def _same_text(written: str, known: str) -> bool:
    """Whether two Markdown texts say the same apart from pictures."""
    def words(text):
        return Counter(_WORD_RE.findall(_HTML_IMG_RE.sub("", _MD_IMG_RE.sub("", text))))

    ours, theirs = words(written), words(known)
    def labels(text):           # one text may name a picture where the other shows it
        return Counter(_WORD_RE.findall(" ".join(_MD_IMG_RE.findall(text))))

    return not ours - theirs - labels(known) and not theirs - ours - labels(written)


def _write_formats(data: dict[str, Any], page: PageRead, opts: _ParsedScrapeOptions, warnings: list[str], *,
                   shell: bool) -> None:
    """Fill in every format that is made from the page's text or tree."""
    spec = opts.formats
    markdown, html = page.markdown, page.html if page.html is not None else page.raw_html or ""
    wants_text = "markdown" in spec.names or "html" in spec.names or spec.tracking is not None
    pictures = "markdown" in spec.names and spec.include_images and page.raw_html is not None
    document = _document_of(page, shell=shell, choose=opts.needs_document) if opts.needs_document or pictures else None
    if spec.links_with_text:
        data["linksWithText"] = []
    if spec.attributes:
        data["attributes"] = [{"selector": sel, "attribute": attr, "values": []} for sel, attr in spec.attributes]
    if document is None and opts.needs_document:
        warnings.append("화면에 보인 HTML을 얻지 못해 선택자·화면 범위·링크 문구·속성 옵션을 적용하지 못했습니다.")
    try:
        if document is not None and wants_text and (opts.page.narrows or pictures):
            written = write_page(document, opts.page, markup="html" in spec.names and opts.page.narrows)
            if opts.page.narrows:
                markdown, html = written["markdown"], written.get("html", html)
                warnings.extend(written["warnings"])
            elif _same_text(written["markdown"], markdown):
                markdown = written["markdown"]
            elif _MD_IMG_RE.search(written["markdown"]):
                warnings.append("그림의 자리를 본문과 맞추지 못해 Markdown에 그림을 넣지 않았습니다.")
        if spec.links_with_text and document is not None:
            data["linksWithText"] = link_texts(document)
        if spec.attributes and document is not None:
            data["attributes"] = read_attributes(document, spec.attributes)
    except ExtractionError as exc:
        if opts.page.narrows:
            markdown = html = ""
        warnings.append(f"페이지의 HTML에서 공개된 내용을 고르지 못했습니다: {exc}")
    except ValueError:
        raise _V2APIError(400, "CSS 선택자가 이 페이지에서 너무 많은 비교를 요구합니다. 더 단순한 선택자를 사용하세요.",
                          code="BAD_REQUEST") from None
    if "markdown" in spec.names or spec.tracking:
        data["markdown"] = opts.clean(markdown)
    if "html" in spec.names:
        data["html"] = html


def _add_pdf_parts(data: dict[str, Any], metadata: dict[str, Any], texts: list[tuple[int, str]], parsers: _ParserSpec,
                   clean: Callable[[str], str], warnings: list[str]) -> None:
    """`pages` and `blocks` of a PDF, if they were asked for."""
    found = metadata.pop("pdfBlocks", None)
    if parsers.pages:
        data["pages"] = page_list(texts, clean)
    if parsers.blocks and found is None:
        warnings.append("저장된 사본에는 blocks가 없습니다. minAge 없이 다시 요청하세요.")
    elif parsers.blocks:
        data["blocks"] = block_list(texts, found, metadata.get("ocr") or {}, data.get("markdown", ""), clean)


def _format_page_read(page: PageRead, opts: _ParsedScrapeOptions) -> dict[str, Any]:
    spec = opts.formats
    warnings = list(page.warnings)
    metadata = _build_metadata(page)
    texts = page_texts(page.markdown, metadata)
    if texts is not None:
        page = replace(page, markdown=join_pages(texts, markers=opts.parsers.page_markers))
    data: dict[str, Any] = {}
    if "links" in spec.names:
        data["links"] = list(page.links)
    # A read for a document was repeated in the browser if it had to be: see read_page.
    _write_formats(data, page, opts, warnings,
                   shell=page.rendered and opts.read.mode != "dynamic" and not opts.needs_document)
    if "rawHtml" in spec.names:
        data["rawHtml"] = page.raw_html if page.raw_html is not None else (page.html or "")
    if "images" in spec.names:
        data["images"] = list(page.images)
    if "screenshot" in spec.names:
        if page.screenshot_png is not None:
            data["screenshot"] = "data:image/png;base64," + base64.b64encode(page.screenshot_png).decode("ascii")
        else:
            data["screenshot"] = None
            warnings.append("스크린샷을 캡처하지 못했습니다(브라우저 비활성 또는 캡처 미제공).")

    data["metadata"] = metadata
    if texts is not None:
        _add_pdf_parts(data, metadata, texts, opts.parsers, opts.clean, warnings)
    if warnings:
        data["warning"] = "; ".join(dict.fromkeys(w for w in warnings if w))
    return data


class _Remembered:
    """The latest values that fit into a bounded number of characters. Safe from several threads."""

    def __init__(self, limit: int):
        self._limit, self._size, self._lock = limit, 0, threading.Lock()
        self._items: OrderedDict[Any, tuple[float, int, Any]] = OrderedDict()

    def get(self, key: Any, max_age_seconds: float) -> Any:
        with self._lock:
            at, _, value = self._items.get(key, (-math.inf, 0, None))
            if time.monotonic() - at >= max_age_seconds:
                return None
            self._items.move_to_end(key)
            return value

    def put(self, key: Any, value: Any, size: int) -> None:
        with self._lock:
            self._size += size - self._items.pop(key, (0.0, 0, None))[1]
            self._items[key] = (time.monotonic(), size, value)
            while self._size > self._limit:
                self._size -= self._items.popitem(last=False)[1][1]


# A client asks for the results of a running job again and again: each page is written once.
_job_formats = _Remembered(MAX_REMEMBERED_CHARS // 2)


def prepare_job_formats(raw: Mapping, budget) -> JobExtraction:
    """Select from the actual browser document before the task releases it. Only plain data is stored."""
    opts = _parse_scrape_options(raw, rules=SCRAPE_OPTION_RULES, for_job=True)

    def write(doc, page):
        if opts.needs_document and page.document is not None:
            warnings = []
            try:
                _write_formats(doc, page, opts, warnings, shell=False)
            except _V2APIError as exc:
                warnings.append(exc.message)
                if opts.page.narrows:
                    doc["markdown"] = ""
                    doc.pop("html", None)
            add_warning(doc, *warnings)

    return JobExtraction(opts.formats.extraction, opts.selection, budget, write)


def _format_stored_document(doc: Mapping[str, Any], raw_opts: Mapping[str, Any] | None) -> dict[str, Any]:
    """One stored result of a job, already in Firecrawl's shape, with the formats that its options ask for."""
    result = dict(doc)
    try:
        opts = _parse_scrape_options(raw_opts or {}, rules=SCRAPE_OPTION_RULES, for_job=True)
    except (_V2APIError, ValueError):         # a job of an older version
        return result
    spec = opts.formats
    meta = doc.get("metadata") if isinstance(doc.get("metadata"), Mapping) else {}
    local = meta.get("localCrawler") if isinstance(meta.get("localCrawler"), Mapping) else {}
    if spec.extraction:
        for name in ("links", "images", "markdown"):
            if name not in spec.names:
                result.pop(name, None)
    if "rawHtml" not in spec.names:
        result.pop("rawHtml", None)     # kept for the choices below only
    if not isinstance(result.get("markdown"), str):
        return result
    metadata = dict(meta)
    texts = page_texts(doc["markdown"], metadata)
    if texts is not None:
        warnings = [doc.get("warning")]
        result |= {"markdown": opts.clean(join_pages(texts, markers=opts.parsers.page_markers)), "metadata": metadata}
        _add_pdf_parts(result, metadata, texts, opts.parsers, opts.clean, warnings)
        if any(warnings):
            result["warning"] = "; ".join(filter(None, warnings))
        return result
    if spec.extraction or not opts.needs_document:
        result["markdown"] = opts.clean(doc["markdown"])
        return result
    page = PageRead(
        url=str(meta.get("sourceURL") or ""), final_url=str(meta.get("url") or meta.get("sourceURL") or ""),
        status_code=200, markdown=doc["markdown"], content_type=str(meta.get("contentType") or "text/html"),
        rendered=bool(local.get("rendered")), html=doc.get("html"), raw_html=doc.get("rawHtml"))
    key = hashlib.blake2b(repr((page.final_url, page.rendered, page.content_type, page.markdown, page.raw_html, page.html,
                                doc.get("warning"), raw_opts))
                          .encode("utf-8", "replace")).digest()
    made = _job_formats.get(key, math.inf)
    if made is None:
        made, warnings = {}, []
        try:
            _write_formats(made, page, opts, warnings, shell=page.rendered and opts.read.mode != "dynamic")
        except _V2APIError as exc:
            warnings.append(exc.message)
        if warnings:
            made["warning"] = "; ".join(dict.fromkeys(filter(None, (doc.get("warning"), *warnings))))
        _job_formats.put(key, made, len(json.dumps(made, ensure_ascii=False)))
    return {**result, **made}


# ---------------------------------------------------------------------------
# Cache-only archive lookup for minAge
# ---------------------------------------------------------------------------

def _lookup_archive_cache(service: Any, url: str, *, min_age_ms: int, max_age_ms: int,
                          max_age_explicit: bool) -> dict[str, Any] | None:
    archive = getattr(service, "archive", None)
    if archive is None:
        return None
    # Firecrawl documents minAge=1 as "accept any cached data regardless of age".
    if min_age_ms <= 1:
        ttl = float(_ms_to_seconds_ceil(max_age_ms)) if max_age_explicit else 10.0**12
        getter = getattr(archive, "get", None)
        if getter is None:
            return None
        return getter(url, ttl)

    # For minAge > 1: Firecrawl specifies the cached entry must be at least minAge ms old.
    # Use _connect() when available to inspect fetched_at without triggering a network call.
    ttl = float(_ms_to_seconds_ceil(max_age_ms)) if max_age_explicit else 10.0**12
    getter = getattr(archive, "get", None)
    if getter is None:
        return None
    cached = getter(url, ttl)
    if cached is None:
        return None
    fetched_raw = cached.get("fetched_at")
    fetched_ts: float | None = None
    if isinstance(fetched_raw, (int, float)) and not isinstance(fetched_raw, bool) and math.isfinite(fetched_raw):
        fetched_ts = float(fetched_raw)
    elif isinstance(fetched_raw, str):
        try:
            fetched_ts = datetime.fromisoformat(fetched_raw.replace("Z", "+00:00")).timestamp()
        except ValueError:
            fetched_ts = None
    if fetched_ts is not None and (time.time() - fetched_ts) * 1000.0 < min_age_ms:
        return None
    return cached


def _archive_dict_to_page_read(url: str, cached: Mapping[str, Any], max_pages: int | None) -> PageRead:
    if is_private(cached):
        raise PageProblem("로그인한 페이지는 캐시에서 제공하지 않습니다.")
    markdown = str(cached.get("markdown", ""))
    meta = dict(cached["metadata"]) if isinstance(cached.get("metadata"), Mapping) else {}
    warnings = list(cached.get("warnings") or ())
    if is_pdf_extraction(cached):
        meta |= pdf_facts(cached, most=max_pages, spans=True)
        warnings.append(ocr_notice(cached))
    return PageRead(
        url=url,
        final_url=str(cached.get("final_url") or cached.get("url") or url),
        status_code=int(cached.get("status_code") or cached.get("http_status_code") or 200),
        title=str(cached.get("title") or ""),
        markdown=markdown,
        links=tuple(cached.get("links") or ()),
        images=tuple(cached.get("images") or ()),
        metadata=meta,
        content_type=str(cached.get("content_type") or "text/html"),
        html=cached.get("html"),
        raw_html=cached.get("raw_html"),
        warnings=tuple(warnings),
        content_sha256=hashlib.sha256(markdown.encode("utf-8")).hexdigest(),
    )


# ---------------------------------------------------------------------------
# Streaming bounded multipart reader for POST /v2/parse
# ---------------------------------------------------------------------------

def _parse_html_upload(content: bytes, filename: str) -> dict[str, Any]:
    reject_unsupported_binary(content, "text/html", filename)
    document = ParsedPage(content, _UPLOAD_BASE)
    page = extract_html_page(content, _UPLOAD_BASE, page=document)
    page["document"] = document
    page["markdown"] = page["markdown"].replace(_UPLOAD_BASE, "/")
    if page.get("title") == _UPLOAD_BASE:
        page["title"] = None
    return page


def _sanitize_upload_filename(raw_name: bytes | None) -> str:
    """Return a safe display basename hint; never used as a filesystem path."""
    if not raw_name:
        return "document"
    try:
        decoded = raw_name.decode("utf-8", errors="replace")
    except Exception:
        return "document"
    # Strip directory components from both POSIX and Windows spellings.
    cleaned = decoded.replace("\\", "/").rsplit("/", 1)[-1]
    cleaned = "".join(ch for ch in cleaned if ord(ch) >= 32 and ord(ch) != 127).strip()
    if not cleaned or cleaned in {".", ".."}:
        return "document"
    return cleaned[:255]


async def _parse_multipart_upload(
    request: Request,
    *,
    max_total_bytes: int,
    max_file_bytes: int,
) -> tuple[tempfile.TemporaryFile[bytes], str, str, dict[str, Any]]:
    """Stream multipart/form-data to a bounded temp file. Caller closes the file."""
    content_type = request.headers.get("content-type", "")
    media_type, ct_params = parse_options_header(content_type)
    if media_type.lower() != b"multipart/form-data":
        raise _V2APIError(400, "Content-Type은 multipart/form-data여야 합니다.", code="BAD_REQUEST")
    boundary = ct_params.get(b"boundary", b"")
    if not boundary or len(boundary) > 200:
        raise _V2APIError(400, "multipart boundary가 없거나 올바르지 않습니다.", code="BAD_REQUEST")

    declared = request.headers.get("content-length", "").strip()
    if declared.isascii() and declared.isdecimal():
        digits = declared.lstrip("0") or "0"
        if len(digits) > len(str(max_total_bytes)) or int(digits) > max_total_bytes:
            raise _V2APIError(413, "업로드 요청이 허용 크기를 초과했습니다.", code="PAYLOAD_TOO_LARGE")

    temp_file: tempfile.TemporaryFile[bytes] | None = tempfile.TemporaryFile()
    file_seen = False
    file_bytes = 0
    file_name = "document"
    file_content_type = "application/octet-stream"
    options_seen = False
    options_buf = bytearray()
    parts_count = 0

    current_name = ""
    current_filename: bytes | None = None
    current_content_type = ""
    header_field = bytearray()
    header_value = bytearray()
    part_headers: dict[bytes, bytes] = {}
    finished = False
    error_to_raise: _V2APIError | None = None

    def flush_header() -> None:
        nonlocal header_field, header_value
        if header_field:
            key = bytes(header_field).strip().lower()
            part_headers[key] = bytes(header_value).strip()
            header_field = bytearray()
            header_value = bytearray()

    def on_part_begin() -> None:
        nonlocal parts_count, current_name, current_filename, current_content_type, part_headers, error_to_raise
        parts_count += 1
        if parts_count > MAX_PARSE_PARTS:
            error_to_raise = _V2APIError(400, "multipart 파트가 너무 많습니다.", code="BAD_REQUEST")
        current_name = ""
        current_filename = None
        current_content_type = ""
        part_headers = {}

    def on_header_field(data: bytes, start: int, end: int) -> None:
        header_field.extend(data[start:end])

    def on_header_value(data: bytes, start: int, end: int) -> None:
        header_value.extend(data[start:end])

    def on_header_end() -> None:
        flush_header()

    def on_headers_finished() -> None:
        nonlocal current_name, current_filename, current_content_type
        nonlocal file_seen, options_seen, file_name, file_content_type, error_to_raise
        flush_header()
        disp_raw = part_headers.get(b"content-disposition", b"")
        disp_type, disp_params = parse_options_header(disp_raw)
        if disp_type.lower() != b"form-data":
            error_to_raise = _V2APIError(400, "유효하지 않은 Content-Disposition 헤더입니다.", code="BAD_REQUEST")
            return
        raw_field = disp_params.get(b"name", b"")
        try:
            current_name = raw_field.decode("utf-8")
        except UnicodeDecodeError:
            error_to_raise = _V2APIError(400, "올바르지 않은 multipart 필드명입니다.", code="BAD_REQUEST")
            return
        if current_name == "file":
            if file_seen:
                error_to_raise = _V2APIError(400, "'file' 파트는 하나만 허용됩니다.", code="BAD_REQUEST")
                return
            file_seen = True
            current_filename = disp_params.get(b"filename")
            file_name = _sanitize_upload_filename(current_filename)
            raw_ct = part_headers.get(b"content-type", b"application/octet-stream")
            file_content_type = raw_ct.decode("latin-1").split(";", 1)[0].strip().lower()
            current_content_type = file_content_type
        elif current_name == "options":
            if options_seen:
                error_to_raise = _V2APIError(400, "'options' 파트는 하나만 허용됩니다.", code="BAD_REQUEST")
                return
            options_seen = True
        else:
            error_to_raise = _V2APIError(400, f"알 수 없는 multipart 필드입니다: '{current_name}'.", code="BAD_REQUEST")

    def on_part_data(data: bytes, start: int, end: int) -> None:
        nonlocal file_bytes, error_to_raise
        if error_to_raise is not None or temp_file is None:
            return
        chunk = data[start:end]
        if current_name == "file":
            file_bytes += len(chunk)
            if file_bytes > max_file_bytes:
                error_to_raise = _V2APIError(413, "업로드 파일이 허용 크기를 초과했습니다.", code="PAYLOAD_TOO_LARGE")
                return
            temp_file.write(chunk)
        elif current_name == "options":
            if len(options_buf) + len(chunk) > MAX_PARSE_OPTIONS_BYTES:
                error_to_raise = _V2APIError(413, "'options' 필드가 허용 크기를 초과했습니다.", code="PAYLOAD_TOO_LARGE")
                return
            options_buf.extend(chunk)

    def on_end() -> None:
        nonlocal finished
        finished = True

    callbacks = {
        "on_part_begin": on_part_begin,
        "on_header_field": on_header_field,
        "on_header_value": on_header_value,
        "on_header_end": on_header_end,
        "on_headers_finished": on_headers_finished,
        "on_part_data": on_part_data,
        "on_end": on_end,
    }
    parser = MultipartParser(boundary, callbacks=callbacks, max_size=max_total_bytes)
    total_read = 0
    try:
        async for chunk in request.stream():
            total_read += len(chunk)
            if total_read > max_total_bytes:
                raise _V2APIError(413, "업로드 요청이 허용 크기를 초과했습니다.", code="PAYLOAD_TOO_LARGE")
            try:
                parser.write(chunk)
            except MultipartParseError:
                raise _V2APIError(400, "올바르지 않은 multipart/form-data 요청입니다.", code="BAD_REQUEST") from None
            if error_to_raise is not None:
                raise error_to_raise
        try:
            parser.finalize()
        except MultipartParseError:
            raise _V2APIError(400, "올바르지 않은 multipart/form-data 요청입니다.", code="BAD_REQUEST") from None
        if error_to_raise is not None:
            raise error_to_raise
        if not finished:
            raise _V2APIError(400, "multipart/form-data 본문이 불완전합니다.", code="BAD_REQUEST")
        if not file_seen or file_bytes == 0:
            raise _V2APIError(400, "비어 있지 않은 'file' 파트가 필요합니다.", code="BAD_REQUEST")

        parsed_options: dict[str, Any] = {}
        if options_seen and bytes(options_buf).strip():
            parsed_options = _decode_json_object(bytes(options_buf), context="options")
        temp_file.seek(0)
        result = temp_file
        temp_file = None
        return result, file_name, file_content_type, parsed_options
    finally:
        if temp_file is not None:
            temp_file.close()


# ---------------------------------------------------------------------------
# Background webhook observer (bridges CrawlManager polling -> WebhookDispatcher)
# ---------------------------------------------------------------------------

class _WebhookHub:
    """Bounded set of polling tasks translating CrawlManager progress into webhooks."""

    def __init__(self, dispatcher: WebhookDispatcher, *, poll_interval: float = 0.25):
        self.dispatcher = dispatcher
        self.poll_interval = poll_interval
        self._tasks: set[asyncio.Task[None]] = set()

    def watch(self, manager: CrawlManager, job: JobRecord, config: WebhookConfig) -> bool:
        if len(self._tasks) >= MAX_WEBHOOK_OBSERVERS:
            return False
        self.dispatcher.enqueue(
            kind=job.kind,
            event="started",
            job_id=job.id,
            config=config,
            success=True,
        )
        task = asyncio.create_task(self._observe(manager, job.id, job.kind, config),
                                   name=f"webhook-watch-{job.id[:8]}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return True

    async def _observe(self, manager: CrawlManager, job_id: str, kind: JobKind, config: WebhookConfig) -> None:
        cursor = 0
        seen_docs: set[bytes] = set()
        seen_errors: set[tuple[str, str, float]] = set()
        raw_scrape_opts: Mapping[str, Any] | None = None
        try:
            while True:
                record = await manager.status(job_id)
                if record is None:
                    self.dispatcher.enqueue(
                        kind=kind, event="failed", job_id=job_id, config=config,
                        success=False, error="Job record disappeared.",
                    )
                    return
                if raw_scrape_opts is None:
                    extra = record.request.get("extra") if isinstance(record.request, Mapping) else None
                    if isinstance(extra, Mapping) and isinstance(extra.get("scrapeOptions"), Mapping):
                        raw_scrape_opts = extra["scrapeOptions"]

                while True:
                    page = await manager.results(job_id, after=cursor, limit=50)
                    for doc in page.documents:
                        formatted = await asyncio.to_thread(_format_stored_document, doc, raw_scrape_opts)
                        digest = hashlib.blake2b(
                            json.dumps(formatted, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
                            digest_size=16,
                        ).digest()
                        if digest in seen_docs:
                            continue
                        if len(seen_docs) < MAX_JOB_PAGES:
                            seen_docs.add(digest)
                        self.dispatcher.enqueue(
                            kind=kind, event="page", job_id=job_id, config=config,
                            success=True, data=(formatted,),
                        )
                    if page.next_after is None or page.next_after == cursor:
                        break
                    cursor = page.next_after

                for err in await manager.errors(job_id):
                    sig = (err.url, err.code, err.at)
                    if sig in seen_errors:
                        continue
                    seen_errors.add(sig)
                    self.dispatcher.enqueue(
                        kind=kind, event="page", job_id=job_id, config=config,
                        success=False,
                        data=({"metadata": {"sourceURL": err.url, "error": err.message}},),
                        error=err.message,
                    )

                if record.status not in ACTIVE:
                    if record.status == "completed":
                        self.dispatcher.enqueue(
                            kind=kind, event="completed", job_id=job_id, config=config, success=True,
                        )
                    else:
                        msg = record.error or ("Job cancelled." if record.status == "cancelled" else "Job failed.")
                        self.dispatcher.enqueue(
                            kind=kind, event="failed", job_id=job_id, config=config,
                            success=False, error=msg,
                        )
                    return

                await asyncio.sleep(self.poll_interval)
        except asyncio.CancelledError:
            raise
        except Exception:
            self.dispatcher.enqueue(
                kind=kind, event="failed", job_id=job_id, config=config,
                success=False, error="Webhook observer encountered an internal error.",
            )

    async def aclose(self) -> None:
        tasks = list(self._tasks)
        self._tasks.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


# ---------------------------------------------------------------------------
# Router factory
# ---------------------------------------------------------------------------

def _parse_skip(request: Request) -> int:
    values = request.query_params.getlist("skip")
    if not values:
        return 0
    if len(values) > 1:
        raise _V2APIError(400, "'skip' 쿼리 파라미터가 중복되었습니다.", code="BAD_REQUEST")
    raw = values[0]
    if not raw.isascii() or not raw.isdecimal() or len(raw) > 8:
        raise _V2APIError(400, "'skip'은 0 이상 정수여야 합니다.", code="BAD_REQUEST")
    value = int(raw)
    if value > MAX_SKIP:
        raise _V2APIError(400, f"'skip'은 {MAX_SKIP} 이하여야 합니다.", code="BAD_REQUEST")
    return value


def _map_status(status: str) -> str:
    # Expose paused jobs as "scraping" so standard SDK polling keeps waiting.
    if status == "paused":
        return "scraping"
    return status


def _job_status_payload(
    request: Request,
    job: JobRecord,
    *,
    docs: list[dict[str, Any]],
    next_cursor: int | None,
) -> dict[str, Any]:
    now = time.time()
    terminal = job.status not in ACTIVE
    completed_at = job.updated_at if terminal else None
    duration = max(0.0, (completed_at if completed_at is not None else now) - job.created_at)
    payload: dict[str, Any] = {
        "success": True,
        "id": job.id,
        "status": _map_status(job.status),
        "total": job.counts.total,
        "completed": job.counts.completed,
        "creditsUsed": 0,
        "createdAt": _iso_utc(job.created_at),
        "expiresAt": _iso_utc(job.expires_at),
        "duration": round(duration, 3),
        "data": docs,
    }
    if terminal and completed_at is not None:
        payload["completedAt"] = _iso_utc(completed_at)
    if next_cursor is not None:
        payload["next"] = _absolute_url(request, query=f"skip={next_cursor}")
    if job.status == "paused":
        payload["warning"] = "작업이 일시 중지되어 재개를 기다리고 있습니다."
    elif job.error:
        payload["warning"] = job.error
    if job.notes.get("model_budget"):
        payload["warning"] = BUDGET_NOTICE
    return payload


async def _collect_result_page(
    manager: CrawlManager,
    job: JobRecord,
    *,
    skip: int,
) -> tuple[list[dict[str, Any]], int | None]:
    extra = job.request.get("extra") if isinstance(job.request, Mapping) else None
    raw_scrape_opts = extra.get("scrapeOptions") if isinstance(extra, Mapping) else None
    result_page = await manager.results(job.id, after=skip, limit=100)
    raw_docs = result_page.documents
    if not raw_docs:
        return [], result_page.next_after

    docs: list[dict[str, Any]] = []
    byte_total = 0
    for idx, doc in enumerate(raw_docs):
        formatted = await asyncio.to_thread(
            _format_stored_document, doc, raw_scrape_opts if isinstance(raw_scrape_opts, Mapping) else None)
        encoded_len = len(json.dumps(formatted, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        # Always include at least one document so a single large page still advances.
        if docs and byte_total + encoded_len + 1 > MAX_PAGE_RESPONSE_BYTES:
            # Handle both contiguous offsets and gap-bearing SQLite seq cursors.
            if result_page.next_after == skip + len(raw_docs):
                return docs, skip + idx
            exact = await manager.results(job.id, after=skip, limit=idx)
            return docs, exact.next_after
        docs.append(formatted)
        byte_total += encoded_len + 1

    return docs, result_page.next_after


def _validate_crawl_request_fields(body: Mapping[str, Any], *, is_batch: bool) -> tuple[
    tuple[str, ...], list[str], _ParsedScrapeOptions, dict[str, Any], dict[str, Any] | None
]:
    if is_batch:
        _validate_against_rules(body, BATCH_OPTION_RULES)
        ignore_invalid = body.get("ignoreInvalidURLs", False)
        if not _is_bool(ignore_invalid):
            raise _V2APIError(400, "'ignoreInvalidURLs'는 boolean이어야 합니다.", code="BAD_REQUEST")
        raw_urls = body.get("urls")
        if not isinstance(raw_urls, list) or not raw_urls:
            raise _V2APIError(400, "'urls'는 비어 있지 않은 URL 배열이어야 합니다.", code="BAD_REQUEST")
        if len(raw_urls) > MAX_BATCH_URLS:
            raise _V2APIError(400, f"'urls'는 최대 {MAX_BATCH_URLS}개까지 허용됩니다.", code="BAD_REQUEST")
        valid_urls: list[str] = []
        invalid_urls: list[str] = []
        for idx, item in enumerate(raw_urls):
            try:
                valid_urls.append(_validate_public_url(item, field_name=f"urls[{idx}]"))
            except _V2APIError:
                if not ignore_invalid:
                    raise
                invalid_urls.append(str(item)[:512])
        if not valid_urls:
            raise _V2APIError(400, "'urls'에 유효한 공개 URL이 없습니다.", code="BAD_REQUEST")
        scrape_source = {k: v for k, v in body.items() if k in SCRAPE_OPTION_RULES}
        scrape_opts = _parse_scrape_options(scrape_source, rules=SCRAPE_OPTION_RULES, for_job=True)
        raw_webhook = body.get("webhook")
        return tuple(valid_urls), invalid_urls, scrape_opts, scrape_source, raw_webhook

    _validate_against_rules(body, CRAWL_OPTION_RULES)
    start_url = _validate_public_url(body.get("url"), field_name="url")
    raw_so = body.get("scrapeOptions")
    if raw_so is None:
        scrape_source = {}
    elif isinstance(raw_so, dict):
        scrape_source = raw_so
    else:
        raise _V2APIError(400, "'scrapeOptions'는 객체여야 합니다.", code="BAD_REQUEST")
    scrape_opts = _parse_scrape_options(
        scrape_source,
        rules=SCRAPE_OPTION_RULES,
        for_job=True,
        prefix="scrapeOptions.",
    )
    raw_webhook = body.get("webhook")
    return (start_url,), [], scrape_opts, scrape_source, raw_webhook



async def _read_operation(request: Request, *, max_bytes: int) -> dict:
    """A client may tag every POST and PATCH, even an otherwise empty request."""
    body = await _read_json_body(request, max_bytes=max_bytes)
    if "origin" in body:
        _validate_hint("origin", body.pop("origin"))
    return body


def _command(body):
    """The SDK always labels code with a language, even when it carries JSON."""
    if "prompt" in body:
        raise PageProblem("자연어로 브라우저를 조작할 수 없습니다. actions를 지정해 주세요.")
    if "code" in body:
        fields(body, ("code",), ("language", "timeout", "allowWrites"))
        if body.pop("language", "json") not in ("bash", "python", "node", "json"):
            raise PageProblem("지원하지 않는 language입니다. JSON 작업만 사용할 수 있습니다.")
        code = body.pop("code")
        try:
            if not isinstance(code, str):
                raise ValueError
            payload = parse_json(code)
        except ValueError:
            raise PageProblem("프로그램은 실행할 수 없습니다. code에는 JSON 작업만 입력해 주세요.") from None
        if isinstance(payload, list):
            payload = {"actions": payload}
        if not isinstance(payload, dict) or payload.keys() & body.keys():
            raise PageProblem("code에는 중복 항목 없는 작업 객체나 목록을 입력해 주세요.")
        body.update(payload)
    fields(body, (), ("url", "actions", "allowWrites", "mobile", "includeFrames", "timeout"))
    if "timeout" in body and not _is_int(body["timeout"]):
        raise PageProblem("timeout은 1~300초의 정수로 지정해 주세요.")
    aliases = {"allowWrites": "allow_writes", "includeFrames": "include_frames", "timeout": "seconds"}
    return {aliases.get(k, k): v for k, v in body.items()}


def _browser_routes(router, service):
    @router.post("/browser")
    @router.post("/interact")
    async def create_browser(request: Request):
        body = await _read_operation(request, max_bytes=DEFAULT_BODY_LIMIT)
        if body.pop("streamWebView", False) is not False or body.pop("blockAds", True) is not True:
            raise PageProblem("실시간 화면 공유와 광고 정제 해제는 지원하지 않습니다.")
        ttl, idle = body.pop("ttl", 300), body.pop("activityTtl", 120)
        command = _command(body) if body else None
        if command is not None and "url" not in command:
            raise PageProblem("브라우저를 열며 작업하려면 url을 지정해 주세요.")
        with safe_errors():
            controller = pages(service)
            key = controller.create(ttl, idle)
            data = dict(success=True, id=key, expiresAt=_iso_utc(time.time() + ttl))
            try:
                if command:
                    data["output"] = await execute(controller, key, command)
                return JSONResponse(bounded(data), headers={"Cache-Control": "no-store"})
            except BaseException:
                await controller.close(key)
                raise

    @router.get("/browser")
    @router.get("/interact")
    async def list_browsers(request: Request):
        args = request.query_params
        status = args.get("status", "active")
        if set(args) - {"status"} or len(args.getlist("status")) > 1 or status not in ("active", "destroyed"):
            raise PageProblem("status에는 active 또는 destroyed를 지정해 주세요.")
        controller = pages(service)
        live = controller.active()
        rows = live if status == "active" else controller.destroyed
        data = dict(success=True, sessions=[dict(
            id=row["session_id"], status=status, createdAt=_iso_utc(row["created_at"]),
            lastActivity=_iso_utc(row["last_activity"]), streamWebView=False, cdpUrl="", liveViewUrl="",
            pending=row["pending"], expiresIn=row["expires_in"]) for row in rows])
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    async def execute(controller, key, command):
        result = await controller.execute(key, command)
        return json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":"))

    @router.post("/browser/{session_id}/execute")
    @router.post("/interact/{session_id}/execute")
    @router.post("/scrape/{session_id}/interact")
    async def execute_browser(session_id: str, request: Request):
        command = _command(await _read_operation(request, max_bytes=DEFAULT_BODY_LIMIT))
        with safe_errors():
            output = await execute(pages(service), session_id, command)
            return JSONResponse(bounded(dict(success=True, output=output)), headers={"Cache-Control": "no-store"})

    @router.delete("/browser/{session_id}")
    @router.delete("/interact/{session_id}")
    @router.delete("/scrape/{session_id}/interact")
    async def delete_browser(session_id: str):
        closed = (await pages(service).call("close", {"session_id": session_id}))["closed"]
        data = dict(success=True, status="destroyed" if closed else "not_found", closed=closed)
        return JSONResponse(data, headers={"Cache-Control": "no-store"})


def _has_value(value):
    if isinstance(value, dict):
        return any(map(_has_value, value.values()))
    if isinstance(value, list):
        return any(map(_has_value, value))
    return value is not None and value != ""


def _agent_status(run: Run):
    # The SDK accepts only processing, completed and failed for agents, including in lists.
    if run.status == "cancelled" and run.kind == "agent":
        return "failed"
    if run.answer:
        if run.options.get("schema") is not None:
            return "completed" if _has_value(run.answer.get("data")) else "failed"
        if not run.answer["claims"]:
            return "failed"
    return run.status


def _run_response(run: Run):
    answer = run.answer or {}
    usage = answer.get("usage", {})
    status = _agent_status(run)
    payload = dict(success=True, id=run.id, status=status, expiresAt=_iso_utc(run.expires), creditsUsed=0)
    warnings = list(answer.get("warnings", []))
    if run.kind == "agent":
        payload.update(model=usage.get("model") or run.meta["model"], effort=run.meta["effort"],
                       sources=answer.get("sources", []))
        if run.meta["requested_model"]:
            warnings.append("요청한 모델 이름 대신 이 PC에 설정된 모델을 사용했습니다.")
        if answer:
            payload["stopReason"] = answer["stop_reason"]
    else:
        payload["tokensUsed"] = usage.get("input_tokens", 0) + usage.get("output_tokens", 0)
    if run.error:
        payload["error"] = run.error
    elif status == "failed":
        reason = " ".join(answer["gaps"] + warnings) or answer["stop_reason"]
        payload["error"] = f"근거가 있는 답이나 값을 찾지 못했습니다. {reason}"
    elif status == "completed":
        if run.options.get("schema") is not None:
            payload["data"] = answer["data"]
        else:
            payload["data"] = {key: answer[key] for key in ("answer", "claims", "sources", "gaps", "conflicts")}
        if run.meta.get("show_sources"):
            if run.options.get("schema") is not None:
                payload["sources"] = answer.get("data_sources") or {}
            else:
                cited = {e["source_id"] for claim in answer["claims"] for e in claim["evidence"]}
                payload["sources"] = {"/answer": [s["url"] for s in answer["sources"] if s["id"] in cited]}
        if answer["status"] == "partial" or answer["gaps"]:
            warnings.append("질문의 일부만 확인했습니다. " + " ".join(answer["gaps"]))
    if warnings:
        payload.update(warnings=warnings, warning=" ".join(warnings))
    return JSONResponse(payload)


def build_v2_router(
    *,
    service: Any,
    manager: CrawlManager,
    reader: PageReader,
    settings: Settings,
    webhook_dispatcher: WebhookDispatcher | None = None,
) -> APIRouter:
    """Build the Firecrawl v2 compatible FastAPI router with prefix ``/v2``."""
    router = APIRouter(prefix="/v2", route_class=_V2Route)
    _browser_routes(router, service)
    install_monitor_routes(router, service=service, reader=reader, settings=settings, read_json=_read_operation)
    secret = str(getattr(settings, "webhook_secret", "") or "")
    fetcher_resolver = getattr(getattr(service, "fetcher", None), "_resolver", None)
    dispatcher = webhook_dispatcher or WebhookDispatcher(secret=secret, resolver=fetcher_resolver)
    hub = _WebhookHub(dispatcher)

    # Expose cleanup handle for host application shutdown without changing CrawlManager.
    router.webhook_dispatcher = dispatcher  # type: ignore[attr-defined]
    router.webhook_hub = hub  # type: ignore[attr-defined]

    async def prepare_webhook(raw_webhook: Any) -> WebhookConfig | None:
        if raw_webhook is None:
            return None
        try:
            config = validate_webhook_config(raw_webhook)
        except ValueError as exc:
            raise _V2APIError(400, f"잘못된 webhook 설정입니다: {exc}", code="BAD_REQUEST") from None
        try:
            await validate_webhook_destination(config.url, resolver=dispatcher._resolver)
        except CrawlerNetworkError as exc:
            raise _V2APIError(400, f"webhook 대상 주소가 차단되었습니다: {exc}", code="BAD_REQUEST") from None
        return config

    model = getattr(service, "extraction_model", None) if settings.llm == "on" else None
    recent = _Remembered(MAX_REMEMBERED_CHARS)
    large_slot = getattr(service, "_large_sem", None) or ParserSlot(2)
    document_slot = getattr(service, "_document_sem", None) or ParserSlot()

    async def read_page(url: str, opts: _ParsedScrapeOptions) -> PageRead:
        read = opts.read
        if not read.screenshot and urlsplit(url).path.lower().endswith(LINK_SUFFIXES):
            read = replace(read, raw_html="rawHtml" in opts.formats.names, html="html" in opts.formats.names)
        # The archive keeps no HTML, so the reader fetches a page anew whenever a format needs it.
        key = (url, replace(read, max_age_seconds=0, timeout_seconds=0.0, pdf_seconds=0.0, store=True), opts.needs_document)
        in_memory = read.raw_html or read.html or read.keep_tree
        if in_memory and (page := recent.get(key, read.max_age_seconds)) is not None:
            return page
        page = await reader.read(url, read)
        require_public(page)
        if opts.needs_document and page.document is None and page.rendered and read.mode != "dynamic":
            # Only a dynamic read hands over the document as the browser showed it.
            page = await reader.read(url, replace(read, mode="dynamic"))
            require_public(page)
        if in_memory and opts.store:
            recent.put(key, page, sum(len(part or "") for part in (
                page.markdown, page.html, page.raw_html, page.screenshot_png)) + sum(map(len, page.links))
                       + (len(page.document.raw) * 12 if page.document is not None else 0))
        return page

    async def get_page(url: str, opts: _ParsedScrapeOptions) -> PageRead:
        if opts.min_age_ms is not None:
            cached = await asyncio.to_thread(
                _lookup_archive_cache,
                service,
                url,
                min_age_ms=opts.min_age_ms,
                max_age_ms=opts.max_age_ms,
                max_age_explicit=opts.max_age_explicit,
            )
            if cached is None:
                raise _V2APIError(404, "조건에 맞는 캐시 데이터가 없습니다.", code="SCRAPE_NO_CACHED_DATA")
            return _archive_dict_to_page_read(url, cached, opts.parsers.max_pages)
        return await read_page(url, opts)

    async def scrape_one(url: str, opts: _ParsedScrapeOptions, *, until: float = math.inf) -> dict[str, Any]:
        deadline = min(until, time.monotonic() + opts.timeout_seconds)
        async with asyncio.timeout(deadline - time.monotonic()):
            page = await get_page(url, opts)
            require_public(page)
            if opts.formats.extraction and page.document is None and page.raw_html:
                page = replace(page, document=_document_of(
                    page, shell=page.rendered and opts.read.mode != "dynamic", choose=True))
            data = await asyncio.to_thread(_format_page_read, page, opts)
        await add_answers(data, page, opts.selection, opts.formats.extraction, model, deadline)
        return data

    # ------------------------------------------------------------------
    # POST /v2/scrape
    # ------------------------------------------------------------------
    @router.post("/scrape")
    async def scrape(request: Request) -> JSONResponse:
        body = await _read_json_body(request, max_bytes=body_limit("/v2/scrape", settings=settings))
        if body.keys() & {"actions", "allowWrites", "keepSession"}:
            fields(body, ("url",), SCRAPE_ENDPOINT_RULES)
        opts = _parse_scrape_options(body, rules=SCRAPE_ENDPOINT_RULES, for_job=False)
        check_enabled(opts.formats.extraction, model)
        await _check_ocr(opts.parsers)
        keep = body.get("keepSession", False)
        if not _is_bool(keep) or not _is_bool(body.get("allowWrites", False)):
            raise PageProblem("keepSession과 allowWrites는 참 또는 거짓이어야 합니다.")
        if "allowWrites" in body and "actions" not in body:
            raise PageProblem("allowWrites에는 actions가 필요합니다.")
        live = keep or "actions" in body
        tracking = opts.formats.tracking
        # maxAge is an upper bound. A fresh read meets it even when the SDK sets it by default.
        if (live or tracking) and opts.min_age_ms is not None:
            raise PageProblem("작업과 변경 비교는 새로 읽어야 하므로 minAge를 사용할 수 없습니다.")
        if live and (tracking or "parsers" in body):
            raise PageProblem("브라우저 작업은 변경 비교, 문서 파서와 함께 사용할 수 없습니다.")
        if tracking and tracking.extraction and model is None:
            raise ModelProblem("구조화 변경 비교에는 CRAWLER_LLM=on 설정이 필요합니다.", code="model_off")
        if not (live or tracking):
            data = await scrape_one(_validate_public_url(body.get("url")), opts)
            return JSONResponse({"success": True, "data": data})

        url = url_of(body.get("url"))

        async def tracking_page():
            page = await fresh(reader, url, opts.read)
            if page.document is None and page.raw_html:
                page = replace(page, document=_document_of(page, shell=page.rendered and opts.read.mode != "dynamic",
                                                           choose=True))
            if opts.needs_document and page.document is None:
                raise PageProblem("비교할 본문 범위를 확인하지 못했습니다.")
            return page

        def tracking_text(page, data):
            if not opts.page.narrows and page.document is not None:
                return opts.clean(page.markdown)
            return data.get("markdown", page.markdown)

        async def reread():
            page = await tracking_page()
            formatted = await asyncio.to_thread(_format_page_read, page, opts)
            return page, tracking_text(page, formatted)

        deadline, started = time.monotonic() + opts.timeout_seconds, time.time_ns()
        key = None
        try:
            async with asyncio.timeout(opts.timeout_seconds):
                if live:
                    with safe_errors():
                        render = options(dict(actions=body.get("actions", []), allow_writes=body.get("allowWrites", False),
                                              mobile=opts.read.mobile, include_frames=opts.page.frames))
                        render = replace(render, wait_for_selector=opts.read.wait_for_selector, wait_ms=opts.read.wait_ms,
                                         screenshot=opts.read.screenshot)
                        controller = pages(service)
                        key = controller.create() if keep else None
                        result = await controller.capture(url, render, key=key, timeout=opts.timeout_seconds)
                        page = result.page
                    opts = replace(opts, read=replace(opts.read, mode="dynamic"))
                else:
                    page = await tracking_page()
                require_public(page)
                # Inspect the selected text before extraction even when only a model format was requested.
                names = opts.formats.names
                if live and opts.page.narrows and "markdown" not in names:
                    opts = replace(opts, formats=replace(opts.formats, names=(*names, "markdown")))
                data = await asyncio.to_thread(_format_page_read, page, opts)
                if live:
                    data["actions"] = result.extra["actions"]
                    add_warning(data, result.extra.get("warning", ""))
                    if body.get("storeInCache") is True:
                        add_warning(data, "브라우저 작업 결과는 저장하거나 재사용하지 않습니다.")
                    if keep:
                        data["metadata"]["scrapeId"] = key
                        data.update({k: result.extra[k] for k in ("elements", "expires_in", "closed")})
                markdown = tracking_text(page, data) if tracking else data.get("markdown", page.markdown)
                if "markdown" not in names:
                    data.pop("markdown", None)
                if tracking:
                    eligible(page, markdown)
                if live and not markdown.strip():
                    if not result.extra.get("warning"):
                        add_warning(data, "작업 후 읽을 수 있는 본문이 없습니다. 작업 결과를 확인해 주세요.")
                else:
                    problem = await add_answers(data, page, opts.selection, opts.formats.extraction, model, deadline)
                if tracking:
                    if problem:
                        raise problem
                    data["changeTracking"] = await track(
                        settings, page, tracking, started, deadline, read=opts.read, options=opts.page,
                        links=opts.formats.include_links, store=opts.store, markdown=markdown, model=model, response=data,
                        reread=reread, parsers=pages(service).parsers)
                    data = redact_links(data)
                return JSONResponse(bounded({"success": True, "data": data}), headers={"Cache-Control": "no-store"})
        except BaseException:
            if key:
                await controller.close(key)
            raise

    # ------------------------------------------------------------------
    # Crawl routes (static paths MUST precede /crawl/{id})
    # ------------------------------------------------------------------
    @router.post("/crawl")
    async def start_crawl(request: Request) -> JSONResponse:
        body = await _read_json_body(request, max_bytes=body_limit("/v2/crawl", settings=settings))
        urls, _, scrape_opts, scrape_source, raw_webhook = _validate_crawl_request_fields(body, is_batch=False)
        check_enabled(scrape_opts.formats.extraction, model)
        await _check_ocr(scrape_opts.parsers)

        include_paths = _validate_regex_list(body.get("includePaths"), "includePaths") if body.get("includePaths") is not None else ()
        exclude_paths = _validate_regex_list(body.get("excludePaths"), "excludePaths") if body.get("excludePaths") is not None else ()

        max_depth = body.get("maxDiscoveryDepth")
        if max_depth is not None and (not _is_int(max_depth) or not 0 <= max_depth <= MAX_DISCOVERY_DEPTH):
            raise _V2APIError(400, f"'maxDiscoveryDepth'는 0..{MAX_DISCOVERY_DEPTH} 정수여야 합니다.", code="BAD_REQUEST")

        sitemap = body.get("sitemap", "include")
        if sitemap not in {"skip", "include", "only"}:
            raise _V2APIError(400, "'sitemap'은 skip, include, only 중 하나여야 합니다.", code="BAD_REQUEST")

        ignore_query = body.get("ignoreQueryParameters", False)
        deduplicate = body.get("deduplicateSimilarURLs", True)
        regex_full = body.get("regexOnFullURL", False)
        entire_domain = body.get("crawlEntireDomain", False)
        allow_external = body.get("allowExternalLinks", False)
        allow_subdomains = body.get("allowSubdomains", False)
        for name, val in (
            ("ignoreQueryParameters", ignore_query),
            ("deduplicateSimilarURLs", deduplicate),
            ("regexOnFullURL", regex_full),
            ("crawlEntireDomain", entire_domain),
            ("allowExternalLinks", allow_external),
            ("allowSubdomains", allow_subdomains),
        ):
            if not _is_bool(val):
                raise _V2APIError(400, f"'{name}'는 boolean이어야 합니다.", code="BAD_REQUEST")

        limit = body.get("limit", 10_000)
        if not _is_int(limit) or not 1 <= limit <= MAX_JOB_PAGES:
            raise _V2APIError(400, f"'limit'은 1..{MAX_JOB_PAGES} 정수여야 합니다.", code="BAD_REQUEST")

        delay = body.get("delay")
        delay_seconds: float | None = None
        if delay is not None:
            if _is_bool(delay) or not isinstance(delay, (int, float)) or not math.isfinite(delay) or not 0 <= delay <= 300:
                raise _V2APIError(400, "'delay'는 0..300초 사이의 유한한 숫자여야 합니다.", code="BAD_REQUEST")
            delay_seconds = float(delay)

        max_conc = body.get("maxConcurrency")
        if max_conc is not None and (not _is_int(max_conc) or not 1 <= max_conc <= 64):
            raise _V2APIError(400, "'maxConcurrency'는 1..64 정수여야 합니다.", code="BAD_REQUEST")

        webhook_cfg = await prepare_webhook(raw_webhook)
        extra: dict[str, Any] = {"scrapeOptions": scrape_source}
        for hint_key in ("origin", "integration", "auditMetadata"):
            if hint_key in body:
                extra[hint_key] = body[hint_key]
        if webhook_cfg is not None:
            extra["webhook"] = webhook_cfg.safe_summary()

        crawl_req = CrawlRequest(
            kind="crawl",
            urls=urls,
            include_paths=include_paths,
            exclude_paths=exclude_paths,
            regex_on_full_url=regex_full,
            limit=limit,
            max_discovery_depth=max_depth,
            crawl_entire_domain=entire_domain,
            allow_subdomains=allow_subdomains,
            allow_external_links=allow_external,
            ignore_query_parameters=ignore_query,
            deduplicate_similar=deduplicate,
            sitemap=sitemap,
            delay_seconds=delay_seconds,
            max_concurrency=max_conc,
            read=scrape_opts.read,
            extra=extra,
        )
        job = await manager.start(crawl_req)
        if webhook_cfg is not None:
            hub.watch(manager, job, webhook_cfg)
        status_url = _absolute_url(request, path=f"/v2/crawl/{job.id}")
        return JSONResponse({"success": True, "id": job.id, "url": status_url})

    @router.get("/crawl/active")
    async def active_crawls() -> JSONResponse:
        jobs = await manager.active()
        crawls = []
        for job in jobs:
            if job.kind != "crawl":
                continue
            urls = job.request.get("urls") if isinstance(job.request, Mapping) else ()
            start_url = urls[0] if isinstance(urls, (list, tuple)) and urls else ""
            extra = job.request.get("extra") if isinstance(job.request, Mapping) else {}
            scrape_opts = extra.get("scrapeOptions") if isinstance(extra, Mapping) else {}
            crawls.append({
                "id": job.id,
                "teamId": "local",
                "url": start_url,
                "options": {"scrapeOptions": scrape_opts if isinstance(scrape_opts, Mapping) else {}},
            })
        return JSONResponse({"success": True, "crawls": crawls})

    @router.get("/crawl/{id}")
    async def get_crawl(id: str, request: Request) -> JSONResponse:
        job_id = _validate_uuid(id)
        skip = _parse_skip(request)
        job = await manager.status(job_id)
        if job is None or job.kind != "crawl":
            raise _V2APIError(404, "해당 크롤 작업을 찾을 수 없습니다.", code="NOT_FOUND")
        docs, next_cursor = await _collect_result_page(manager, job, skip=skip)
        return JSONResponse(_job_status_payload(request, job, docs=docs, next_cursor=next_cursor))

    @router.delete("/crawl/{id}")
    async def delete_crawl(id: str) -> JSONResponse:
        job_id = _validate_uuid(id)
        existing = await manager.status(job_id)
        if existing is None or existing.kind != "crawl":
            raise _V2APIError(404, "해당 크롤 작업을 찾을 수 없습니다.", code="NOT_FOUND")
        cancelled = await manager.cancel(job_id)
        if cancelled is None:
            raise _V2APIError(404, "해당 크롤 작업을 찾을 수 없습니다.", code="NOT_FOUND")
        return JSONResponse({"status": "cancelled"})

    @router.get("/crawl/{id}/errors")
    async def get_crawl_errors(id: str) -> JSONResponse:
        job_id = _validate_uuid(id)
        job = await manager.status(job_id)
        if job is None or job.kind != "crawl":
            raise _V2APIError(404, "해당 크롤 작업을 찾을 수 없습니다.", code="NOT_FOUND")
        errs = await manager.errors(job_id)
        return JSONResponse({
            "success": True,
            "errors": [
                {"id": f"{job_id}:{idx}", "timestamp": _iso_utc(err.at), "url": err.url, "error": err.message}
                for idx, err in enumerate(errs)
            ],
            "robotsBlocked": list(dict.fromkeys(err.url for err in errs if err.code == "robots_denied")),
        })

    # ------------------------------------------------------------------
    # Batch scrape routes
    # ------------------------------------------------------------------
    @router.post("/batch/scrape")
    async def start_batch_scrape(request: Request) -> JSONResponse:
        body = await _read_json_body(request, max_bytes=body_limit("/v2/batch/scrape", settings=settings))
        urls, invalid_urls, scrape_opts, scrape_source, raw_webhook = _validate_crawl_request_fields(body, is_batch=True)
        check_enabled(scrape_opts.formats.extraction, model)
        await _check_ocr(scrape_opts.parsers)

        max_conc = body.get("maxConcurrency")
        if max_conc is not None and (not _is_int(max_conc) or not 1 <= max_conc <= 64):
            raise _V2APIError(400, "'maxConcurrency'는 1..64 정수여야 합니다.", code="BAD_REQUEST")

        webhook_cfg = await prepare_webhook(raw_webhook)
        extra: dict[str, Any] = {"scrapeOptions": scrape_source}
        for hint_key in ("origin", "integration", "auditMetadata"):
            if hint_key in body:
                extra[hint_key] = body[hint_key]
        if webhook_cfg is not None:
            extra["webhook"] = webhook_cfg.safe_summary()

        batch_req = CrawlRequest(
            kind="batch",
            deduplicate_similar=not scrape_opts.formats.extraction,
            urls=urls,
            limit=len(urls),
            max_concurrency=max_conc,
            read=scrape_opts.read,
            extra=extra,
        )
        job = await manager.start(batch_req)
        if webhook_cfg is not None:
            hub.watch(manager, job, webhook_cfg)
        status_url = _absolute_url(request, path=f"/v2/batch/scrape/{job.id}")
        payload: dict[str, Any] = {"success": True, "id": job.id, "url": status_url}
        if invalid_urls:
            payload["invalidURLs"] = invalid_urls
        return JSONResponse(payload)

    @router.get("/batch/scrape/{id}")
    async def get_batch_scrape(id: str, request: Request) -> JSONResponse:
        job_id = _validate_uuid(id)
        skip = _parse_skip(request)
        job = await manager.status(job_id)
        if job is None or job.kind != "batch":
            raise _V2APIError(404, "해당 배치 작업을 찾을 수 없습니다.", code="NOT_FOUND")
        docs, next_cursor = await _collect_result_page(manager, job, skip=skip)
        return JSONResponse(_job_status_payload(request, job, docs=docs, next_cursor=next_cursor))

    @router.delete("/batch/scrape/{id}")
    async def delete_batch_scrape(id: str) -> JSONResponse:
        job_id = _validate_uuid(id)
        existing = await manager.status(job_id)
        if existing is None or existing.kind != "batch":
            raise _V2APIError(404, "해당 배치 작업을 찾을 수 없습니다.", code="NOT_FOUND")
        cancelled = await manager.cancel(job_id)
        if cancelled is None:
            raise _V2APIError(404, "해당 배치 작업을 찾을 수 없습니다.", code="NOT_FOUND")
        return JSONResponse({"status": "cancelled"})

    @router.get("/batch/scrape/{id}/errors")
    async def get_batch_errors(id: str) -> JSONResponse:
        job_id = _validate_uuid(id)
        job = await manager.status(job_id)
        if job is None or job.kind != "batch":
            raise _V2APIError(404, "해당 배치 작업을 찾을 수 없습니다.", code="NOT_FOUND")
        errs = await manager.errors(job_id)
        return JSONResponse({
            "success": True,
            "errors": [
                {"id": f"{job_id}:{idx}", "timestamp": _iso_utc(err.at), "url": err.url, "error": err.message}
                for idx, err in enumerate(errs)
            ],
            "robotsBlocked": list(dict.fromkeys(err.url for err in errs if err.code == "robots_denied")),
        })

    # ------------------------------------------------------------------
    # POST /v2/map
    # ------------------------------------------------------------------
    @router.post("/map")
    async def map_site(request: Request) -> JSONResponse:
        body = await _read_json_body(request, max_bytes=body_limit("/v2/map", settings=settings))
        _validate_against_rules(body, MAP_OPTION_RULES)
        url = _validate_public_url(body.get("url"), field_name="url")
        search = body.get("search")
        if search is not None and (not isinstance(search, str) or len(search) > 500):
            raise _V2APIError(400, "'search'는 500자 이하 문자열이어야 합니다.", code="BAD_REQUEST")
        sitemap = body.get("sitemap", "include")
        if sitemap not in {"skip", "include", "only"}:
            raise _V2APIError(400, "'sitemap'은 skip, include, only 중 하나여야 합니다.", code="BAD_REQUEST")
        include_subdomains = body.get("includeSubdomains", True)
        ignore_query = body.get("ignoreQueryParameters", True)
        ignore_cache = body.get("ignoreCache", False)
        for name, val in (
            ("includeSubdomains", include_subdomains),
            ("ignoreQueryParameters", ignore_query),
            ("ignoreCache", ignore_cache),
        ):
            if not _is_bool(val):
                raise _V2APIError(400, f"'{name}'는 boolean이어야 합니다.", code="BAD_REQUEST")
        limit = body.get("limit", 5000)
        if not _is_int(limit) or not 1 <= limit <= MAX_MAP_LIMIT:
            raise _V2APIError(400, f"'limit'은 1..{MAX_MAP_LIMIT} 정수여야 합니다.", code="BAD_REQUEST")
        raw_timeout = body.get("timeout")
        timeout_seconds: float | None = None
        if raw_timeout is not None:
            if not _is_int(raw_timeout) or not MIN_TIMEOUT_MS <= raw_timeout <= MAX_TIMEOUT_MS:
                raise _V2APIError(400, f"'timeout'은 {MIN_TIMEOUT_MS}..{MAX_TIMEOUT_MS}ms 정수여야 합니다.",
                                  code="BAD_REQUEST")
            timeout_seconds = raw_timeout / 1000.0

        map_req = CrawlRequest(
            kind="crawl",
            urls=(url,),
            limit=min(limit, MAX_JOB_PAGES),
            sitemap=sitemap,
            crawl_entire_domain=True,
            allow_subdomains=include_subdomains,
            ignore_query_parameters=ignore_query,
            read=ReadOptions(max_age_seconds=0 if ignore_cache else MAX_DEFAULT_AGE_MS // 1000),
        )
        if timeout_seconds is not None:
            async with asyncio.timeout(timeout_seconds):
                links, warnings = await manager.discover(map_req, search=search)
        else:
            links, warnings = await manager.discover(map_req, search=search)

        clean_links: list[dict[str, Any]] = []
        for item in links[:limit]:
            if not isinstance(item, Mapping) or not isinstance(item.get("url"), str):
                continue
            row: dict[str, Any] = {"url": item["url"]}
            if isinstance(item.get("title"), str) and item["title"]:
                row["title"] = item["title"]
            if isinstance(item.get("description"), str) and item["description"]:
                row["description"] = item["description"]
            clean_links.append(row)

        response: dict[str, Any] = {"success": True, "links": clean_links}
        if warnings:
            response["warning"] = "; ".join(str(w) for w in warnings if w)
        return JSONResponse(response)

    # ------------------------------------------------------------------
    # POST /v2/search
    # ------------------------------------------------------------------
    @router.post("/search")
    async def search(request: Request) -> JSONResponse:
        body = await _read_json_body(request, max_bytes=body_limit("/v2/search", settings=settings))
        _validate_against_rules(body, SEARCH_OPTION_RULES)
        query = body.get("query")
        if not isinstance(query, str) or not query.strip() or len(query) > 500:
            raise _V2APIError(400, "'query'는 1..500자의 비어 있지 않은 문자열이어야 합니다.", code="BAD_REQUEST")

        limit = body.get("limit", 10)
        if not _is_int(limit) or not 1 <= limit <= MAX_SEARCH_LIMIT:
            raise _V2APIError(400, f"'limit'은 1..{MAX_SEARCH_LIMIT} 정수여야 합니다.", code="BAD_REQUEST")

        raw_sources = body.get("sources")
        if raw_sources is not None:
            if not isinstance(raw_sources, list) or not raw_sources:
                raise _V2APIError(400, "'sources'는 비어 있지 않은 배열이어야 합니다.", code="BAD_REQUEST")
            for src in raw_sources:
                if src == "web":
                    continue
                if isinstance(src, dict) and src.get("type") == "web":
                    extra = set(src.keys()) - {"type"}
                    if extra:
                        raise _V2APIError(
                            400,
                            f"지원하지 않는 옵션입니다 ('sources.web.{', '.join(sorted(extra))}').",
                            code="BAD_REQUEST",
                        )
                    continue
                raise _V2APIError(400, "지원하지 않는 옵션입니다 ('sources'): 현재 'web' 검색만 지원합니다.",
                                  code="BAD_REQUEST")

        highlights = body.get("highlights", True)
        if not _is_bool(highlights):
            raise _V2APIError(
                400,
                "지원하지 않는 옵션입니다 ('highlights'): 객체 옵션은 지원하지 않습니다.",
                code="BAD_REQUEST",
            )

        include_domains: list[str] | None = None
        if body.get("includeDomains") is not None:
            include_domains = _validate_hostname_list(body["includeDomains"], "includeDomains",
                                                      max_items=MAX_SEARCH_DOMAINS)
        exclude_domains: list[str] = []
        if body.get("excludeDomains") is not None:
            exclude_domains = _validate_hostname_list(body["excludeDomains"], "excludeDomains",
                                                      max_items=MAX_EXCLUDE_DOMAINS)

        ignore_invalid = body.get("ignoreInvalidURLs", False)
        if not _is_bool(ignore_invalid):
            raise _V2APIError(400, "'ignoreInvalidURLs'는 boolean이어야 합니다.", code="BAD_REQUEST")

        raw_timeout = body.get("timeout", 60_000)
        if raw_timeout is None:
            raw_timeout = 60_000
        if not _is_int(raw_timeout) or not MIN_TIMEOUT_MS <= raw_timeout <= MAX_TIMEOUT_MS:
            raise _V2APIError(400, f"'timeout'은 {MIN_TIMEOUT_MS}..{MAX_TIMEOUT_MS}ms 정수여야 합니다.",
                              code="BAD_REQUEST")
        timeout_seconds = raw_timeout / 1000.0

        scrape_opts: _ParsedScrapeOptions | None = None
        raw_so = body.get("scrapeOptions")
        if raw_so is not None:
            if not isinstance(raw_so, dict):
                raise _V2APIError(400, "'scrapeOptions'는 객체여야 합니다.", code="BAD_REQUEST")
            if raw_so:
                scrape_opts = _parse_scrape_options(
                    raw_so,
                    rules=SCRAPE_OPTION_RULES,
                    for_job=False,
                    prefix="scrapeOptions.",
                )
                check_enabled(scrape_opts.formats.extraction, model)
                await _check_ocr(scrape_opts.parsers, prefix="scrapeOptions.parsers")

        warnings: list[str] = []
        effective_limit = min(limit, LOCAL_SEARCH_MAX_LIMIT)
        if limit > LOCAL_SEARCH_MAX_LIMIT:
            warnings.append(f"로컬 검색은 최대 {LOCAL_SEARCH_MAX_LIMIT}건까지 반환합니다(요청: {limit}건).")

        deadline = time.monotonic() + timeout_seconds
        async with asyncio.timeout(timeout_seconds):
            raw_result = await service.search_web(
                query=query,
                limit=effective_limit,
                domains=include_domains or None,
            )

        results = raw_result.get("results") if isinstance(raw_result, Mapping) else None
        status = raw_result.get("status") if isinstance(raw_result, Mapping) else "error"
        if isinstance(raw_result, Mapping) and isinstance(raw_result.get("warnings"), list):
            warnings.extend(str(w) for w in raw_result["warnings"] if w)
        if status in {"error", "unconfigured"} and not results:
            err_msg = "; ".join(warnings) if warnings else "웹 검색을 수행하지 못했습니다."
            raise _V2APIError(500, err_msg, code="SEARCH_FAILED")

        web_items: list[dict[str, Any]] = []
        for item in results or ():
            if not isinstance(item, Mapping):
                continue
            raw_url = item.get("url")
            if not isinstance(raw_url, str):
                continue
            if ignore_invalid:
                try:
                    clean_url = _validate_public_url(raw_url)
                except _V2APIError:
                    continue
            else:
                clean_url = raw_url
            host = (urlsplit(clean_url).hostname or "").lower()
            if exclude_domains and any(host_matches(host, dom) for dom in exclude_domains):
                continue
            row: dict[str, Any] = {
                "url": clean_url,
                "title": str(item.get("title") or ""),
                "description": str(item.get("snippet") or item.get("description") or ""),
            }
            web_items.append(row)

        if scrape_opts is not None and web_items:
            sem = asyncio.Semaphore(MAX_SEARCH_SCRAPE_CONCURRENCY)

            async def enrich(row: dict[str, Any]) -> None:
                async with sem:
                    if time.monotonic() >= deadline:
                        warnings.append(f"시간 초과로 본문 읽기를 생략했습니다: {row['url']}")
                        return
                    try:
                        checked = _validate_public_url(row["url"])
                        scraped = await scrape_one(checked, scrape_opts, until=deadline)
                        for key, val in scraped.items():
                            if key != "warning":
                                row[key] = val
                        if scraped.get("warning"):
                            warnings.append(str(scraped["warning"]))
                    except (_V2APIError, ReadProblem, ModelProblem, TimeoutError) as exc:
                        warnings.append(f"결과 페이지 읽기 실패({row['url']}): {exc}")

            await asyncio.gather(*(enrich(row) for row in web_items))

        response: dict[str, Any] = {
            "success": True,
            "id": str(uuid.uuid4()),
            "creditsUsed": 0,
            "data": {"web": web_items},
        }
        if warnings:
            response["warning"] = "; ".join(dict.fromkeys(warnings))
        return JSONResponse(response)

    # ------------------------------------------------------------------
    # POST /v2/parse (multipart streamed to a bounded temp file)
    # ------------------------------------------------------------------
    @router.post("/parse")
    async def parse_file(request: Request) -> JSONResponse:
        file_limit = settings.max_document_bytes
        temp_file, filename, content_type, raw_options = await _parse_multipart_upload(
            request, max_total_bytes=body_limit("/v2/parse", settings=settings), max_file_bytes=file_limit)
        try:
            _validate_against_rules(raw_options, PARSE_OPTION_RULES)
            spec = _parse_formats(raw_options.get("formats"), allowed=_PARSE_SUPPORTED_FORMATS)
            check_enabled(spec.extraction, model)
            parsers = _parse_parsers(raw_options.get("parsers"))
            await _check_ocr(parsers)
            remove_b64 = raw_options.get("removeBase64Images", True)
            if not _is_bool(remove_b64):
                raise _V2APIError(400, "'removeBase64Images'는 boolean이어야 합니다.", code="BAD_REQUEST")
            raw_timeout = raw_options.get("timeout", 30_000)
            if raw_timeout is None:
                raw_timeout = 30_000
            if not _is_int(raw_timeout) or not MIN_TIMEOUT_MS <= raw_timeout <= MAX_TIMEOUT_MS:
                raise _V2APIError(400, f"'timeout'은 {MIN_TIMEOUT_MS}..{MAX_TIMEOUT_MS}ms 정수여야 합니다.",
                                  code="BAD_REQUEST")
            deadline = time.monotonic() + raw_timeout / 1000.0
            async with asyncio.timeout(raw_timeout / 1000.0):
                await large_slot.acquire()          # until then the upload waits on the disk, not in memory
            try:
                parsed, suffix = await read_upload(temp_file.read(), filename, content_type, parsers, deadline)
            finally:
                large_slot.release()
        finally:
            temp_file.close()

        def clean(text: str) -> str:
            return _postprocess_markdown(text, remove_base64_images=remove_b64, include_links=True, include_images=True)

        meta: dict[str, Any] = {"title": str(parsed.get("title") or filename), "sourceFile": filename,
                                "contentType": content_type}
        warnings, texts = list(parsed.get("warnings") or ()), None
        if suffix == ".pdf":
            meta |= pdf_facts(parsed, spans=True)
            meta["pdfBlocks"] = {"items": parsed.get("blocks") or [], "sizes": {
                str(number): size for number, size in parsed.get("page_sizes", {}).items()}}
            warnings += ["PDF 텍스트는 시각적 원문 대조 전 추출본입니다.", ocr_notice(parsed)]
            texts = page_texts(parsed["markdown"], meta)
        elif isinstance(parsed.get("page_count"), int):
            meta["numPages"] = meta["totalPages"] = parsed["page_count"]
        text = parsed["markdown"] if texts is None else join_pages(texts, markers=parsers.page_markers)
        data: dict[str, Any] = {"metadata": meta}
        if "markdown" in spec.names:
            data["markdown"] = clean(text)
        if texts is not None:
            _add_pdf_parts(data, meta, texts, parsers, clean, warnings)
        if any(warnings):
            data["warning"] = "; ".join(dict.fromkeys(str(w) for w in warnings if w))
        if spec.extraction:
            page = PageRead("", "", 200, title=meta["title"], markdown=text, content_type=content_type,
                            document=parsed.get("document"))
            await add_answers(data, page, raw_options, spec.extraction, model, deadline)
        return JSONResponse({"success": True, "data": data})

    async def read_upload(content: bytes, filename: str, content_type: str, parsers: _ParserSpec,
                          deadline: float) -> tuple[dict[str, Any], str]:
        """The page record of an uploaded file and the suffix of what it is."""
        # Windows calls every CSV file an Excel file: where the bytes do not tell, the name is worth more than the type.
        suffix = document_suffix(filename, "", content) or document_suffix(filename, content_type, content)
        extension = PurePosixPath(filename).suffix.lower()
        try:
            if suffix is None and (extension in _HTML_UPLOAD_EXTENSIONS or content_type in _HTML_UPLOAD_TYPES):
                if len(content) > settings.max_download_bytes:
                    raise _V2APIError(413, "업로드한 HTML이 허용 크기를 초과했습니다.", code="PAYLOAD_TOO_LARGE")
                async with asyncio.timeout(deadline - time.monotonic()):
                    return await asyncio.to_thread(_parse_html_upload, content, filename), ".html"
            if suffix is None and extension == ".txt":
                if len(content) > settings.max_download_bytes:
                    raise _V2APIError(413, "업로드한 텍스트가 허용 크기를 초과했습니다.", code="PAYLOAD_TOO_LARGE")
                reject_unsupported_binary(content, "text/plain", filename)
                async with asyncio.timeout(deadline - time.monotonic()):
                    return await asyncio.to_thread(parse_source_text, content, "text/plain", filename), ".txt"
            if suffix is None:
                try:
                    reject_unsupported_binary(content, content_type, filename)
                    reason = f"{extension or '(확장자 없음)'}. 지원 형식: {FORMAT_TEXT}, HTML"
                except CrawlerError as exc:
                    reason = str(exc)
                raise _V2APIError(400, f"지원하지 않는 파일 형식입니다: {reason}", code="UNSUPPORTED_FILE_TYPE")
            name = KNOWN[suffix[1:]].name
            if name == "pdf" and not parsers.read_pdf or name == "image" and not parsers.read_images:
                raise _V2APIError(400, f"'parsers'에 '{name}'가 없어 이 파일을 읽지 않았습니다.", code="UNSUPPORTED_FILE_TYPE")
            pages = f"1-{parsers.max_pages}" if suffix == ".pdf" and parsers.max_pages else None
            return await read_document(
                document_slot, content, suffix, pdf=PdfOptions(parsers.mode, parsers.blocks, MAX_TIMEOUT_MS / 1000),
                deadline=deadline, max_input_bytes=settings.max_document_bytes, pages=pages), suffix
        except EmptyPDFTextError:
            raise _V2APIError(400, await asyncio.to_thread(empty_pdf_message, parsers.mode),
                              code="EMPTY_DOCUMENT") from None
        except ValueError as exc:       # unreadable document or page; the messages name formats, never content
            if isinstance(exc, CrawlerError) and exc.code == "timeout":
                raise TimeoutError from None
            raise _V2APIError(400, str(exc), code="PARSE_ERROR") from None

    def start_investigation(body, kind, urls):
        effort = body.get("effort", "medium")
        if not isinstance(effort, str) or effort not in EFFORTS:
            raise ValueError("effort는 low, medium, high 중 하나여야 합니다.")
        strict = body.get("strictConstrainToURLs", False)
        if not _is_bool(strict):
            raise ValueError("strictConstrainToURLs에 참 또는 거짓을 넣어 주세요.")
        if "model" in body and (not isinstance(body["model"], str) or not body["model"].strip()):
            raise ValueError("모델 이름을 문자열로 입력해 주세요.")
        prompt, schema = body.get("prompt"), body.get("schema")
        if kind == "extract" and urls and schema and prompt is None:
            prompt = "지정한 자료와 웹 검색 결과에서 스키마에 맞는 값을 찾아 주세요."
        parse_format("json", {"schema": schema, "prompt": prompt})
        check_enabled((Format("json"),), model)
        options = dict(query=prompt, schema=schema, urls=urls, use_model=True, only_urls=strict, **EFFORTS[effort])
        meta = dict(model=settings.llm_model, requested_model="model" in body, effort=effort,
                    show_sources=body.get("showSources", False))
        run = service.agent_runs.start(kind, options, meta=meta)
        return JSONResponse(dict(success=True, id=run.id, status="processing", expiresAt=_iso_utc(run.expires)))

    @router.post("/agent")
    async def start_agent(request: Request) -> JSONResponse:
        body = await _read_json_body(request, max_bytes=body_limit("/v2/agent", settings=settings))
        _validate_against_rules(body, AGENT_OPTION_RULES)
        return start_investigation(body, "agent", body.get("urls"))

    @router.get("/agent")
    async def list_agents(request: Request) -> JSONResponse:
        cursor = request.query_params.get("before")
        if cursor is not None and (len(cursor) > 16 or not cursor.isascii() or not cursor.isdecimal()):
            raise ValueError("before는 밀리초 단위의 유닉스 시각이어야 합니다.")
        runs = service.agent_runs.list(int(cursor) / 1000 if cursor else None, 21, kind="agent")
        agents = []
        for run in runs[:20]:
            opts = run.options
            actual = (run.answer or {}).get("usage", {}).get("model") or run.meta["model"]
            options = dict(prompt=opts["query"], urls=opts["urls"], schema=opts["schema"],
                           model=actual, effort=run.meta["effort"])
            agents.append(dict(id=run.id, status=_agent_status(run), createdAt=_iso_utc(run.created),
                               targetHint=opts["query"][:120], options=options))
        payload = dict(success=True, agents=agents)
        if len(runs) > 20:
            payload["next"] = _absolute_url(request, query=f"before={round(runs[19].created * 1000)}")
        return JSONResponse(payload)

    def find_agent(key):
        run = service.agent_runs.get(_validate_uuid(key))
        if not run or run.kind != "agent":
            raise _V2APIError(404, "에이전트 조사를 찾을 수 없습니다.", code="NOT_FOUND")
        return run

    @router.get("/agent/{jobId}")
    async def get_agent(jobId: str) -> JSONResponse:
        return _run_response(find_agent(jobId))

    @router.delete("/agent/{jobId}")
    async def cancel_agent(jobId: str) -> JSONResponse:
        service.agent_runs.cancel(find_agent(jobId).id)
        return JSONResponse({"success": True})

    @router.get("/agent/threads/{thread_id}")
    async def agent_thread(thread_id: str) -> JSONResponse:
        return _error_response(501, "에이전트 대화 기록은 지원하지 않습니다.", code="NOT_SUPPORTED_YET")

    @router.post("/extract")
    async def start_extract(request: Request) -> JSONResponse:
        body = await _read_json_body(request, max_bytes=body_limit("/v2/extract", settings=settings))
        _validate_against_rules(body, EXTRACT_OPTION_RULES)
        if body.get("agent") is not None:
            raise ValueError("추출에 agent는 지원하지 않습니다.")
        for key in ("ignoreInvalidURLs", "allowExternalLinks", "showSources", "enableWebSearch"):
            if key in body and not _is_bool(body[key]):
                raise ValueError(f"'{key}'는 boolean이어야 합니다.")
        urls = body.get("urls")
        searching = body.get("enableWebSearch") or urls is None or urls == []
        if searching and (body.get("systemPrompt") or body.get("scrapeOptions") or body.get("allowExternalLinks")):
            raise ValueError("검색 추출에서는 systemPrompt, scrapeOptions, allowExternalLinks를 지정할 수 없습니다.")
        if searching and (urls is None or urls == []):
            return start_investigation(body, "extract", None)
        if not isinstance(urls, list) or not 1 <= len(urls) <= MAX_EXTRACT_PAGES:
            raise ValueError("'urls'에 추출할 공개 주소를 1~100개 넣어 주세요.")
        valid, invalid = [], []
        for i, url in enumerate(urls):
            try:
                if searching:
                    research_url(url)
                valid.append(_validate_public_url(url, f"urls[{i}]"))
            except _V2APIError:
                if not body.get("ignoreInvalidURLs"):
                    raise
                invalid.append(str(url)[:512])
        if searching:
            if any(url.endswith("/*") for url in valid):
                raise ValueError("/* 경로를 순회하려면 enableWebSearch를 꺼 주세요.")
            return start_investigation(body, "extract", valid)
        options = body.get("scrapeOptions", {})
        if not isinstance(options, dict) or "formats" in options:
            raise ValueError("'scrapeOptions'는 formats를 제외한 객체여야 합니다.")
        opts = _parse_scrape_options(options, rules=SCRAPE_OPTION_RULES, for_job=True, prefix="scrapeOptions.")
        job_request = extract_request(
            valid, schema=body.get("schema"), prompt=body.get("prompt"), system_prompt=body.get("systemPrompt"),
            show_sources=body.get("showSources", False), external=body.get("allowExternalLinks", False),
            options=options, read=opts.read, ttl_seconds=settings.job_ttl_hours * 3600)
        check_enabled((Format("json", schema=body.get("schema")),), model)
        await _check_ocr(opts.parsers)
        job = await manager.start(job_request)
        result = {"success": True, "id": job.id, "status": "processing", "expiresAt": _iso_utc(job.expires_at)}
        if invalid:
            result["invalidURLs"] = invalid
        return JSONResponse(result)

    @router.get("/extract/{id}")
    async def get_extract(id: str) -> JSONResponse:
        job_id = _validate_uuid(id)
        job = await manager.status(job_id)
        if job is None or job.kind != "extract":
            run = service.agent_runs.get(job_id)
            if run and run.kind == "extract":
                return _run_response(run)
            raise _V2APIError(404, "추출 작업을 찾을 수 없습니다.", code="NOT_FOUND")
        status = "processing" if job.status in ACTIVE else job.status
        return JSONResponse({"success": True, "id": job.id, "status": status,
                             "expiresAt": _iso_utc(job.expires_at), **client_answer(job)})

    @router.get("/parse/formats")
    async def parse_formats() -> JSONResponse:
        ocr = (await asyncio.to_thread(ocr_state))["ready"]
        rows = [{"format": item.name, "kind": "image" if item.name == "image" else "document",
                 "extensions": ["." + suffix for suffix in item.suffixes], "mimeTypes": list(item.mimes),
                 "available": item.available() and (item.name != "image" or ocr)}
                for item in dict.fromkeys(KNOWN.values())]
        rows.append({"format": "txt", "kind": "document", "extensions": [".txt"],
                     "mimeTypes": ["text/plain"], "available": True})
        rows.append({"format": "html", "kind": "document", "extensions": sorted(_HTML_UPLOAD_EXTENSIONS),
                     "mimeTypes": sorted(_HTML_UPLOAD_TYPES), "available": True})
        return JSONResponse({"success": True, "data": {"formats": rows}},
                            headers={"Cache-Control": "private, max-age=3600"})

    # ------------------------------------------------------------------
    # Team status routes (honest local values)
    # ------------------------------------------------------------------
    @router.get("/team/credit-usage")
    async def credit_usage() -> JSONResponse:
        return JSONResponse({
            "success": True,
            "data": {
                "remainingCredits": 0,
                "planCredits": 0,
                "billingPeriodStart": None,
                "billingPeriodEnd": None,
            },
        })

    @router.get("/team/token-usage")
    async def token_usage() -> JSONResponse:
        return JSONResponse({
            "success": True,
            "data": {
                "remainingTokens": 0,
                "planTokens": 0,
                "billingPeriodStart": None,
                "billingPeriodEnd": None,
            },
        })

    @router.get("/team/queue-status")
    async def queue_status() -> JSONResponse:
        active_jobs = await manager.active()
        running = sum(1 for job in active_jobs if job.status == "scraping")
        waiting = sum(1 for job in active_jobs if job.status == "paused")
        profile = getattr(settings, "profile", "lite")
        return JSONResponse({
            "success": True,
            "jobsInQueue": len(active_jobs),
            "activeJobsInQueue": running,
            "waitingJobsInQueue": waiting,
            "maxConcurrency": 6 if profile == "lite" else 12,
            "mostRecentSuccess": None,
        })

    # ------------------------------------------------------------------
    # Register every other documented v2 route as HTTP 501
    # ------------------------------------------------------------------
    def _make_stub(route_method: str, route_path: str, reason: str) -> Callable[[], Awaitable[JSONResponse]]:
        async def not_supported() -> JSONResponse:
            message = (
                reason
                if reason != "NOT_SUPPORTED_YET"
                else f"'{route_method} /v2{route_path}' 엔드포인트는 아직 지원하지 않습니다."
            )
            return _error_response(501, message, code="NOT_SUPPORTED_YET")
        return not_supported

    for method, path, reason in DOCUMENTED_UNIMPLEMENTED_ROUTES:
        router.add_api_route(
            path,
            _make_stub(method, path, reason),
            methods=[method],
            name=f"unsupported_{method.lower()}_{path.strip('/').replace('/', '_').replace('{', '').replace('}', '')}",
        )

    return router
