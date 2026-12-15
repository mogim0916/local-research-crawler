"""Structured OpenAI Responses web search, verified 2026-12-11.

Contract: https://developers.openai.com/api/docs/guides/tools-web-search
Pricing: https://developers.openai.com/api/docs/pricing
"""
from __future__ import annotations

import asyncio
from collections import Counter
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from hashlib import sha256
import json
import math
import re
from threading import Lock
import time
from urllib.parse import urlsplit

import httpx

from .network import normalize_url
from .provider_health import ProviderResult

_ENDPOINT = "https://api.openai.com/v1/responses"
_BACKEND = "openai_responses"
_MAX_BODY = 2 * 1024 * 1024
_MODEL_RATES = {
    "gpt-6-luna": (0.10, 0.01, 0.50),
    "gpt-6.2-sol": (2.00, 0.10, 10.00),
    "gpt-6.2-astra": (8.00, 0.40, 40.00),
}
_SEARCH_USD = 0.01
_QUOTA_CODES = frozenset({
    "insufficient_quota", "credit_balance_exhausted", "organization_spend_limit_exceeded",
    "project_spend_limit_exceeded", "api_key_spend_limit_exceeded",
    "organization_usage_limit_exceeded",
})
_RESPONSE_STATUSES = frozenset({
    "completed", "failed", "in_progress", "incomplete", "cancelled", "queued",
})
_WEB_STATUSES = frozenset({"in_progress", "searching", "completed", "failed", "incomplete"})
_ACTIONS = frozenset({"search", "open_page", "find_in_page"})
_LANGUAGE = re.compile(r"[a-z]{2,3}(?:-[A-Za-z]{2})?")
_CONTROL = re.compile(r"[\x00-\x1f\x7f\ud800-\udfff]")
_VISIBLE_ASCII = re.compile(r"[!-~]+")
_daily_lock = Lock()
_daily_day = None
_daily_counts: dict[tuple[bytes, str], int] = {}


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _reserve_dispatch(identity: tuple[bytes, str], cap: int) -> bool:
    """Count admissions across clients, including failed and cancelled dispatches."""
    global _daily_day
    with _daily_lock:
        today = _utc_now().date()
        if _daily_day is None or today > _daily_day:
            _daily_day = today
            _daily_counts.clear()
        count = _daily_counts.get(identity, 0)
        if count >= cap:
            return False
        _daily_counts[identity] = count + 1
        return True


def _result(outcome: str, *, dispatched: bool, **kwargs) -> ProviderResult:
    metadata = kwargs.pop("metadata", {})
    return ProviderResult(
        backend=_BACKEND, outcome=outcome,
        metadata={**metadata, "request_dispatched": dispatched}, **kwargs,
    )


def _valid_text(value, limit: int) -> bool:
    return isinstance(value, str) and len(value) <= limit and _CONTROL.search(value) is None


def _valid_number(value) -> bool:
    return type(value) in {int, float} and -math.inf < value < math.inf


def _has_context(query: str, context: str) -> bool:
    # Formulation can fold whitespace while retaining the supplied phrase.
    phrase = re.escape(" ".join(context.split()))
    return not phrase or bool(re.search(
        rf"(?<!\w)(?<!\w[.:/-]){phrase}(?!\w|[.:/-]\w)", " ".join(query.split()),
    ))


def _object(value) -> dict:
    return value if isinstance(value, dict) else {}


def _array(value) -> list:
    return value if isinstance(value, list) else []


def _choice(value, known) -> str:
    return value if isinstance(value, str) and value in known else "unknown"


def _count(value) -> int | None:
    # A bound keeps provider-supplied types and extreme integers out of diagnostics.
    return value if type(value) is int and 0 <= value <= 2**31 - 1 else None


def _counts(obj: dict, *names: str) -> dict:
    return {name: value for name in names if (value := _count(obj.get(name))) is not None}


