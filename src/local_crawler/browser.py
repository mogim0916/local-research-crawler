"""Optional headless-Chromium rendering for pages whose text exists only after JavaScript runs.

Off unless the operator sets CRAWLER_BROWSER=on and installs the `browser` extra. The rendered
DOM goes through the same HTML extraction as a static page, so quality flags, interstitial
detection and archive saving are identical; only the way the HTML was obtained differs.

Safety model (the same principles as the static fetcher, adapted to a real browser):

* robots.txt is checked for the page URL, and again for every main-frame navigation
  (redirects, script navigations), with the product's own rules and user agent.
* Every request the page makes is intercepted. Only http/https is allowed, the host must
  resolve to public addresses only (the fetcher's resolver and `_is_public` rule), images,
  media and fonts are not fetched, iframes and popups are refused, WebSockets are closed,
  and request count, response bytes and wall-clock time are capped.
* A fresh, non-persistent browser context is created per render: no cookies, storage or
  cache survive. Service workers are blocked, downloads refused, dialogs dismissed,
  permissions denied, the viewport fixed, and the product's honest user agent is sent.
* Bot challenges and access-denied pages are never solved or bypassed; the render stops.
  HTTP 403/429 and robots refusals are never retried through the browser.
* Page actions (click, scroll, wait) never type text or run caller scripts. Once the first
  action starts, the page may only send GET, HEAD and OPTIONS requests, so a click cannot
  submit a form, vote or change anything on the site; navigations still pass robots and
  public-address checks. Screenshots load images and fonts within the same request caps.

KNOWN LIMITATION (why this is opt-in): Chromium resolves DNS itself. The address check made
in the request handler resolves the host separately, so unlike the static fetcher the
connection is not pinned to the validated address. A hostile DNS server could answer the check
with a public address and Chromium's own lookup with a private one (DNS rebinding). Only enable
the browser on a machine and network where that residual risk is acceptable, and render
pages you have reason to read.
"""

from __future__ import annotations

import asyncio
import importlib.util
import re
import sys
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal, Protocol
from urllib.parse import urlsplit

from lxml import html as lxml_html
from pydantic import BaseModel, ConfigDict, Field, model_validator
from trafilatura.utils import decode_file

from .config import MIB, Settings
from .network import USER_AGENT, normalize_url

__all__ = [
    "BrowserDriver", "BrowserRenderError", "BrowserRenderer", "BrowserUnavailable",
    "JS_SHELL_WARNING", "PageAction", "PlaywrightDriver", "RawRender", "RenderGate", "RenderLimits",
    "RenderOptions", "RenderedPage", "RequestInfo", "annotate_rendered_page", "browser_status",
    "detect_challenge", "js_shell_signals", "normalize_actions",
]

