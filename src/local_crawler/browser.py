"""Optional headless-Chromium rendering for pages whose text exists only after JavaScript runs.

Off unless the operator sets CRAWLER_BROWSER=auto or on and installs the `browser` extra (or has Chrome/Edge
installed). The rendered DOM goes through the same HTML extraction as a static page, so quality
flags, interstitial detection and archive saving are identical; only the way the HTML was obtained
differs.

Safety model (the same principles as the static fetcher, adapted to a real browser):

* robots.txt is checked for the page URL, again for every main-frame navigation (redirects,
  meta refresh, script navigations, history changes), and for every captured http/https iframe.
  With `CRAWLER_BROWSER_ROBOTS=all` it is checked for everything else that the page loads as well.
* Every request the page makes is intercepted. Only http/https is allowed, the host must resolve
  to public addresses only (the fetcher's resolver and `_is_public` rule), images/media/fonts are
  not fetched unless a screenshot is requested for that render, popups are refused, WebSockets are
  closed, speculation/prerender/prefetch/preconnect are disabled, downloads are refused, dialogs
  are handled without user interaction, permissions denied, and request count, response bytes, frames, scroll and time
  are capped.
* When an `Egress` proxy is supplied to `BrowserRenderer`, each render opens a dedicated session
  with `bypass: "<-loopback>"` so Chromium cannot bypass DNS pinning or reach loopback directly;
  the session is closed in every outcome and its refusals/bytes are merged into reported facts.
  The caller owns the `Egress` itself and closes it separately.
* A fresh, non-persistent browser context is created per render: no cookies, storage or cache
  survive. Service workers are blocked and the product's honest user agent is always sent.
* Bot challenges and access-denied pages are never solved or bypassed; the render stops.
  HTTP 403/429 and robots refusals are never retried through the browser.

KNOWN LIMITATION (when no `Egress` proxy is configured): Chromium resolves DNS itself, so the
connection is not pinned to the address validated in the request handler (DNS rebinding risk).
Playwright's `context.route` only intercepts the initial hop, so redirects are paused and checked
through CDP before they are followed: those of documents always, those of subresources only during
actions or with the stricter robots rule. `CrawlerService` always supplies the proxy.
"""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import inspect
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import time
from collections import Counter, OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from contextlib import asynccontextmanager, suppress
from functools import partial
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urljoin, urlsplit

from lxml.html import HtmlElement

from .config import MIB, Settings
from .errors import CrawlerError, error_code
from .html_encoding import browser_charset
from .html_tree import parse_decoded_html
from .page_source import parse_html_tree
from .network import USER_AGENT, PartialResponseError, normalize_url, require_complete_response
from .page_actions import (
    SENSITIVE_FIELD_JS, Action, ActionResults, ScrapedState, run_actions, temporary_handles,
)
from .request_policy import RequestPolicy
from .signed_state import SignedState
from .render_contract import (
    FRAME_ATTRIBUTE, CapturedFrame, Egress, EgressSession, RenderOptions, Screenshot,
)
from .urls import registered_domain, same_document

__all__ = [
    "BrowserDriver", "BrowserRenderError", "BrowserRenderer", "BrowserUnavailable",
    "JS_SHELL_WARNING", "PlaywrightDriver", "RawRender", "RenderGate", "RenderLimits",
    "RenderedPage", "RequestInfo", "annotate_rendered_page", "browser_status",
    "detect_challenge", "discover_browser", "js_shell_signals",
]

INSTALL_HINT = (
    "Windows 앱에서는 브라우저를 넣어 만든 배포본과 이 PC의 Chrome이 있어야 합니다."
    if getattr(sys, "frozen", False) else
    "설치: 가상환경에서 `python -m pip install -e \".[browser]\"` 후 "
    "`python -m playwright install chromium` (Windows는 `windows/setup.ps1 -Browser`)."
)
DISABLED_MESSAGE = (
    "동적 브라우저 렌더링이 꺼져 있습니다. 운영자가 .env에 CRAWLER_BROWSER=auto를 설정하고 "
    "브라우저를 설치해야 mode=dynamic을 쓸 수 있습니다. " + INSTALL_HINT
)
JS_SHELL_WARNING = (
    "이 페이지는 JavaScript로 본문을 그리는 것으로 보이며 정적 추출은 짧습니다. 브라우저 렌더링은 "
    "운영자가 CRAWLER_BROWSER=on과 Chromium 설치를 설정한 경우에만 mode=dynamic으로 쓸 수 있습니다."
)
RENDER_WARNING = (
    "브라우저(Chromium)가 JavaScript를 실행한 뒤의 DOM에서 추출했습니다. 서버가 보낸 원본 HTML과 "
    "다를 수 있고, 이미지·미디어·글꼴·iframe은 불러오지 않았습니다."
)

# Resource types the page may not fetch. Document navigation is never in this set.
DEFAULT_BLOCKED_RESOURCE_TYPES = frozenset(
    {"image", "media", "font", "texttrack", "ping", "cspviolationreport"})
_READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_SETTLE_RESOURCE_TYPES = frozenset({"document", "script", "xhr", "fetch"})
_MIN_CONCURRENCY = 1
_MAX_CONCURRENCY = 16
_MIN_RENDERS_PER_BROWSER = 1
_MAX_RENDERS_PER_BROWSER = 1000
_MAX_TRACKED_HOSTS = 512
_MAX_PRESERVED_BYTES = 256 * 1024
_MAX_PRESERVED_BLOCKS = 300
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
# A static extraction shorter than this, with a JS-shell signal, is worth one browser retry.
AUTO_SHELL_MAX_CHARS = 500
# The rendered text must add at least this much before it replaces the static extraction.
AUTO_MIN_GAIN_CHARS = 100


class BrowserUnavailable(CrawlerError):
    """Rendering is disabled, or Playwright/Chromium is not installed or cannot start."""

    code = "browser_unavailable"


class BrowserRenderError(CrawlerError):
    """The render was stopped or failed; the message is safe to show to the caller."""

    def __init__(self, message: str, *, code: str | None = None, status_code: int | None = None):
        super().__init__(message, code=code)
        self.status_code = status_code  # what the server answered, if that is the reason


class BrowserDisconnected(BrowserRenderError):
    """The browser process ended during this render, not necessarily because of this page."""

    code = "browser_disconnected"


# Why a navigation was refused decides what the caller is told; every other reason is just a refusal.
_REFUSAL_CODES = frozenset({"robots_disallowed", "robots_unavailable", "robots_pacing_limit",
                            "non_public_destination"})


def _refusal_code(exc: BaseException) -> str:
    code = error_code(exc)
    return code if code in _REFUSAL_CODES else "navigation_refused"


def _refused_navigation(gate: "RenderGate", reason: str | None = None) -> BrowserRenderError:
    return BrowserRenderError(f"브라우저 이동이 거부되었습니다: {gate.main_block or reason}",
                              code=gate.main_block_code)


# Playwright raises one Error class for unrelated events; only its wording tells them apart.
def _is_download_start(exc: BaseException) -> bool:
    return "download is starting" in str(exc).lower()


def _page_is_gone(exc: BaseException) -> bool:
    message = str(exc).lower()
    return "closed" in message or "target" in message and "destroy" not in message


@dataclass(frozen=True)
class RenderLimits:
    navigation_seconds: float = 20.0
    settle_seconds: float = 10.0
    grace_seconds: float = 5.0  # browser/context setup, frames, screenshot and DOM serialization
    min_settle_seconds: float = 0.25
    quiet_seconds: float = 0.5
    long_poll_seconds: float = 4.0
    scroll_seconds: float = 8.0
    scroll_step_pause_seconds: float = 0.25
    screenshot_wait_seconds: float = 3.0
    max_requests: int = 300
    max_decisions: int = 1000  # all intercepted requests, including refused ones
    max_main_navigations: int = 8  # caps meta-refresh / client-side redirect loops
    max_response_bytes: int = 5 * MIB
    max_total_bytes: int = 25 * MIB
    max_html_bytes: int = 10 * MIB
    max_scroll_steps: int = 20
    max_scroll_height: int = 20_000
    max_frames: int = 10
    max_frame_depth: int = 3
    max_frame_bytes: int = 1 * MIB
    max_total_frame_bytes: int = 3 * MIB
    max_screenshot_height: int = 8000
    max_screenshot_pixels: int = 16_000_000
    max_screenshot_bytes: int = 5 * MIB
    viewport: tuple[int, int] = (1280, 800)
    mobile_viewport: tuple[int, int] = (390, 844)
    blocked_resource_types: frozenset[str] = DEFAULT_BLOCKED_RESOURCE_TYPES
    actions_seconds: float = 20.0

    def __post_init__(self):
        if not math.isfinite(self.actions_seconds) or self.actions_seconds <= 0:
            raise ValueError("actions_seconds에는 유한한 양수를 지정해 주세요.")

    @property
    def deadline(self) -> float:
        return self.navigation_seconds + self.settle_seconds + self.grace_seconds


@dataclass(frozen=True)
class RequestInfo:
    """What the gate needs to know about one request the page wants to make."""
    url: str
    resource_type: str = "other"
    method: str = "GET"
    is_main_navigation: bool = False
    is_subframe: bool = False
    frame_depth: int = 0


@dataclass
class RawRender:
    """What a driver returns for one page."""
    html: str = field(repr=False)
    final_url: str = field(repr=False)
    status: int | None = None
    headers: Mapping[str, str] = field(default_factory=dict, repr=False)
    settled: bool = True
    frames: tuple[CapturedFrame, ...] = ()
    screenshot: Screenshot | None = None
    settle_reason: str = ""
    selector_found: bool | None = None
    frames_omitted: Mapping[str, int] = field(default_factory=dict)
    scrolled: bool = False
    actions: ActionResults | None = None
    sign_in: Mapping | None = field(default=None, repr=False)


@dataclass(frozen=True)
class RenderedPage:
    html: bytes = field(repr=False)
    final_url: str = field(repr=False)
    settled: bool
    seconds: float
    requests: int
    bytes_received: int
    blocked: Mapping[str, int]
    limits_hit: tuple[str, ...]
    frames: tuple[CapturedFrame, ...] = ()
    screenshot: Screenshot | None = None
    settle_reason: str = ""
    selector_found: bool | None = None
    frames_omitted: Mapping[str, int] = field(default_factory=dict)
    scrolled: bool = False
    actions: ActionResults | None = None
    sign_in: Mapping | None = field(default=None, repr=False)


class BrowserDriver(Protocol):
    """The only thing the renderer needs from a browser; tests substitute a fake."""

    async def render(
        self, url: str, gate: RenderGate, limits: RenderLimits,
        options: RenderOptions | None = None, *, proxy: Mapping[str, str] | None = None,
    ) -> RawRender: ...

    async def close(self) -> None: ...


# General token rules (never site-specific vendor lists) for skipping non-content iframes.
_FRAME_CAPTCHA_RE = re.compile(
    r"(?:^|[^a-z0-9])(captcha|recaptcha|hcaptcha|turnstile|bot[-_]?check|human[-_]?verify|"
    r"security[-_]?check|challenge[-_]?platform|arkose|geetest)(?:$|[^a-z0-9])", re.I)
_FRAME_CONSENT_RE = re.compile(
    r"(?:^|[^a-z0-9])(consent|cookie[-_]?(banner|notice|wall|popup|bar|modal|consent|pref|mgr|manager)|"
    r"gdpr|ccpa|privacy[-_]?(banner|modal|center|choice|choices)|cmp[-_]?frame|tcfapi)(?:$|[^a-z0-9])", re.I)
_FRAME_ANALYTICS_RE = re.compile(
    r"(?:^|[^a-z0-9])(analytics|telemetry|tracking|tracker|beacon|pixel|tag[-_]?manager|"
    r"heatmap|session[-_]?replay)(?:$|[^a-z0-9])", re.I)
_FRAME_AD_RE = re.compile(
    r"(?:^|[^a-z0-9])(adserver|adservice|adunit|adframe|advert|advertisement|prebid|"
    r"header[-_]?bidding|popunder|banner[-_]?ad|ad[-_]?slot|ad[-_]?banner|ad[-_]?box|"
    r"double[-_]?click|sponsor(?:ed)?)(?:$|[^a-z0-9])", re.I)
_FRAME_AD_SEGMENT_RE = re.compile(r"(?:^|[/.])ads?(?:[/.]|$)", re.I)
_FRAME_AD_ATTR_RE = re.compile(r"(?:^|[\s_-])(?:ad|ads|adv|sponsor)(?:$|[\s_-])", re.I)
_FRAME_COLLECT_PATH_RE = re.compile(r"/(?:g/)?collect(?:/|$)", re.I)

# General URL/query patterns for analytics and long-poll requests ignored when settling.
_POLL_PATH_RE = re.compile(
    r"/(?:(?:g/)?collect|beacon|telemetry|analytics|metrics|heartbeat|keep[-_]?alive|ping|"
    r"long[-_]?poll|poll(?:ing)?|events|stream|socket\.io|sockjs|signalr|track(?:ing)?|"
    r"log(?:s|ging)?|rum)(?:/|$)", re.I)
_POLL_QUERY_RE = re.compile(r"(?:^|&)(?:poll|longpoll|heartbeat|beacon|keepalive|telemetry)=", re.I)


def _skip_frame_reason(
    url: str, *, name: str = "", title: str = "", element_id: str = "", cls: str = "",
    width: float | None = None, height: float | None = None,
) -> str | None:
    """Classify an iframe to skip using general rules only (no site lists)."""
    if width is not None and height is not None and width <= 2 and height <= 2:
        return "hidden_frame"
    parts = urlsplit(url) if url else None
    host = (parts.hostname or "") if parts else ""
    path = (parts.path or "") if parts else ""
    query = (parts.query or "")[:512] if parts else ""
    url_text = " ".join((host, path, query))
    attr_text = " ".join((name, title, element_id, cls))[:512]
    combined = f"{url_text} {attr_text}"
    if _FRAME_CAPTCHA_RE.search(combined):
        return "captcha_frame"
    if _FRAME_CONSENT_RE.search(combined):
        return "consent_frame"
    if _FRAME_ANALYTICS_RE.search(combined) or _FRAME_COLLECT_PATH_RE.search(path):
        return "analytics_frame"
    if (_FRAME_AD_RE.search(combined) or _FRAME_AD_SEGMENT_RE.search(host)
            or _FRAME_AD_SEGMENT_RE.search(path) or _FRAME_AD_ATTR_RE.search(attr_text)):
        return "ad_frame"
    return None


def _is_poll_or_analytics_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except Exception:
        return False
    return bool(_POLL_PATH_RE.search(parts.path or "") or _POLL_QUERY_RE.search((parts.query or "")[:512]))


def _normalized_endpoint(url: str) -> tuple[str, str, str] | None:
    try:
        parts = urlsplit(url)
    except Exception:
        return None
    if parts.scheme.lower() not in {"http", "https"} or not parts.netloc:
        return None
    return (parts.scheme.lower(), parts.netloc.lower(), parts.path or "/")


def _safe_normalize(url: str) -> str | None:
    try:
        return normalize_url(url)
    except Exception:
        return None


def _png_dimensions(png: bytes) -> tuple[int, int] | None:
    if len(png) >= 24 and png[:8] == _PNG_SIGNATURE and png[12:16] == b"IHDR":
        width, height = struct.unpack(">II", png[16:24])
        if width > 0 and height > 0:
            return width, height
    return None


