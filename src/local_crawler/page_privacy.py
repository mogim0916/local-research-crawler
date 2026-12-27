"""Public addresses, and what may be kept of a page for interactive reads and both kinds of page history."""

from __future__ import annotations

import re
from dataclasses import replace
from unicodedata import normalize
from urllib.parse import unquote, urlsplit

from .crawl_contract import PageRead, ReadProblem, is_private
from .network import _API_SECRET_QUERY_NAMES
from .page_source import ParsedPage
from .signed_state import is_token
from .urls import is_internal_host
from .visual_source import public_archive_url

_USER = re.compile(r"""((?:https?:)?//)[^/\s?#<>"'@]{1,4096}@""", re.I)
_FIELD = re.compile(r"""(&amp;|[?&#])([^=&#?\s"'<>]{1,200})=([^&#\s"'<>()\]]+)""")


def _key(name):
    return normalize("NFKC", name).strip().lower().replace("-", "").replace("_", "").replace("\\", "")


_SECRETS = {_key(name) for name in _API_SECRET_QUERY_NAMES} | {
    "auth", "bearer", "jwt", "password", "passwd", "pwd", "secret", "clientsecret", "cookie",
    "session", "sessionid", "phpsessid", "jsessionid", "csrf", "sig", "xamzcredential", "xgoogcredential",
}


def _is_secret(name, value):
    """Whether a field of an address carries a credential, however often its name is percent-encoded."""
    for _ in range(5):
        decoded = unquote(name)
        if decoded == name:
            break
        name = decoded
    else:
        return True
    name = _key(name)
    if name in {"key", "session", "auth", "cookie", "sig"}:
        return is_token(unquote(value))
    return name in _SECRETS or name.endswith(("token", "signature"))


def public_url(url):
    """A public web address as the crawler requests it. Fields such as `token=` belong to many public pages."""
    if not isinstance(url, str) or not 0 < len(url) <= 4096 or re.search(r"[\x00-\x20\x7f\\]", url):
        raise ValueError("공개 웹페이지 주소를 입력해 주세요.")
    clean = public_archive_url(url)
    if is_internal_host(urlsplit(clean).hostname or ""):
        raise ValueError("공개 주소만 확인합니다.")
    return clean


def webhook_url(url):
    """A webhook's address is shown with its monitor, its headers never are."""
    if any(_is_secret(field[2], field[3]) for field in _FIELD.finditer(url)):
        raise ValueError("웹훅의 비밀 값은 주소 대신 headers에 넣어 주세요.")
    return public_url(url)


def redact_urls(text):
    """Blank the credentials in the addresses of a text. Where an address leads stays readable."""
    if "@" in text:
        text = _USER.sub(r"\1…@", text)
    if "=" not in text:
        return text
    return _FIELD.sub(lambda m: f"{m[1]}{m[2]}=…" if _is_secret(m[2], m[3]) else m[0], text)


def redact_links(value):
    """The same for every text in JSON data."""
    if isinstance(value, str):
        return redact_urls(value)
    if isinstance(value, dict):
        return {redact_links(k): redact_links(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(redact_links(v) for v in value)
    return value


def check_copy(page: PageRead) -> set[str]:
    """Accept only a fresh complete public response. A confirmed removal is handled separately."""
    meta = page.metadata
    if (is_private(page) or "sign_in" in meta
            or any(meta.get(k) for k in ("paywall", "paywalled", "login_required", "challenge", "restricted"))):
        raise ReadProblem("공개된 본문을 확인할 수 없습니다.", code="restricted")
    if (page.not_modified or getattr(page, "cached", False) or meta.get("cached") or meta.get("full_text", True) is not True
            or page.status_code == 206):
        raise ReadProblem("최신 본문 전체를 확인할 수 없습니다.", code="incomplete")
    if page.status_code != 200:
        raise ReadProblem("페이지를 읽지 못했습니다.", code="http_error", status_code=page.status_code)
    # 'noindex' and 'noarchive' ask search engines not to show the page or a copy of it to the public.
    # A comparison that stays on this computer does neither.
    return {d.lower() for d in page.robots_directives}


def history_page(page: PageRead) -> PageRead:
    """Remove credentials before selecting text or facts for a comparison, including model inputs."""
    doc = page.document
    final = redact_urls(page.final_url)
    if doc is not None:
        markup = redact_urls(doc.text)
        if markup != doc.text or final != page.final_url:
            doc = ParsedPage(markup.encode(), final, "text/html; charset=utf-8")
    return replace(page, url=redact_urls(page.url), final_url=final, title=redact_urls(page.title),
                   markdown=redact_urls(page.markdown), metadata=redact_links(page.metadata),
                   document=doc, canonical_url=redact_links(page.canonical_url), links=redact_links(page.links),
                   images=redact_links(page.images), html=redact_links(page.html), raw_html=redact_links(page.raw_html))