INSTALL_HINT = (
    "설치: 가상환경에서 `python -m pip install -e \".[browser]\"` 후 "
    "`python -m playwright install chromium` (Windows는 `windows/setup.ps1 -Browser`)."
)
DISABLED_MESSAGE = (
    "동적 브라우저 렌더링이 꺼져 있습니다. 운영자가 .env에 CRAWLER_BROWSER=on을 설정하고 "
    "브라우저를 설치해야 mode=dynamic·화면 캡처·페이지 조작을 쓸 수 있습니다. " + INSTALL_HINT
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
_ALLOWED_METHODS = frozenset({"GET", "HEAD", "POST", "OPTIONS"})
# After the first page action the page may only read: no form posts, votes or API writes.
_READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# A screenshot should look like the page, so it loads images and fonts (media stays blocked).
SCREENSHOT_BLOCKED_RESOURCE_TYPES = DEFAULT_BLOCKED_RESOURCE_TYPES - {"image", "font"}
MAX_ACTIONS = 10
ACTION_SECONDS = 15.0  # all actions of one render together
ACTION_SETTLE_SECONDS = 2.0  # network quiet wait after a click or scroll
SCREENSHOT_SECONDS = 10.0
SCREENSHOT_MAX_HEIGHT = 4000  # pixels; a taller full-page screenshot is clipped
SCREENSHOT_MAX_BYTES = 5 * MIB
# Installed only for renders with actions, in every document of that render. A form whose
# method is not GET (or dialog) does not submit; the network gate would refuse it anyway,
# but Chromium would then replace the page with an error page and the text would be lost.
_FORM_GUARD = """(() => {
  if (window.__lrcFormGuard) return;
  window.__lrcFormGuard = true;
  window.__lrcRefusedForms = 0;
  const reads = (form, submitter) => {
    const method = ((submitter && submitter.getAttribute('formmethod')) || form.getAttribute('method') || 'get');
    return ['get', 'dialog'].includes(method.trim().toLowerCase());
  };
  document.addEventListener('submit', (event) => {
    if (reads(event.target, event.submitter)) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    window.__lrcRefusedForms += 1;
  }, true);
  const submit = HTMLFormElement.prototype.submit;
  HTMLFormElement.prototype.submit = function () {
    if (reads(this, null)) return submit.call(this);
    window.__lrcRefusedForms += 1;
  };
})();"""
# A static extraction shorter than this, with a JS-shell signal, is worth one browser retry.
AUTO_SHELL_MAX_CHARS = 500
# The rendered text must add at least this much before it replaces the static extraction.
AUTO_MIN_GAIN_CHARS = 100


class BrowserUnavailable(ValueError):
    """Rendering is disabled, or Playwright/Chromium is not installed or cannot start."""


class BrowserRenderError(ValueError):
    """The render was stopped or failed; the message is safe to show to the caller."""


@dataclass(frozen=True)
class RenderLimits:
    navigation_seconds: float = 20.0
    settle_seconds: float = 3.0
    grace_seconds: float = 5.0  # browser/context setup and DOM serialization
    max_requests: int = 150
    max_decisions: int = 1000  # all intercepted requests, including refused ones
    max_response_bytes: int = 5 * MIB
    max_total_bytes: int = 25 * MIB
    max_html_bytes: int = 10 * MIB
    viewport: tuple[int, int] = (1280, 800)
    blocked_resource_types: frozenset[str] = DEFAULT_BLOCKED_RESOURCE_TYPES
    action_seconds: float = 0.0  # page actions; zero when none were requested

    @property
    def deadline(self) -> float:
        return self.navigation_seconds + self.settle_seconds + self.grace_seconds + self.action_seconds


class PageAction(BaseModel):
    """One browser step before the page is read. Steps never type text or run scripts."""
    model_config = ConfigDict(extra="forbid", frozen=True)

    type: Literal["click", "scroll", "wait"]
    selector: str | None = Field(default=None, min_length=1, max_length=300, description=(
        "CSS selector of the element to click or to wait for."))
    text: str | None = Field(default=None, min_length=1, max_length=200, description=(
        "click: visible text of the button or link, e.g. Load more."))
    direction: Literal["down", "up"] = Field(default="down", description="scroll direction.")
    times: int = Field(default=1, ge=1, le=10, description="scroll: screens to scroll, 1-10.")
    milliseconds: int | None = Field(default=None, ge=1, le=5000, description=(
        "wait: pause in milliseconds, up to 5000."))

    @model_validator(mode="after")
    def _one_target(self):
        given = {name for name in ("selector", "text", "milliseconds") if getattr(self, name) is not None}
        allowed = {"click": ({"selector"}, {"text"}), "wait": ({"selector"}, {"milliseconds"}),
                   "scroll": (set(),)}[self.type]
        if given not in allowed:
            needs = {"click": "exactly one of selector or text", "wait": "exactly one of selector or milliseconds",
                     "scroll": "only direction and times"}[self.type]
            raise ValueError(f"{self.type} takes {needs}.")
        if self.type != "scroll" and {"direction", "times"} & self.model_fields_set:
            raise ValueError("direction and times apply to scroll only.")
        return self

    def record(self) -> dict:
        """The step as requested, without defaults that do not apply to its type."""
        if self.type == "scroll":
            return {"type": "scroll", "direction": self.direction, "times": self.times}
        return {"type": self.type, **{name: getattr(self, name) for name in ("selector", "text", "milliseconds")
                                      if getattr(self, name) is not None}}


def normalize_actions(actions) -> tuple[PageAction, ...]:
    """Validate caller steps (dicts or PageAction) into an immutable tuple."""
    if not actions:
        return ()
    if not isinstance(actions, (list, tuple)):
        raise ValueError("actions must be a list of steps.")
    if len(actions) > MAX_ACTIONS:
        raise ValueError(f"At most {MAX_ACTIONS} actions are allowed.")
    return tuple(action if isinstance(action, PageAction) else PageAction.model_validate(action)
                 for action in actions)


@dataclass(frozen=True)
class RenderOptions:
    """What a render does beyond loading the page."""
    actions: tuple[PageAction, ...] = ()
    screenshot: Literal["viewport", "full_page"] | None = None


@dataclass(frozen=True)
class RequestInfo:
    """What the gate needs to know about one request the page wants to make."""
    url: str
    resource_type: str = "other"
    method: str = "GET"
    is_main_navigation: bool = False


@dataclass
class RawRender:
    """What a driver returns for one page."""
    html: str
    final_url: str
    status: int | None = None
    headers: Mapping[str, str] = field(default_factory=dict)
    settled: bool = True
    screenshot: bytes | None = None
    screenshot_info: Mapping | None = None  # media_type, width, height, full_page, clipped
    action_results: tuple[dict, ...] = ()


@dataclass(frozen=True)
class RenderedPage:
    html: bytes
    final_url: str
    settled: bool
    seconds: float
    requests: int
    bytes_received: int
    blocked: Mapping[str, int]
    limits_hit: tuple[str, ...]
    screenshot: bytes | None = None
    screenshot_info: Mapping | None = None
    action_results: tuple[dict, ...] = ()


class BrowserDriver(Protocol):
    """The only thing the renderer needs from a browser; tests substitute a fake."""

    async def render(self, url: str, gate: RenderGate, limits: RenderLimits) -> RawRender: ...

    async def close(self) -> None: ...


class RenderGate:
    """Per-render request policy. A driver asks `decide` for every request before sending it."""

    def __init__(
        self, start_url: str, limits: RenderLimits, *,
        check_public: Callable[[str], Awaitable[None]],
        check_robots: Callable[[str], Awaitable[None]],
    ):
        self.start_url = start_url
        self.limits = limits
        self._check_public = check_public
        self._check_robots = check_robots
        self._hosts: dict[tuple[str, str, int | None], asyncio.Future[bool]] = {}
        self.seen = 0
        self.allowed = 0
        self.total_bytes = 0
        self.blocked: Counter[str] = Counter()
        self.limits_hit: set[str] = set()
        self.stop_reason: str | None = None
        self.stopped = asyncio.Event()
        # Message for a refused main-frame navigation (robots or non-public redirect).
        self.main_block: str | None = None
        # Set when the first page action starts; from then on the page may only read.
        self.interacting = False
        # Main-frame navigations refused as writes; Chromium then shows an error page.
        self.refused_write_navigations = 0

    def begin_actions(self) -> None:
        self.interacting = True

    def _stop(self, reason: str) -> None:
        self.limits_hit.add(reason)
        if self.stop_reason is None:
            self.stop_reason = reason
            self.stopped.set()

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
        if info.method.upper() not in _ALLOWED_METHODS:
            return "method"
        if self.interacting and info.method.upper() not in _READ_METHODS:
            if info.is_main_navigation:
                self.refused_write_navigations += 1
            return "write_after_action"
        if info.resource_type in self.limits.blocked_resource_types and not info.is_main_navigation:
            return "resource_type"
        if info.resource_type == "document" and not info.is_main_navigation:
            return "subframe"  # iframes and popups are not read
        if self.allowed >= self.limits.max_requests:
            self.limits_hit.add("request_cap")
            return "request_cap"
        self.allowed += 1
        try:
            if not await self._host_is_public(info.url, parts):
                return "non_public"
        except Exception:
            return "non_public"
        if info.is_main_navigation and normalize_url(info.url) != self.start_url:
            try:
                await self._check_robots(info.url)
            except Exception as exc:
                self.main_block = str(exc) if isinstance(exc, ValueError) else "Navigation was refused."
                return "navigation_refused"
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
            if self.main_block is None and normalize_url(url) == self.start_url:
                self.main_block = "Blocked non-public destination."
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
_SCRIPT_OR_STYLE = re.compile(r"<(script|style|noscript)\b.*?</\1\s*>", re.I | re.S)
_TAG = re.compile(r"<[^>]+>")
_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)


