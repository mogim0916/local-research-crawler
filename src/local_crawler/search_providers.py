"""Search services the user holds a key for, after their official documents of 2026-12-27. Never tried with a real key."""

from __future__ import annotations

import asyncio
import json
import math
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from html import unescape
from urllib.parse import unquote, urlencode, urlsplit

from .config import OTHER_CREDENTIALS, SEARCH_CREDENTIALS, SEARCH_TOKEN, Settings
from .errors import CrawlerNetworkError
from .provider_health import ProviderResult, SearchProvider
from .urls import is_internal_host, normalize_url

SEARCH_NOTICE = (
    "키를 설정한 검색 서비스로 검색어와 사이트 조건이 전송됩니다. "
    "그 서비스의 호출 한도와 요금이 적용됩니다."
)
SEARCH_BODY_LIMIT = 2 * 1024 * 1024
_BAD_TEXT = re.compile(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]")
_TAG = re.compile(r"<[^<>]*>")
_BRAVE_LANGUAGES = frozenset("ar bg bn ca cs da de el en es et eu fi fr gl gu he hi hr hu is it ja kn ko lt lv ml mr ms nb "
                             "nl pa pl ro ru sk sl sr sv ta te th tr uk vi zh-hans zh-hant pt-br pt-pt".split())
_BRAVE_COUNTRIES = frozenset("AR AT AU BE BR CA CH CL CN DE DK ES FI FR GB GR HK ID IN IT JP KR MX MY NL NO NZ PH PL PT "
                             "RU SA SE TR TW US ZA".split())


def _contains(value: str, secrets: tuple[str, ...]) -> bool:
    # Check before and after decoding. Formatting may split a token across HTML tags.
    for _ in range(6):
        text = value.casefold()
        compact = "".join(_TAG.sub("", text).split())
        if any(key in text or key in compact for key in secrets):
            return True
        decoded = unescape(unquote(value))
        if decoded == value:
            return False
        value = decoded
    return True


def _text(value, limit: int) -> bool:
    return type(value) is str and len(value) <= limit and not _BAD_TEXT.search(value)


def _brave_market(language: str) -> dict:
    """Brave answers in English for the United States unless it is told otherwise."""
    name, _, region = language.partition("-")
    region = region.upper()
    if name in {"zh", "pt"}:
        name = {"TW": "zh-hant", "HK": "zh-hant", "BR": "pt-br"}.get(region, {"zh": "zh-hans", "pt": "pt-pt"}[name])
    market = {"country": region if region in _BRAVE_COUNTRIES else {"ko": "KR", "en": "US"}.get(name, "ALL")}
    return market | ({"search_lang": name} if name in _BRAVE_LANGUAGES else {})


def search_request(name: str, query: str, limit: int, credentials: dict, user_agent: str,
                   language: str | None = None) -> tuple[str, dict]:
    """The only wire shapes accepted by SafeFetcher. No caller-supplied URL, header or parameter names."""
    if (type(name) is not str or name not in SEARCH_CREDENTIALS or type(credentials) is not dict
            or credentials.keys() != set(SEARCH_CREDENTIALS[name])
            or any(type(key) is not str or not SEARCH_TOKEN.fullmatch(key) for key in credentials.values())
            or not _text(query, 4096) or not query.strip() or type(limit) is not int or not 1 <= limit <= 20):
        raise ValueError("외부 검색 요청의 인증값이나 검색 조건을 확인하세요.")
    secrets = tuple(key.casefold() for key in credentials.values())
    if _contains(query, secrets) or _contains(user_agent, secrets):
        raise ValueError("외부 검색에 인증값을 포함할 수 없습니다.")
    headers = {"Accept": "application/json"}
    if name == "naver":
        endpoint = "https://openapi.naver.com/v1/search/webkr.json"
        params = {"query": query, "display": limit}
        headers["X-Naver-Client-Id"] = credentials["naver_client_id"]
        headers["X-Naver-Client-Secret"] = credentials["naver_client_secret"]
    elif name == "kakao":
        endpoint = "https://dapi.kakao.com/v2/search/web"
        params = {"query": query, "size": limit}
        headers["Authorization"] = "KakaoAK " + credentials["kakao_rest_api_key"]
    else:
        endpoint = "https://api.search.brave.com/res/v1/web/search"
        params = {"q": query, "count": limit, "text_decorations": "false", **(_brave_market(language) if language else {})}
        headers["X-Subscription-Token"] = credentials["brave_search_api_key"]
    url = endpoint + "?" + urlencode(params)
    if len(url) > 8192:
        raise ValueError("외부 검색 요청 주소가 너무 깁니다.")
    return url, headers


