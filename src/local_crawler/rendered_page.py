"""What a browser made of a page: reading it, describing it, and whether it says more than the static page."""

from __future__ import annotations

import re

from .browser import AUTO_MIN_GAIN_CHARS, RenderedPage, annotate_rendered_page
from .errors import error_code
from .html_encoding import browser_charset, decode_html
from .render_contract import FlattenedHtml, RenderDecision, RenderOptions
from .render_flatten import flatten_rendered_html

_COOKIE_WALL_PHRASES = (
    "cookie policy", "cookie settings", "cookie preferences", "manage cookies", "manage consent",
    "accept all cookies", "accept cookies", "reject all", "we use cookies", "before you continue",
    "your privacy choices", "consent preferences", "privacy preference center",
    "strictly necessary cookies", "essential cookies",
    "쿠키 사용", "쿠키 설정", "쿠키 동의", "쿠키 정책", "모두 동의", "모두 거부",
    "필수 쿠키", "선택 쿠키", "동의하고 계속",
)
_SOFT_ERROR_TITLE_RE = re.compile(
    r"(?<!\d)(?:403|404|410|500|502|503)(?!\d)|page not found|not found|access denied|forbidden|"
    r"service unavailable|temporarily unavailable|something went wrong|this page isn't available|"
    r"cannot be found|페이지를 찾을 수 없|찾을 수 없는 페이지|존재하지 않는 페이지|접근이 거부|"
    r"접근 권한|서비스를 이용할 수 없|일시적인 오류|오류가 발생|잘못된 접근",
    re.I,
)
_SOFT_ERROR_BODY_RE = re.compile(
    r"\b(?:404|403|500|502|503)\s+(?:error|not found|forbidden|internal server error|bad gateway|"
    r"service unavailable)\b|page not found|this page (?:could not|cannot|isn't) (?:be )?(?:found|available)|"
    r"페이지를 찾을 수 없|찾을 수 없는 페이지|존재하지 않는 페이지|접근이 거부되었|서비스를 이용할 수 없",
    re.I,
)
_SHELL_BOILERPLATE_RE = re.compile(
    r"(?:you\s+)?(?:need|must)\s+(?:to\s+)?enable\s+javascript[^.\n]{0,80}|"
    r"javascript\s+(?:is\s+)?(?:disabled|required|must\s+be\s+enabled)[^.\n]{0,80}|"
    r"please\s+enable\s+javascript[^.\n]{0,80}|"
    r"자바\s?스크립트[^.\n]{0,60}(?:필요|활성화|켜)|loading(?:\.\.\.|…|\s+content)?|로딩\s*중",
    re.I,
)
_CONTENT_TOKEN_RE = re.compile(r"[가-힣]{2,}|[\u3040-\u30ff\u4e00-\u9fff]{2,}|[a-z0-9]{2,}", re.I)
# A static read that failed for one of these reasons is not tried again in the browser.
_NON_RETRYABLE_CODES = frozenset({
    "robots_disallowed", "robots_unavailable", "robots_pacing_limit", "challenge", "login_required",
    "access_denied", "rejection_page", "partial_response", "unsupported_format", "decode_error",
})

def canonical_render_options(options: RenderOptions | None) -> dict:
    opt = options or RenderOptions()
    return {
        "wait_for_selector": opt.wait_for_selector.strip() if opt.wait_for_selector is not None else None,
        "wait_ms": opt.wait_ms,
        "scroll": opt.scroll,
        "include_frames": opt.include_frames,
        "mobile": opt.mobile,
    }


def render_options_match(cached: dict, options: RenderOptions | None, *, mode: str, explicit: bool) -> bool:
    rendering = cached.get("rendering")
    if explicit:
        if rendering != "browser":
            return False
        stored_opts = (cached.get("render") or {}).get("options")
        return isinstance(stored_opts, dict) and stored_opts == canonical_render_options(options)
    if rendering != "browser":
        return mode != "dynamic"
    stored_opts = (cached.get("render") or {}).get("options")
    if stored_opts is None:
        # Legacy browser captures predate render options; allow default requests to reuse them.
        return True
    return isinstance(stored_opts, dict) and stored_opts == canonical_render_options(None)


def is_final_error(exc: BaseException) -> bool:
    return getattr(exc, "status_code", None) is not None or error_code(exc) in _NON_RETRYABLE_CODES


def _content_tokens(text: str, *, strip_shell: bool = False) -> list[str]:
    if strip_shell:
        text = _SHELL_BOILERPLATE_RE.sub(" ", text)
    return _CONTENT_TOKEN_RE.findall(text.lower())