def _visible_length(html: str) -> int:
    text = _TAG.sub(" ", _SCRIPT_OR_STYLE.sub(" ", html))
    return len(" ".join(text.split()))


def detect_challenge(html: str, status: int | None, headers: Mapping[str, str]) -> str | None:
    """Recognize a bot challenge or human-verification page; never solved or bypassed."""
    lowered = {str(k).lower(): str(v) for k, v in headers.items()}
    if lowered.get("cf-mitigated", "").lower() == "challenge":
        return "Cloudflare challenge response header"
    title_match = _TITLE.search(html[:50_000])
    title = " ".join(title_match.group(1).split()).lower() if title_match else ""
    visible = _visible_length(html)
    platform = bool(re.search(r"/cdn-cgi/challenge-platform/|id=[\"']challenge-form|cf-chl", html, re.I))
    if any(term in title for term in _CHALLENGE_TITLES) and (platform or visible < 2000):
        return "challenge page title"
    if platform and visible < 1500 and status in {403, 429, 503}:
        return "challenge markup"
    if _CAPTCHA_WIDGET.search(html) and visible < 1500 and (status is None or status >= 400
                                                          or visible < 600):
        return "CAPTCHA widget on a near-empty page"
    return None


_JS_REQUIRED = re.compile(
    r"(enable|requires?|need|must\s+have|turn\s+on)\s+(javascript|js)\b"
    r"|javascript\s+(is\s+)?(disabled|required|must\s+be\s+enabled|needs\s+to\s+be\s+enabled)"
    r"|without\s+javascript|자바\s?스크립트", re.I)