def _billing(payload: dict, requested_model: str, observed: int) -> tuple[dict, float | None]:
    tool = _object(_object(payload.get("tool_usage")).get("web_search"))
    requests = _count(tool.get("num_requests"))
    raw_usage = _object(payload.get("usage"))
    usage = _counts(raw_usage, "input_tokens", "output_tokens", "total_tokens")
    for name, keys in (
        ("input_tokens_details", ("cached_tokens", "cache_write_tokens")),
        ("output_tokens_details", ("reasoning_tokens",)),
    ):
        details = _counts(_object(raw_usage.get(name)), *keys)
        if details:
            usage[name] = details
    metadata = {
        "usage": usage,
        "tool_usage": {"web_search": {"num_requests": requests}} if requests is not None else {},
        "cost_basis": "unknown",
        # Separate search/cache pricing and the billed total remain unobserved.
        "cost_uncertain": True,
    }
    input_tokens = usage.get("input_tokens")
    output_tokens = usage.get("output_tokens")
    rates = _MODEL_RATES.get(requested_model)
    if rates is None or input_tokens is None or output_tokens is None:
        return metadata, None
    usable_count = requests is not None and (requests > 0 or not observed)
    search_count = requests if usable_count else observed
    if not usable_count and not observed:
        return metadata, None
    input_rate, cached_rate, output_rate = rates
    cached = min(input_tokens, usage.get("input_tokens_details", {}).get("cached_tokens", 0))
    cost = (
        ((input_tokens - cached) * input_rate + cached * cached_rate
         + output_tokens * output_rate) / 1_000_000 + search_count * _SEARCH_USD
    )
    debit = (
        (input_tokens * input_rate + output_tokens * output_rate) / 1_000_000
        + max(search_count, observed) * _SEARCH_USD
    )
    metadata["cost_basis"] = "reported_search_requests" if usable_count else "observed_search_records"
    metadata["budget_debit_usd"] = round(debit, 10)
    return metadata, round(cost, 10)


def _retry_after(value: str | None) -> float | None:
    if not value or len(value) > 128:
        return None
    value = value.strip()
    if value.isascii() and value.isdecimal():
        return float(min(300, int(value)))
    try:
        expires = parsedate_to_datetime(value)
        if expires.tzinfo is None:
            return None
        return min(300.0, max(0.0, (expires - _utc_now()).total_seconds()))
    except (TypeError, ValueError, OverflowError):
        return None


def _error_hash(value) -> str | None:
    if isinstance(value, str) and value:
        return sha256(value.encode("utf-8", errors="surrogatepass")).hexdigest()
    return None


def _http_error(status: int, payload: dict, retry_after: str | None) -> ProviderResult:
    error = _object(payload.get("error"))
    code = _choice(error.get("code"), _QUOTA_CODES)
    if code == "unknown":
        code = _choice(error.get("type"), _QUOTA_CODES)
    if status in {401, 403}:
        outcome, classification = "auth_error", "authentication_or_permission"
    elif status in {402, 429} and code != "unknown":
        outcome, classification = "quota_exhausted", code
    elif status == 429:
        outcome, classification = "ratelimited", "request_rate_limit"
    elif 300 <= status < 400:
        outcome, classification = "http_error", "redirect_blocked"
    else:
        outcome, classification = "http_error", "server_error" if status >= 500 else "http_status"
    retry = _retry_after(retry_after) if outcome == "ratelimited" or status >= 500 else None
    return _result(
        outcome, dispatched=True, error_type="HTTPStatusError", error_class=classification,
        error_message_sha256=_error_hash(error.get("message")), retry_after_s=retry,
        metadata={"http_status": status, "cost_uncertain": True},
    )


class _InvalidBody(ValueError):
    pass


async def _read_json(response: httpx.Response) -> dict:
    # Reject unexpected encodings before HTTPX decodes them, including compressed bombs.
    if response.headers.get("content-encoding", "identity").strip().lower() != "identity":
        raise _InvalidBody("unexpected_encoding")
    size = response.headers.get("content-length", "")
    if size.isascii() and size.isdecimal():
        digits = size.lstrip("0")
        if len(digits) > 7 or (digits and int(digits) > _MAX_BODY):
            raise _InvalidBody("response_too_large")
    body = bytearray()
    async for chunk in response.aiter_bytes():
        if len(body) + len(chunk) > _MAX_BODY:
            raise _InvalidBody("response_too_large")
        body.extend(chunk)
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeError, RecursionError):
        raise _InvalidBody("invalid_json") from None
    if not isinstance(payload, dict):
        raise _InvalidBody("invalid_json_object")
    return payload


def _source_url(value, api_key: str) -> str | None:
    if not _valid_text(value, 8192) or not value or api_key in value:
        return None
    try:
        parsed = urlsplit(value)
        if parsed.scheme in {"http", "https"} and parsed.hostname:
            return value
    except ValueError:
        pass
    return None


def _citations(record: dict, api_key: str):
    if record.get("status") not in (None, "completed"):
        return
    for content in map(_object, _array(record.get("content"))):
        if content.get("type") != "output_text":
            continue
        # Use only typed citation fields. The generated text is never consulted.
        for citation in map(_object, _array(content.get("annotations"))):
            if citation.get("type") != "url_citation":
                continue
            url = _source_url(citation.get("url"), api_key)
            if url is None:
                continue
            title = citation.get("title")
            if not _valid_text(title, 4000) or api_key in title:
                title = ""
            yield url, title.strip()


