"""General web discovery: search metadata, not fetched or verified full text.

API references checked 2026-11-30:
https://github.com/deedy5/ddgs#1-text
https://docs.searxng.org/dev/search_api.html

Category presets are transparent search starting points. They are deliberately
independent of the personalized source catalogue and are never fetch allowlists.
Only explicitly requested domains impose a returned-URL domain boundary.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import re
import threading
import time
from collections.abc import Mapping
from contextlib import AsyncExitStack
from contextvars import ContextVar
from dataclasses import dataclass, field
from hashlib import sha256
from math import isfinite
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from itertools import islice
from urllib.parse import urlsplit

import httpx

from ._korean_institution import named_source_index
from .config import SEARCH_CREDENTIALS
from .network import USER_AGENT
from .provider_health import ProviderHealth, ProviderResult, SearchProvider, bounded_retry_after
from .query_formulation import _QUOTES
from .search_providers import SEARCH_NOTICE, contains_search_secret, search_warning
from .urls import _is_public, host_matches, normalize_url, retry_after_seconds

KNOWN_SOURCE_ACTION = (
    "With an independently known public source in scope, call research_web once with the same "
    "query and urls=[public_url] for a page or root_url=site_root for a site. Preserve saving "
    "preferences. Never infer a URL from a relative link. Otherwise report the gap and stop "
    "without repeating the search."
)

_SEARCH_TIMEOUT = 12.0
_DISCOVERY_TIMEOUT = 25.0
_HEDGE_DELAY = 6.0
_DISPATCHED = ContextVar("search_request_dispatched", default=False)
_DDGS_NOTES: ContextVar[dict | None] = ContextVar("ddgs_notes", default=None)
_SEARX_LANGUAGE: ContextVar[str | None] = ContextVar("searx_language", default=None)
# DDGS 9.16 shuffles auto and groups Yahoo and DuckDuckGo together.
# Select a single member of that group alongside independent sources.
# DDGS still controls engine priorities and execution. Its other engines refuse requests from a program or leave them
# unanswered until our own time limit: auto took 11 to 12 of the 12 seconds for what these three find in two.
_DDGS_BACKEND = "yahoo,startpage,wikipedia"
_KOREAN_REGION = "kr-ko"
_HANGUL = re.compile(r"[\u1100-\u11ff\u3131-\u318e\ua960-\ua97c가-힣\ud7b0-\ud7fb]")
_SITE_OPERATOR = re.compile(r"(?<!\w)site:[^\s()]+", re.IGNORECASE)
# Preserve literal addresses and bare DNS names, including IDNs, but allow versions like 2.1.
_ADDRESS_HINT = re.compile(r"://|[\w-]\.(?:[^\W\d_]{2}|\d{1,3}\.\d{1,3}\.\d{1,3})", re.I)
_DDGS_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="web-discovery")
_DDGS_SLOTS = threading.BoundedSemaphore(2)
_MAX_RESPONSE = 2 * 1024 * 1024
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")

_KOREAN_CATEGORY_SEEDS = {
    "government": ("한국 행정·입법·사법기관", "go.kr"),
    "university": ("한국 대학·대학원", "ac.kr"),
}
CATEGORY_SOURCES = {
    "all": (),
    "university": (
        ("Stanford University", "stanford.edu"),
        ("Massachusetts Institute of Technology", "mit.edu"),
        ("Yale University", "yale.edu"),
        ("University of California, Berkeley", "berkeley.edu"),
        ("University of Oxford", "ox.ac.uk"),
    ),
    "government": (
        ("US Securities and Exchange Commission", "sec.gov"),
        ("US Government Publishing Office", "govinfo.gov"),
        ("US Department of the Treasury", "treasury.gov"),
        ("Board of Governors of the Federal Reserve System", "federalreserve.gov"),
        ("NASA", "nasa.gov"),
        ("UK Government", "gov.uk"),
    ),
    "news": (
        ("Reuters", "reuters.com"),
        ("Associated Press", "apnews.com"),
        ("BBC", "bbc.com"),
        ("The Guardian", "theguardian.com"),
        ("Yonhap News Agency", "yna.co.kr"),
        ("The Hankyoreh", "hani.co.kr"),
    ),
    "technology": (
        ("OpenAI", "openai.com"),
        ("Anthropic", "anthropic.com"),
        ("Claude documentation", "claude.com"),
        ("Google", "google.com"),
        ("Google AI for Developers", "ai.google.dev"),
        ("Microsoft Learn", "learn.microsoft.com"),
        ("Amazon Web Services", "aws.amazon.com"),
        ("NVIDIA Developer", "developer.nvidia.com"),
        ("Apple Developer", "developer.apple.com"),
        ("WebKit", "webkit.org"),
    ),
    "policy": (
        ("OpenAI policies", "openai.com"),
        ("Anthropic policies", "anthropic.com"),
        ("Google policies", "policies.google.com"),
        ("Microsoft legal", "microsoft.com"),
        ("AWS legal", "aws.amazon.com"),
        ("NVIDIA legal", "nvidia.com"),
        ("Apple legal", "apple.com"),
    ),
    "admissions": (
        ("한국 대학·학술기관 도메인", "ac.kr"),
        ("대입정보포털 어디가", "adiga.kr"),
        ("한국대학교육협의회", "kcue.or.kr"),
    ),
}


class _UnconfirmedEmpty(ValueError):
    pass


class _Busy(RuntimeError):
    pass


_FALLBACK_HINT = (
    "Configure SEARXNG_URL to enable a fallback search engine, or use search_literature / "
    "search_public_documents for scholarly and official sources."
)


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag in {"script", "style"} and self.hidden:
            self.hidden -= 1

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def _plain(value, limit=2000):
    if not isinstance(value, str):
        return ""
    parser = _Text()
    parser.feed(value[: limit * 4])
    return " ".join(" ".join(parser.parts).split())[:limit]


def normalize_domains(domains) -> list[str]:
    if domains is None:
        return []
    if not isinstance(domains, (list, tuple)) or len(domains) > 10:
        raise ValueError("domains must be a list of at most 10 bare domain names.")
    results = []
    for value in domains:
        if (
            not isinstance(value, str)
            or not value
            or any(c.isspace() or ord(c) < 32 for c in value)
        ):
            raise ValueError("domains must contain bare domain names without spaces or operators.")
        try:
            domain = value.removesuffix(".").encode("idna").decode("ascii").lower()
        except UnicodeError as exc:
            raise ValueError("Invalid internationalized domain name.") from exc
        labels = domain.split(".")
        if (
            not 1 <= len(domain) <= 253
            or len(labels) < 2
            or any(not _LABEL.fullmatch(label) for label in labels)
            or all(label.isdecimal() for label in labels)
        ):
            raise ValueError(
                "domains must contain valid bare DNS names, not URLs, IPs or operators."
            )
        if domain not in results:
            results.append(domain)
    return results


def _matches_domain(host: str, domains: list[str]) -> bool:
    return any(host_matches(host, domain) for domain in domains)


def _publication(item: dict) -> tuple[str | None, str | None, str | None]:
    """Use only explicit provider fields; never infer dates from snippets/footers."""
    for field_name in ("published_at", "publishedDate", "published_date", "date"):
        value = item.get(field_name)
        if value is None or value == "":
            continue
        if isinstance(value, (datetime, date)):
            return value.isoformat(), field_name, value.isoformat()
        if not isinstance(value, str):
            continue
        raw = value.strip()[:128]
        try:
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
                return date.fromisoformat(raw).isoformat(), field_name, raw
            if re.match(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", raw):
                return datetime.fromisoformat(raw).isoformat(), field_name, raw
            parsed = parsedate_to_datetime(raw)
            return parsed.isoformat(), field_name, raw
        except (TypeError, ValueError, OverflowError):
            return None, field_name, raw
    return None, None, None


def _result_url(item: dict, source: str):
    if source == "openai_web_search":
        return item.get("url")
    return item.get("href") or item.get("url") or item.get("link")


def _relative_link(value) -> bool:
    if not isinstance(value, str) or not 0 < len(value) <= 8192:
        return False
    value = value.strip()
    if not value or any(char.isspace() for char in value):
        return False
    try:
        return not urlsplit(value).scheme
    except ValueError:
        return False


def _candidate(item: dict, source: str, category: str) -> dict | None:
    official = source == "openai_web_search"
    if official and item.get("structured_source") is not True:
        return None
    raw_url = _result_url(item, source)
    if not isinstance(raw_url, str):
        return None
    try:
        url = normalize_url(raw_url)
        host = (urlsplit(url).hostname or "").rstrip(".")
        if not host or host.endswith((".localhost", ".local", ".internal", ".home.arpa")):
            return None
        try:
            address = ipaddress.ip_address(host)
            if not _is_public(str(address)):
                return None
        except ValueError:
            if "." not in host.rstrip("."):
                return None
    except (ValueError, TypeError):
        return None
    title = _plain(item.get("title"), 1000)
    if official and (item.get("title_generated") is True or item.get("title_available") is False):
        title = ""
    if not title and not official:
        return None
    published, date_source, raw_date = (None, None, None) if official else _publication(item)
    candidate = {
        "url": url,
        "title": title,
        "snippet": ""
        if official
        else _plain(item.get("body") or item.get("snippet") or item.get("content")),
        "published_at": published,
        "publication_date_source": date_source,
        "publication_date_raw": raw_date,
        "source_engine": source,
        "category": category,
        "metadata_only": True,
        "content_read": False,
    }
    if official:
        candidate.update(structured_source=True, title_available=bool(title), title_generated=False)
        for key in ("provider_return_order", "provider_citation_order"):
            order = item.get(key)
            if type(order) is int and 1 <= order <= _MAX_RESPONSE:
                candidate[key] = order
        for key, allowed in (
            ("provider_source_origin", ("search", "citation", "search_and_citation")),
            ("provider_selection_reason", ("search_source_order", "typed_url_citation")),
        ):
            value = item.get(key)
            if value in allowed:
                candidate[key] = value
        for key in ("provider_source_url", "provider_citation_url"):
            raw = item.get(key)
            if isinstance(raw, str):
                try:
                    if normalize_url(raw) == url:
                        candidate[key] = raw
                except ValueError:
                    continue
    return candidate


def _retry_after(response: httpx.Response) -> float | None:
    return retry_after_seconds(response.headers.get("retry-after"), cap=300.0)


def _legacy_failure(exc: Exception) -> ProviderResult:
    name = type(exc).__name__
    text = str(exc)
    retry_after = None
    if isinstance(exc, _Busy):
        outcome = "busy_local"
    elif isinstance(exc, _UnconfirmedEmpty):
        outcome = "ambiguous_empty_or_error"
    elif isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        outcome = "timeout"
    elif isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        outcome = {429: "ratelimited", 401: "auth_error", 403: "auth_error"}.get(code, "http_error")
        retry_after = _retry_after(exc.response)
    elif isinstance(exc, httpx.TransportError):
        outcome = "network_error"
    elif type(exc).__module__ == "ddgs.exceptions":
        outcome = {
            "TimeoutException": "timeout",
            "RatelimitException": "ratelimited",
        }.get(name, "ambiguous_empty_or_error")
        if name == "DDGSException" and text == "query is mandatory.":
            outcome = "invalid_response"
    else:
        outcome = "invalid_response"
    return ProviderResult(
        outcome=outcome,
        error_type=name,
        error_class=outcome,
        error_message_sha256=sha256(text.encode("utf-8", "replace")).hexdigest(),
        retry_after_s=retry_after,
    )


_SUCCESS = frozenset({"ok", "empty"})
_PROVIDER_OUTCOMES = _SUCCESS | {
    "blocked",
    "ratelimited",
    "timeout",
    "busy_local",
    "network_error",
    "http_error",
    "auth_error",
    "quota_exhausted",
    "invalid_response",
    "ambiguous_empty_or_error",
    "skipped_open_circuit",
    "skipped_deadline",
    "skipped_unconfigured",
    "skipped_daily_cap",
    "cancelled",
}
_SAFE_ERROR = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")
_SAFE_HASH = re.compile(r"[a-f0-9]{64}")
_OFFICIAL_RESPONSE_STATUSES = frozenset(
    {
        "completed",
        "failed",
        "in_progress",
        "incomplete",
        "cancelled",
        "queued",
        "unknown",
    }
)
_OFFICIAL_SEARCH_STATUSES = (
    "in_progress",
    "searching",
    "completed",
    "failed",
    "incomplete",
    "unknown",
)
_OFFICIAL_COST_BASES = frozenset({"reported_search_requests", "observed_search_records", "unknown"})


def _finite_amount(value) -> float | None:
    if type(value) in {float, int} and 0 <= value < float("inf"):
        return float(value)
    return None


def _error_label(value, pattern=_SAFE_ERROR) -> str | None:
    return value if isinstance(value, str) and pattern.fullmatch(value) else None


def _count_fields(value, keys: tuple[str, ...]) -> dict:
    return {
        key: value[key]
        for key in keys
        if isinstance(value, dict) and type(value.get(key)) is int and 0 <= value[key] <= 2**31 - 1
    }


def _safe_provider_metadata(metadata: dict) -> dict:
    """Keep typed OpenAI usage and status fields separate from source metadata."""
    safe = _count_fields(metadata, ("web_search_count", "completed_search_count", "http_status"))
    response_status = metadata.get("response_status")
    if isinstance(response_status, str) and response_status in _OFFICIAL_RESPONSE_STATUSES:
        safe["response_status"] = response_status
    cost_basis = metadata.get("cost_basis")
    if isinstance(cost_basis, str) and cost_basis in _OFFICIAL_COST_BASES:
        safe["cost_basis"] = cost_basis
    if type(metadata.get("cost_uncertain")) is bool:
        safe["cost_uncertain"] = metadata["cost_uncertain"]
    debit = _finite_amount(metadata.get("budget_debit_usd"))
    if debit is not None:
        safe["budget_debit_usd"] = debit

    raw_usage = metadata.get("usage")
    if isinstance(raw_usage, dict):
        usage = _count_fields(raw_usage, ("input_tokens", "output_tokens", "total_tokens"))
        for key, names in (
            ("input_tokens_details", ("cached_tokens", "cache_write_tokens")),
            ("output_tokens_details", ("reasoning_tokens",)),
        ):
            details = _count_fields(raw_usage.get(key), names)
            if details:
                usage[key] = details
        safe["usage"] = usage

    tool_usage = metadata.get("tool_usage")
    if isinstance(tool_usage, dict):
        search = _count_fields(tool_usage.get("web_search"), ("num_requests",))
        safe["tool_usage"] = {"web_search": search} if search else {}
    statuses = metadata.get("web_search_status_counts")
    if isinstance(statuses, dict):
        safe["web_search_status_counts"] = {
            kind: counts
            for kind in ("search", "open_page", "find_in_page", "unknown")
            if (counts := _count_fields(statuses.get(kind), _OFFICIAL_SEARCH_STATUSES))
        }
    return safe


def _query_text(value, max_length: int) -> str:
    if (
        not isinstance(value, str)
        or not 1 <= len(value.strip()) <= max_length
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
    ):
        raise ValueError(
            f"query must contain 1 to {max_length} characters without control characters."
        )
    return value.strip()


def _site_suffix(hints: list[str]) -> str:
    if len(hints) == 1:
        return f" site:{hints[0]}"
    if hints:
        return " (" + " OR ".join(f"site:{domain}" for domain in hints) + ")"
    return ""


def _korean_terms(query: str) -> bool:
    """Do not infer the request language from quoted examples or a site: host."""
    if not _HANGUL.search(query):
        return False
    start = 0
    for quote in _QUOTES.finditer(query):
        if _HANGUL.search(_SITE_OPERATOR.sub(" ", query[start : quote.start()])):
            return True
        if quote.lastgroup == "uncertain":
            return False
        start = quote.end()
    return bool(_HANGUL.search(_SITE_OPERATOR.sub(" ", query[start:])))


def _prefer_korean(language: str | None, raw: str, query: str) -> bool:
    if language is not None:
        return isinstance(language, str) and language.lower() in {"ko", "ko-kr"}
    # Formulation can remove a Korean request wrapper or add a topic hint.
    return _korean_terms(raw) or (query != raw and _korean_terms(query))


def _diversify_hosts(candidates: list[dict]) -> list[dict]:
    """Keep two per host first, then restore deferred rows in provider order."""
    seen = {}
    first, deferred = [], []
    for candidate in candidates:
        host = (urlsplit(candidate["url"]).hostname or "").rstrip(".")
        prefix, _, rest = host.partition(".")
        if prefix in {"m", "www"} and "." in rest:
            host = rest
        seen[host] = seen.get(host, 0) + 1
        if seen[host] <= 2:
            first.append(candidate)
        else:
            deferred.append(candidate)
    return first + deferred


@dataclass
class _SearchRun:
    started: float
    deadline: float
    limit: int
    domains: list[str]
    category: str
    language: str | None
    context: str | None
    raw_query: str
    attempts: list[dict] = field(default_factory=list)
    batches: dict[str, list[dict]] = field(default_factory=dict)
    invalid: int = 0
    filtered: int = 0

    def korean_ddgs(self, provider: str, query: str) -> bool:
        return provider == "ddgs" and _prefer_korean(self.language, self.raw_query, query)

    def unrestricted_query(self, query: str) -> bool:
        if self.domains or self.category != "all":
            return False
        return not any(
            _QUOTES.search(text) or _SITE_OPERATOR.search(text) or _ADDRESS_HINT.search(text)
            for text in (self.raw_query, query)
        )

    def merged(self, providers: list[str], limit: int) -> list[dict]:
        batches = [self.batches.get(provider, []) for provider in providers]
        seen = set()
        results = []
        for rank in range(max(map(len, batches), default=0)):
            for batch in batches:
                if rank >= len(batch):
                    continue
                candidate = batch[rank]
                if candidate["url"] in seen:
                    continue
                seen.add(candidate["url"])
                results.append(candidate)
                if len(results) == limit:
                    return results
        return results


class WebDiscovery:
    def __init__(
        self,
        fetcher,
        *,
        profile="lite",
        searxng_url="",
        openai_provider: SearchProvider | None = None,
        keyed_providers: Mapping[str, SearchProvider] | None = None,
        ddgs_search="on",
        discovery_policy="fallback",
    ):
        if ddgs_search not in {"on", "off"}:
            raise ValueError("ddgs_search must be on or off.")
        if discovery_policy not in {"fallback", "parallel"}:
            raise ValueError("discovery_policy must be fallback or parallel.")
        if profile not in {"lite", "full"}:
            raise ValueError("profile must be lite or full.")
        if searxng_url:
            parsed = urlsplit(searxng_url)
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.hostname
                or parsed.username is not None
                or parsed.password is not None
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError(
                    "SEARXNG_URL must be an HTTP(S) operator URL without credentials or query."
                )
            searxng_url = normalize_url(searxng_url).rstrip("/")
        self.fetcher = fetcher
        self.profile = profile
        self.searxng_url = searxng_url
        self._http_slots = asyncio.Semaphore(2)
        self._openai_provider = openai_provider
        keyed = {} if keyed_providers is None else keyed_providers
        if not isinstance(keyed, Mapping) or any(
            name not in SEARCH_CREDENTIALS or getattr(engine, "name", None) != name
            for name, engine in keyed.items()
        ):
            raise ValueError("인증 검색 공급자 이름과 설정을 확인하세요.")
        self._keyed_providers = {name: keyed[name] for name in SEARCH_CREDENTIALS if name in keyed}
        if contains_search_secret(self._keyed_providers.values(), self.searxng_url):
            raise ValueError("SearXNG 주소에 인증값을 포함할 수 없습니다.")
        self._ddgs_search = ddgs_search
        self._policy = discovery_policy

    async def aclose(self) -> None:
        async with AsyncExitStack() as stack:
            for engine in self._keyed_providers.values():
                stack.push_async_callback(engine.aclose)
            if self._openai_provider is not None:
                stack.push_async_callback(self._openai_provider.aclose)

    def _providers(self, allow_model: bool = True) -> list[str]:
        providers = []
        if self.profile == "full" and self.searxng_url:
            providers.append("searxng")
        elif self.profile == "lite" and self._ddgs_search == "on":
            providers.append("ddgs")
        providers.extend(self._keyed_providers)
        if allow_model and self._openai_provider is not None:
            providers.append("openai_web_search")
        if self.searxng_url and "searxng" not in providers:
            providers.append("searxng")
        return providers

    def _health_identity(self, provider: str) -> str:
        if provider == "searxng":
            return f"searxng:{sha256(self.searxng_url.encode('utf-8')).hexdigest()}"
        return provider

    async def _search_ddgs(self, query: str, limit: int) -> list[dict]:
        from ddgs import DDGS

        # Capture the task-local choice before crossing the worker-thread boundary.
        metadata = _DDGS_NOTES.get()
        observed = {}
        options = {"backend": _DDGS_BACKEND}
        if region := (metadata or {}).get("configured_region"):
            options["region"] = region

        # Admission is process-wide and nonblocking. A timed-out/cancelled Python
        # thread cannot be killed safely, so its slot stays occupied until it exits.
        if not _DDGS_SLOTS.acquire(blocking=False):
            raise _Busy("Web search workers are still occupied.")

        def run():
            from ._ddgs_yahoo import yahoo_mobile_layout

            client = DDGS(timeout=10)
            with yahoo_mobile_layout(client, _MAX_RESPONSE, observed=observed):
                rows = client.text(query, max_results=min(limit * 3, 60), **options)
            # Do not turn an empty mapping or string into a successful empty search.
            if isinstance(rows, (dict, str, bytes)):
                raise ValueError("Invalid DDGS result collection.")
            return list(islice(rows, 60))

        try:
            worker = _DDGS_EXECUTOR.submit(run)
        except BaseException:
            _DDGS_SLOTS.release()
            raise
        _DISPATCHED.set(True)
        worker.add_done_callback(lambda _: _DDGS_SLOTS.release())
        pending = asyncio.wrap_future(worker)

        def consume(future):
            if not future.cancelled():
                future.exception()

        pending.add_done_callback(consume)
        try:
            return await asyncio.wait_for(asyncio.shield(pending), timeout=_SEARCH_TIMEOUT)
        finally:
            # The worker never owns the receipt. A late result cannot change
            # an already returned failure or the metadata of the next call.
            if metadata is not None and pending.done() and not pending.cancelled():
                metadata.update(observed)

    async def _search_searxng(self, query: str, limit: int) -> list[dict]:
        if self._http_slots.locked():
            raise _Busy("SearXNG search workers are still occupied.")
        params = {"q": query, "categories": "general", "format": "json"}
        if language := _SEARX_LANGUAGE.get():
            params["language"] = language
        async with asyncio.timeout(20), self._http_slots:
            async with (
                httpx.AsyncClient(
                    timeout=12,
                    trust_env=False,
                    follow_redirects=False,
                    headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"},
                ) as client,
                self._searx_request(
                    client,
                    "GET",
                    f"{self.searxng_url}/search",
                    params=params,
                ) as response,
            ):
                response.raise_for_status()
                if response.headers.get("content-encoding", "identity").lower() not in {
                    "",
                    "identity",
                }:
                    raise ValueError("Compressed SearXNG metadata is not accepted.")
                length = response.headers.get("content-length", "")
                if length.isdecimal() and int(length) > _MAX_RESPONSE:
                    raise ValueError("SearXNG response exceeds 2 MiB.")
                content = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(content) + len(chunk) > _MAX_RESPONSE:
                        raise ValueError("SearXNG response exceeds 2 MiB.")
                    content.extend(chunk)
            payload = json.loads(content)
            if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
                raise ValueError("SearXNG response has no results array.")
            if not payload["results"] and payload.get("unresponsive_engines"):
                raise _UnconfirmedEmpty(
                    "SearXNG returned an empty array with unresponsive engines."
                )
            return payload["results"][: min(limit * 3, 60)]

    @staticmethod
    def _searx_request(client: httpx.AsyncClient, *args, **kwargs):
        _DISPATCHED.set(True)
        return client.stream(*args, **kwargs)

    async def _dispatch(self, provider: str, query: str, run: _SearchRun) -> ProviderResult:
        engine = self._openai_provider if provider == "openai_web_search" else self._keyed_providers.get(provider)
        if engine is not None:
            language = run.language
            if language is None and provider in self._keyed_providers and _prefer_korean(None, run.raw_query, query):
                language = "ko"
            return await engine.search(
                query,
                min(run.limit * 3, 60),
                deadline=run.deadline,
                language=language,
                context=run.context,
            )
        engine = self._search_searxng if provider == "searxng" else self._search_ddgs
        rows = await engine(query, run.limit)
        if not isinstance(rows, list):
            raise ValueError("Search provider returned an invalid result list.")
        return ProviderResult(results=rows)

    def _candidates(self, provider: str, rows: list[dict], run: _SearchRun) -> tuple[list[dict], dict]:
        # Account for each examined row once, before merging providers or applying the output limit.
        candidates = {}
        rows = rows[:60]
        counts = dict(examined=len(rows), relative_url=0, invalid=0, domain_filtered=0, duplicate=0)
        for rank, item in enumerate(rows, start=1):
            if not isinstance(item, dict):
                counts["invalid"] += 1
                continue
            try:
                candidate = _candidate(item, provider, run.category)
            except (AssertionError, ValueError, IndexError):
                # Malformed markup or dates can also fail in the stdlib parsers.
                if provider not in self._keyed_providers:
                    raise
                candidate = None
            if candidate and self._keyed_providers and contains_search_secret(
                self._keyed_providers.values(), *candidate.values()
            ):
                candidate = None
            if candidate is None:
                relative = _relative_link(_result_url(item, provider))
                counts["relative_url" if relative else "invalid"] += 1
                continue
            host = urlsplit(candidate["url"]).hostname or ""
            if run.domains and not _matches_domain(host, run.domains):
                counts["domain_filtered"] += 1
                continue
            if candidate["url"] in candidates:
                counts["duplicate"] += 1
                continue
            candidate["provider_local_rank"] = rank
            candidates[candidate["url"]] = candidate
        run.filtered += counts["domain_filtered"]
        run.invalid += counts["invalid"] + counts["relative_url"]
        return list(candidates.values()), counts

    async def _attempt(self, provider: str, query: str, role: str, run: _SearchRun) -> dict:
        started = time.monotonic()
        health = ProviderHealth(self._health_identity(provider))
        attempt = dict(
            provider=provider,
            backend="ordered" if provider == "ddgs" else None,
            query_role=role,
            effective_query=query,
            t_offset_ms=round(1000 * (started - run.started), 3),
            elapsed_ms=0.0,
            result_count=0,
            error_type=None,
            error_class=None,
            error_message_sha256=None,
            retry_after_s=None,
            estimated_cost_usd=None,
            request_dispatched=False,
        )
        korean_ddgs = run.korean_ddgs(provider, query)
        searx_language = None
        if provider in self._keyed_providers:
            attempt["provider_metadata"] = {"notice": SEARCH_NOTICE}
        elif provider == "ddgs":
            # These are configured arguments, not a trace of individual engine requests.
            attempt["provider_metadata"] = {"configured_backend": _DDGS_BACKEND}
            if korean_ddgs:
                attempt["backend"] = "korean_ordered"
                attempt["provider_metadata"]["configured_region"] = _KOREAN_REGION
        elif provider == "searxng" and _prefer_korean(run.language, run.raw_query, query):
            searx_language = "ko"
            attempt["provider_metadata"] = {"configured_language": searx_language}
        run.attempts.append(attempt)
        if (
            provider == "openai_web_search" and not getattr(self._openai_provider, "enabled", True)
        ) or started >= run.deadline:
            outcome = "skipped_deadline" if started >= run.deadline else "skipped_unconfigured"
            breaker, delay = health.snapshot()
            attempt.update(
                outcome=outcome, breaker_before=breaker, breaker_after=breaker, retry_after_s=delay
            )
            return attempt
        admission = health.begin()
        attempt["breaker_before"] = admission.before
        if not admission.allowed:
            attempt.update(
                outcome="skipped_open_circuit",
                breaker_after=admission.before,
                retry_after_s=admission.retry_after_s,
            )
            return attempt

        dispatch_token = _DISPATCHED.set(False)
        searx_token = _SEARX_LANGUAGE.set(searx_language)
        ddgs_token = _DDGS_NOTES.set(attempt.get("provider_metadata") if provider == "ddgs" else None)
        outcome = "cancelled"
        retry_after = None
        budget = asyncio.timeout(max(0.0, run.deadline - time.monotonic()))
        try:
            try:
                async with budget:
                    result = await self._dispatch(provider, query, run)
                if not isinstance(result, ProviderResult) or not isinstance(result.results, list):
                    raise ValueError("Search provider returned an invalid result envelope.")
            except asyncio.CancelledError as exc:
                attempt["request_dispatched"] = getattr(exc, "request_dispatched", False) is True
                raise
            except Exception as exc:
                if budget.expired() and exc.__cause__ is not None:
                    attempt["request_dispatched"] = (
                        getattr(exc.__cause__, "request_dispatched", False) is True
                    )
                result = _legacy_failure(exc)

            outcome = result.outcome if result.outcome in _PROVIDER_OUTCOMES else "invalid_response"
            metadata = result.metadata if isinstance(result.metadata, dict) else {}
            dispatched = (
                attempt["request_dispatched"]
                or _DISPATCHED.get()
                or metadata.get("request_dispatched") is True
            )
            if budget.expired() or (outcome in _SUCCESS and time.monotonic() >= run.deadline):
                outcome = "timeout" if dispatched else "skipped_deadline"
            if outcome in _SUCCESS:
                candidates, counts = self._candidates(provider, result.results, run)
                attempt["candidate_counts"] = counts
                if not candidates and counts["examined"] and not counts["domain_filtered"]:
                    outcome = "invalid_response"
                else:
                    outcome = "ok" if candidates else "empty"
                    if candidates:
                        korean_keyword = korean_ddgs or searx_language is not None
                        unrestricted = korean_keyword and run.unrestricted_query(query)
                        if unrestricted and not run.context and run.limit > 1 and len(candidates) > 2:
                            index = named_source_index(run.raw_query, query, candidates)
                            if index is not None and index > 1:
                                candidates.insert(1, candidates.pop(index))
                                attempt["provider_metadata"]["named_source_reordered"] = True
                        if korean_ddgs and unrestricted:
                            ordered = _diversify_hosts(candidates)
                            if ordered != candidates:
                                attempt["provider_metadata"]["host_diversified"] = True
                                candidates = ordered
                        run.batches.setdefault(provider, []).extend(candidates)
                        attempt["result_count"] = len(candidates)
            retry_after = bounded_retry_after(result.retry_after_s)
            attempt.update(
                backend=_error_label(result.backend) or attempt["backend"],
                error_type=_error_label(result.error_type),
                error_class=_error_label(result.error_class),
                error_message_sha256=_error_label(result.error_message_sha256, _SAFE_HASH),
                estimated_cost_usd=_finite_amount(result.estimated_cost_usd),
                request_dispatched=dispatched,
            )
            if provider == "openai_web_search":
                safe_metadata = _safe_provider_metadata(metadata)
                if safe_metadata:
                    attempt["provider_metadata"] = safe_metadata
        finally:
            attempt["request_dispatched"] |= _DISPATCHED.get()
            _DDGS_NOTES.reset(ddgs_token)
            _SEARX_LANGUAGE.reset(searx_token)
            _DISPATCHED.reset(dispatch_token)
            breaker, delay = health.finish(admission, outcome, retry_after)
            attempt.update(
                outcome=outcome,
                elapsed_ms=round(1000 * (time.monotonic() - started), 3),
                retry_after_s=delay if delay is not None else retry_after,
                breaker_after=breaker,
            )
        return attempt

    async def _schedule(self, providers: list[str], query: str, role: str, run: _SearchRun) -> None:
        counts = {
            provider: sum(row["provider"] == provider for row in run.attempts)
            for provider in providers
        }
        remaining = iter(provider for provider in providers if counts[provider] < 2)
        active = {}
        parallel = self._policy == "parallel"

        def start(provider: str) -> asyncio.Task:
            counts[provider] += 1
            task = asyncio.create_task(self._attempt(provider, query, role, run))
            active[task] = provider
            return task

        latest = None
        next_provider = next(remaining, None)
        hedge = run.started
        try:
            while active or next_provider is not None:
                if next_provider is not None and (parallel or latest is None):
                    latest = start(next_provider)
                    next_provider = next(remaining, None)
                    hedge = time.monotonic() + _HEDGE_DELAY
                    if parallel:
                        continue
                timeout = None
                if next_provider is not None:
                    timeout = max(0.0, min(hedge, run.deadline) - time.monotonic())
                done, _ = await asyncio.wait(
                    active, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
                )
                for task in tuple(active):
                    if task not in done:
                        continue
                    provider = active.pop(task)
                    attempt = task.result()
                    # The ordered DDGS request already offers multiple engines in one call.
                    if (
                        attempt["outcome"] == "network_error"
                        and not run.korean_ddgs(provider, query)
                        and counts[provider] == 1
                        and attempt["breaker_after"] == "closed"
                        and run.deadline - time.monotonic() >= 15
                    ):
                        start(provider)
                if not parallel and len(run.merged(providers, 3)) == 3:
                    return
                # A finished current provider or the hedge timer justifies
                # expanding the route. A retry can run beside the next provider.
                if latest in done or not done:
                    latest = None
        finally:
            for task in active:
                if not task.done():
                    task.cancel()
            if active:
                await asyncio.gather(*active, return_exceptions=True)

    async def search(
        self,
        query,
        limit=10,
        domains=None,
        category="all",
        *,
        queries: list[str] | None = None,
        deadline: float | None = None,
        language: str | None = None,
        context: str | None = None,
        allow_model: bool = True,
    ) -> dict:
        started = time.monotonic()
        if type(allow_model) is not bool:
            raise ValueError("allow_model에는 참 또는 거짓을 지정하세요.")
        raw = _query_text(query, 500 if queries is None else 2000)
        if queries is None:
            variants = [raw]
            role = "raw"
        elif isinstance(queries, list) and 1 <= len(queries) <= 2:
            variants = list(dict.fromkeys(_query_text(value, 500) for value in queries))
            role = "primary"
        else:
            raise ValueError("queries must contain one or two search queries.")
        if deadline is not None and (type(deadline) not in {int, float} or not isfinite(deadline)):
            raise ValueError("deadline must be a finite monotonic timestamp.")
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("limit must be an integer from 1 to 20.")
        if not isinstance(category, str) or category not in CATEGORY_SOURCES:
            raise ValueError("category must be one of: " + ", ".join(CATEGORY_SOURCES) + ".")
        requested = normalize_domains(domains)
        sources = CATEGORY_SOURCES[category]
        if (not requested and category in _KOREAN_CATEGORY_SEEDS
                and _prefer_korean(language, raw, variants[0])):
            sources = (_KOREAN_CATEGORY_SEEDS[category], *sources)
        presets = [{"name": name, "domain": domain} for name, domain in sources]
        suffix = _site_suffix(requested or [entry["domain"] for entry in presets])
        effective_query = variants[0] + suffix
        if contains_search_secret(self._keyed_providers.values(), raw, *variants, suffix, context, language):
            raise ValueError("검색어와 검색 조건에 인증값을 포함할 수 없습니다.")
        providers = self._providers(allow_model)
        source = providers[0] if providers else "searxng" if self.profile == "full" else None
        scope_note = (
            "Explicit domains replace category site: operators and restrict returned URLs to those hosts "
            "and their subdomains using a local post-filter."
            if requested
            else "Category presets add site: operators that narrow the engine query to non-exhaustive "
            "starting points. They are not an access allowlist; category results have no local domain filter. "
            "Use category='all' or explicit domains to search beyond these starting points."
            if presets
            else "General web discovery is not restricted to the personalized source catalogue."
        )
        if category == "policy":
            scope_note += (
                " Official legal hosts are starting points only. Service/product terms and website access "
                "or crawling terms can differ; search metadata does not establish permission to crawl."
            )
        elif category == "admissions":
            scope_note += (
                " Korean academic-domain, Adiga and KCUE sites are starting points only. Domain hints do not "
                "establish a result's official status. This does not verify "
                "admissions requirements, application dates, document completeness or current-year validity."
            )
        output = {
            "results": [],
            "warnings": [],
            "source_engine": source,
            "status": "ok",
            "query": raw,
            "effective_query": effective_query,
            "category": category,
            "requested_domains": requested,
            "category_sources": presets,
            "category_seed_query_applied": bool(presets and not requested),
            "scope_note": scope_note
            + " Results are untrusted search metadata; no target page was read or verified.",
            "metadata_only": True,
        }
        run = _SearchRun(
            started,
            min(started + _DISCOVERY_TIMEOUT, deadline if deadline is not None else float("inf")),
            limit,
            requested,
            category,
            language,
            context,
            raw,
        )
        await self._schedule(providers, effective_query, role, run)
        if len(variants) == 2 and not run.batches and time.monotonic() < run.deadline:
            await self._schedule(providers, variants[1] + suffix, "variant", run)

        results = run.merged(providers, limit)
        chain = list(dict.fromkeys(row["provider"] for row in run.attempts))
        # A fallback that provided enough results may end an in-flight hedge.
        # That receipt stays visible without counting the unused work as a failure.
        failed = [
            row
            for row in run.attempts
            if row["outcome"] not in _SUCCESS and not (row["outcome"] == "cancelled" and results)
        ]
        output.update(
            results=results,
            attempts=run.attempts,
            provider_chain=chain,
            fallback_used=self._policy == "fallback"
            and any(
                row["provider"] != providers[0] and row["request_dispatched"]
                for row in run.attempts
            ),
        )
        if results:
            output.update(
                source_engine=results[0]["source_engine"],
                completeness="partial" if failed else "complete",
            )
        elif not failed and any(row["outcome"] == "empty" for row in run.attempts):
            output.update(status="no_results", completeness="complete")
        else:
            legacy_unconfigured = not providers and self.profile == "full"
            output.update(
                status="unconfigured" if legacy_unconfigured else "error", completeness="failed"
            )
            if not providers:
                output["warnings"].append(
                    "SearXNG general search needs the configured SEARXNG_URL; use Lite for DDGS."
                    if legacy_unconfigured
                    else "No web search provider is configured and enabled."
                )
        if not results:
            output["recovery"] = {"suggested_actions": [KNOWN_SOURCE_ACTION]}
        for row in failed:
            if row["provider"] in self._keyed_providers:
                output["warnings"].append(search_warning(row))
                continue
            reason = row["error_type"]
            reason = f" ({reason})" if reason else ""
            if (
                self._policy == "fallback"
                and row["provider"] == "ddgs"
                and results
                and output["source_engine"] == "searxng"
            ):
                legacy_reason = {
                    "busy_local": "busy",
                    "timeout": "timeout",
                }.get(row["outcome"], row["error_type"] or row["outcome"])
                output["warnings"].append(
                    f"ddgs failed ({legacy_reason}); results come from the configured SearXNG fallback."
                )
            else:
                output["warnings"].append(f"{row['provider']} search: {row['outcome']}{reason}.")
        if failed:
            output["error_code"] = _legacy_error_code(failed[0]["outcome"])
            if len({row["provider"] for row in failed}) > 1:
                output["fallback_error_code"] = _legacy_error_code(failed[-1]["outcome"])
            if output["status"] == "error" and source == "ddgs" and not self.searxng_url:
                output["warnings"][0] += " " + _FALLBACK_HINT
        if run.filtered:
            output["warnings"].append(
                f"Omitted {run.filtered} results outside the explicitly requested domains."
            )
        if run.invalid:
            relative = sum(row.get("candidate_counts", {}).get("relative_url", 0) for row in run.attempts)
            output["warnings"].append(
                f"Omitted {run.invalid} invalid search results including {relative} relative URLs."
            )
        if any(name in self._keyed_providers for name in chain):
            output["warnings"].append(SEARCH_NOTICE)
        return output


def _legacy_error_code(outcome: str) -> str:
    return {"busy_local": "busy", "timeout": "timeout"}.get(
        outcome,
        "provider_error"
        if outcome in {"invalid_response", "ambiguous_empty_or_error"}
        else outcome,
    )