_APP_ROOT_IDS = {"root", "app", "__next", "__nuxt", "react-root", "q-app", "svelte"}


def js_shell_signals(html: bytes | str) -> list[str]:
    """Observable markup that suggests the text is drawn by JavaScript (not proof)."""
    try:
        if isinstance(html, bytes):
            html = decode_file(html)  # the same charset detection the extractor uses
        parser = lxml_html.HTMLParser(no_network=True, recover=True, remove_comments=True,
                                      huge_tree=False)
        root = lxml_html.document_fromstring(html, parser=parser)
    except Exception:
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


def js_shell_candidate(markdown: str, static_html: bytes) -> list[str]:
    """Signals only when the static extraction is also very short; otherwise nothing."""
    if len(markdown.strip()) >= AUTO_SHELL_MAX_CHARS:
        return []
    return js_shell_signals(static_html)


def _encode_for_extraction(html: str) -> bytes:
    """Bytes the extractor decodes the way a browser would: the declared charset, if any.

    `page.content()` is already text. The extractor honours a `<meta charset>` found in the
    bytes, so encode with that charset; characters it cannot hold become numeric references,
    which parse back to the same text.
    """
    declared = re.search(r"<meta\b[^>]*charset\s*=\s*[\"']?\s*([\w.:-]+)", html[:20_000], re.I)
    if declared:
        import codecs
        with suppress(LookupError):
            codecs.lookup(declared.group(1))
            return html.encode(declared.group(1), errors="xmlcharrefreplace")
    return html.encode("utf-8")


def annotate_rendered_page(page: dict, rendered: RenderedPage, *, static_chars: int | None = None) -> dict:
    """Mark an extracted page as browser-rendered, with the observable render facts."""
    page["engine"] = f"{page.get('engine', 'html')}+chromium"
    page["rendering"] = "browser"
    render = {"requests": rendered.requests, "bytes": rendered.bytes_received,
              "seconds": round(rendered.seconds, 1), "settled": rendered.settled,
              "blocked": dict(rendered.blocked), "limits_hit": list(rendered.limits_hit)}
    if static_chars is not None:
        render["static_chars"] = static_chars
    if rendered.action_results:
        render["actions"] = len(rendered.action_results)
        page["actions"] = [dict(step) for step in rendered.action_results]
    page["render"] = render
    warnings = [RENDER_WARNING]
    for step in rendered.action_results:
        if step.get("status") != "done":
            target = step.get("text") or step.get("selector") or ""
            warnings.append(f"동작 {step.get('step')}({step.get('type')}{' ' + repr(target) if target else ''})"
                            f"을 마치지 못했습니다: {step.get('status')}.")
    if static_chars is not None:
        warnings.append(f"정적 수집의 본문은 {static_chars}자였고 브라우저 렌더링 후 "
                        f"{len(page.get('markdown', '').strip())}자가 되었습니다.")
    if rendered.limits_hit:
        warnings.append("렌더링이 한도(" + ", ".join(rendered.limits_hit)
                        + ")에 도달해 일부 내용이 불러와지지 않았을 수 있습니다.")
    elif not rendered.settled:
        warnings.append("렌더링 대기 시간 안에 네트워크가 잠잠해지지 않아 늦게 나타나는 내용은 빠졌을 수 있습니다.")
    refused = {key: count for key, count in rendered.blocked.items()
               if key not in {"resource_type", "stopped"}}
    if refused:
        warnings.append("안전 규칙으로 일부 하위 요청을 차단했습니다: "
                        + ", ".join(f"{key} {count}건" for key, count in sorted(refused.items())) + ".")
    page["warnings"] = list(dict.fromkeys([*warnings, *page.get("warnings", [])]))
    quality = dict(page.get("quality") or {})
    quality["rendering"] = "browser"
    if rendered.limits_hit or not rendered.settled:
        quality["status"] = "needs_review"
    page["quality"] = quality
    return page