class RenderGate:
    """Per-render request policy. A driver asks `decide` for every request before sending it."""

    def __init__(
        self, start_url: str, limits: RenderLimits, *,
        check_public: Callable[[str], Awaitable[None]],
        check_robots: Callable[[str], Awaitable[None]],
        include_frames: bool = False, robots_for_all: bool = False,
    ):
        self.start_url = start_url
        self.limits = limits
        self.include_frames = include_frames
        self.robots_for_all = robots_for_all
        self._check_public = check_public
        self._check_robots = check_robots
        self._hosts: dict[tuple[str, str, int | None], asyncio.Future[bool]] = {}
        self.approved_urls: set[str] = set()
        self.seen = 0
        self.allowed = 0
        self.frames_allowed = 0
        self.main_navigations = 0
        self.total_bytes = 0
        self.blocked: Counter[str] = Counter()
        self.limits_hit: set[str] = set()
        self.stop_reason: str | None = None
        self.stopped = asyncio.Event()
        # Message for a refused main-frame navigation (robots, non-public redirect, or loop).
        self.main_block: str | None = None
        self.main_block_code = "navigation_refused"
        self.allow_writes = False
        self.touched = False    # an action has clicked, typed or run something
        self.recovered: RawRender | None = None
        self.private = False

    def permits_method(self, method: str, url: str) -> bool:
        # Many pages load their own content by POST, for every visitor. Once an action has touched the page, a POST may
        # be what that action set off.
        if method in _READ_METHODS or (method == "POST" and not self.touched):
            return True
        if not self.allow_writes or method not in _WRITE_METHODS:
            return False
        start, target = urlsplit(self.start_url).hostname, urlsplit(url).hostname
        return bool(start and target and registered_domain(start) == registered_domain(target))

    def _block(self, message: str, code: str = "navigation_refused") -> None:
        """Why the main navigation was refused: what to tell the caller, and the reason as a code."""
        self.main_block = "로그인 프로필의 이동 요청이 차단되었습니다." if self.private else message
        self.main_block_code = code

    def _stop(self, reason: str) -> None:
        self.limits_hit.add(reason)
        if self.stop_reason is None:
            self.stop_reason = reason
            self.stopped.set()

    def record_blocked(self, reason: str, count: int = 1) -> None:
        if count > 0:
            self.blocked[reason] += count

    def check_declared_size(self, size: int) -> None:
        if size > self.limits.max_response_bytes:
            self._stop("response_bytes")

    def add_response_bytes(self, size: int) -> None:
        self.total_bytes += max(0, size)
        if size > self.limits.max_response_bytes:
            self._stop("response_bytes")
        if self.total_bytes > self.limits.max_total_bytes:
            self._stop("total_bytes")

    async def decide(self, info: RequestInfo) -> str | None:
        """None to allow, otherwise the short reason the request must be refused."""
        try:
            reason = await self._decide(info)
        except Exception:
            reason = "invalid_url"  # fail closed on anything unexpected
        if reason:
            self.blocked[reason] += 1
        return reason

    async def _decide(self, info: RequestInfo) -> str | None:
        self.seen += 1
        if self.stop_reason:
            return "stopped"
        if self.seen > self.limits.max_decisions:
            self._stop("request_cap")
            return "request_cap"
        parts = urlsplit(info.url)
        if parts.scheme.lower() not in {"http", "https"}:
            return "scheme"
        if not parts.hostname or parts.username is not None or parts.password is not None:
            return "invalid_url"
        if not self.permits_method(info.method, info.url):
            return "method"
        if info.is_main_navigation:
            self.main_navigations += 1
            if self.main_navigations > self.limits.max_main_navigations:
                self._block("Too many navigations.")
                self._stop("navigation_limit")
                return "navigation_limit"
        if info.resource_type in self.limits.blocked_resource_types and not info.is_main_navigation:
            return "resource_type"
        if info.resource_type == "document" and not info.is_main_navigation:
            if not self.include_frames or not info.is_subframe:
                return "subframe"  # popups are always refused; iframes require include_frames
            skip = _skip_frame_reason(info.url)
            if skip:
                return skip
            if info.frame_depth > self.limits.max_frame_depth:
                self.limits_hit.add("frame_depth")
                return "frame_depth"
            if self.frames_allowed >= self.limits.max_frames:
                self.limits_hit.add("frame_cap")
                return "frame_cap"
        if self.allowed >= self.limits.max_requests:
            self.limits_hit.add("request_cap")
            return "request_cap"
        self.allowed += 1
        try:
            if not await self._host_is_public(info.url, parts):
                return "non_public"
        except Exception:
            return "non_public"
        clean = _safe_normalize(info.url)
        if info.is_main_navigation:
            if clean is None:
                self._block("Invalid navigation URL.")
                return "invalid_url"
            if clean != self.start_url:
                try:
                    await self._check_robots(info.url)
                except Exception as exc:
                    self._block(
                        str(exc) if isinstance(exc, ValueError) else "Navigation was refused.", _refusal_code(exc))
                    return "navigation_refused"
            self.approved_urls.add(clean)
        elif (frame := info.resource_type == "document" and info.is_subframe) or self.robots_for_all:
            if clean is None:
                return "invalid_url"
            try:
                await self._check_robots(info.url)
            except Exception:
                # Refuse only this request. A subresource never grants navigation approval.
                return "frame_robots" if frame else "resource_robots"
            if frame:
                self.frames_allowed += 1
                self.approved_urls.add(clean)
        return None

    async def check_navigation_target(
        self, url: str, *, is_main: bool, is_subframe: bool = False,
    ) -> str | None:
        """Validate a 30x redirect target, history change, or frame URL not routed by Playwright."""
        try:
            parts = urlsplit(url)
        except Exception:
            reason = "invalid_url"
        else:
            if parts.scheme.lower() not in {"http", "https"}:
                reason = "scheme"
            elif not parts.hostname or parts.username is not None or parts.password is not None:
                reason = "invalid_url"
            else:
                reason = None
        if reason is not None:
            self.blocked[reason] += 1
            if is_main:
                self._block("Navigation target was refused.")
                self._stop("navigation_refused")
            return reason
        clean = _safe_normalize(url)
        if clean is None:
            self.blocked["invalid_url"] += 1
            if is_main:
                self._block("Invalid navigation URL.")
                self._stop("navigation_refused")
            return "invalid_url"
        if clean in self.approved_urls:
            return None
        try:
            public = await self._host_is_public(url, parts)
        except Exception:
            public = False
        if not public:
            self.blocked["non_public"] += 1
            if is_main:
                if self.main_block is None:
                    self._block("Blocked non-public destination.", "non_public_destination")
                self._stop("navigation_refused")
            return "non_public"
        if is_main and clean != self.start_url:
            try:
                await self._check_robots(url)
            except Exception as exc:
                self.blocked["navigation_refused"] += 1
                self._block(str(exc) if isinstance(exc, ValueError) else "Navigation was refused.", _refusal_code(exc))
                self._stop("navigation_refused")
                return "navigation_refused"
            self.approved_urls.add(clean)
        elif is_subframe:
            try:
                await self._check_robots(url)
            except Exception:
                self.blocked["frame_robots"] += 1
                return "frame_robots"
            self.approved_urls.add(clean)
        return None

    async def _host_is_public(self, url: str, parts) -> bool:
        key = (parts.scheme.lower(), (parts.hostname or "").lower(), parts.port)
        pending = self._hosts.get(key)
        if pending is None:
            pending = asyncio.ensure_future(self._resolve_public(url))
            self._hosts[key] = pending
        return await asyncio.shield(pending)

    async def _resolve_public(self, url: str) -> bool:
        try:
            await self._check_public(url)
        except Exception:
            if self.main_block is None and _safe_normalize(url) == self.start_url:
                self._block("Blocked non-public destination.", "non_public_destination")
            return False
        return True

    def summary(self) -> dict:
        return {"requests": self.allowed, "bytes": self.total_bytes,
                "blocked": dict(self.blocked), "limits_hit": sorted(self.limits_hit)}


_CHALLENGE_TITLES = (
    "just a moment", "attention required", "checking your browser", "verify you are human",
    "security verification", "are you a robot", "ddos protection",
)
_CAPTCHA_WIDGET = re.compile(r"hcaptcha|g-recaptcha|cf-turnstile|geetest|arkoselabs", re.I)
# Imperva answers 200 with its own page, a check for humans or a block notice, in one frame with this address.
# Its script "/_Incapsula_Resource?SWJIYLWA=" says nothing: every page that it protects has it.
_IMPERVA_PAGE = re.compile(r"/_Incapsula_Resource\?SWUDNSAI=", re.I)
_HIDDEN_OPEN = re.compile(r"<(script|style|noscript)\b", re.I)
_HIDDEN_CLOSE = {name: re.compile(rf"</{name}\s*>", re.I) for name in ("script", "style", "noscript")}
_TITLE_OPEN, _TITLE_CLOSE = re.compile(r"<title", re.I), re.compile(r"</title>", re.I)


def _visible_length(html: str) -> int:
    """Length of the text outside tags, scripts and styles; one pass, also on unclosed markup."""
    kept: list[str] = []
    unclosed: set[str] = set()   # no later closing tag exists: do not search for it again
    position = 0
    while (start := html.find("<", position)) >= 0:
        kept.append(html[position:start])
        end = -1
        hidden = _HIDDEN_OPEN.match(html, start)
        if hidden and (name := hidden.group(1).lower()) not in unclosed:
            close = _HIDDEN_CLOSE[name].search(html, hidden.end())
            if close:
                end = close.end()
            else:
                unclosed.add(name)
        if end < 0:
            end = html.find(">", start) + 1
            if not end:   # no tag ends after this point; the rest is text
                position = start
                break
        position = end
    kept.append(html[position:])
    return len(" ".join(" ".join(kept).split()))


def _title_text(html: str) -> str:
    opened = _TITLE_OPEN.search(html)
    start = html.find(">", opened.end()) + 1 if opened else 0
    close = _TITLE_CLOSE.search(html, start) if start else None
    return " ".join(html[start:close.start()].split()) if close else ""


def detect_challenge(html: str, status: int | None, headers: Mapping[str, str]) -> str | None:
    """Recognize a bot challenge or human-verification page; never solved or bypassed."""
    lowered = {str(k).lower(): str(v) for k, v in headers.items()}
    if lowered.get("cf-mitigated", "").lower() == "challenge":
        return "Cloudflare challenge response header"
    title = _title_text(html[:50_000]).lower()
    visible = _visible_length(html)
    platform = bool(re.search(r"/cdn-cgi/challenge-platform/|id=[\"']challenge-form|cf-chl", html, re.I))
    if any(term in title for term in _CHALLENGE_TITLES) and (platform or visible < 2000):
        return "challenge page title"
    if platform and visible < 1500 and status in {403, 429, 503}:
        return "challenge markup"
    if _CAPTCHA_WIDGET.search(html) and visible < 1500 and (status is None or status >= 400
                                                          or visible < 600):
        return "CAPTCHA widget on a near-empty page"
    if visible < 1500 and _IMPERVA_PAGE.search(html):
        return "Imperva check or block page"
    return None


_JS_REQUIRED = re.compile(
    r"(enable|requires?|need|must\s+have|turn\s+on)\s+(javascript|js)\b"
    r"|javascript\s+(is\s+)?(disabled|required|must\s+be\s+enabled|needs\s+to\s+be\s+enabled)"
    r"|without\s+javascript|자바\s?스크립트", re.I)
_APP_ROOT_IDS = {"root", "app", "__next", "__nuxt", "react-root", "q-app", "svelte"}


def js_shell_signals(html: bytes | str | HtmlElement, *, url: str = "", content_type: str = "") -> list[str]:
    """Observable markup that suggests the text is drawn by JavaScript (not proof)."""
    if isinstance(html, HtmlElement):
        root = html      # already parsed by the caller; only read here
    else:
        root = (parse_html_tree(html, url, content_type=content_type)
                if isinstance(html, bytes) else parse_decoded_html(html))
    if root is None:
        return []
    signals: list[str] = []
    visible = " ".join(" ".join(root.xpath(
        "//body//text()[not(ancestor::script or ancestor::style or ancestor::noscript)]")).split())
    noscript = " ".join(root.xpath("//noscript//text()"))
    if _JS_REQUIRED.search(noscript) or (len(visible) < 500 and _JS_REQUIRED.search(visible)):
        signals.append("javascript_required_notice")
    for node in root.xpath("//*[@id] | //app-root | //*[@ng-version]"):
        if (node.tag == "app-root" or node.get("ng-version") is not None
                or (node.get("id") or "").lower() in _APP_ROOT_IDS):
            if len(" ".join(node.text_content().split())) < 20:
                signals.append("empty_app_root")
                break
    inline_chars = sum(len(text) for text in root.xpath("//script[not(@src)]/text()"))
    if (len(root.xpath("//script[@src]")) >= 3 or inline_chars >= 1000) and len(visible) < 200:
        signals.append("script_heavy_empty_body")
    return signals


def js_shell_candidate(markdown: str, static_html: bytes, *, url: str = "", content_type: str = "") -> list[str]:
    """Signals only when the static extraction is also very short; otherwise nothing."""
    if len(markdown.strip()) >= AUTO_SHELL_MAX_CHARS:
        return []
    return js_shell_signals(static_html, url=url, content_type=content_type)


def _encode_for_extraction(html: str) -> bytes:
    """Bytes the extractor decodes the way a browser would: the declared charset, if any.

    `page.content()` is already text. The extractor honours a `<meta charset>` found in the
    bytes, so encode with that charset; characters it cannot hold become numeric references,
    which parse back to the same text.
    """
    return html.encode(browser_charset(html), errors="xmlcharrefreplace")


def annotate_rendered_page(page: dict, rendered: RenderedPage, *, static_chars: int | None = None) -> dict:
    """Mark an extracted page as browser-rendered, with the observable render facts."""
    page["engine"] = f"{page.get('engine', 'html')}+chromium"
    page["rendering"] = "browser"
    render: dict[str, Any] = {
        "requests": rendered.requests, "bytes": rendered.bytes_received,
        "seconds": round(rendered.seconds, 1), "settled": rendered.settled,
        "blocked": dict(rendered.blocked), "limits_hit": list(rendered.limits_hit),
    }
    if rendered.settle_reason:
        render["settle_reason"] = rendered.settle_reason
    if rendered.selector_found is not None:
        render["selector_found"] = rendered.selector_found
    if rendered.scrolled:
        render["scrolled"] = True
    if rendered.frames:
        render["frames"] = len(rendered.frames)
    if rendered.frames_omitted:
        render["frames_omitted"] = dict(rendered.frames_omitted)
    if rendered.screenshot is not None:
        render["screenshot"] = {
            "width": rendered.screenshot.width, "height": rendered.screenshot.height,
            "full_page": rendered.screenshot.full_page, "truncated": rendered.screenshot.truncated,
            "bytes": len(rendered.screenshot.png),
        }
    if static_chars is not None:
        render["static_chars"] = static_chars
    page["render"] = render
    if rendered.frames or rendered.screenshot is not None:
        fetched = []
        if rendered.screenshot is not None:
            fetched.append("스크린샷용 이미지·글꼴")
        if rendered.frames:
            fetched.append(f"iframe {len(rendered.frames)}개")
        warning = (
            "브라우저(Chromium)가 JavaScript를 실행한 뒤의 DOM에서 추출했습니다. 서버가 보낸 원본 HTML과 "
            f"다를 수 있습니다({', '.join(fetched)} 포함)."
        )
    else:
        warning = RENDER_WARNING
    warnings = [warning]
    if static_chars is not None:
        warnings.append(f"정적 수집의 본문은 {static_chars}자였고 브라우저 렌더링 후 "
                        f"{len(page.get('markdown', '').strip())}자가 되었습니다.")
    if rendered.limits_hit:
        warnings.append("렌더링이 한도(" + ", ".join(rendered.limits_hit)
                        + ")에 도달해 일부 내용이 불러와지지 않았을 수 있습니다.")
    elif not rendered.settled:
        detail = f"({rendered.settle_reason})" if rendered.settle_reason else ""
        warnings.append(f"렌더링 대기 시간 안에 페이지가 안정화되지 않아{detail} 늦게 나타나는 내용은 빠졌을 수 있습니다.")
    if rendered.selector_found is False:
        warnings.append("지정한 CSS 선택자 요소를 대기 시간 안에 찾지 못했습니다.")
    if rendered.frames_omitted:
        warnings.append("일부 iframe을 제외했습니다: "
                        + ", ".join(f"{key} {count}건" for key, count in sorted(rendered.frames_omitted.items()))
                        + ".")
    refused = {key: count for key, count in rendered.blocked.items()
               if key not in {"resource_type", "stopped"}}
    if refused:
        warnings.append("안전 규칙으로 일부 하위 요청을 차단했습니다: "
                        + ", ".join(f"{key} {count}건" for key, count in sorted(refused.items())) + ".")
    page["warnings"] = list(dict.fromkeys([*warnings, *page.get("warnings", [])]))
    quality = dict(page.get("quality") or {})
    quality["rendering"] = "browser"
    if rendered.limits_hit or not rendered.settled or rendered.selector_found is False:
        quality["status"] = "needs_review"
    page["quality"] = quality
    return page


# ---- Browser discovery (filesystem only; never launches a browser) -------------------------

def _playwright_browsers_dirs() -> list[Path]:
    raw = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "").strip()
    if raw == "0":
        spec = importlib.util.find_spec("playwright")
        if spec and spec.origin:
            return [Path(spec.origin).resolve().parent / "driver" / "package" / ".local-browsers"]
        return []
    if raw:
        return [Path(raw)]
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA", "")
        return [Path(local) / "ms-playwright"] if local else []
    if sys.platform == "darwin":
        return [Path.home() / "Library" / "Caches" / "ms-playwright"]
    xdg = os.environ.get("XDG_CACHE_HOME", "").strip()
    base = Path(xdg) if xdg else Path.home() / ".cache"
    return [base / "ms-playwright"]


def _revision_key(name: str) -> int:
    match = re.search(r"(\d+)$", name)
    return int(match.group(1)) if match else 0


def _find_playwright_chromium() -> Path | None:
    if sys.platform == "win32":
        full_rels = ("chrome-win/chrome.exe", "chrome-win64/chrome.exe")
        shell_rels = ("chrome-headless-shell-win64/chrome-headless-shell.exe",
                      "chrome-headless-shell-win/chrome-headless-shell.exe")
    elif sys.platform == "darwin":
        full_rels = ("chrome-mac/Chromium.app/Contents/MacOS/Chromium",
                     "chrome-mac-arm64/Chromium.app/Contents/MacOS/Chromium",
                     "chrome-mac-x64/Chromium.app/Contents/MacOS/Chromium")
        shell_rels = ("chrome-headless-shell-mac-arm64/chrome-headless-shell",
                      "chrome-headless-shell-mac-x64/chrome-headless-shell",
                      "chrome-headless-shell-mac/chrome-headless-shell")
    else:
        full_rels = ("chrome-linux/chrome", "chrome-linux64/chrome")
        shell_rels = ("chrome-headless-shell-linux64/chrome-headless-shell",
                      "chrome-headless-shell-linux/chrome-headless-shell")

    for base in _playwright_browsers_dirs():
        if not base.is_dir():
            continue
        for prefix, rels in (("chromium-", full_rels), ("chromium_headless_shell-", shell_rels)):
            try:
                candidates = sorted(
                    (entry for entry in base.iterdir() if entry.is_dir() and entry.name.startswith(prefix)),
                    key=lambda entry: _revision_key(entry.name), reverse=True,
                )
            except OSError:
                continue
            for entry in candidates:
                for rel in rels:
                    exe = entry / rel
                    if exe.is_file():
                        return exe
    return None