def _candidate_rows(source_urls, citations, limit, api_key):
    # This is the pre-priority adapter order: exact source URLs followed by
    # previously unseen citation URLs. It was never a search-engine rank.
    canonical_order = {}
    canonical = {}
    for order, raw_url in enumerate(dict.fromkeys([*source_urls, *(url for url, _ in citations)]), 1):
        try:
            url = normalize_url(raw_url)
        except ValueError:
            continue
        if api_key not in url:
            canonical[raw_url] = url
            canonical_order.setdefault(url, order)

    search_sources = {}
    for raw_url in source_urls:
        if raw_url in canonical:
            search_sources.setdefault(canonical[raw_url], raw_url)

    cited_sources = {}
    for order, (raw_url, title) in enumerate(citations, 1):
        url = canonical.get(raw_url)
        if url is None:
            continue
        previous = cited_sources.get(url)
        if previous is None or (title and not previous[1]):
            cited_sources[url] = (raw_url, title, order)

    rows = []
    for url in dict.fromkeys([*cited_sources, *search_sources]):
        source_url = search_sources.get(url)
        citation = cited_sources.get(url)
        title = ""
        row = {}
        origin = "search"
        reason = "search_source_order"
        if citation is not None:
            citation_url, title, citation_order = citation
            row.update(provider_citation_url=citation_url, provider_citation_order=citation_order)
            origin = "search_and_citation" if source_url is not None else "citation"
            reason = "typed_url_citation"
        if source_url is not None:
            row["provider_source_url"] = source_url
        row.update(
            url=url, title=title, snippet="", source_engine=OpenAIWebSearch.name,
            structured_source=True, title_available=bool(title), title_generated=False,
            metadata_only=True, content_read=False, provider_return_order=canonical_order[url],
            provider_source_origin=origin, provider_selection_reason=reason,
        )
        rows.append(row)
        if len(rows) == limit:
            break
    return rows


def _parse_results(payload: dict, limit: int, api_key: str, model: str) -> ProviderResult:
    statuses: dict[str, Counter[str]] = {}
    source_urls: dict[str, None] = {}
    citations: list[tuple[str, str]] = []
    for record in map(_object, _array(payload.get("output"))):
        if record.get("type") == "message":
            citations.extend(_citations(record, api_key))
        if record.get("type") != "web_search_call":
            continue
        action = _object(record.get("action"))
        kind = _choice(action.get("type"), _ACTIONS)
        status = _choice(record.get("status"), _WEB_STATUSES)
        statuses.setdefault(kind, Counter())[status] += 1
        if kind != "search" or status != "completed":
            continue
        for source in map(_object, _array(action.get("sources"))):
            if source.get("type") == "url" and (url := _source_url(source.get("url"), api_key)):
                source_urls[url] = None

    search_statuses = statuses.get("search", Counter())
    observed = search_statuses.total()
    completed = search_statuses["completed"]
    response_status = _choice(payload.get("status"), _RESPONSE_STATUSES)
    metadata, cost = _billing(payload, model, observed)
    metadata.update(
        response_status=response_status, web_search_count=observed,
        completed_search_count=completed,
        web_search_status_counts={kind: dict(counts) for kind, counts in statuses.items()},
    )
    error = _object(payload.get("error"))
    if response_status != "completed" or payload.get("error") is not None:
        failure = "response_not_completed"
    elif not completed:
        failure = "completed_search_missing"
    else:
        rows = _candidate_rows(source_urls, citations, limit, api_key)
        if rows:
            return _result("ok", dispatched=True, results=rows, metadata=metadata, estimated_cost_usd=cost)
        # The observed contract has no proof that missing metadata means genuine no results.
        failure = "structured_sources_missing"
    return _result(
        "invalid_response", dispatched=True, error_type="InvalidResponse", error_class=failure,
        error_message_sha256=_error_hash(error.get("message")),
        metadata=metadata, estimated_cost_usd=cost,
    )