def browser_status(settings: Settings) -> dict:
    """What `doctor` can report without launching a browser."""
    executable = settings.browser_executable
    return {
        "enabled": settings.browser,
        "playwright_installed": importlib.util.find_spec("playwright") is not None,
        "executable_configured": bool(executable),
        "executable_found": Path(executable).is_file() if executable else None,
    }


class PlaywrightDriver:
    """Playwright/Chromium implementation of `BrowserDriver`; imported lazily.

    `launch_options` exists for development and tests (for example a proxy); production
    code passes only the optional executable path.
    """

    _ARGS = (
        "--disable-extensions", "--disable-sync", "--disable-background-networking",
        "--no-first-run", "--no-default-browser-check", "--mute-audio",
        # No WebRTC address probing or non-proxied UDP.
        "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
    )

    def __init__(self, *, executable_path: str | None = None, launch_options: dict | None = None):
        self._executable = executable_path or None
        self._launch_options = dict(launch_options or {})
        self._playwright = None
        self._browser = None
        self._lock = asyncio.Lock()

    async def _ensure_browser(self):
        async with self._lock:
            if self._browser is not None and self._browser.is_connected():
                return self._browser
            await self._shutdown()
            try:
                from playwright.async_api import async_playwright
            except ImportError as exc:
                raise BrowserUnavailable(
                    "Playwright가 설치되어 있지 않습니다. " + INSTALL_HINT) from exc
            if self._executable and not Path(self._executable).is_file():
                raise BrowserUnavailable(
                    "CRAWLER_BROWSER_EXECUTABLE이 가리키는 브라우저 파일을 찾을 수 없습니다.")
            try:
                self._playwright = await async_playwright().start()
                options = {
                    "headless": True, "args": list(self._ARGS),
                    "handle_sigint": False, "handle_sigterm": False, "handle_sighup": False,
                    # Keep Chromium's own sandbox where it works; Linux containers often cannot.
                    "chromium_sandbox": sys.platform in {"win32", "darwin"},
                    **({"executable_path": self._executable} if self._executable else {}),
                    **self._launch_options,
                }
                self._browser = await self._playwright.chromium.launch(**options)
            except NotImplementedError as exc:
                await self._shutdown()
                raise BrowserUnavailable(
                    "이 이벤트 루프는 브라우저 하위 프로세스를 지원하지 않습니다(Windows는 Proactor 루프 필요).") from exc
            except Exception as exc:
                await self._shutdown()
                raise BrowserUnavailable(
                    f"Chromium을 시작하지 못했습니다({type(exc).__name__}). " + INSTALL_HINT) from exc
            return self._browser

    async def _shutdown(self) -> None:
        browser, playwright = self._browser, self._playwright
        self._browser = self._playwright = None
        if browser is not None:
            with suppress(Exception):
                await asyncio.wait_for(browser.close(), 5)
        if playwright is not None:
            with suppress(Exception):
                await asyncio.wait_for(playwright.stop(), 5)

    async def close(self) -> None:
        async with self._lock:
            await self._shutdown()

    async def version(self) -> str:
        return (await self._ensure_browser()).version

    async def render(self, url: str, gate: RenderGate, limits: RenderLimits,
                     options: RenderOptions | None = None) -> RawRender:
        browser = await self._ensure_browser()  # raises BrowserUnavailable first if not installed
        from playwright.async_api import Error as PlaywrightError
        from playwright.async_api import TimeoutError as PlaywrightTimeout

        width, height = limits.viewport
        context = await browser.new_context(
            user_agent=USER_AGENT, viewport={"width": width, "height": height},
            service_workers="block", accept_downloads=False, permissions=[],
            java_script_enabled=True, ignore_https_errors=False,
        )
        accounting: set[asyncio.Task] = set()
        try:
            page = await context.new_page()
            page.on("dialog", lambda dialog: accounting.add(asyncio.ensure_future(_quietly(dialog.dismiss()))))
            context.on("page", lambda popup: (None if popup is page else
                                              accounting.add(asyncio.ensure_future(_quietly(popup.close())))))

            async def on_route(route) -> None:
                request = route.request
                try:
                    frame = request.frame
                    main = bool(request.is_navigation_request() and frame.parent_frame is None
                                and frame.page is page)
                except Exception:
                    main = False
                reason = await gate.decide(RequestInfo(
                    url=request.url, resource_type=request.resource_type,
                    method=request.method, is_main_navigation=main))
                with suppress(Exception):
                    if reason is None:
                        await route.continue_()
                    else:
                        await route.abort("blockedbyclient")

            await context.route("**/*", on_route)
            if options and options.actions:
                await context.add_init_script(script=_FORM_GUARD)
            with suppress(Exception):  # Playwright >= 1.48
                await context.route_web_socket(
                    "**/*", lambda ws: accounting.add(asyncio.ensure_future(_quietly(ws.close()))))

            def on_response(response) -> None:
                declared = response.headers.get("content-length", "")
                if declared.isdecimal():
                    gate.check_declared_size(int(declared))

            async def account(request) -> None:
                sizes = await request.sizes()
                gate.add_response_bytes(int(sizes.get("responseBodySize", 0) or 0))

            context.on("response", on_response)
            traffic = _Traffic()
            context.on("request", traffic.start)
            context.on("requestfinished", traffic.end)
            context.on("requestfailed", traffic.end)
            context.on("requestfinished",
                       lambda request: accounting.add(asyncio.ensure_future(_quietly(account(request)))))

            try:
                response = await page.goto(url, wait_until="domcontentloaded",
                                           timeout=limits.navigation_seconds * 1000)
            except PlaywrightTimeout as exc:
                raise BrowserRenderError(
                    f"페이지가 {limits.navigation_seconds:g}초 안에 열리지 않았습니다.") from exc
            except PlaywrightError as exc:
                raise BrowserRenderError("브라우저가 페이지를 열지 못했습니다.") from exc
            status = response.status if response is not None else None
            headers: dict[str, str] = {}
            if response is not None:
                with suppress(Exception):
                    headers = await response.all_headers()
            settled = True
            if not gate.stop_reason:
                waiter = asyncio.ensure_future(_quietly(page.wait_for_load_state(
                    "networkidle", timeout=limits.settle_seconds * 1000)))
                stopper = asyncio.ensure_future(gate.stopped.wait())
                try:
                    done, _ = await asyncio.wait({waiter, stopper}, return_when=asyncio.FIRST_COMPLETED)
                    settled = waiter in done and waiter.result() is True
                finally:
                    for task in (waiter, stopper):
                        task.cancel()
            else:
                settled = False
            results: list[dict] = []
            kept = None
            if options and options.actions and not gate.stop_reason:
                gate.begin_actions()
                results, kept = await _run_actions(page, gate, limits, options.actions, traffic)
            shot, shot_info = None, None
            if options and options.screenshot and not gate.stop_reason:
                if kept is None:
                    shot, shot_info = await _take_screenshot(page, limits, options.screenshot)
                else:
                    shot_info = {"omitted": "page_lost_after_refused_step"}
            html, final_url = kept if kept is not None else await _snapshot(page)
            return RawRender(html=html, final_url=final_url, status=status, headers=headers,
                             settled=settled, screenshot=shot, screenshot_info=shot_info,
                             action_results=tuple(results))
        finally:
            for task in accounting:
                task.cancel()
            with suppress(Exception):
                await asyncio.wait_for(context.close(), 5)