def _is_cookie_wall(page: dict) -> bool:
    title = (page.get("title") or "")
    markdown = (page.get("markdown") or "")
    combined = re.sub(r"\s+", " ", f"{title}\n{markdown}").strip().lower()
    if not combined or len(combined) > 4000:
        return False
    hits = sum(1 for phrase in _COOKIE_WALL_PHRASES if phrase in combined)
    if hits >= 2:
        return True
    head = re.sub(r"\s+", " ", f"{title}\n{markdown[:300]}").strip().lower()
    return hits == 1 and len(combined) <= 1200 and any(
        term in head for term in ("cookie", "쿠키", "consent", "privacy choices", "동의")
    )


def _is_soft_error_page(page: dict) -> bool:
    title = re.sub(r"\s+", " ", (page.get("title") or "")).strip()
    markdown = re.sub(r"\s+", " ", (page.get("markdown") or "")).strip()
    if _SOFT_ERROR_TITLE_RE.search(title) and len(markdown) < 2000:
        return True
    if len(markdown) < 600 and _SOFT_ERROR_BODY_RE.search(markdown):
        return True
    return False


_PAGE_SCRIPT = re.compile(rb"<script\b(?![^>]{0,300}type\s*=\s*[\"']?application/(?:ld\+)?json)", re.I)
_EMBEDDED_DOCUMENT = re.compile(
    rb"<(?:iframe|frame|frameset|[a-z][a-z0-9]*-[a-z0-9-]+)\b|\bshadowroot(?:mode)?\s*=", re.I)
_CONTENT_AFTER_BODY = re.compile(rb"</body\s*>.{0,2000}?<(?:body|main|article|section|div|p|table)\b", re.I | re.S)
SHORT_PAGE_CHARS = 1500
HEAVY_MARKUP_BYTES = 32_000


def worth_a_second_look(html: bytes, markdown: str, reasons=()) -> bool:
    """A short text beside scripts, frames or custom elements may be only part of the page.

    This costs one extra page load, so the longer majority of pages is left alone.
    """
    if len(markdown.strip()) >= SHORT_PAGE_CHARS or "login_or_challenge" in reasons:
        return False
    return bool(_PAGE_SCRIPT.search(html) or _EMBEDDED_DOCUMENT.search(html)
                or _CONTENT_AFTER_BODY.search(html) or len(html) >= HEAVY_MARKUP_BYTES)


def compare_rendered_vs_static(static_page: dict, rendered_page: dict) -> tuple[bool, str, str]:
    """Compare content, not only length, before letting a rendered page replace static text."""
    static_md = (static_page.get("markdown") or "").strip()
    rendered_md = (rendered_page.get("markdown") or "").strip()
    if not rendered_md:
        return False, "rendered_empty", "브라우저 렌더링 결과가 비어 있어 정적 추출을 유지했습니다."
    if _is_cookie_wall(rendered_page) and not _is_cookie_wall(static_page):
        return False, "rendered_cookie_wall", (
            "브라우저 렌더링 결과가 쿠키/동의 안내 화면으로 보여 정적 추출을 유지했습니다."
        )
    if _is_soft_error_page(rendered_page) and not _is_soft_error_page(static_page):
        return False, "rendered_error_page", (
            "브라우저 렌더링 결과가 오류/접근 제한 화면으로 보여 정적 추출을 유지했습니다."
        )
    if ((rendered_page.get("quality") or {}).get("navigation_only")
            and not (static_page.get("quality") or {}).get("navigation_only")):
        return False, "rendered_navigation_only", (
            "브라우저 렌더링 결과가 탐색 메뉴뿐이어서 정적 추출을 유지했습니다."
        )

    rendered_tokens = set(_content_tokens(rendered_md))
    if len(rendered_md) >= 200 and len(rendered_tokens) < 4:
        return False, "rendered_repetitive", (
            "브라우저 렌더링 결과가 반복 문구 위주여서 정적 추출을 유지했습니다."
        )

    static_sub_text = _SHELL_BOILERPLATE_RE.sub(" ", static_md).strip()
    static_sub_tokens = set(_content_tokens(static_sub_text))
    rendered_sub_tokens = set(_content_tokens(rendered_md, strip_shell=True))
    if len(static_sub_tokens) >= 15 and len(static_sub_text) >= 120:
        retained = len(static_sub_tokens & rendered_tokens) / len(static_sub_tokens)
        if retained < 0.5:
            return False, "rendered_lost_static_text", (
                "브라우저 렌더링 결과에서 정적 본문의 상당 부분이 사라져 정적 추출을 유지했습니다."
            )

    if not static_md or len(static_sub_text) < 15:
        if len(rendered_md) >= 10 or len(rendered_tokens) >= 2:
            return True, "accepted", ""
        return False, "rendered_no_gain", (
            "브라우저로 다시 렌더링했지만 본문이 늘지 않아 정적 추출을 유지했습니다."
        )

    if (len(static_md) < SHORT_PAGE_CHARS and rendered_sub_tokens - static_sub_tokens
            and len(rendered_sub_tokens) >= 4 and len(rendered_md) >= len(static_sub_text) / 2):
        # Most of the short static text is still there (checked above) and the finished page
        # says something else as well: it is what a reader sees.
        return True, "accepted", ""
    char_gain = len(rendered_md) - len(static_md)
    new_tokens = rendered_tokens - static_sub_tokens
    if (char_gain >= AUTO_MIN_GAIN_CHARS and len(new_tokens) >= 4) or (
            len(new_tokens) >= 12 and char_gain >= 30):
        return True, "accepted", ""
    if (len(static_sub_tokens) < 6 and len(rendered_sub_tokens) >= 8
            and len(rendered_sub_tokens) > len(static_sub_tokens) + 5):
        return True, "accepted", ""
    return False, "rendered_no_gain", (
        "브라우저로 다시 렌더링했지만 본문이 늘지 않아 정적 추출을 유지했습니다."
    )