def _object(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError
    return value


def _invalid_constant(value):
    raise ValueError


def _rows(name: str, body: bytes, limit: int, exposes: Callable[[str], bool]) -> list[dict]:
    if type(body) is not bytes or len(body) > SEARCH_BODY_LIMIT:
        raise ValueError
    payload = json.loads(body.decode("utf-8"), object_pairs_hook=_object, parse_constant=_invalid_constant)
    if not isinstance(payload, dict) or payload.keys() & {"error", "errors", "errorCode", "errorType", "errorMessage"}:
        raise ValueError
    if name == "naver":
        items, url_field, snippet_field = payload.get("items"), "link", "description"
    elif name == "kakao":
        items, url_field, snippet_field = payload.get("documents"), "url", "contents"
    else:
        web = payload.get("web")
        items = web.get("results") if isinstance(web, dict) else None
        url_field, snippet_field = "url", "description"
    if not isinstance(items, list):
        raise ValueError

    rows = []
    for item in items[:limit]:
        # Keep an empty slot for rejected rows so discovery can count them and preserve local ranks.
        rows.append({})
        if not isinstance(item, dict):
            continue
        url, title = item.get(url_field), item.get("title")
        snippet = item.get(snippet_field, "")
        date = item.get("datetime", "") if name == "kakao" else ""
        if (not _text(url, 8192) or not _text(title, 4000) or not title.strip()
                or not _text(snippet, 8000) or not _text(date, 128)
                or any(map(exposes, (url, title, snippet, date)))):
            continue
        try:
            clean = normalize_url(url)
        except ValueError:
            continue
        if is_internal_host(urlsplit(clean).hostname or "") or exposes(clean):
            continue
        rows[-1] = {"url": clean, "title": title, "snippet": snippet}
        if date:
            rows[-1]["published_at"] = date
    return rows


def _failure(error: CrawlerNetworkError, dispatched: bool) -> str:
    # A denial still matters when its body exceeded the download or decompression limit.
    if dispatched and error.status_code in {401, 403, 429}:
        return "ratelimited" if error.status_code == 429 else "auth_error"
    if error.code == "timeout":
        return "timeout"
    if error.code in {"too_large", "decode_error", "partial_response"}:
        return "invalid_response"
    if error.code == "http_error":
        return "http_error"
    if error.code in {"non_public_destination", "budget_exhausted", "redirect_out_of_scope"}:
        return "blocked"
    return "network_error"


def search_warning(attempt: dict) -> str:
    messages = {
        "auth_error": "인증이 거부되었습니다. 설정과 이용 권한을 확인하세요.",
        "ratelimited": "호출 한도에 도달했습니다.",
        "http_error": "요청이 거부되었거나 다른 주소로 연결되었습니다.",
        "network_error": "서버에 연결하지 못했습니다.",
        "invalid_response": "검색 요청이나 응답 형식을 확인할 수 없습니다.",
        "timeout": "응답 대기 시간이 초과되었습니다.",
        "blocked": "주소 확인이나 요청 한도에서 중단했습니다.",
        "skipped_open_circuit": "앞선 요청 실패로 잠시 쉬고 있습니다.",
        "skipped_deadline": "남은 시간이 없어 건너뛰었습니다.",
    }
    return f"{attempt['provider']} 검색을 완료하지 못했습니다. " + messages.get(attempt["outcome"], "")


@dataclass
class _KeyedSearch:
    name: str
    fetcher: object = field(repr=False)
    _credentials: dict[str, str] = field(repr=False)
    exposes: Callable[[str], bool] = field(repr=False)
    closed: bool = False

    async def aclose(self) -> None:
        # The service owns the shared fetcher.
        self.closed = True

    async def search(self, query: str, limit: int, *, deadline: float, language: str | None = None,
                     context: str | None = None) -> ProviderResult:
        metadata = {"request_dispatched": False, "notice": SEARCH_NOTICE}

        def dispatched():
            metadata["request_dispatched"] = True

        def failure(outcome, reason=None, retry_after=None):
            return ProviderResult(outcome=outcome, error_type=reason, error_class=outcome,
                                  retry_after_s=retry_after, metadata=metadata)

        if self.closed:
            return failure("skipped_unconfigured")
        if (not _text(query, 4096) or not query.strip() or self.exposes(query)
                or type(limit) is not int or not 1 <= limit <= 60 or type(deadline) not in {float, int}
                or not -math.inf < deadline < math.inf):
            return failure("invalid_response", "invalid_input")
        started = time.monotonic()
        expires = min(deadline, started + 12.0)
        if expires <= started:
            return failure("skipped_deadline")
        limit = min(limit, 20)
        try:
            async with asyncio.timeout(expires - started):
                body = await self.fetcher.fetch_search_api(
                    self.name, query, limit, credentials=self._credentials, on_dispatch=dispatched, language=language,
                )
                rows = _rows(self.name, body, limit, self.exposes)
        except asyncio.CancelledError as exc:
            exc.request_dispatched = metadata["request_dispatched"]
            raise
        except TimeoutError:
            return failure("timeout")
        except CrawlerNetworkError as exc:
            return failure(_failure(exc, metadata["request_dispatched"]), exc.error_code, exc.retry_after)
        except (ValueError, RecursionError):
            return failure("invalid_response", "invalid_response")
        except Exception:
            # Never retain or format an exception from the wire.
            return failure("network_error")
        if expires <= time.monotonic():
            return failure("timeout")
        return ProviderResult(results=rows, outcome="ok" if rows else "empty", metadata=metadata)


def contains_search_secret(providers, *values) -> bool:
    """Check the whole route before any engine receives a query or it becomes a receipt."""
    checks = {engine.exposes for engine in providers if isinstance(engine, _KeyedSearch)}
    return any(exposes(value) for exposes in checks for value in values if isinstance(value, str))


def keyed_providers(settings: Settings, fetcher) -> dict[str, SearchProvider]:
    if not (enabled := settings.keyed_search_providers):
        return {}
    keys = {key: getattr(settings, key) for fields in SEARCH_CREDENTIALS.values() for key in fields}
    other = (getattr(settings, name) for name in OTHER_CREDENTIALS)
    secrets = tuple(value.casefold() for value in (*keys.values(), *other) if isinstance(value, str) and value)

    def exposes(value):
        return _contains(value, secrets)

    agent = getattr(fetcher, "user_agent", None)
    if isinstance(agent, str) and exposes(agent):
        raise ValueError("외부 검색의 사용자 에이전트에 인증값을 포함할 수 없습니다.")
    return {name: _KeyedSearch(name, fetcher, {key: keys[key] for key in SEARCH_CREDENTIALS[name]}, exposes)
            for name in enabled}