class _Traffic:
    """Requests in flight. Playwright's networkidle fires once per document, so a click's
    later requests are waited for here."""

    def __init__(self):
        self.active = 0
        self.changed = time.monotonic()

    def start(self, _request) -> None:
        self.active += 1
        self.changed = time.monotonic()

    def end(self, _request) -> None:
        self.active = max(0, self.active - 1)
        self.changed = time.monotonic()

    async def quiet(self, gate: RenderGate, seconds: float, idle: float = 0.5) -> bool:
        """True once nothing was in flight for `idle` seconds; False at the limit or a stop."""
        deadline = time.monotonic() + max(0.0, seconds)
        await asyncio.sleep(min(0.1, max(0.0, seconds)))  # let the step's first request start
        while time.monotonic() < deadline and not gate.stop_reason:
            if self.active == 0 and time.monotonic() - self.changed >= idle:
                return True
            await asyncio.sleep(0.05)
        return False


async def _snapshot(page) -> tuple[str, str]:
    """The current DOM and URL; waits out a navigation that is replacing the document."""
    for _ in range(3):
        try:
            return await page.content(), page.url
        except Exception:
            await _quietly(page.wait_for_load_state("domcontentloaded", timeout=1000))
    return await page.content(), page.url


async def _refused_forms(page) -> int:
    try:
        return int(await page.evaluate("window.__lrcRefusedForms || 0"))
    except Exception:
        return 0