def _normalize_frames_omitted(value):
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return max(0, value)
    if isinstance(value, dict):
        return {str(k): v for k, v in list(value.items())[:32]}
    if isinstance(value, (list, tuple)):
        return list(value[:32])
    return str(value)[:200]

def _has_omitted_frames(value) -> bool:
    if isinstance(value, int):
        return value > 0
    return bool(value)


def describe_rendering(page: dict, rendered: RenderedPage, flattened: FlattenedHtml | None, *,
                       options: RenderOptions | None = None, static_chars: int | None = None,
                       decision: RenderDecision | None = None) -> dict:
    """Mark the page read from `flatten(rendered)`: how it was rendered, and what may be missing."""
    page = annotate_rendered_page(page, rendered, static_chars=static_chars)
    render = dict(page.get("render") or {})
    render["options"] = canonical_render_options(options)
    settle_reason = getattr(rendered, "settle_reason", None)
    if settle_reason is not None:
        render["settle_reason"] = str(settle_reason)[:100]
    selector_found = getattr(rendered, "selector_found", None)
    if selector_found is not None:
        render["selector_found"] = bool(selector_found)
    scrolled = getattr(rendered, "scrolled", None)
    if scrolled is not None:
        render["scrolled"] = bool(scrolled)
    frames_omitted = _normalize_frames_omitted(getattr(rendered, "frames_omitted", None))
    if frames_omitted is not None:
        render["frames_omitted"] = frames_omitted
    render["frames_captured"] = len(getattr(rendered, "frames", ()) or ())
    if flattened is None:
        render["flatten_failed"] = True
    else:
        render["frames_inlined"] = int(flattened.frames_inlined)
        render["shadow_roots"] = int(flattened.shadow_roots)
        if flattened.removed:
            render["removed"] = {str(k): v for k, v in list(flattened.removed.items())[:32]}
    if decision is not None:
        render["decision"] = {
            "render": bool(decision.render),
            "strong": bool(decision.strong),
            "reasons": list(decision.reasons[:20]),
        }

    warnings = list(page.get("warnings", []))
    quality = dict(page.get("quality") or {})
    partial = bool(
        rendered.limits_hit
        or not rendered.settled
        or selector_found is False
        or _has_omitted_frames(frames_omitted)
        or flattened is None
    )
    render["partial"] = partial
    if selector_found is False:
        warnings.append("지정한 CSS 선택자를 대기 시간 안에 찾지 못했습니다.")
    if _has_omitted_frames(frames_omitted):
        warnings.append(f"일부 iframe을 포함하지 못했습니다({frames_omitted}).")
    if flattened is None:
        warnings.append("렌더링된 HTML 평탄화에 실패해 원본 DOM에서 추출했습니다.")
    else:
        if flattened.frames_inlined:
            warnings.append(f"iframe {flattened.frames_inlined}개를 본문에 합쳤습니다.")
        if flattened.shadow_roots:
            warnings.append(f"open shadow root {flattened.shadow_roots}개를 평탄화했습니다.")
        if flattened.removed:
            removed_desc = ", ".join(f"{k} {v}건" for k, v in sorted(flattened.removed.items())[:12])
            warnings.append(f"렌더링된 방해 요소를 제외했습니다: {removed_desc}.")
    if partial:
        quality["status"] = "needs_review"
    page["render"] = render
    page["warnings"] = list(dict.fromkeys(warnings))
    page["quality"] = quality
    return page


def flatten(rendered: RenderedPage) -> tuple[FlattenedHtml | None, bytes]:
    """The final document with its frames and shadow roots in place, as bytes; (None, the DOM as it was) on failure."""
    text, _, _ = decode_html(rendered.html, rendered.final_url)
    try:
        flattened = flatten_rendered_html(text, tuple(getattr(rendered, "frames", ()) or ()), url=rendered.final_url)
    except Exception:
        return None, rendered.html
    return flattened, flattened.html.encode(browser_charset(flattened.html), errors="xmlcharrefreplace")