class OpenAIWebSearch:
    """Search for source metadata with a local UTC dispatch cap and a per-client semaphore."""

    name = "openai_web_search"

    def __init__(
        self, api_key, *, model="gpt-6-luna", timeout_seconds=20.0, daily_cap=200, transport=None,
    ):
        if not isinstance(api_key, str) or (api_key and not _VISIBLE_ASCII.fullmatch(api_key)):
            raise ValueError("Invalid web search API credential.")
        if (
            not isinstance(model, str) or not 1 <= len(model) <= 64
            or not _VISIBLE_ASCII.fullmatch(model)
            or (api_key and api_key in model)
        ):
            raise ValueError("Invalid web search model.")
        if not _valid_number(timeout_seconds) or not 0.5 <= timeout_seconds <= 25:
            raise ValueError("Invalid web search timeout.")
        if type(daily_cap) is not int or not 1 <= daily_cap <= 10_000:
            raise ValueError("Invalid web search daily cap.")
        self._api_key = api_key
        self.enabled = bool(api_key)
        self._model = model
        self._timeout_seconds = timeout_seconds
        self._daily_cap = daily_cap
        self._identity = (sha256(api_key.encode("ascii")).digest(), model)
        self._transport = transport
        self._client: httpx.AsyncClient | None = None
        self._slots = asyncio.Semaphore(2)
        self._closed = False

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                transport=self._transport, trust_env=False, follow_redirects=False, verify=True,
                timeout=self._timeout_seconds,
                headers={"Authorization": f"Bearer {self._api_key}", "Accept-Encoding": "identity"},
            )
        return self._client

    async def aclose(self):
        self._closed = True
        if self._client is not None:
            await self._client.aclose()

    async def search(
        self, query: str, limit: int, *, deadline: float, language: str | None = None,
        context: str | None = None,
    ) -> ProviderResult:
        if not self.enabled or self._closed:
            return _result("skipped_unconfigured", dispatched=False)
        # Discovery's 500-character query limit applies before it appends scope operators.
        if (
            not _valid_text(query, 4096) or not query.strip() or self._api_key in query
            or type(limit) is not int or not 1 <= limit <= 60
            or not _valid_number(deadline)
            or (context is not None and (
                not _valid_text(context, 200) or self._api_key in context
            ))
            or (language is not None and (
                not isinstance(language, str) or not _LANGUAGE.fullmatch(language)
                or self._api_key in language
            ))
        ):
            return _result(
                "invalid_response", dispatched=False,
                error_type="ValueError", error_class="invalid_input",
            )
        started = time.monotonic()
        expires = min(deadline, started + self._timeout_seconds)
        remaining = expires - started
        if remaining <= 0:
            return _result("skipped_deadline", dispatched=False)

        search_input = query
        if context and not _has_context(query, context):
            search_input += f"\nContext: {context}"
        if language:
            search_input += f"\nPreferred source language: {language}"
        request_body = {
            "model": self._model, "input": search_input,
            "tools": [{"type": "web_search"}], "tool_choice": "required",
            "include": ["web_search_call.action.sources"], "store": False,
            "max_tool_calls": 1, "max_output_tokens": 2048,
        }
        # This exact Responses model accepted the combination with web_search in the native probe.
        if self._model == "gpt-6-luna":
            request_body["reasoning"] = {"effort": "none"}
        dispatched = False
        try:
            async with asyncio.timeout(remaining), self._slots:
                if self._closed:
                    return _result("skipped_unconfigured", dispatched=False)
                if expires <= time.monotonic():
                    return _result("skipped_deadline", dispatched=False)
                client = self._get_client()
                if expires <= time.monotonic():
                    return _result("skipped_deadline", dispatched=False)
                if not _reserve_dispatch(self._identity, self._daily_cap):
                    return _result("skipped_daily_cap", dispatched=False)
                dispatched = True
                async with client.stream("POST", _ENDPOINT, json=request_body) as response:
                    status = response.status_code
                    if 300 <= status < 400:
                        return _http_error(status, {}, None)
                    try:
                        payload = await _read_json(response)
                    except _InvalidBody as error:
                        if response.is_success:
                            return _result(
                                "invalid_response", dispatched=True, error_type="InvalidResponse",
                                error_class=str(error),
                                metadata={"http_status": status, "cost_uncertain": True},
                            )
                        payload = {}
                    if not response.is_success:
                        return _http_error(status, payload, response.headers.get("retry-after"))
                result = _parse_results(payload, limit, self._api_key, self._model)
                if expires <= time.monotonic():
                    raise TimeoutError
                return result
        except asyncio.CancelledError as error:
            error.request_dispatched = dispatched
            raise
        except (TimeoutError, httpx.TimeoutException) as error:
            return _result(
                "timeout" if dispatched else "busy_local", dispatched=dispatched,
                error_type="TimeoutError",
                error_class="request_timeout" if dispatched else "local_admission_timeout",
                error_message_sha256=_error_hash(str(error)),
                metadata={"cost_uncertain": dispatched},
            )
        except httpx.RequestError as error:
            return _result(
                "network_error", dispatched=dispatched, error_type="RequestError",
                error_class="request_transport_error", error_message_sha256=_error_hash(str(error)),
                metadata={"cost_uncertain": dispatched},
            )