async def _run_actions(page, gate: RenderGate, limits: RenderLimits, actions, traffic: _Traffic):
    """Run caller steps in order; a step that cannot run is recorded, not raised.

    Returns the step records and, if a refused step left Chromium on an error page, the
    (html, url) of the page just before that step, which is then what gets read.
    """
    from playwright.async_api import Error as PlaywrightError
    from playwright.async_api import TimeoutError as PlaywrightTimeout

    loop = asyncio.get_running_loop()
    end = loop.time() + limits.action_seconds
    height = limits.viewport[1]
    results = []
    kept = None
    for number, action in enumerate(actions, 1):
        remaining = end - loop.time()
        status = "done"
        if kept is not None:
            status = "skipped_page_lost"
        elif gate.stop_reason:
            status = "skipped_render_stopped"
        elif remaining <= 0.1:
            status = "skipped_time_limit"
        else:
            before = await _snapshot(page)
            refused = (gate.blocked.get("write_after_action", 0), await _refused_forms(page),
                       gate.refused_write_navigations)
            timeout = min(remaining, 5.0) * 1000
            try:
                if action.type == "click":
                    if action.selector is not None:
                        target = page.locator(action.selector)
                    else:
                        target = (page.get_by_role("button", name=action.text)
                                  .or_(page.get_by_role("link", name=action.text))
                                  .or_(page.get_by_text(action.text)))
                    await target.first.click(timeout=timeout)
                elif action.type == "scroll":
                    for _ in range(action.times):
                        await page.mouse.wheel(0, height if action.direction == "down" else -height)
                        await page.wait_for_timeout(250)
                elif action.selector is not None:
                    await page.locator(action.selector).first.wait_for(state="visible", timeout=timeout)
                else:
                    await page.wait_for_timeout(min(action.milliseconds, remaining * 1000))
            except PlaywrightTimeout:
                status = "not_found" if action.type == "click" or action.selector else "timeout"
            except PlaywrightError:
                status = "failed"
            if action.type != "wait" and status == "done":
                await traffic.quiet(gate, min(ACTION_SETTLE_SECONDS, end - loop.time()))
            if gate.refused_write_navigations > refused[2]:
                # The refused navigation turns into an error page; read the page before the step.
                await _quietly(page.wait_for_url(lambda address: address.startswith("chrome-error:"),
                                                 timeout=2000))
                kept, status = before, "write_refused"
            elif page.url.startswith("chrome-error:"):
                kept, status = before, "failed"
            elif status == "done" and (gate.blocked.get("write_after_action", 0) > refused[0]
                                       or await _refused_forms(page) > refused[1]):
                status = "write_refused"
        results.append({"step": number, **action.record(), "status": status})
    return results, kept


async def _take_screenshot(page, limits: RenderLimits, kind: str) -> tuple[bytes | None, dict | None]:
    """PNG of the window or the whole page (clipped at SCREENSHOT_MAX_HEIGHT); JPEG if large."""
    width, height = limits.viewport
    full = kind == "full_page"
    clipped = False
    options: dict = {}
    if full:
        page_height = height
        with suppress(Exception):
            page_height = int(await page.evaluate(
                "Math.max(document.documentElement.scrollHeight, document.body ? document.body.scrollHeight : 0)"))
        page_height = max(1, page_height)
        if page_height > SCREENSHOT_MAX_HEIGHT:
            page_height, clipped = SCREENSHOT_MAX_HEIGHT, True
        options = {"full_page": True, "clip": {"x": 0, "y": 0, "width": width, "height": page_height}}
        height = page_height
    try:
        data = await page.screenshot(type="png", animations="disabled", timeout=SCREENSHOT_SECONDS * 1000,
                                     **options)
        media_type = "image/png"
        if len(data) > SCREENSHOT_MAX_BYTES:
            data = await page.screenshot(type="jpeg", quality=70, animations="disabled",
                                         timeout=SCREENSHOT_SECONDS * 1000, **options)
            media_type = "image/jpeg"
    except Exception:
        return None, {"omitted": "screenshot_failed"}
    if len(data) > SCREENSHOT_MAX_BYTES:
        return None, {"omitted": "screenshot_too_large"}
    return data, {"media_type": media_type, "width": width, "height": height,
                  "full_page": full, "clipped": clipped}


async def _quietly(awaitable) -> bool:
    """Await a browser call whose failure (closed page, timeout) must not become an error."""
    try:
        await awaitable
        return True
    except Exception:
        return False