def _system_browser_candidates(kind: str) -> tuple[list[Path], tuple[str, ...]]:
    if kind == "chrome":
        if sys.platform == "win32":
            roots = [os.environ.get(name, "") for name in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
            paths = [Path(root) / "Google" / "Chrome" / "Application" / "chrome.exe" for root in roots if root]
            which_names = ("chrome", "google-chrome")
        elif sys.platform == "darwin":
            paths = [
                Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
                Path.home() / "Applications" / "Google Chrome.app" / "Contents" / "MacOS" / "Google Chrome",
            ]
            which_names = ("google-chrome", "chromium")
        else:
            paths = [Path("/usr/bin/google-chrome"), Path("/usr/bin/google-chrome-stable"),
                     Path("/usr/bin/chromium"), Path("/usr/bin/chromium-browser")]
            which_names = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser")
    else:
        if sys.platform == "win32":
            roots = [os.environ.get(name, "") for name in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA")]
            paths = [Path(root) / "Microsoft" / "Edge" / "Application" / "msedge.exe" for root in roots if root]
            which_names = ("msedge",)
        elif sys.platform == "darwin":
            paths = [
                Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
                Path.home() / "Applications" / "Microsoft Edge.app" / "Contents" / "MacOS" / "Microsoft Edge",
            ]
            which_names = ("microsoft-edge",)
        else:
            paths = [Path("/usr/bin/microsoft-edge"), Path("/usr/bin/microsoft-edge-stable")]
            which_names = ("microsoft-edge", "microsoft-edge-stable")
    return paths, which_names


def discover_browser(executable_path: str = "") -> dict[str, Any]:
    """Choose the browser without launching it: explicit > Playwright Chromium > Chrome > Edge."""
    configured = executable_path.strip()
    if configured:
        return {
            "source": "configured",
            "executable": configured,
            "channel": None,
            "found": Path(configured).is_file(),
        }
    pw_exe = _find_playwright_chromium()
    if pw_exe is not None:
        return {
            "source": "playwright_chromium",
            "executable": str(pw_exe),
            "channel": None,
            "found": True,
        }
    for kind, channel in (("chrome", "chrome"), ("msedge", "msedge")):
        paths, which_names = _system_browser_candidates(kind)
        for path in paths:
            if path.is_file():
                # Standard OS Chrome/Edge installs launch via Playwright channel when available.
                use_channel = channel if "chromium" not in path.name.lower() else None
                return {
                    "source": kind,
                    "executable": str(path),
                    "channel": use_channel,
                    "found": True,
                }
        for name in which_names:
            found = shutil.which(name)
            if found and Path(found).is_file():
                return {
                    "source": kind,
                    "executable": found,
                    "channel": None,
                    "found": True,
                }
    return {"source": None, "executable": None, "channel": None, "found": False}


def browser_status(settings: Settings) -> dict:
    """What `doctor` can report without launching a browser."""
    executable = settings.browser_executable
    discovered = discover_browser(executable)
    return {
        "enabled": settings.browser,
        "playwright_installed": importlib.util.find_spec("playwright") is not None,
        "executable_configured": bool(executable),
        "executable_found": Path(executable).is_file() if executable else None,
        "browser_source": discovered["source"],
        "browser_channel": discovered["channel"],
        "browser_executable": discovered["executable"],
        "browser_found": discovered["found"],
    }


# ---- Injected page scripts -----------------------------------------------------------------

# Minimal, honest browser script: disables popups/speculation hints and observes DOM mutations.
# It never alters navigator.webdriver, User-Agent, or any fingerprinting surface.
_INIT_SCRIPT = f"""(() => {{
  const KEY = Symbol.for("lrc.pageState");
  const FRAME_ATTR = {FRAME_ATTRIBUTE!r};
  const state = {{
    startedAt: performance.now(),
    lastMutationAt: performance.now(),
    mutations: 0,
    popups: 0,
    observer: null,
  }};
  Object.defineProperty(document, KEY, {{ value: state, configurable: true }});

  try {{
    window.open = function() {{
      state.popups += 1;
      return null;
    }};
  }} catch (_) {{}}

  // One-shot timers often draw or replace the text a moment after loading. Remember the few that
  // the page starts early or just after an action. Ignore long chains such as polling.
  try {{
    const realSet = window.setTimeout, realClear = window.clearTimeout;
    let generation = 0;
    state.timers = new Map();
    window.setTimeout = function(handler, delay, ...args) {{
      if (typeof handler !== "function") return realSet.call(window, handler, delay, ...args);
      const own = generation + 1, wait = Number(delay) || 0;
      let id = 0;
      const run = function() {{
        state.timers.delete(id);
        const previous = generation;
        generation = own;
        try {{ return handler.apply(this, arguments); }} finally {{ generation = previous; }}
      }};
      id = realSet.call(window, run, delay, ...args);
      if (own <= 2 && wait >= 50 && wait <= 6500 && state.timers.size < 200
          && performance.now() - state.startedAt < 3000) state.timers.set(id, wait);
      return id;
    }};
    window.clearTimeout = function(id) {{ state.timers.delete(id); return realClear.call(window, id); }};
  }} catch (_) {{}}

  const stripSpeculation = (root) => {{
    if (!root || !root.querySelectorAll) return;
    try {{
      for (const el of root.querySelectorAll('script[type="speculationrules"]')) {{
        el.remove();
      }}
      for (const el of root.querySelectorAll(
        'link[rel~="prerender"], link[rel~="preconnect"], link[rel~="dns-prefetch"], link[rel~="prefetch"]'
      )) {{
        el.remove();
      }}
    }} catch (_) {{}}
  }};

  const installObserver = () => {{
    try {{
      if (state.observer) state.observer.disconnect();
      const target = document.documentElement || document;
      const obs = new MutationObserver((records) => {{
        let meaningful = false;
        for (let i = 0; i < records.length; i++) {{
          const r = records[i];
          if (r.type === "attributes" && r.attributeName === FRAME_ATTR) continue;
          if (r.type === "childList" && r.addedNodes.length) {{
            for (let j = 0; j < Math.min(r.addedNodes.length, 8); j++) {{
              const n = r.addedNodes[j];
              if (n.nodeType === 1) {{
                const tag = (n.tagName || "").toUpperCase();
                if (tag === "SCRIPT" && (n.type || "").toLowerCase() === "speculationrules") {{
                  try {{ n.remove(); }} catch (_) {{}}
                  continue;
                }}
                if (tag === "LINK") {{
                  const rel = (n.rel || "").toLowerCase();
                  if (/\\b(prerender|preconnect|dns-prefetch|prefetch)\\b/.test(rel)) {{
                    try {{ n.remove(); }} catch (_) {{}}
                    continue;
                  }}
                }}
              }}
              meaningful = true;
            }}
          }} else {{
            meaningful = true;
          }}
        }}
        if (meaningful) {{
          state.mutations += 1;
          state.lastMutationAt = performance.now();
        }}
      }});
      obs.observe(target, {{
        subtree: true,
        childList: true,
        characterData: true,
        attributes: true,
        attributeFilter: ["aria-busy", "hidden", "open", "data-loading", "data-state", "class"],
      }});
      state.observer = obs;
    }} catch (_) {{}}
  }};

  installObserver();
  document.addEventListener("DOMContentLoaded", () => stripSpeculation(document), {{ once: true }});
}})();"""

# Only a real click can use a new-window link. Send the navigation through the tab's normal route.
_ACTION_LINKS_JS = """(() => {
  const block = window.open;
  const sensitive = """ + SENSITIVE_FIELD_JS + """;
  // A keydown handler may move focus after the caller's target was checked.
  for (const type of ["keydown", "keypress", "beforeinput"]) {
    addEventListener(type, event => {
      const el = event.composedPath()[0];
      if (!el || !(sensitive(el) || (el.form && sensitive(el.form)))) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      try { top.document[Symbol.for("lrc.pageState")].blockedField = true; } catch {}
    }, true);
  }
  let click;
  const target = value => {
    try {
      const url = new URL(value, document.baseURI);
      if (["http:", "https:"].includes(url.protocol) && !url.username && !url.password) return url.href;
    } catch {}
  };
  window.open = function(value) {
    if (!click || !click.eventPhase || window.event !== click) return block();
    click = null;
    const href = value && target(value);
    if (!href) return block();
    location.assign(href);
    return null;
  };
  addEventListener("click", event => {
    click = event.isTrusted ? event : null;
    const path = event.composedPath();
    if (path.some(n => n.matches?.("input[type=file]"))) {
      event.preventDefault();
      event.stopImmediatePropagation();
      return;
    }
    const link = path.find(n => n.matches?.("a[href],area[href]"));
    if (!link) return;
    const name = link.getAttribute("target") || document.querySelector("base[target]")?.target;
    const popup = name && !["_self","_parent","_top"].includes(name.toLowerCase());
    if (link.protocol === "javascript:" || (popup && (!click || !target(link.getAttribute("href"))))) {
      event.preventDefault();
      block();
    } else if (popup) {
      link.setAttribute("target", "_self");
    }
  }, true);
})();"""


_SETTLE_PROBE_JS = f"""(opts) => {{
  const checkLoading = !opts || opts.checkLoading !== false;
  const KEY = Symbol.for("lrc.pageState");
  const FRAME_ATTR = {FRAME_ATTRIBUTE!r};
  let state = document[KEY];
  let reinstalled = false;
  if (!state) {{
    // document.write() after load replaces the document and wipes the observer.
    state = {{ startedAt: performance.now(), lastMutationAt: performance.now(), mutations: 1, popups: 0, observer: null }};
    try {{
      Object.defineProperty(document, KEY, {{ value: state, configurable: true }});
      const obs = new MutationObserver((records) => {{
        for (let i = 0; i < records.length; i++) {{
          const r = records[i];
          if (r.type === "attributes" && r.attributeName === FRAME_ATTR) continue;
          state.mutations += 1;
          state.lastMutationAt = performance.now();
          break;
        }}
      }});
      obs.observe(document.documentElement || document, {{
        subtree: true, childList: true, characterData: true, attributes: true,
        attributeFilter: ["aria-busy", "hidden", "open", "data-loading", "data-state", "class"],
      }});
      state.observer = obs;
    }} catch (_) {{}}
    reinstalled = true;
  }}

  const body = document.body;
  const hasBody = !!body;
  let textLen = 0;
  let rawText = "";
  if (body) {{
    const count = document.getElementsByTagName("*").length;
    if (count < 5000) {{
      rawText = body.innerText || "";
    }} else {{
      rawText = body.textContent || "";
    }}
    textLen = rawText.trim().length;
  }}

  const isVisible = (el) => {{
    if (!el || el.hidden) return false;
    try {{
      const style = window.getComputedStyle(el);
      if (style.display === "none" || style.visibility === "hidden" || parseFloat(style.opacity || "1") === 0) {{
        return false;
      }}
      const rect = el.getBoundingClientRect();
      return rect.width > 0 && rect.height > 0;
    }} catch (_) {{
      return false;
    }}
  }};

  const DONE_RE = /(?:^|[^a-z])(loaded|done|complete|completed|finished|ready|inactive|hidden)(?:$|[^a-z])/i;
  const LOADER_TOKEN_RE = /(?:^|[^a-z])(skeleton|shimmer|spinner|loader|is[-_]?loading|loading[-_]?(?:spinner|indicator|overlay|placeholder|mask|screen|state)|placeholder[-_]?(?:line|card|block|glow|wave))(?:$|[^a-z])/i;
  const STATUS_LOADING_RE = /(loading|please wait|fetching|preparing|로딩|불러오는\\s*중|잠시만|준비\\s*중)/i;
  const SHORT_LOADING_ONLY_RE = /^(loading|please wait|fetching|로딩|불러오는\\s*중|잠시만|기다려\\s*주세요|読み込み中|加载中|正在加载|載入中|chargement|cargando|wird geladen|загрузка)(?:[,.\\s…!]|content|data|page|please wait|중|입니다|기다려|주세요|です)*$/i;

  const findLoading = () => {{
    if (!body) return null;
    let scanned = 0;
    const stack = [body];
    while (stack.length && scanned < 2000) {{
      const root = stack.pop();
      const els = root.querySelectorAll ? root.querySelectorAll(
        '[aria-busy="true"], [role="progressbar"], progress, [role="status"], ' +
        '[class*="skeleton" i], [class*="spinner" i], [class*="shimmer" i], [class*="loader" i], ' +
        '[class*="loading" i], [class*="placeholder" i], [id*="spinner" i], [id*="skeleton" i], ' +
        '[id*="loader" i], [data-testid*="skeleton" i], [data-testid*="spinner" i], ' +
        '[data-testid*="loading" i], [aria-label*="loading" i], [aria-label*="로딩"], [aria-label*="불러오는"]'
      ) : [];
      for (let i = 0; i < els.length && scanned < 2000; i++) {{
        scanned++;
        const el = els[i];
        if (!isVisible(el)) continue;
        const ownText = (el.textContent || "").trim();
        if (el.getAttribute("aria-busy") === "true") return "aria_busy";
        const tag = (el.tagName || "").toUpperCase();
        if (tag === "PROGRESS") {{
          if (!el.hasAttribute("value")) return "progressbar";
          const val = parseFloat(el.getAttribute("value") || "0");
          const max = parseFloat(el.getAttribute("max") || "1");
          if (Number.isFinite(val) && Number.isFinite(max) && val < max) return "progressbar";
          continue;
        }}
        if (el.getAttribute("role") === "progressbar") {{
          const now = el.getAttribute("aria-valuenow");
          const max = el.getAttribute("aria-valuemax") || "100";
          if (now === null || parseFloat(now) < parseFloat(max)) return "progressbar";
          continue;
        }}
        if (el.getAttribute("role") === "status" && ownText.length <= 80 && STATUS_LOADING_RE.test(ownText)) {{
          return "status_loading";
        }}
        if (ownText.length > 80) continue;
        const meta = [
          el.className && typeof el.className === "string" ? el.className : "",
          el.id || "",
          el.getAttribute("data-testid") || "",
          el.getAttribute("aria-label") || "",
        ].join(" ");
        if (DONE_RE.test(meta)) continue;
        if (LOADER_TOKEN_RE.test(meta) || STATUS_LOADING_RE.test(el.getAttribute("aria-label") || "")) {{
          return "loading_element";
        }}
      }}
      // Also inspect open shadow roots within the same node budget.
      if (root.querySelectorAll && scanned < 2000) {{
        const all = root.querySelectorAll("*");
        for (let i = 0; i < all.length && scanned < 2000; i++) {{
          if (all[i].shadowRoot && all[i].shadowRoot.mode === "open") {{
            stack.push(all[i].shadowRoot);
          }}
        }}
      }}
    }}
    if (textLen > 0 && textLen < 1500
        && rawText.split("\\n").some((line) => SHORT_LOADING_ONLY_RE.test(line.trim()))) {{
      return "loading_text";
    }}
    return null;
  }};

  return {{
    now: performance.now(),
    lastMutationAt: state.lastMutationAt,
    mutations: state.mutations,
    popups: state.popups || 0,
    textLen,
    loadingReason: checkLoading ? findLoading() : null,
    // A page that already shows a long text is held only for short timers.
    timers: state.timers ? [...state.timers.values()].filter((ms) => ms <= (textLen < 1500 ? 6500 : 1500)).length : 0,
    url: location.href,
    hasBody,
    readyState: document.readyState,
    reinstalled,
  }};
}}"""

_SNAPSHOT_INITIAL_JS = """(opts) => {
  const maxBlocks = opts.maxBlocks;
  const maxBytes = opts.maxBytes;
  const SKIP_TAGS = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "SVG", "TEMPLATE", "IFRAME", "FRAME"]);
  const IGNORE_RE = /(?:^|[^a-z])(spinner|skeleton|shimmer|loading|cookie|consent|modal|toast|tooltip)(?:$|[^a-z])/i;
  const isVisible = (el) => {
    if (!el || el.hidden) return false;
    const role = (el.getAttribute("role") || "").toLowerCase();
    if (role === "dialog" || role === "alertdialog" || el.getAttribute("aria-modal") === "true") return false;
    if (el.getAttribute("aria-busy") === "true") return false;
    const style = window.getComputedStyle(el);
    if (style.display === "none" || style.visibility === "hidden" || parseFloat(style.opacity || "1") === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const pathOf = (el) => {
    const parts = [];
    let cur = el;
    while (cur && cur.nodeType === 1 && cur !== document.body && parts.length < 10) {
      if (cur.id) { parts.unshift("#" + CSS.escape(cur.id)); break; }
      const parent = cur.parentElement;
      if (!parent) break;
      const tag = cur.tagName.toLowerCase();
      let idx = 1;
      for (const sib of parent.children) {
        if (sib === cur) break;
        if (sib.tagName === cur.tagName) idx++;
      }
      parts.unshift(tag + ":nth-of-type(" + idx + ")");
      cur = parent;
    }
    return parts.join(" > ");
  };

  const blocks = [];
  const seenText = new Set();
  let bytes = 0;
  const containers = document.querySelectorAll(
    '[role="list"], [role="feed"], [role="table"], [role="grid"], [data-virtual], ul, ol, tbody, main, article, section'
  );
  for (const container of containers) {
    if (blocks.length >= maxBlocks || bytes >= maxBytes) break;
    if (!isVisible(container)) continue;
    const kids = container.children;
    if (!kids || kids.length < 2) continue;
    const isList = ["UL", "OL", "TBODY"].includes(container.tagName) ||
      ["list", "feed", "table", "grid"].includes((container.getAttribute("role") || "").toLowerCase()) ||
      container.hasAttribute("data-virtual");
    const minLen = (isList && kids.length >= 3) ? 4 : 20;
    const parentSelector = pathOf(container);
    for (let i = 0; i < kids.length && blocks.length < maxBlocks && bytes < maxBytes; i++) {
      const child = kids[i];
      if (SKIP_TAGS.has(child.tagName)) continue;
      if (!isVisible(child)) continue;
      const meta = (typeof child.className === "string" ? child.className : "") + " " + (child.id || "");
      const norm = (child.innerText || child.textContent || "").replace(/\\s+/g, " ").trim();
      if (norm.length < minLen || norm.length > 4000) continue;
      if (norm.length < 80 && IGNORE_RE.test(meta)) continue;
      if (seenText.has(norm)) continue;
      // Avoid capturing huge wrapper containers that hold an already-tracked list.
      if (child.querySelector('[role="list"], [role="feed"], ul, ol, tbody')) continue;
      const html = child.outerHTML;
      if (html.length > 16384 || bytes + html.length > maxBytes) continue;
      seenText.add(norm);
      bytes += html.length;
      blocks.push({ text: norm, html, parentSelector });
    }
  }
  return { url: location.href, blocks };
}"""

_RESTORE_INITIAL_JS = """(snapshot) => {
  if (!snapshot || !snapshot.blocks || !snapshot.blocks.length) return 0;
  if (location.href !== snapshot.url) return 0;
  const fullNorm = (document.body ? (document.body.innerText || document.body.textContent || "") : "")
    .replace(/\\s+/g, " ");
  const missingByParent = new Map();
  let restored = 0;
  let bytes = 0;
  const maxBytes = 256 * 1024;
  for (const item of snapshot.blocks) {
    if (!item || !item.text || fullNorm.includes(item.text)) continue;
    if (bytes + item.html.length > maxBytes) break;
    const key = item.parentSelector || "";
    if (!missingByParent.has(key)) missingByParent.set(key, []);
    missingByParent.get(key).push(item.html);
    bytes += item.html.length;
    restored++;
  }
  if (!restored) return 0;
  for (const [selector, htmls] of missingByParent.entries()) {
    let target = null;
    if (selector) {
      try { target = document.querySelector(selector); } catch (_) { target = null; }
    }
    if (!target) target = document.querySelector("main") || document.body;
    if (!target) continue;
    const wrapper = document.createElement("div");
    wrapper.setAttribute("data-lrc-preserved", "initial");
    const tpl = document.createElement("template");
    tpl.innerHTML = htmls.join("");
    for (const s of tpl.content.querySelectorAll("script")) s.remove();
    wrapper.appendChild(tpl.content.cloneNode(true));
    target.insertBefore(wrapper, target.firstChild);
  }
  return restored;
}"""

_WAIT_MEDIA_JS = """async (opts) => {
  const timeoutMs = Math.max(50, opts.timeoutMs || 50);
  const maxHeight = opts.maxHeight || 8000;
  const deadline = performance.now() + timeoutMs;

  const waitWithCap = (promise) => {
    const left = Math.max(10, deadline - performance.now());
    return Promise.race([promise.catch(() => {}), new Promise((r) => setTimeout(r, left))]);
  };

  if (document.fonts && document.fonts.ready) {
    await waitWithCap(document.fonts.ready);
  }
  const imgs = Array.from(document.querySelectorAll("img")).filter((img) => {
    if (img.complete || (!img.getAttribute("src") && !img.getAttribute("srcset"))) return false;
    const r = img.getBoundingClientRect();
    return r.top < maxHeight && r.width > 0 && r.height > 0;
  });
  if (imgs.length && performance.now() < deadline) {
    const promises = imgs.slice(0, 60).map((img) => new Promise((resolve) => {
      img.addEventListener("load", resolve, { once: true });
      img.addEventListener("error", resolve, { once: true });
    }));
    await waitWithCap(Promise.all(promises));
  }
  return true;
}"""

# Text that the page itself does not show on screen (print versions, duplicates, off-screen traps) is
# marked `hidden`, which the extractor already leaves out. Panels a reader can open stay readable.
_MARK_HIDDEN_JS = """(changed) => {
  const OPENABLE = /tab|accordion|collaps|panel|faq|answer|toggle|expand|more|fold|drop|slide|swiper|detail|content|답변|펼/i;
  const deadline = performance.now() + 400;
  const controlled = new Set();
  const visit = (root, depth) => {
    for (const el of root.querySelectorAll("[aria-controls],[data-target],[data-bs-target],a[href^='#']")) {
      for (const name of ["aria-controls", "data-target", "data-bs-target", "href"]) {
        for (const id of (el.getAttribute(name) || "").split(/\\s+/)) if (id) controlled.add(id.replace(/^#/, ""));
      }
    }
    let marked = 0, seen = 0;
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT);
    let el = root === document ? document.body : walker.nextNode();
    if (el && root === document) walker.currentNode = el;
    while (el && seen < 60000) {
      if (++seen % 500 === 0 && performance.now() > deadline) break;
      if (el.shadowRoot && depth < 8) marked += visit(el.shadowRoot, depth + 1);
      const tag = el.tagName, style = getComputedStyle(el);
      let hide = style.display === "none";
      if (!hide && (style.position === "absolute" || style.position === "fixed")) {
        hide = parseFloat(style.left) <= -1000 || parseFloat(style.top) <= -1000;
      }
      if (hide && !/^(SCRIPT|STYLE|TEMPLATE|NOSCRIPT|LINK|META|HEAD|TITLE|IFRAME|FRAME|SLOT)$/.test(tag)) {
        const own = [el.id, typeof el.className === "string" ? el.className : "", el.getAttribute("role") || ""].join(" ");
        const openable = OPENABLE.test(own) || (el.id && controlled.has(el.id)) || el.closest("details")
          || el.hasAttribute("aria-labelledby") || /^(DD|TR|TD|TBODY)$/.test(tag);
        if (!openable && !el.hasAttribute("hidden")) {
          if (changed) changed.push(el);
          el.setAttribute("hidden", ""); marked++;
        }
        let next = walker.nextSibling();   // nothing below a hidden element needs its own mark
        while (!next && walker.parentNode()) next = walker.nextSibling();
        el = next;
        continue;
      }
      el = walker.nextNode();
    }
    return marked;
  };
  return visit(document, 0);
}"""

# Script source and inlined media can exceed the size limit on their own; neither is page text.
_SLIM_DOM_JS = """() => {
  const slim = (root, depth) => {
    for (const el of root.querySelectorAll("script:not([type*='json']):not([type*='math']), style, link")) el.remove();
    for (const el of root.querySelectorAll("*")) {
      for (const a of Array.from(el.attributes)) {
        if (a.value.length > 2000 && (a.name === "style" || /^\\s*data:/i.test(a.value))) el.removeAttribute(a.name);
      }
      if (el.shadowRoot && depth < 8) slim(el.shadowRoot, depth + 1);
    }
  };
  slim(document, 0);
}"""

_SERIALIZE_DOM_JS = """(maxHtmlBytes) => {
  const VOID = new Set([
    "AREA", "BASE", "BR", "COL", "EMBED", "HR", "IMG", "INPUT",
    "LINK", "META", "PARAM", "SOURCE", "TRACK", "WBR",
  ]);
  const RAW = new Set(["SCRIPT", "STYLE", "IFRAME", "NOEMBED", "NOFRAMES", "XMP", "TITLE", "TEXTAREA"]);
  const MAX_NODES = 250000;
  const MAX_DEPTH = 128;

  const roots = [];
  let scanned = 0;
  const collectRoots = (root, depth) => {
    if (depth > MAX_DEPTH || scanned > MAX_NODES || !root.querySelectorAll) return;
    const all = root.querySelectorAll("*");
    for (let i = 0; i < all.length && scanned < MAX_NODES; i++) {
      scanned++;
      const el = all[i];
      if (el.shadowRoot && el.shadowRoot.mode === "open") {
        roots.push(el.shadowRoot);
        collectRoots(el.shadowRoot, depth + 1);
      }
    }
  };
  collectRoots(document, 0);

  if (!roots.length) {
    const len = document.documentElement ? document.documentElement.outerHTML.length : 0;
    if (len > maxHtmlBytes) return { tooLarge: true, hasShadow: false, html: "" };
    return { tooLarge: false, hasShadow: false, html: "" };
  }

  const doctypeStr = () => {
    const dt = document.doctype;
    if (!dt) return "";
    let s = "<!DOCTYPE " + dt.name;
    if (dt.publicId) s += ' PUBLIC "' + dt.publicId + '"';
    else if (dt.systemId) s += " SYSTEM";
    if (dt.systemId) s += ' "' + dt.systemId + '"';
    return s + ">";
  };

  let html = "";
  const docEl = document.documentElement;
  if (docEl && typeof docEl.getHTML === "function") {
    try {
      html = doctypeStr() + docEl.getHTML({ serializableShadowRoots: true, shadowRoots: roots });
    } catch (_) {
      html = "";
    }
  }

  if (!html) {
    const escText = (s) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
    const escAttr = (s) => escText(s).replace(/"/g, "&quot;");
    let nodes = 0;
    const parts = [];
    const dt = doctypeStr();
    if (dt) parts.push(dt);
    const ser = (node, depth, inRaw) => {
      if (depth > MAX_DEPTH || ++nodes > MAX_NODES) return;
      const t = node.nodeType;
      if (t === 3) {
        parts.push(inRaw ? node.nodeValue : escText(node.nodeValue));
      } else if (t === 8) {
        parts.push("<!--" + node.nodeValue + "-->");
      } else if (t === 1) {
        const tag = node.tagName.toLowerCase();
        const upper = node.tagName;
        let open = "<" + tag;
        for (let i = 0; i < node.attributes.length; i++) {
          const a = node.attributes[i];
          open += " " + a.name + '="' + escAttr(a.value) + '"';
        }
        open += ">";
        parts.push(open);
        if (VOID.has(upper)) return;
        if (node.shadowRoot && node.shadowRoot.mode === "open") {
          parts.push('<template shadowrootmode="open">');
          for (const ch of node.shadowRoot.childNodes) ser(ch, depth + 1, false);
          parts.push("</template>");
        }
        if (upper === "TEMPLATE" && node.content) {
          for (const ch of node.content.childNodes) ser(ch, depth + 1, false);
        } else {
          const childRaw = RAW.has(upper);
          for (const ch of node.childNodes) ser(ch, depth + 1, childRaw);
        }
        parts.push("</" + tag + ">");
      }
    };
    if (docEl) ser(docEl, 0, false);
    html = parts.join("");
  }

  if (html.length > maxHtmlBytes) {
    return { tooLarge: true, hasShadow: true, html: "" };
  }
  return { tooLarge: false, hasShadow: true, html };
}"""


_LIVE_DOM_JS = """limit => {
    const changed = [];
    try {
        (""" + _MARK_HIDDEN_JS + """)(changed);
        const result = (""" + _SERIALIZE_DOM_JS + """)(limit);
        const state = document[Symbol.for("lrc.pageState")];
        if (state) state.startedAt = performance.now();
        if (state?.blockedField) {
            result.blockedField = true;
            state.blockedField = false;
        }
        if (!result.hasShadow && !result.tooLarge) result.html = document.documentElement.outerHTML;
        return result;
    } finally {
        for (const el of changed) el.removeAttribute("hidden");
    }
}"""


# ---- Helpers for cleanup and lifecycle -----------------------------------------------------

async def _quietly(awaitable) -> bool:
    """Await a browser call whose failure (closed page, timeout) must not become an error."""
    try:
        await awaitable
        return True
    except Exception:
        return False


async def _run_cleanup(awaitable, timeout: float = 5.0) -> bool:
    """Run teardown to completion (bounded) even if the caller task was cancelled."""
    task = asyncio.create_task(_quietly(awaitable))
    deadline = time.monotonic() + max(0.05, timeout)
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            task.cancel()
            with suppress(Exception, asyncio.CancelledError):
                await task
            return False
        try:
            return await asyncio.wait_for(asyncio.shield(task), timeout=left)
        except asyncio.CancelledError:
            continue
        except TimeoutError:
            task.cancel()
            with suppress(Exception, asyncio.CancelledError):
                await task
            return False


def _close_driver_transport(playwright: Any, *, force: bool) -> None:
    """Release our driver pipes before the event loop closes, even if stop() timed out."""
    with suppress(Exception):
        manager = playwright.stop.__self__
        owner = getattr(manager, "_client", None) or manager._connection
        proc = owner._transport._proc
        pid = getattr(proc, "pid", None)
        try:
            if force and isinstance(pid, int) and pid > 0 and proc.returncode is None:
                if sys.platform == "win32":
                    subprocess.run(
                        ["taskkill", "/T", "/F", "/PID", str(pid)],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=False,
                    )
                else:
                    proc.kill()
        finally:
            if force or proc.returncode is not None:
                proc._transport.close()


def _protocol_debug() -> bool:
    # The driver inherits DEBUG at launch. Python's transport also checks DEBUGP per message.
    debug = os.environ.get("DEBUG", "")
    logger = getattr(sys.modules.get("playwright._impl._utils.debug_logger"), "debug_logger", None)
    return bool("DEBUGP" in os.environ or os.getenv("PWDEBUG") or os.getenv("SSLKEYLOGFILE")
                or "pw:" in debug or "*" in debug
                or (logger and logger.is_enabled("channel")))


@dataclass(eq=False)
class _BrowserInstance:
    playwright: Any
    browser: Any
    generation: int
    protocol_debug: bool = field(default_factory=_protocol_debug)
    renders_started: int = 0
    active_renders: int = 0
    retired: bool = False
    disconnected: bool = False
    closing: bool = False
    disconnect_event: asyncio.Event = field(default_factory=asyncio.Event)


class PlaywrightDriver:
    """Playwright/Chromium implementation of `BrowserDriver`; imported lazily.

    Manages browser generations so a crashed, disconnected, hung, or recycled browser can be
    replaced immediately while remaining renders on an older healthy generation drain cleanly.
    """

    _ARGS = (
        "--disable-extensions", "--disable-sync", "--disable-background-networking",
        "--no-first-run", "--no-default-browser-check", "--mute-audio",
        "--dns-prefetch-disable", "--disable-domain-reliability", "--disable-component-update",
        # No WebRTC address probing or non-proxied UDP.
        "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
        "--disable-features=SpeculationRules,SpeculationRulesPrefetchProxy,Prerender2,"
        "OptimizationHints,MediaRouter,Translate,AutofillServerCommunication,"
        "InterestFeedContentSuggestions,NetworkPrediction,PreconnectToSearch,PreconnectToSearchNonGoogle,"
        # Chrome would otherwise open an http page as https and stop at that host's broken certificate.
        "HttpsUpgrades,HttpsFirstBalancedModeAutoEnable,PaintHolding,DestroyProfileOnBrowserClose",
    )

    def __init__(
        self, *, executable_path: str | None = None, launch_options: dict | None = None,
        max_renders_per_browser: int = 50, user_agent: str = USER_AGENT,
    ):
        if type(max_renders_per_browser) is not int or not (
                _MIN_RENDERS_PER_BROWSER <= max_renders_per_browser <= _MAX_RENDERS_PER_BROWSER):
            raise ValueError(
                f"max_renders_per_browser must be an integer from "
                f"{_MIN_RENDERS_PER_BROWSER} to {_MAX_RENDERS_PER_BROWSER}."
            )
        self._user_agent = user_agent
        self._executable = executable_path or None
        self._launch_options = dict(launch_options or {})
        self._max_renders_per_browser = max_renders_per_browser
        self._current: _BrowserInstance | None = None
        self._retiring: set[_BrowserInstance] = set()
        self._generation = 0
        self._lock = asyncio.Lock()

    async def _launch_instance(self) -> _BrowserInstance:
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise BrowserUnavailable(
                "Playwright가 설치되어 있지 않습니다. " + INSTALL_HINT) from exc

        discovered = discover_browser(self._executable or "")
        if self._executable and not discovered["found"]:
            raise BrowserUnavailable(
                "CRAWLER_BROWSER_EXECUTABLE이 가리키는 브라우저 파일을 찾을 수 없습니다.")

        playwright = None
        browser = None
        try:
            playwright = await async_playwright().start()
            options: dict[str, Any] = {
                "headless": True, "args": list(self._ARGS),
                "handle_sigint": False, "handle_sigterm": False, "handle_sighup": False,
                # Keep Chromium's own sandbox where it works; Linux containers often cannot.
                "chromium_sandbox": sys.platform in {"win32", "darwin"},
            }
            if self._executable:
                options["executable_path"] = self._executable
            elif not self._launch_options.get("executable_path") and not self._launch_options.get("channel"):
                if discovered["source"] == "playwright_chromium":
                    pass  # Playwright resolves its own managed Chromium binary.
                elif discovered["channel"]:
                    options["channel"] = discovered["channel"]
                elif discovered["executable"]:
                    options["executable_path"] = discovered["executable"]
            options.update(self._launch_options)
            browser = await playwright.chromium.launch(**options)
        except asyncio.CancelledError:
            await self._dispose_raw(browser, playwright, force=True)
            raise
        except NotImplementedError as exc:
            await self._dispose_raw(browser, playwright, force=True)
            raise BrowserUnavailable(
                "이 이벤트 루프는 브라우저 하위 프로세스를 지원하지 않습니다(Windows는 Proactor 루프 필요).") from exc
        except BrowserUnavailable:
            await self._dispose_raw(browser, playwright, force=True)
            raise
        except Exception as exc:
            await self._dispose_raw(browser, playwright, force=True)
            raise BrowserUnavailable(
                f"Chromium을 시작하지 못했습니다({type(exc).__name__}). " + INSTALL_HINT) from exc

        self._generation += 1
        inst = _BrowserInstance(playwright=playwright, browser=browser, generation=self._generation)

        def on_disconnected(_=None) -> None:
            inst.disconnected = True
            inst.disconnect_event.set()
            if self._current is inst:
                self._current = None
                self._retiring.add(inst)

        with suppress(Exception):
            browser.on("disconnected", on_disconnected)
        return inst

    async def _dispose_raw(self, browser: Any, playwright: Any, *, force: bool = False) -> None:
        clean = True
        if browser is not None:
            if not await _run_cleanup(browser.close(), timeout=3.0):
                clean = False
        if playwright is not None:
            if not await _run_cleanup(playwright.stop(), timeout=5.0):
                clean = False
            _close_driver_transport(playwright, force=force or not clean)

    async def _dispose_instance(self, inst: _BrowserInstance, *, force: bool = False) -> None:
        if inst.closing:
            return
        inst.closing = True
        self._retiring.discard(inst)
        await self._dispose_raw(inst.browser, inst.playwright, force=force or inst.disconnected)

    async def _acquire_instance(self) -> _BrowserInstance:
        async with self._lock:
            inst = self._current
            if inst is not None:
                connected = False
                if not inst.disconnected and not inst.retired:
                    with suppress(Exception):
                        connected = bool(inst.browser.is_connected())
                if not connected or inst.renders_started >= self._max_renders_per_browser:
                    inst.retired = True
                    if not connected:
                        inst.disconnected = True
                        inst.disconnect_event.set()
                    self._current = None
                    if inst.active_renders == 0:
                        await self._dispose_instance(inst, force=inst.disconnected)
                    else:
                        self._retiring.add(inst)
                    inst = None
            if inst is None:
                inst = await self._launch_instance()
                self._current = inst
            inst.renders_started += 1
            inst.active_renders += 1
        return inst

    async def _release_instance(self, inst: _BrowserInstance, *, broken: bool = False) -> None:
        should_close = False
        async with self._lock:
            inst.active_renders = max(0, inst.active_renders - 1)
            if broken:
                inst.disconnected = True
                inst.retired = True
                inst.disconnect_event.set()
                if self._current is inst:
                    self._current = None
                self._retiring.add(inst)
            if (inst.retired or inst.disconnected) and inst.active_renders == 0:
                should_close = True
        if should_close:
            await self._dispose_instance(inst, force=inst.disconnected)

    async def reset(self) -> None:
        """Retire and tear down the current browser instance (e.g., after a hard hang)."""
        async with self._lock:
            inst, self._current = self._current, None
            if inst is not None:
                inst.disconnected = True
                inst.retired = True
                inst.disconnect_event.set()
                self._retiring.add(inst)
            idle = [item for item in list(self._retiring) if item.active_renders == 0]
        for item in idle:
            await self._dispose_instance(item, force=True)

    async def close(self) -> None:
        async with self._lock:
            instances: list[_BrowserInstance] = []
            if self._current is not None:
                self._current.retired = True
                instances.append(self._current)
                self._current = None
            instances.extend(self._retiring)
            self._retiring.clear()
        for inst in instances:
            await self._dispose_instance(inst, force=inst.disconnected)

    async def version(self) -> str:
        inst = await self._acquire_instance()
        try:
            return str(inst.browser.version)
        finally:
            await self._release_instance(inst)

    async def _wait_for_settle(
        self, page, gate: RenderGate, limits: RenderLimits, *,
        inflight: dict[int, tuple[float, tuple[str, str, str] | None]],
        polling_endpoints: set[tuple[str, str, str]],
        soft_deadline: float, max_wait: float, pending_until=None,
    ) -> tuple[bool, str, int, str]:
        """Wait for DOM quietness, tracked in-flight requests, and loading indicators to clear."""
        started = time.monotonic()
        settle_cap = quiet_cap = min(soft_deadline, started + max(0.05, max_wait))
        min_wait = min(limits.min_settle_seconds, max(0.0, max_wait * 0.5))
        quiet_needed = min(limits.quiet_seconds, max(0.05, max_wait * 0.7))
        long_poll_age = min(limits.long_poll_seconds, max(0.5, max_wait * 0.6))

        last_text_len: int | None = None
        last_mutations: int | None = None
        last_timers = 0
        last_change_at = started
        last_url = ""
        last_loading: str | None = None
        popups_seen = 0

        while True:
            now = time.monotonic()
            if gate.stop_reason:
                return False, "limit_stopped", popups_seen, last_url
            # Only an outstanding request can extend the short post-action DOM wait.
            if pending_until:
                until = pending_until(started)
                if until > now:
                    quiet_cap = max(quiet_cap, now + 0.25)
                settle_cap = min(soft_deadline, max(quiet_cap, until))
            if now >= settle_cap:
                if now >= soft_deadline:
                    return False, "deadline", popups_seen, last_url
                if last_loading:
                    return False, "loading_indicator", popups_seen, last_url
                if _active_inflight_count(inflight, polling_endpoints, now, long_poll_age) > 0:
                    return False, "in_flight_requests", popups_seen, last_url
                return False, "settle_timeout", popups_seen, last_url

            probe_timeout = max(0.1, min(1.5, settle_cap - now))
            should_check_loading = (
                last_text_len is None
                or (now - started >= min_wait and now - last_change_at >= quiet_needed * 0.8)
                or now >= settle_cap - 0.25
            )
            try:
                snap = await asyncio.wait_for(
                    page.evaluate(_SETTLE_PROBE_JS, {"checkLoading": should_check_loading}),
                    timeout=probe_timeout,
                )
            except TimeoutError:
                # A busy page, or one moving to its next address. Ask again while time is left.
                last_change_at = time.monotonic()
                if pending_until or last_change_at < min(settle_cap, soft_deadline):
                    continue
                return False, "deadline" if last_change_at >= soft_deadline else "settle_timeout", popups_seen, last_url
            except Exception as exc:
                if _page_is_gone(exc):
                    raise
                # Navigation or document.write destroyed the execution context; wait briefly and retry.
                with suppress(Exception):
                    await asyncio.wait_for(page.wait_for_load_state("domcontentloaded"), timeout=min(0.5, probe_timeout))
                last_change_at = time.monotonic()
                await asyncio.sleep(0.08)
                continue

            if isinstance(snap, dict):
                popups_seen = max(popups_seen, int(snap.get("popups", 0) or 0))
                cur_url = str(snap.get("url") or "")
                text_len = int(snap.get("textLen", 0) or 0)
                mutations = int(snap.get("mutations", 0) or 0)
                last_loading = snap.get("loadingReason")
                now = time.monotonic()

                if snap.get("reinstalled") or (last_url and cur_url and not same_document(last_url, cur_url)):
                    last_change_at = now
                last_url = cur_url
                timers = int(snap.get("timers", 0) or 0)
                # A timer that just ran may have started a request that is not visible yet.
                changed = (last_text_len is None or text_len != last_text_len or mutations != last_mutations
                           or timers < last_timers)
                last_timers = timers
                if changed:
                    last_text_len = text_len
                    last_mutations = mutations
                    last_change_at = now

                active_requests = _active_inflight_count(inflight, polling_endpoints, now, long_poll_age)
                active_requests += timers
                elapsed = now - started
                quiet_for = now - last_change_at
                if (elapsed >= min_wait and quiet_for >= quiet_needed
                        and active_requests == 0 and not last_loading):
                    if not should_check_loading:
                        # Re-probe with spinner/skeleton detection before declaring settled.
                        with suppress(Exception):
                            check = await asyncio.wait_for(
                                page.evaluate(_SETTLE_PROBE_JS, {"checkLoading": True}),
                                timeout=max(0.1, min(1.0, settle_cap - time.monotonic())),
                            )
                            if isinstance(check, dict):
                                last_loading = check.get("loadingReason")
                    if not last_loading and (not pending_until or pending_until(started) <= time.monotonic()):
                        return True, "quiet", popups_seen, last_url

            # Probe when the quiet interval ends instead of adding another polling interval.
            now = time.monotonic()
            quiet_at = max(started + min_wait, last_change_at + quiet_needed)
            pause = min(0.12, quiet_at - now) if quiet_at > now else 0.12
            sleep_for = max(0.02, min(pause, settle_cap - now))
            stopper = asyncio.ensure_future(gate.stopped.wait())
            sleeper = asyncio.ensure_future(asyncio.sleep(sleep_for))
            try:
                await asyncio.wait({stopper, sleeper}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                stopper.cancel()
                sleeper.cancel()

    async def _wait_for_selector(
        self, page, selector: str, gate: RenderGate, soft_deadline: float,
    ) -> tuple[bool, str | None]:
        """Wait for a CSS selector within the overall deadline. Never raises on absence."""
        remaining = soft_deadline - time.monotonic()
        if remaining <= 0.05:
            return False, "deadline"
        # Validate CSS syntax first so malformed selectors fail soft with a distinct code.
        try:
            exists = await asyncio.wait_for(
                page.evaluate(
                    "(sel) => { try { return !!document.querySelector(sel); } "
                    "catch (e) { if (e && e.name === 'SyntaxError') return 'SYNTAX'; return false; } }",
                    selector,
                ),
                timeout=min(1.5, remaining),
            )
        except Exception:
            exists = False
        if exists == "SYNTAX":
            return False, "invalid_selector"
        if exists is True:
            return True, None
        remaining = soft_deadline - time.monotonic()
        if remaining <= 0.05 or gate.stop_reason:
            return False, "deadline" if not gate.stop_reason else "limit_stopped"
        waiter = asyncio.ensure_future(_quietly(page.wait_for_selector(
            selector, state="attached", timeout=remaining * 1000)))
        stopper = asyncio.ensure_future(gate.stopped.wait())
        try:
            done, _ = await asyncio.wait({waiter, stopper}, return_when=asyncio.FIRST_COMPLETED)
            if waiter in done and waiter.result() is True:
                return True, None
            return False, "limit_stopped" if gate.stop_reason else "selector_timeout"
        finally:
            waiter.cancel()
            stopper.cancel()

    async def _bounded_scroll(
        self, page, gate: RenderGate, limits: RenderLimits, soft_deadline: float,
    ) -> bool:
        """Scroll incrementally to trigger lazy loaders, return to top, preserve virtualized rows."""
        remaining = soft_deadline - time.monotonic()
        if remaining < 0.25 or gate.stop_reason:
            return False
        scroll_deadline = min(soft_deadline, time.monotonic() + limits.scroll_seconds)
        start_url = ""
        try:
            metrics = await asyncio.wait_for(
                page.evaluate(
                    "() => ({ y: window.scrollY, vh: window.innerHeight || 800, "
                    "sh: Math.max(document.documentElement.scrollHeight || 0, "
                    "document.body ? document.body.scrollHeight : 0), url: location.href })"
                ),
                timeout=min(1.5, remaining),
            )
            start_url = str(metrics.get("url") or "")
        except Exception:
            return False

        if metrics["sh"] > limits.max_scroll_height:
            gate.limits_hit.add("scroll_height")
            return False
        if metrics["sh"] <= metrics["vh"] + 5:
            return False

        snapshot = None
        with suppress(Exception):
            snapshot = await asyncio.wait_for(
                page.evaluate(
                    _SNAPSHOT_INITIAL_JS,
                    {"maxBlocks": _MAX_PRESERVED_BLOCKS, "maxBytes": _MAX_PRESERVED_BYTES},
                ),
                timeout=min(1.5, max(0.2, scroll_deadline - time.monotonic())),
            )

        scrolled = False
        cur_height = int(metrics["sh"])
        vh = max(1, int(metrics["vh"]))
        cur_y = int(metrics["y"])
        hit_bottom_stable = False

        for step in range(limits.max_scroll_steps):
            if gate.stop_reason:
                break
            if time.monotonic() >= scroll_deadline:
                gate.limits_hit.add("scroll_time")
                break
            step_px = max(int(vh * 0.85), 400)
            target_y = min(cur_y + step_px, cur_height)
            try:
                pos = await asyncio.wait_for(
                    page.evaluate(
                        "(y) => { window.scrollTo({ top: y, behavior: 'instant' }); "
                        "return { y: window.scrollY, vh: window.innerHeight || 800, "
                        "sh: Math.max(document.documentElement.scrollHeight || 0, "
                        "document.body ? document.body.scrollHeight : 0), url: location.href }; }",
                        target_y,
                    ),
                    timeout=min(1.5, max(0.2, scroll_deadline - time.monotonic())),
                )
            except Exception:
                break
            if start_url and pos.get("url") and not same_document(start_url, str(pos["url"])):
                break
            new_y = int(pos["y"])
            if new_y > 0:
                scrolled = True
            prev_height = cur_height
            cur_height = int(pos["sh"])
            vh = max(1, int(pos["vh"]))
            cur_y = new_y
            if cur_height > limits.max_scroll_height:
                gate.limits_hit.add("scroll_height")
                break

            pause = min(limits.scroll_step_pause_seconds, max(0.02, scroll_deadline - time.monotonic()))
            await asyncio.sleep(pause)

            try:
                after = await asyncio.wait_for(
                    page.evaluate(
                        "() => ({ y: window.scrollY, vh: window.innerHeight || 800, "
                        "sh: Math.max(document.documentElement.scrollHeight || 0, "
                        "document.body ? document.body.scrollHeight : 0) })"
                    ),
                    timeout=min(1.0, max(0.15, scroll_deadline - time.monotonic())),
                )
            except Exception:
                break
            after_height = int(after["sh"])
            grew = after_height > cur_height or cur_height > prev_height
            cur_height = after_height
            cur_y = int(after["y"])
            if cur_height > limits.max_scroll_height:
                gate.limits_hit.add("scroll_height")
                break
            if cur_y + vh >= cur_height - 5 and not grew:
                hit_bottom_stable = True
                break
            if step == limits.max_scroll_steps - 1 and (grew or cur_y + vh < cur_height - 5):
                gate.limits_hit.add("scroll_steps")
        else:
            if not hit_bottom_stable and not gate.stop_reason:
                gate.limits_hit.add("scroll_steps")

        # Return to top before final settle and serialization.
        if scrolled:
            with suppress(Exception):
                await asyncio.wait_for(
                    page.evaluate("() => window.scrollTo({ top: 0, behavior: 'instant' })"),
                    timeout=min(1.0, max(0.15, soft_deadline - time.monotonic())),
                )
            await asyncio.sleep(0.08)

        # Keep snapshot restoration helper saved on the caller via attribute so it runs after re-settle.
        page._lrc_initial_snapshot = snapshot if scrolled else None  # type: ignore[attr-defined]
        return scrolled

    async def _serialize_frame_html(
        self, frame, max_bytes: int, soft_deadline: float, *, live=False,
    ) -> tuple[str | None, bool]:
        """Serialize one frame; an oversized one is tried again without scripts and inlined media."""
        if live:
            snap = await asyncio.wait_for(frame.evaluate(_LIVE_DOM_JS, max_bytes),
                                          timeout=min(3.0, max(0.05, soft_deadline - time.monotonic())))
            return snap["html"], snap["tooLarge"]
        html, too_large = await self._serialize_frame_once(frame, max_bytes, soft_deadline)
        remaining = soft_deadline - time.monotonic()
        if not too_large or remaining <= 0.5:
            return html, too_large
        with suppress(Exception):
            await asyncio.wait_for(frame.evaluate(_SLIM_DOM_JS), timeout=min(2.0, remaining / 2))
            return await self._serialize_frame_once(frame, max_bytes, soft_deadline)
        return None, True

    async def _serialize_frame_once(
        self, frame, max_bytes: int, soft_deadline: float,
    ) -> tuple[str | None, bool]:
        """Serialize one frame including open shadow roots; returns (html, too_large)."""
        remaining = soft_deadline - time.monotonic()
        if remaining <= 0.1:
            return None, False
        with suppress(Exception):   # a page that blocks this is still read, only with more noise
            await asyncio.wait_for(frame.evaluate(_MARK_HIDDEN_JS), timeout=min(1.0, remaining / 3))
        remaining = max(0.1, soft_deadline - time.monotonic())
        result = await asyncio.wait_for(
            frame.evaluate(_SERIALIZE_DOM_JS, max_bytes),
            timeout=min(3.0, remaining),
        )
        if isinstance(result, dict):
            if result.get("tooLarge"):
                return None, True
            if result.get("hasShadow"):
                return str(result.get("html") or ""), False
        remaining = soft_deadline - time.monotonic()
        if remaining <= 0.1:
            return None, False
        html = await asyncio.wait_for(frame.content(), timeout=min(3.0, remaining))
        if len(html) > max_bytes:
            return None, True
        return html, False

    async def _capture_frames_and_main(
        self, page, gate: RenderGate, limits: RenderLimits, options: RenderOptions,
        tainted_frames: dict[Any, str], soft_deadline: float, *, handles, live=False,
    ) -> tuple[str, tuple[CapturedFrame, ...], dict[str, int]]:
        """Mark eligible iframes bottom-up so every parent HTML references its captured children."""
        omitted: Counter[str] = Counter()
        if not options.include_frames:
            main_html, too_large = await self._serialize_frame_html(
                page.main_frame, limits.max_html_bytes, soft_deadline, live=live)
            if too_large:
                raise BrowserRenderError("렌더링된 HTML이 크기 한도를 넘습니다.", code="too_large")
            if main_html is None:
                raise BrowserRenderError("렌더링된 DOM을 읽지 못했습니다.", code="browser_error")
            return main_html, (), {}

        # Pass 1 (BFS): discover eligible frames, assign unique indices, set FRAME_ATTRIBUTE.
        # Entries: (index, frame, url, parent_index_or_none, depth, element_handle)
        entries: list[tuple[int, Any, str, int | None, int, Any]] = []
        queue: list[tuple[Any, int | None, int]] = [(page.main_frame, None, 0)]
        next_index = 0

        while queue and time.monotonic() < soft_deadline - 0.15:
            parent_frame, parent_idx, parent_depth = queue.pop(0)
            try:
                children = list(parent_frame.child_frames)
            except Exception:
                continue
            for child in children:
                if time.monotonic() >= soft_deadline - 0.15:
                    omitted["deadline"] += 1
                    break
                depth = parent_depth + 1
                if depth > limits.max_frame_depth:
                    omitted["frame_depth"] += 1
                    gate.limits_hit.add("frame_depth")
                    continue
                if child in tainted_frames:
                    omitted[tainted_frames[child]] += 1
                    continue
                if child.is_detached():
                    continue
                url = str(child.url or "")
                if url.startswith("chrome-error://"):
                    omitted["frame_blocked"] += 1
                    continue
                if len(entries) >= limits.max_frames:
                    omitted["frame_cap"] += 1
                    gate.limits_hit.add("frame_cap")
                    continue
                try:
                    elem = await asyncio.wait_for(child.frame_element(), timeout=1.0)
                    handles.append(elem)
                    meta = await asyncio.wait_for(
                        elem.evaluate(
                            "(el) => { const r = el.getBoundingClientRect(); return {"
                            "name: el.getAttribute('name') || '', "
                            "title: el.getAttribute('title') || '', "
                            "id: el.getAttribute('id') || '', "
                            "cls: typeof el.className === 'string' ? el.className : '', "
                            "srcdoc: el.hasAttribute('srcdoc'), "
                            "w: (el.clientWidth > 0 && el.clientWidth < r.width) ? el.clientWidth : r.width, "
                            "h: (el.clientHeight > 0 && el.clientHeight < r.height) ? el.clientHeight : r.height}; }"
                        ),
                        timeout=1.0,
                    )
                except Exception:
                    omitted["detached"] += 1
                    continue

                is_blank_or_srcdoc = url in {"", "about:blank", "about:srcdoc"} or url.startswith("about:srcdoc")
                if not is_blank_or_srcdoc:
                    scheme = urlsplit(url).scheme.lower()
                    if scheme not in {"http", "https"}:
                        omitted["scheme"] += 1
                        continue
                skip = _skip_frame_reason(
                    "" if is_blank_or_srcdoc else url,
                    name=meta.get("name", ""), title=meta.get("title", ""),
                    element_id=meta.get("id", ""), cls=meta.get("cls", ""),
                    width=meta.get("w"), height=meta.get("h"),
                )
                if skip:
                    omitted[skip] += 1
                    continue
                if not is_blank_or_srcdoc:
                    reason = await gate.check_navigation_target(url, is_main=False, is_subframe=True)
                    if reason:
                        omitted[reason] += 1
                        continue
                else:
                    # Skip empty dummy about:blank iframes unless they carry text or nested frames.
                    try:
                        has_content = await asyncio.wait_for(
                            child.evaluate(
                                "() => !!(document.body && ((document.body.textContent || '').trim().length > 0 "
                                "|| document.body.querySelector('iframe, frame, img, table, article, p')))"
                            ),
                            timeout=1.0,
                        )
                    except Exception:
                        has_content = False
                    if not has_content and not meta.get("srcdoc"):
                        omitted["empty_frame"] += 1
                        continue

                idx = next_index
                next_index += 1
                try:
                    await asyncio.wait_for(
                        elem.evaluate("(el, pair) => el.setAttribute(pair[0], pair[1])", [FRAME_ATTRIBUTE, str(idx)]),
                        timeout=1.0,
                    )
                except Exception:
                    omitted["detached"] += 1
                    continue
                entries.append((idx, child, url or "about:blank", parent_idx, depth, elem))
                queue.append((child, idx, depth))

        # Pass 2 (bottom-up: deepest first): serialize each frame, drop oversized/orphaned frames
        # and remove FRAME_ATTRIBUTE from their parent element BEFORE the parent is serialized.
        captured_by_idx: dict[int, CapturedFrame] = {}
        dropped_indices: set[int] = set()
        total_frame_bytes = 0

        for idx, child, url, parent_idx, _depth, elem in sorted(entries, key=lambda item: item[4], reverse=True):
            try:
                frame_html, too_large = await self._serialize_frame_html(
                    child, limits.max_frame_bytes, soft_deadline, live=live)
            except Exception:
                frame_html, too_large = None, False
                omitted["detached"] += 1
                with suppress(Exception):
                    await asyncio.wait_for(elem.evaluate(f"(el) => el.removeAttribute({FRAME_ATTRIBUTE!r})"), timeout=0.5)
                dropped_indices.add(idx)
                continue
            if too_large or frame_html is None:
                omitted["frame_bytes" if too_large else "deadline"] += 1
                with suppress(Exception):
                    await asyncio.wait_for(elem.evaluate(f"(el) => el.removeAttribute({FRAME_ATTRIBUTE!r})"), timeout=0.5)
                dropped_indices.add(idx)
                continue
            encoded_len = len(frame_html.encode("utf-8", errors="replace"))
            if encoded_len > limits.max_frame_bytes:
                omitted["frame_bytes"] += 1
                with suppress(Exception):
                    await asyncio.wait_for(elem.evaluate(f"(el) => el.removeAttribute({FRAME_ATTRIBUTE!r})"), timeout=0.5)
                dropped_indices.add(idx)
                continue
            if total_frame_bytes + encoded_len > limits.max_total_frame_bytes:
                omitted["total_frame_bytes"] += 1
                with suppress(Exception):
                    await asyncio.wait_for(elem.evaluate(f"(el) => el.removeAttribute({FRAME_ATTRIBUTE!r})"), timeout=0.5)
                dropped_indices.add(idx)
                continue
            total_frame_bytes += encoded_len
            captured_by_idx[idx] = CapturedFrame(index=idx, url=url, html=frame_html, parent=parent_idx)

        # Remove descendants of any dropped parent so no CapturedFrame.parent is orphaned.
        if dropped_indices:
            changed = True
            while changed:
                changed = False
                for idx, item in list(captured_by_idx.items()):
                    if item.parent is not None and item.parent in dropped_indices:
                        dropped_indices.add(idx)
                        del captured_by_idx[idx]
                        changed = True

        # Serialize main document last so every surviving FRAME_ATTRIBUTE is present.
        main_html, too_large = await self._serialize_frame_html(
            page.main_frame, limits.max_html_bytes, soft_deadline, live=live)
        if too_large:
            raise BrowserRenderError("렌더링된 HTML이 크기 한도를 넘습니다.", code="too_large")
        if main_html is None:
            raise BrowserRenderError("렌더링된 DOM을 읽지 못했습니다.", code="browser_error")

        frames = tuple(captured_by_idx[idx] for idx in sorted(captured_by_idx))
        return main_html, frames, dict(omitted)

    async def _capture_screenshot(
        self, page, gate: RenderGate, limits: RenderLimits, mode: str, soft_deadline: float,
        *, action: Action | None = None, handle=None, cdp=None,
    ) -> Screenshot | None:
        remaining = soft_deadline - time.monotonic()
        if remaining < 0.2 or gate.stop_reason:
            return None
        try:
            dims = await asyncio.wait_for(
                page.evaluate(
                    "() => ({ vw: window.innerWidth || 1280, vh: window.innerHeight || 800, "
                    "dh: Math.max(document.documentElement.scrollHeight || 0, "
                    "document.body ? document.body.scrollHeight : 0) })"
                ),
                timeout=min(1.5, remaining),
            )
            vw = max(1, int(dims["vw"]))
            vh = max(1, int(dims["vh"]))
            dh = max(vh, int(dims["dh"]))
        except Exception:
            return None

        full_page = mode == "full"
        fmt = action.format if action and action.format else "png"
        quality = action.quality if action and fmt != "png" else None
        x = y = 0
        height = dh if full_page else vh
        if action and action.clip:
            x, y, vw, height = action.clip
        if handle:
            box = await handle.bounding_box()
            if not box:
                return None
            offset = await page.evaluate("() => [window.scrollX, window.scrollY]")
            x, y = box["x"] + offset[0], box["y"] + offset[1]
            vw, height = box["width"], box["height"]
        vw, height = math.ceil(vw), math.ceil(height)
        if not 0 < vw <= limits.max_screenshot_pixels:
            return None
        capture_h = min(height, limits.max_screenshot_height, limits.max_screenshot_pixels // vw)
        truncated = height > capture_h
        if action and action.clip and truncated:
            return None

        # Wait for fonts and images within a bounded share of the remaining deadline.
        media_wait = min(limits.screenshot_wait_seconds, max(0.05, soft_deadline - time.monotonic() - 0.5))
        if media_wait >= 0.05:
            with suppress(Exception):
                await asyncio.wait_for(
                    page.evaluate(_WAIT_MEDIA_JS, {"timeoutMs": int(media_wait * 1000), "maxHeight": capture_h}),
                    timeout=media_wait + 0.5,
                )

        while capture_h >= 1:
            remaining = soft_deadline - time.monotonic()
            if remaining < 0.15:
                gate.limits_hit.add("deadline")
                return None
            try:
                clip = {"x": max(0, x), "y": max(0, y), "width": vw, "height": capture_h}
                document = full_page or handle is not None or bool(action and action.clip)
                if fmt == "webp":
                    if not document:
                        clip["x"], clip["y"] = await page.evaluate("() => [window.scrollX, window.scrollY]")
                    response = await asyncio.wait_for(cdp.send("Page.captureScreenshot", {
                        "format": fmt, "quality": quality or 80, "clip": {**clip, "scale": 1},
                        "captureBeyondViewport": True,
                    }), timeout=min(4.0, remaining))
                    data = base64.b64decode(response["data"])
                else:
                    data = await asyncio.wait_for(page.screenshot(
                        type=fmt, quality=quality, full_page=document, clip=clip if document or truncated else None,
                        animations="disabled" if not action or action.settle_animations else "allow",
                    ), timeout=min(4.0, remaining))
            except Exception:
                return None
            if len(data) <= limits.max_screenshot_bytes:
                w, h = _png_dimensions(data) or (vw, capture_h)
                if h > limits.max_screenshot_height or w * h > limits.max_screenshot_pixels:
                    return None
                return Screenshot(data, w, h, full_page, truncated, fmt)
            if capture_h <= vh:
                gate.limits_hit.add("screenshot_bytes")
                return None
            capture_h = max(vh, capture_h // 2)
            truncated = True
        return None

    async def render(
        self, url: str, gate: RenderGate, limits: RenderLimits,
        options: RenderOptions | None = None, *, proxy: Mapping[str, str] | None = None,
    ) -> RawRender:
        opts = options or RenderOptions()
        async with self.open_page(gate, limits, opts, proxy=proxy) as tab:
            return await tab.start(url)

    @asynccontextmanager
    async def open_page(self, gate, limits, options, *, proxy, persistent=False):
        inst = await self._acquire_instance()
        started = time.monotonic()
        tab = _GuardedPage(self, inst, gate, limits, options, persistent)
        broken = False
        try:
            await tab.setup(proxy)
            yield tab
        except BrowserRenderError:
            if inst.disconnected:
                broken = True
            raise
        except TimeoutError:
            broken = True
            elapsed = time.monotonic() - started
            if elapsed >= limits.deadline - 0.5:
                raise BrowserRenderError(
                    f"렌더링이 {limits.deadline:g}초 한도를 넘겨 중단했습니다.", code="timeout") from None
            raise BrowserRenderError("브라우저 작업이 제한 시간 안에 끝나지 않았습니다.", code="timeout") from None
        except asyncio.CancelledError:
            raise
        except Exception:
            if inst.disconnected:
                broken = True
                raise BrowserDisconnected("브라우저 연결이 끊어져 렌더링에 실패했습니다.") from None
            raise
        finally:
            for task in list(tab.accounting):
                task.cancel()
            if tab.context is not None:
                if not await _run_cleanup(tab.context.close(), timeout=2.5):
                    broken = True
            await self._release_instance(inst, broken=broken)


class _GuardedPage:
    """One context, one gate, one set of lifetime counters for all visits to this tab."""

    def __init__(self, driver, inst, gate, limits, options, persistent):
        self.driver, self.inst, self.gate = driver, inst, gate
        self.limits, self.options = limits, options
        self.persistent = persistent
        self.interactive = persistent or bool(options.actions)
        self.context = self.page = self.cdp = None
        self.accounting: set[asyncio.Task] = set()
        self.pending_nav_checks: set[asyncio.Task] = set()
        self.inflight = {}
        self.main_requests = set()
        self.action_started = 0.0
        self.polling_endpoints = set()
        self.endpoint_counts = Counter()
        self.tainted_frames = {}
        self.dom_loaded = self.download_started = False
        self.status = None
        self.headers = {}
        self.settled = self.scrolled = False
        self.settle_reason = ""
        self.selector_found = None
        self.last_url = gate.start_url
        self.checkpoint: RawRender | None = None
        self.refused_document = False
        self.abandoned = self.in_actions = False
        self.refused = ""
        self.dialogs: list[str] = []
        self.typed: set[str] = set()
        gate.private = options.sign_in is not None
        self.private: SignedState | None = None
        self.checked_generation = -1
        self.history_changes = 0
        self.reserve = min(1.5, max(0.25, limits.grace_seconds * 0.4)) if limits.deadline > 0.6 else 0.0
        self.soft_deadline = time.monotonic() + max(0.05, limits.deadline - self.reserve)
        self.gone = asyncio.Event()

    def protect(self, raw: RawRender):
        clean = self.private.clean
        # Reject challenges on the original text. Filtering must never hide the reason to stop.
        if detect_challenge(raw.html, raw.status, raw.headers):
            raise BrowserRenderError("봇 확인 화면에서는 작업을 계속하지 않습니다.", code="challenge")
        raw.sign_in = self.private.latest
        raw.headers = {k: v for k, v in raw.headers.items() if k.lower() in {
            "content-length", "content-range", "content-encoding", "content-type", "cf-mitigated"}}
        raw.final_url = clean(raw.final_url)
        raw.html = clean(raw.html)
        raw.frames = tuple(replace(f, url=clean(f.url), html=clean(f.html)) for f in raw.frames)
        if raw.actions:
            raw.actions = replace(
                raw.actions,
                outcomes=tuple(replace(o, detail=clean(o.detail)) for o in raw.actions.outcomes),
                scrapes=tuple(ScrapedState(clean(s.url), _encode_for_extraction(clean(s.html.decode())))
                              for s in raw.actions.scrapes),
            )

    def _check_debug(self):
        if self.options.sign_in is not None and (self.inst.protocol_debug or _protocol_debug()):
            raise BrowserRenderError("프로토콜 디버그 기록을 끈 후 로그인 프로필을 사용해 주세요.", code="browser_error")

    async def refresh_state(self):
        if self.private:
            self._check_debug()
            await asyncio.to_thread(self.private.remember, await self.context.storage_state())

    def redact(self, detail: str) -> str:
        for text in self.typed:
            detail = detail.replace(text, "…")
        return detail

    def track(self, coro):
        task = asyncio.ensure_future(coro)
        self.accounting.add(task)
        task.add_done_callback(self.accounting.discard)
        return task

    async def await_nav_checks(self):
        while self.pending_nav_checks:
            tasks, self.pending_nav_checks = self.pending_nav_checks, set()
            await asyncio.wait_for(asyncio.gather(*tasks), 2)

    def _history(self, frame):
        url = frame.url
        main = frame is self.page.main_frame
        if url in ("about:blank", "about:srcdoc") and not main:
            return

        async def check():
            reason = await self.gate.check_navigation_target(url, is_main=main, is_subframe=not main)
            if reason and not main:
                self.tainted_frames[frame] = reason

        self.history_changes += 1
        if self.history_changes > self.limits.max_decisions:
            self.gate._stop("request_cap")
        elif not self.gate.stop_reason:
            self.pending_nav_checks.add(self.track(check()))

    async def _dialog(self, dialog):
        if self.in_actions and len(self.dialogs) < 5:
            message = dialog.message[:240] if self.options.sign_in is None else "…"
            self.dialogs.append(f"{dialog.type}({message})")
        if dialog.type in ("alert", "beforeunload") or self.gate.allow_writes:
            await dialog.accept()
        else:
            await dialog.dismiss()

    async def setup(self, proxy):
        opts, limits, gate = self.options, self.limits, self.gate
        inst, soft_deadline = self.inst, self.soft_deadline
        width, height = limits.mobile_viewport if opts.mobile else limits.viewport

        context_kwargs: dict[str, Any] = {
            "user_agent": self.driver._user_agent,
            "viewport": {"width": width, "height": height},
            "service_workers": "block",
            "accept_downloads": False,
            "permissions": [],
            "java_script_enabled": True,
            "ignore_https_errors": False,
            "device_scale_factor": 1,
        }
        if opts.mobile:
            context_kwargs["is_mobile"] = True
            context_kwargs["has_touch"] = True
        if proxy is not None:
            context_kwargs["proxy"] = dict(proxy)

        if opts.sign_in is not None:
            self._check_debug()
            self.private = await asyncio.to_thread(SignedState, opts.sign_in)
            context_kwargs["storage_state"] = dict(opts.sign_in)
        track_task = self.track
        tainted_frames, inflight = self.tainted_frames, self.inflight
        polling_endpoints = self.polling_endpoints
        endpoint_counts = self.endpoint_counts
        setup_timeout = min(15.0, max(1.0, soft_deadline - time.monotonic()))
        context = self.context = await asyncio.wait_for(inst.browser.new_context(**context_kwargs), timeout=setup_timeout)
        page = self.page = await asyncio.wait_for(context.new_page(), timeout=setup_timeout)
        await page.add_init_script(_INIT_SCRIPT + (_ACTION_LINKS_JS if self.interactive else ""))

        page.on("dialog", lambda dialog: track_task(_quietly(self._dialog(dialog))))
        if self.interactive:
            page.on("close", lambda _: self.gone.set())
            page.on("crash", lambda _: self.gone.set())
            page.on("framenavigated", self._history)

        def on_popup(popup) -> None:
            if popup is not page:
                gate.record_blocked("popup")
                track_task(_quietly(popup.close(run_before_unload=False)))

        def on_download(download) -> None:
            self.download_started = True
            if self.in_actions:
                self.refused = "refused_navigation"
            gate.record_blocked("download")
            track_task(_quietly(download.cancel()))

        context.on("page", on_popup)
        page.on("download", on_download)

        async def on_route(route) -> None:
            request = route.request
            purpose = (
                request.headers.get("sec-purpose") or request.headers.get("purpose") or ""
            ).lower()
            if "prerender" in purpose:
                gate.record_blocked("prerender")
                with suppress(Exception):
                    await route.abort("blockedbyclient")
                return
            if "prefetch" in purpose:
                gate.record_blocked("prefetch")
                with suppress(Exception):
                    await route.abort("blockedbyclient")
                return
            is_main = False
            is_subframe = False
            frame_depth = 0
            try:
                frame = request.frame
                if frame.page is page and request.is_navigation_request():
                    parent = frame.parent_frame
                    if parent is None:
                        is_main = True
                    else:
                        is_subframe = True
                        cur = parent
                        while cur is not None and frame_depth <= limits.max_frame_depth + 1:
                            frame_depth += 1
                            cur = cur.parent_frame
            except Exception:
                is_main = False
                is_subframe = False
            reason = await gate.decide(RequestInfo(
                url=request.url, resource_type=request.resource_type,
                method=request.method, is_main_navigation=is_main,
                is_subframe=is_subframe, frame_depth=frame_depth,
            ))
            with suppress(Exception):
                if reason is None:
                    await route.continue_()
                else:
                    if is_main:
                        self.refused_document = True
                    if self.in_actions and reason in ("request_cap", "navigation_limit", "frame_cap", "frame_depth"):
                        self.refused = "limit"
                    elif self.in_actions and (reason == "method" or is_main):
                        self.refused = "refused_method" if reason == "method" else "refused_navigation"
                    if is_subframe:
                        tainted_frames[request.frame] = reason
                    await route.abort("blockedbyclient")

        await context.route("**/*", on_route)
        with suppress(Exception):  # Playwright >= 1.48
            await context.route_web_socket(
                "**/*",
                lambda ws: (gate.record_blocked("websocket"), track_task(_quietly(ws.close())))[1],
            )

        def on_request(request) -> None:
            rtype = request.resource_type
            if rtype not in _SETTLE_RESOURCE_TYPES:
                return
            if request.method.upper() in {"HEAD", "OPTIONS"}:
                return
            if request.redirected_from is not None:
                clear_request(request.redirected_from)
            main = False
            if rtype == "document":
                with suppress(Exception):  # A navigation may start before Playwright knows its frame.
                    main = request.frame == page.main_frame
            if not main and _is_poll_or_analytics_url(request.url):
                return
            ep = _normalized_endpoint(request.url)
            if self.dom_loaded and rtype in {"xhr", "fetch"} and ep is not None:
                endpoint_counts[ep] += 1
                if endpoint_counts[ep] >= 2:
                    polling_endpoints.add(ep)
                    return
            key = id(request)
            if main:
                self.main_requests.add(key)
            inflight[key] = (time.monotonic(), ep)

        def clear_request(request) -> None:
            key = id(request)
            self.main_requests.discard(key)
            inflight.pop(key, None)

        def on_response(response) -> None:
            declared = response.headers.get("content-length", "")
            if declared.isdecimal():
                gate.check_declared_size(int(declared))
            ctype = (response.headers.get("content-type") or "").lower()
            if ctype.startswith("text/event-stream"):
                clear_request(response.request)
            req = response.request
            with suppress(Exception):
                is_nav = req.is_navigation_request()
                frame = req.frame
                if is_nav and frame.page is page and frame.parent_frame is None:
                    self.status = response.status
                    self.headers = dict(response.headers)
                # Check 30x redirect targets because Playwright's context.route skips server redirects.
                location = response.headers.get("location")
                if 300 <= response.status < 400 and location:
                    target = urljoin(response.url, location)
                    if is_nav and frame.page is page and frame.parent_frame is None:
                        task = track_task(gate.check_navigation_target(target, is_main=True))
                        self.pending_nav_checks.add(task)
                    elif is_nav and frame.page is page and frame.parent_frame is not None:
                        async def check_sub(f=frame, t=target):
                            sub_reason = await gate.check_navigation_target(t, is_main=False, is_subframe=True)
                            if sub_reason:
                                tainted_frames[f] = sub_reason
                        task = track_task(check_sub())
                        self.pending_nav_checks.add(task)

        async def account(request) -> None:
            sizes = await request.sizes()
            gate.add_response_bytes(int(sizes.get("responseBodySize", 0) or 0))

        # Playwright's response notification is too late to prevent the next hop. Pausing a response means
        # that a refused target is never requested at all.
        cdp = self.cdp = await asyncio.wait_for(context.new_cdp_session(page), timeout=setup_timeout)
        tree = await asyncio.wait_for(cdp.send("Page.getFrameTree"), timeout=setup_timeout)
        main_frame_id = tree["frameTree"]["frame"]["id"]

        async def undeclared_utf8(event) -> dict | None:
            """The same response, labelled UTF-8, if its bytes are UTF-8 and nothing says so (Chromium misreads it)."""
            headers = event.get("responseHeaders") or []
            values = {h["name"].lower(): h["value"] for h in headers}
            ctype, size = values.get("content-type", ""), values.get("content-length", "")
            if (event.get("responseStatusCode") != 200 or "charset" in ctype.lower()
                    or ctype.split(";")[0].strip().lower() not in {"text/html", ""}
                    or not size.isdecimal() or int(size) > 2 * MIB):
                return None
            raw = await cdp.send("Fetch.getResponseBody", {"requestId": event["requestId"]})
            body = base64.b64decode(raw["body"]) if raw.get("base64Encoded") else raw["body"].encode()
            if b"charset" in body[:4096].lower() or body[:2] in {b"\xff\xfe", b"\xfe\xff"} or body.isascii():
                return None
            try:
                body.decode("utf-8")
            except UnicodeDecodeError:
                return None
            skip = {"content-type", "content-length", "content-encoding", "transfer-encoding"}
            return {"responseHeaders": [h for h in headers if h["name"].lower() not in skip] + [
                        {"name": "Content-Type", "value": "text/html; charset=utf-8"}],
                    "body": base64.b64encode(body).decode()}

        async def guard_redirect(event) -> None:
            reason = None
            document = event["resourceType"] == "Document"
            if 300 <= int(event.get("responseStatusCode") or 0) < 400:
                location = next((h["value"] for h in event.get("responseHeaders", [])
                                 if h["name"].lower() == "location"), "")
                if location:
                    is_main = document and event.get("frameId") == main_frame_id
                    reason = "invalid_url"
                    with suppress(Exception):
                        request = event["request"]
                        target = urljoin(request["url"], location.replace(chr(92), "/"))
                        status, method = event["responseStatusCode"], request["method"]
                        if status == 303 or (status in (301, 302) and method == "POST"):
                            method = "GET"
                        if not gate.permits_method(method, target):
                            gate.record_blocked("method")
                            reason = "method"
                            self.refused = "refused_method"
                        elif document:
                            reason = await gate.check_navigation_target(target, is_main=is_main, is_subframe=not is_main)
                        else:
                            reason = await gate.decide(RequestInfo(target, method=method))
                    if is_main and reason:
                        self.refused_document = True
                        self.refused = self.refused or "refused_navigation"
            corrected = None
            if reason is None and document:
                with suppress(Exception):
                    corrected = await undeclared_utf8(event)
            with suppress(Exception):   # the page may be gone by now
                if reason:
                    await cdp.send("Fetch.failRequest", {
                        "requestId": event["requestId"], "errorReason": "BlockedByClient"})
                elif corrected:
                    await cdp.send("Fetch.fulfillRequest", {
                        "requestId": event["requestId"], "responseCode": 200, **corrected})
                else:
                    await cdp.send("Fetch.continueRequest", {"requestId": event["requestId"]})

        cdp.on("Fetch.requestPaused", lambda event: track_task(guard_redirect(event)))
        await asyncio.wait_for(cdp.send("Fetch.enable", {"patterns": [
            {"urlPattern": "*", "requestStage": "Response",
             **({} if self.interactive or gate.robots_for_all else {"resourceType": "Document"})}]}),
            timeout=setup_timeout)

        context.on("request", on_request)
        context.on("response", on_response)
        context.on("requestfailed", clear_request)
        context.on(
            "requestfinished",
            lambda request: (clear_request(request), track_task(_quietly(account(request))))[1],
        )


    async def start(self, url):
        # Persistent tabs are opened by a session holding the caller's original URL.
        await self.navigate(self.gate.start_url if self.persistent else url)
        opts = self.options
        actions = None
        if opts.actions:
            actions = await self.act(opts.actions, {}, opts.allow_writes, self.limits.actions_seconds)
        return await self.capture(actions)

    async def navigate(self, url):
        from playwright.async_api import Error as PlaywrightError
        from playwright.async_api import TimeoutError as PlaywrightTimeout

        page, gate, limits, inst = self.page, self.gate, self.limits, self.inst
        soft_deadline, opts = self.soft_deadline, self.options
        # Start racing against browser disconnect so affected renders fail fast.
        goto_budget = min(limits.navigation_seconds, max(0.2, soft_deadline - time.monotonic()))
        goto_task = asyncio.ensure_future(
            page.goto(url, wait_until="domcontentloaded", timeout=goto_budget * 1000))
        disc_task = asyncio.ensure_future(inst.disconnect_event.wait())
        goto_timed_out = False
        response = None
        try:
            done, _ = await asyncio.wait({goto_task, disc_task}, return_when=asyncio.FIRST_COMPLETED)
            if disc_task in done and inst.disconnected:
                goto_task.cancel()
                raise BrowserDisconnected("브라우저 연결이 끊어져 렌더링에 실패했습니다.")
            response = goto_task.result()
        except PlaywrightTimeout:
            goto_timed_out = True
        except PlaywrightError as exc:
            if gate.main_block:
                raise _refused_navigation(gate) from exc
            if self.download_started or _is_download_start(exc):
                raise BrowserRenderError("다운로드 응답은 렌더링하지 않습니다.", code="browser_error") from exc
            if inst.disconnected:
                raise BrowserDisconnected("브라우저 연결이 끊어져 렌더링에 실패했습니다.") from exc
            raise BrowserRenderError("브라우저가 페이지를 열지 못했습니다.", code="browser_error") from exc
        finally:
            disc_task.cancel()
            if not goto_task.done():
                goto_task.cancel()

        self.dom_loaded = True
        await self.await_nav_checks()
        if gate.main_block:
            raise _refused_navigation(gate)
        if self.download_started:
            raise BrowserRenderError("다운로드 응답은 렌더링하지 않습니다.", code="browser_error")

        if response is not None and self.status is None:
            self.status = response.status
            self.headers = dict(response.headers)
        if goto_timed_out:
            cur_url = str(page.url or "")
            usable = False
            if cur_url.startswith(("http://", "https://")):
                with suppress(Exception):
                    text_len = await asyncio.wait_for(
                        page.evaluate("() => document.body ? (document.body.textContent || '').trim().length : 0"),
                        timeout=min(1.0, max(0.15, soft_deadline - time.monotonic())),
                    )
                    usable = int(text_len or 0) > 0
            if not usable:
                raise BrowserRenderError(
                    f"페이지가 {limits.navigation_seconds:g}초 안에 열리지 않았습니다.", code="timeout")
            gate.limits_hit.add("deadline")
            self.settle_reason = "deadline"
            self.selector_found = False if opts.wait_for_selector else None
            self.last_url = cur_url
            return

        await self.settle()
        await self.await_nav_checks()
        if gate.main_block:
            raise _refused_navigation(gate)

        # A scripted move may have just started the next document: do not save its empty shell.
        if not self.settled and not gate.stop_reason and (left := soft_deadline - time.monotonic()) > 0.3:
            with suppress(PlaywrightError, TimeoutError):
                await asyncio.wait_for(
                    page.wait_for_load_state("domcontentloaded"), timeout=min(5.0, left - 0.2))

        # Optional bounded scrolling for lazy content, followed by a brief re-settle.
        if opts.scroll and not gate.stop_reason and time.monotonic() < soft_deadline - 0.3:
            self.scrolled = await self.driver._bounded_scroll(page, gate, limits, soft_deadline)
            if self.scrolled and not gate.stop_reason and time.monotonic() < soft_deadline - 0.15:
                await self.settle(resettle=True)
            snapshot = getattr(page, "_lrc_initial_snapshot", None)
            if snapshot:
                with suppress(Exception):
                    await asyncio.wait_for(
                        page.evaluate(_RESTORE_INITIAL_JS, snapshot),
                        timeout=min(1.5, max(0.2, soft_deadline - time.monotonic())),
                    )

        # Optional selector wait inside the same overall deadline.
        if opts.wait_for_selector is not None:
            self.selector_found, sel_reason = await self.driver._wait_for_selector(
                page, opts.wait_for_selector, gate, soft_deadline)
            if not self.selector_found and sel_reason:
                self.settled = False
                self.settle_reason = sel_reason

        # Optional extra fixed wait inside the same overall deadline.
        if opts.wait_ms > 0:
            left = soft_deadline - time.monotonic()
            target_wait = opts.wait_ms / 1000.0
            if left <= 0.02:
                self.settled = False
                self.settle_reason = "deadline"
            else:
                actual_wait = min(target_wait, left)
                stopper = asyncio.ensure_future(gate.stopped.wait())
                disconnect = asyncio.ensure_future(inst.disconnect_event.wait())
                sleeper = asyncio.ensure_future(asyncio.sleep(actual_wait))
                try:
                    done, _ = await asyncio.wait(
                        {stopper, disconnect, sleeper}, return_when=asyncio.FIRST_COMPLETED)
                    if disconnect in done and inst.disconnected:
                        raise BrowserDisconnected("브라우저 연결이 끊어져 렌더링에 실패했습니다.")
                    if target_wait > left or stopper in done:
                        self.settled = False
                        self.settle_reason = "limit_stopped" if gate.stop_reason else "deadline"
                finally:
                    stopper.cancel()
                    disconnect.cancel()
                    sleeper.cancel()

        await self.await_nav_checks()
        self.last_url = await self.checked_url()

    def _pending_until(self, started):
        if self.main_requests:
            return started + 10
        if any(start >= self.action_started and endpoint not in self.polling_endpoints
               for start, endpoint in self.inflight.values()):
            return started + 4
        return 0

    async def settle(self, *, after_action=False, resettle=False):
        limits = self.limits
        deadline = self.soft_deadline
        if after_action:
            limits = replace(limits, quiet_seconds=min(0.1, limits.quiet_seconds), min_settle_seconds=0.08)
            deadline = time.monotonic() + 10
            # Leave time in the 1.5 s DOM budget for the final probe and action check.
            budget = min(limits.settle_seconds, 1.35)
        else:
            budget = min(limits.settle_seconds, 3 if resettle else limits.settle_seconds,
                         max(0.05, deadline - time.monotonic()))
        wait = self.driver._wait_for_settle(
            self.page, self.gate, limits, inflight=self.inflight, polling_endpoints=self.polling_endpoints,
            soft_deadline=deadline, max_wait=budget, pending_until=self._pending_until if after_action else None)
        if after_action:
            task = asyncio.create_task(wait)
            watchers = [asyncio.create_task(event.wait()) for event in (self.gate.stopped, self.gone)]
            try:
                await asyncio.wait([task, *watchers], return_when=asyncio.FIRST_COMPLETED)
                if self.gone.is_set():
                    self.refused = self.refused or "refused_navigation"
                    return
                if self.gate.stop_reason:
                    return
                settled, reason, popups, _ = await task
                if self.main_requests:
                    raise TimeoutError
            finally:
                if self.main_requests or self.gone.is_set():
                    self.abandoned = True
                for pending in [task, *watchers]:
                    pending.cancel()
                await asyncio.gather(task, *watchers, return_exceptions=True)
        else:
            settled, reason, popups, _ = await wait
        if not resettle or not settled:
            self.settled, self.settle_reason = settled, reason
        if popups > self.gate.blocked["popup"]:
            self.gate.record_blocked("popup", popups - self.gate.blocked["popup"])

    async def checked_url(self):
        gate = self.gate
        final_url = self.page.url
        reason = await gate.check_navigation_target(final_url, is_main=True)
        if reason or gate.main_block:
            raise _refused_navigation(gate, reason)
        return final_url

    async def check(self, *, checkpoint=False):
        await self.await_nav_checks()
        if self.refused:
            return self.refused
        try:
            url = await self.checked_url()
        except BrowserRenderError:
            return "refused_navigation"
        if self.gate.stop_reason:
            return "limit"

        # Capture the approved document before dispatch. A blocked navigation can replace it
        # with chrome-error:// and going back or reloading might submit the form again.
        generation = self.history_changes
        if checkpoint:
            await self.refresh_state()
        html = await self.page.main_frame.evaluate(_LIVE_DOM_JS, self.limits.max_html_bytes)
        if html["tooLarge"]:
            return "limit"
        if self.history_changes != generation or self.page.url != url:
            return "refused_navigation"
        text = html["html"]
        if detect_challenge(text, self.status, self.headers):
            self.last_url = url
            return "challenge"
        if self.status and self.status >= 400:
            return "refused_navigation"
        self.last_url = url
        if html.get("blockedField"):
            return "refused_field"
        if checkpoint:
            self.endpoint_counts.clear()
            self.action_started = time.monotonic()
            self.checked_generation = generation
            self.checkpoint = RawRender(text, url, self.status, self.headers, settled=False,
                                        selector_found=self.selector_found, scrolled=self.scrolled)
        return ""

    async def challenge(self, frame):
        html = await frame.evaluate(_LIVE_DOM_JS, self.limits.max_frame_bytes)
        if html["tooLarge"]:
            return "limit"
        return "challenge" if detect_challenge(html["html"], None, {}) else ""

    async def act(self, actions, refs, allow_writes, seconds):
        start = time.monotonic()
        self._check_debug()
        self.in_actions = True
        self.checkpoint = None
        self.refused_document = False
        self.refused = ""
        try:
            return await run_actions(self, actions, refs=refs, allow_writes=allow_writes, seconds=seconds)
        finally:
            self.in_actions = False
            self.soft_deadline += time.monotonic() - start

    async def scrape(self):
        from .page_actions import _Failure

        html, too_large = await self.driver._serialize_frame_html(
            self.page.main_frame, self.limits.max_html_bytes, time.monotonic() + 4, live=True)
        # Keep signed snapshots as UTF-8 until we know the final storage values.
        data = (html or "").encode() if self.private else _encode_for_extraction(html or "")
        if too_large or html is None or len(data) > self.limits.max_html_bytes:
            raise _Failure("limit")
        return ScrapedState(self.page.url, data)

    async def capture(self, actions):
        self._check_debug()
        raw = await self._capture(actions)
        self.checkpoint = None
        if self.private:
            await self.refresh_state()
            await asyncio.to_thread(self.protect, raw)
        return raw

    async def _capture(self, actions):
        opts, limits, gate, page = self.options, self.limits, self.gate, self.page
        reason = actions.outcomes[-1].problem if actions and actions.outcomes else ""
        left_page = self.refused_document or gate.main_block or page.url != self.last_url
        if self.abandoned or reason == "challenge" or (reason and left_page):
            self.abandoned = True
            if reason in ("refused_navigation", "refused_method") and self.checkpoint:
                gate.recovered = replace(self.checkpoint, actions=actions, settle_reason=reason)
                return gate.recovered
            return RawRender("", self.last_url, settled=False, settle_reason=reason, actions=actions,
                             sign_in=opts.sign_in, selector_found=self.selector_found, scrolled=self.scrolled)
        if self.interactive:
            self.last_url = await self.checked_url()
        soft_deadline = self.soft_deadline
        if not self.settled and self.settle_reason == "deadline":
            gate.limits_hit.add("deadline")

        # Optional screenshot (captures after DOM settles, images/fonts allowed for this render).
        screenshot: Screenshot | None = None
        if opts.screenshot is not None and not gate.stop_reason:
            if not self.private:
                screenshot = await self.driver._capture_screenshot(
                    page, gate, limits, opts.screenshot, soft_deadline)
            else:
                gate.record_blocked("private_state")

        capture_deadline = max(soft_deadline, time.monotonic() + 0.1) + max(0.2, self.reserve)
        async with temporary_handles() as handles:
            html, frames, frames_omitted = await self.driver._capture_frames_and_main(
                page, gate, limits, opts, self.tainted_frames, capture_deadline, handles=handles, live=self.persistent)
        if self.interactive:
            await self.await_nav_checks()
            self.last_url = await self.checked_url()
        return RawRender(actions=actions,
            html=html, final_url=self.last_url, status=self.status, headers=self.headers,
            settled=self.settled, frames=frames, screenshot=screenshot,
            settle_reason=self.settle_reason, selector_found=self.selector_found,
            frames_omitted=frames_omitted, scrolled=self.scrolled,
        )


def _active_inflight_count(
    inflight: dict[int, tuple[float, tuple[str, str, str] | None]],
    polling_endpoints: set[tuple[str, str, str]],
    now: float,
    long_poll_age: float,
) -> int:
    count = 0
    for started_at, endpoint in inflight.values():
        if endpoint is not None and endpoint in polling_endpoints:
            continue
        if now - started_at >= long_poll_age:
            continue
        count += 1
    return count


def _driver_accepts_kwargs(driver: BrowserDriver) -> tuple[bool, bool]:
    """Return (accepts_options, accepts_proxy) for compatibility with legacy 3-arg test fakes."""
    try:
        sig = inspect.signature(driver.render)
    except (TypeError, ValueError):
        return True, True
    params = sig.parameters
    has_var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
    has_options = has_var_kw or "options" in params
    has_proxy = has_var_kw or "proxy" in params
    return has_options, has_proxy


class BrowserRenderer:
    """Bounded concurrent, lazily started renderer owned by one `CrawlerService`.

    When an `Egress` is supplied, one session is opened per render and closed in every outcome.
    The caller retains ownership of the `Egress` instance itself.
    """

    def __init__(
        self, settings: Settings, fetcher, *,
        driver_factory: Callable[[], BrowserDriver] | None = None,
        limits: RenderLimits | None = None,
        egress: Egress | None = None,
        concurrency: int = 3,
        max_renders_per_browser: int = 50,
    ):
        if type(concurrency) is not int or not _MIN_CONCURRENCY <= concurrency <= _MAX_CONCURRENCY:
            raise ValueError(f"concurrency must be an integer from {_MIN_CONCURRENCY} to {_MAX_CONCURRENCY}.")
        if type(max_renders_per_browser) is not int or not (
                _MIN_RENDERS_PER_BROWSER <= max_renders_per_browser <= _MAX_RENDERS_PER_BROWSER):
            raise ValueError(
                f"max_renders_per_browser must be an integer from "
                f"{_MIN_RENDERS_PER_BROWSER} to {_MAX_RENDERS_PER_BROWSER}."
            )
        self.settings = settings
        self.fetcher = fetcher
        self.enabled = bool(settings.browser)
        self.limits = limits or RenderLimits(max_html_bytes=settings.max_download_bytes)
        self._egress = egress
        self._concurrency = concurrency
        self._max_renders_per_browser = max_renders_per_browser
        self._driver_factory = driver_factory or (
            lambda: PlaywrightDriver(
                executable_path=settings.browser_executable or None,
                max_renders_per_browser=max_renders_per_browser,
                user_agent=getattr(fetcher, "user_agent", USER_AGENT),
            )
        )
        self._driver: BrowserDriver | None = None
        self._sem = asyncio.Semaphore(concurrency)
        self._hosts: OrderedDict[str, tuple[asyncio.Lock, float]] = OrderedDict()
        self._active_tasks: set[asyncio.Task] = set()
        self._closed = False
        self._close_task: asyncio.Task | None = None

    def require_enabled(self) -> None:
        if not self.enabled:
            raise BrowserUnavailable(DISABLED_MESSAGE)

    def _get_driver(self) -> BrowserDriver:
        if self._driver is None:
            self._driver = self._driver_factory()
        return self._driver

    async def _pace_host(self, url: str) -> None:
        interval = getattr(self.fetcher, "interval", 0.0)
        if not isinstance(interval, (int, float)) or interval <= 0:
            return
        host = (urlsplit(url).hostname or "").lower()
        if not host:
            return
        if host in self._hosts:
            self._hosts.move_to_end(host)
            lock, next_at = self._hosts[host]
        else:
            if len(self._hosts) >= _MAX_TRACKED_HOSTS:
                now = time.monotonic()
                for key, (existing_lock, ts) in list(self._hosts.items()):
                    if not existing_lock.locked() and ts <= now:
                        del self._hosts[key]
                        break
            lock, next_at = asyncio.Lock(), 0.0
            self._hosts[host] = (lock, next_at)
        async with lock:
            _, next_at = self._hosts[host]
            wait = max(0.0, next_at - time.monotonic())
            if wait > 0:
                target = time.monotonic() + wait
                while (left := target - time.monotonic()) > 0:
                    await asyncio.sleep(left)
            self._hosts[host] = (lock, time.monotonic() + float(interval))

    async def _open_egress_session(self, max_total_bytes: int) -> tuple[EgressSession, dict[str, str]]:
        assert self._egress is not None
        try:
            session = await self._egress.open_session(max_total_bytes=max_total_bytes)
        except Exception as exc:
            raise BrowserRenderError(
                f"브라우저 프록시 세션을 열지 못했습니다({type(exc).__name__}).", code="browser_error") from None
        server = getattr(session, "server", "")
        if not isinstance(server, str) or not server.startswith(("http://", "https://")):
            await _run_cleanup(session.aclose(), timeout=5.0)
            raise BrowserRenderError("브라우저 프록시 주소가 올바르지 않습니다.", code="browser_error")
        proxy = {
            "server": server,
            "username": str(getattr(session, "username", "")),
            "password": str(getattr(session, "password", "")),
            "bypass": "<-loopback>",
        }
        return session, proxy

    async def render(self, url: str, options: RenderOptions | None = None, *,
                     policy: RequestPolicy | None = None) -> RenderedPage:
        """Render one public page. ValueError subclasses carry caller-safe messages.

        `policy` holds for every navigation of the page, also for those that the browser starts in its own tasks.
        """
        self.require_enabled()
        if self._closed:
            raise BrowserUnavailable("브라우저 렌더러가 닫혀 있습니다.")
        if options is None:
            opts = RenderOptions()
        elif isinstance(options, RenderOptions):
            opts = options
        else:
            raise TypeError("options must be a RenderOptions instance or None.")

        clean = normalize_url(url)
        check_robots = self.fetcher.check_robots if policy is None else partial(self.fetcher.check_robots, policy=policy)
        task = asyncio.current_task()
        if task is not None:
            self._active_tasks.add(task)
        try:
            try:
                return await self._render_one(clean, opts, check_robots)
            except BrowserDisconnected:
                if opts.actions:
                    raise  # An action may already have submitted data.
                # Usually another page hung or crashed the shared browser. Read once more in a new one.
                return await self._render_one(clean, opts, check_robots)
        finally:
            if task is not None:
                self._active_tasks.discard(task)

    @asynccontextmanager
    async def visit(self, clean, opts, check_robots):
        limits = self.limits
        if opts.screenshot or any(a.kind in ("screenshot", "pdf") for a in opts.actions):
            limits = replace(limits, blocked_resource_types=limits.blocked_resource_types - {"image", "font"})
        if self._closed:
            raise BrowserUnavailable("브라우저 렌더러가 닫혀 있습니다.")
        # Public-address and robots checks come first; a refusal never starts a browser.
        try:
            clean = await check_robots(clean) or clean
        except ValueError as exc:
            if opts.sign_in is not None:
                raise BrowserRenderError("로그인 프로필의 이동 요청이 차단되었습니다.", code=_refusal_code(exc)) from None
            raise
        await self._pace_host(clean)
        if self._closed:
            raise BrowserUnavailable("브라우저 렌더러가 닫혀 있습니다.")

        async def check_navigation(url):
            # Only the initial navigation can be retargeted. HTTPS rules never authorize a browser's HTTP request.
            checked = await check_robots(url)
            if checked and checked != normalize_url(url):
                raise ValueError("이 주소는 HTTPS로만 확인할 수 있습니다.")

        session: EgressSession | None = None
        proxy: dict[str, str] | None = None
        try:
            if self._egress is not None:
                session, proxy = await self._open_egress_session(limits.max_total_bytes)
            gate = RenderGate(
                clean, limits,
                check_public=self.fetcher.assert_public_host,
                check_robots=check_navigation,
                include_frames=opts.include_frames,
                robots_for_all=self.settings.browser_robots == "all",
            )
            yield self._get_driver(), gate, proxy, session
        except BrowserRenderError as exc:
            if session and session.refused:
                codes = ", ".join(f"{k} {v}건" for k, v in sorted(session.refused.items()) if v > 0)
                exc.args = (f"{exc.args[0]} (프록시 차단: {codes})",)
            raise
        finally:
            if session is not None:
                await _run_cleanup(session.aclose(), timeout=5.0)

    async def _render_one(self, clean: str, opts: RenderOptions, check_robots) -> RenderedPage:
        async with self._sem, self.visit(clean, opts, check_robots) as (driver, gate, proxy, session):
            clean, limits = gate.start_url, gate.limits
            budget = limits.deadline + (limits.actions_seconds if opts.actions else 0)
            accepts_options, accepts_proxy = _driver_accepts_kwargs(driver)
            if proxy is not None and not accepts_proxy:
                raise BrowserRenderError("이 브라우저 드라이버는 프록시 설정을 지원하지 않습니다.", code="browser_error")
            started = time.monotonic()
            try:
                async with asyncio.timeout(budget):
                    if accepts_options and accepts_proxy:
                        raw = await driver.render(clean, gate, limits, options=opts, proxy=proxy)
                    elif accepts_options:
                        raw = await driver.render(clean, gate, limits, options=opts)
                    else:
                        raw = await driver.render(clean, gate, limits)
            except TimeoutError:
                reset = getattr(driver, "reset", None)
                if callable(reset):
                    await _run_cleanup(reset(), timeout=5.0)
                raise BrowserRenderError(
                    f"렌더링이 {budget:g}초 한도를 넘겨 중단했습니다.", code="timeout") from None
            except (BrowserRenderError, BrowserUnavailable) as exc:
                if gate.main_block:
                    raise _refused_navigation(gate) from exc
                raise
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                raise BrowserRenderError(
                    f"브라우저 렌더링에 실패했습니다({type(exc).__name__}).", code="browser_error") from None
            return self.result(raw, gate, session, time.monotonic() - started)

    @staticmethod
    def result(raw: RawRender, gate, session, seconds: float) -> RenderedPage:
        limits, clean = gate.limits, gate.start_url
        session_bytes = session.bytes_received if session else 0
        session_refused = session.refused if session else {}
        if gate.main_block and raw is not gate.recovered and (not raw.actions or raw.html):
            raise _refused_navigation(gate)
        reason = detect_challenge(raw.html, raw.status, raw.headers)
        if reason:
            raise BrowserRenderError(
                f"봇 확인/차단 페이지로 보여 중단했습니다({reason}). 확인 절차를 풀거나 우회하지 않습니다.", code="challenge")
        if raw.status is not None and raw.status >= 400:
            hint = " 접근 제한일 수 있으며 브라우저로 우회하지 않습니다." if raw.status in {403, 429} else ""
            raise BrowserRenderError(f"HTTP {raw.status} while rendering page.{hint}", code="http_error",
                status_code=raw.status)
        # Only the navigation response identifies a range. The rendered DOM
        # can change size and cannot be compared with its HTTP Content-Length.
        try:
            require_complete_response(raw.final_url or clean, raw.status or 200, raw.headers, size=None)
        except PartialResponseError:
            raise BrowserRenderError("브라우저가 문서의 일부만 받아 본문 추출을 중단했습니다(partial_response).",
                code="partial_response") from None
        data = _encode_for_extraction(raw.html)
        if len(data) > limits.max_html_bytes:
            raise BrowserRenderError("렌더링된 HTML이 크기 한도를 넘습니다.", code="too_large")

        summary = gate.summary()
        blocked = Counter(summary["blocked"])
        limits_hit = set(summary["limits_hit"])
        bytes_received = summary["bytes"]
        if session_refused:
            for key, count in session_refused.items():
                blocked[key] += count
            if any(key in {"total_bytes", "max_total_bytes", "byte_limit"} for key in session_refused):
                limits_hit.add("total_bytes")
        if session_bytes:
            bytes_received = max(bytes_received, session_bytes)
            if session_bytes > limits.max_total_bytes:
                limits_hit.add("total_bytes")

        return RenderedPage(
            html=data, final_url=raw.final_url or clean, settled=raw.settled, seconds=seconds,
            requests=summary["requests"], bytes_received=bytes_received,
            blocked=dict(blocked), limits_hit=tuple(sorted(limits_hit)),
            frames=tuple(raw.frames), screenshot=raw.screenshot,
            settle_reason=raw.settle_reason, selector_found=raw.selector_found,
            frames_omitted=dict(raw.frames_omitted), scrolled=bool(raw.scrolled),
            actions=raw.actions, sign_in=raw.sign_in,
        )

    async def probe(self) -> dict:
        """Start the browser once and report; for diagnostics, never called implicitly."""
        status = browser_status(self.settings)
        if not self.enabled:
            return status | {"available": None}
        try:
            driver = self._get_driver()
            version = await driver.version() if hasattr(driver, "version") else None
        except BrowserUnavailable as exc:
            return status | {"available": False, "reason": str(exc)}
        return status | {"available": True, "browser_version": version}

    async def _shutdown(self) -> None:
        self._closed = True
        current = asyncio.current_task()
        tasks = [task for task in list(self._active_tasks) if task is not current and not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await _run_cleanup(asyncio.gather(*tasks, return_exceptions=True), timeout=10.0)
        driver, self._driver = self._driver, None
        if driver is not None:
            await _run_cleanup(driver.close(), timeout=10.0)

    async def aclose(self) -> None:
        if self._close_task is None:
            self._close_task = asyncio.create_task(self._shutdown())
        await asyncio.shield(self._close_task)