class BrowserRenderer:
    """Serialised, lazily started renderer owned by one `CrawlerService`."""

    def __init__(
        self, settings: Settings, fetcher, *,
        driver_factory: Callable[[], BrowserDriver] | None = None,
        limits: RenderLimits | None = None,
    ):
        self.settings = settings
        self.fetcher = fetcher
        self.enabled = bool(settings.browser)
        self.limits = limits or RenderLimits(max_html_bytes=settings.max_download_bytes)
        self._driver_factory = driver_factory or (
            lambda: PlaywrightDriver(executable_path=settings.browser_executable or None))
        self._driver: BrowserDriver | None = None
        self._sem = asyncio.Semaphore(1)  # one render at a time
        self._closed = False

    def require_enabled(self) -> None:
        if not self.enabled:
            raise BrowserUnavailable(DISABLED_MESSAGE)

    def _get_driver(self) -> BrowserDriver:
        if self._driver is None:
            self._driver = self._driver_factory()
        return self._driver

    async def render(self, url: str, *, actions=(), screenshot: str | None = None) -> RenderedPage:
        """Render one public page. ValueError subclasses carry caller-safe messages.

        actions run in order after the page settles; screenshot is "viewport" or "full_page".
        """
        self.require_enabled()
        if self._closed:
            raise BrowserUnavailable("브라우저 렌더러가 닫혀 있습니다.")
        actions = normalize_actions(actions)
        if screenshot not in {None, "viewport", "full_page"}:
            raise ValueError("screenshot must be viewport or full_page.")
        clean = normalize_url(url)
        limits = self.limits
        options = None
        if actions or screenshot:
            options = RenderOptions(actions=actions, screenshot=screenshot)
            limits = replace(
                limits, action_seconds=ACTION_SECONDS if actions else 0.0,
                grace_seconds=limits.grace_seconds + (SCREENSHOT_SECONDS if screenshot else 0.0),
                blocked_resource_types=(limits.blocked_resource_types & SCREENSHOT_BLOCKED_RESOURCE_TYPES
                                        if screenshot else limits.blocked_resource_types))
        async with self._sem:
            # Public-address and robots checks come first; a refusal never starts a browser.
            await self.fetcher.check_robots(clean)
            driver = self._get_driver()
            gate = RenderGate(clean, limits, check_public=self.fetcher.assert_public_host,
                              check_robots=self.fetcher.check_robots)
            started = time.monotonic()
            try:
                async with asyncio.timeout(limits.deadline):
                    # Drivers are given options only when the caller asked for them.
                    raw = await (driver.render(clean, gate, limits, options=options) if options
                                 else driver.render(clean, gate, limits))
            except TimeoutError:
                raise BrowserRenderError(
                    f"렌더링이 {limits.deadline:g}초 한도를 넘겨 중단했습니다.") from None
            except ValueError as exc:
                if gate.main_block:
                    raise BrowserRenderError(
                        f"브라우저 이동이 거부되었습니다: {gate.main_block}") from exc
                raise
            except Exception as exc:
                if gate.main_block:  # a refused navigation can surface as a browser error
                    raise BrowserRenderError(
                        f"브라우저 이동이 거부되었습니다: {gate.main_block}") from None
                raise BrowserRenderError(
                    f"브라우저 렌더링에 실패했습니다({type(exc).__name__}).") from None
            seconds = time.monotonic() - started
        if gate.main_block:
            raise BrowserRenderError(f"브라우저 이동이 거부되었습니다: {gate.main_block}")
        reason = detect_challenge(raw.html, raw.status, raw.headers)
        if reason:
            raise BrowserRenderError(
                f"봇 확인/차단 페이지로 보여 중단했습니다({reason}). 확인 절차를 풀거나 우회하지 않습니다.")
        if raw.status is not None and raw.status >= 400:
            hint = " 접근 제한일 수 있으며 브라우저로 우회하지 않습니다." if raw.status in {403, 429} else ""
            raise BrowserRenderError(f"HTTP {raw.status} while rendering page.{hint}")
        data = _encode_for_extraction(raw.html)
        if len(data) > limits.max_html_bytes:
            raise BrowserRenderError("렌더링된 HTML이 크기 한도를 넘습니다.")
        summary = gate.summary()
        return RenderedPage(
            html=data, final_url=raw.final_url or clean, settled=raw.settled, seconds=seconds,
            requests=summary["requests"], bytes_received=summary["bytes"],
            blocked=summary["blocked"], limits_hit=tuple(summary["limits_hit"]),
            screenshot=raw.screenshot if screenshot else None,
            screenshot_info=raw.screenshot_info if screenshot else None,
            action_results=tuple(raw.action_results) if actions else ())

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

    async def aclose(self) -> None:
        self._closed = True
        driver, self._driver = self._driver, None
        if driver is not None:
            await driver.close()
