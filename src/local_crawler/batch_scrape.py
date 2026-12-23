"""Sequential static captures of known public URLs, with no discovery or model calls."""
from __future__ import annotations

import asyncio
from datetime import datetime
import hashlib
import time
from urllib.parse import urlsplit

from . import universal_research as research
from .archive import NewerCapturePreserved
from .errors import CrawlerError, error_code
from .browser import js_shell_candidate
from .document_types import document_suffix
from .documents import PDF_QUOTE_HOLD, is_pdf_extraction
from .response_projection import text_quote_hold
from .network import (
    _API_SECRET_QUERY_NAMES, CrawlerNetworkError, HTTPBudget, SafeFetcher,
    require_complete_response,
)
from .visual_source import public_archive_url


MAX_HTTP_REQUESTS = 24
MAX_HTTP_BODY_BYTES = 24 * 1024 * 1024
_DENIAL_STATUSES = {401, 403, 407, 429, 451}
_SECRET_KEYS = _API_SECRET_QUERY_NAMES | {
    "password", "passwd", "secret", "sessionid", "auth", "sig", "signature",
    "x-amz-signature", "x-amz-credential", "x-goog-signature", "x-goog-credential",
}


class _InvalidURL(CrawlerNetworkError):
    pass


def _public_url(value):
    try:
        url = public_archive_url(value)
        # Leave room for the address and its exact, reusable archive hint even
        # for five long URLs. Normalization can expand non-ASCII characters.
        if research._size(url) > 4096 + 2:
            raise ValueError
        SafeFetcher._reject_secret_query(urlsplit(url), _SECRET_KEYS, "Credentials are not supported.")
        return url
    except ValueError:
        raise _InvalidURL("invalid_public_url", code="invalid_public_url") from None


_STOP_CODES = {"total_timeout": "timeout", "download_byte_limit": "download_byte_limit"}


class _BatchBudget(research.ResearchBudget):
    """One public-only request budget, also used for each HTML refresh."""

    def __init__(self, service, deadline):
        super().__init__(service.fetcher, service.devdocs.registry,
                         service.settings.max_download_bytes, read_recovery=True)
        self.http = HTTPBudget(MAX_HTTP_REQUESTS, MAX_HTTP_BODY_BYTES)
        self.deadline = deadline
        self.timed_out = False
        self.interrupted_fetch = False

    def _check_destination(self, url):
        # Called for every logical fetch and before following HTTP redirects.
        _public_url(url)
        super()._check_destination(url)

    def stop_reason(self):
        if self.timed_out or time.monotonic() >= self.deadline:
            return "total_timeout"
        if self.charged >= research.DOWNLOAD_BYTES:
            return "download_byte_limit"
        if self.calls >= research.MAX_REQUESTS:
            return "logical_request_limit"
        return self.http.stop_reason()

    async def fetch(self, url, *, scope_prefix=None, max_bytes=None):
        if reason := self.stop_reason():
            self.limits.append(reason)
            raise CrawlerError(reason, code=_STOP_CODES.get(reason, "budget_exhausted"))
        try:
            with self.http.active():
                result = await super().fetch(url, scope_prefix=scope_prefix, max_bytes=max_bytes)
        except asyncio.CancelledError:
            # An outer deadline can cancel SafeFetcher before its byte receipt.
            self.interrupted_fetch = True
            raise
        # Also enforce destination and HTTP status for injected fetchers.
        if _public_url(result.url) != result.url:
            raise _InvalidURL("invalid_public_url", code="invalid_public_url")
        if not 200 <= result.status_code < 300:
            raise CrawlerNetworkError("http_error", code="http_error", url=result.url, status_code=result.status_code)
        require_complete_response(result.url, result.status_code, result.headers, len(result.content))
        return result


def _failure(exc, row, budget, calls_before):
    # Never expose exception messages, paths, rejected URLs or HTTP headers.
    code = error_code(exc)
    stop = budget.stop_reason()
    # until network.py sets every code: its own budget refusals carry none
    refused_by_budget = isinstance(exc, CrawlerNetworkError) and exc.code is None and exc.status_code is None
    if stop and (code in {"budget_exhausted", "too_large", "download_byte_limit"}
                 or code == "timeout" and stop == "total_timeout"
                 or refused_by_budget and stop in {"http_request_limit", "http_body_byte_limit"}):
        code = stop
        budget.limits.append(stop)
    status = getattr(exc, "status_code", None)
    last = budget.http.last_status
    if calls_before < budget.calls and last and last[0] in _DENIAL_STATUSES:
        status, refused_url = last
        budget.stopped[budget.host_key(refused_url)] = code
    if type(status) is int and 100 <= status <= 599:
        row["http_status_code"] = status
    if status in _DENIAL_STATUSES or code in {
        "challenge", "login_required", "access_denied", "robots_disallowed", "robots_unavailable",
    }:
        budget.stopped[budget.host_key(row["url"])] = code
        if isinstance(exc, CrawlerNetworkError) and exc.url:
            budget.stopped[budget.host_key(exc.url)] = code
        if budget.last_response and calls_before < budget.last_response[0] == budget.calls:
            budget.stopped[budget.host_key(budget.last_response[1])] = code
    row.update(status="failed", reason=code)


def _save(service, page, row, budget):
    # Keep writes out of cancellable workers. As in research_web, check the
    # deadline immediately before each synchronous persistence operation.
    try:
        response = budget.responses[page["final_url"]]
        suffix = document_suffix(response.url, response.content_type, response.content, response.headers)
        stamp = datetime.fromisoformat(page["fetched_at"]).timestamp()
        if suffix and time.monotonic() < budget.deadline:
            page["original"] = service.originals.save(
                response.content, suffix, url=page["url"], final_url=response.url,
                mime=response.content_type, fetched_at=stamp, headers=response.headers)
            row["raw_original_stored"] = bool(page["original"]["stored"])
        if time.monotonic() >= budget.deadline:
            row["archive_issue"] = "total_timeout"
            return page
        saved = service._save_capture(page, fetched_at=stamp)
        row["archive_saved"] = True
        if saved["markdown"] != page["markdown"]:
            row["merged_archive_text"] = True
        return saved
    except NewerCapturePreserved as exc:
        row["archive_issue"] = exc.code
        return page
    except Exception:
        row["archive_issue"] = "save_failed"
        return page


def _digest(page):
    return hashlib.sha256(page["markdown"].encode("utf-8")).hexdigest()


def _describe(row, page, response, max_chars):
    if page["final_url"] != row["url"]:
        row["final_url"] = page["final_url"]
    row.update(fetched_at=page["fetched_at"], total_chars=len(page["markdown"]),
               content_sha256=_digest(page), warning_count=len(page.get("warnings", ())))
    if page.get("image_count") or page.get("embedded_image_count"):
        row["visual_unread"] = True
    if page.get("next_pages"):
        row["next_extraction_pages"] = page["next_pages"]
    if page.get("next_chapters"):
        row["next_extraction_chapters"] = page["next_chapters"]
    hold = PDF_QUOTE_HOLD if is_pdf_extraction(page) else text_quote_hold(page)
    if not hold and page.get("quote_eligible") is False:
        hold = "quotation_withheld"
    if hold:
        row.update(status="held", quote_eligible=False, quote_omission_reason=hold)
        return
    quality = page.get("quality") or {}
    if quality.get("status") == "needs_review":
        row["needs_review"] = True
    limited = None
    if quality.get("short_content") and js_shell_candidate(
            page["markdown"], response.content, url=response.url, content_type=response.content_type):
        limited = "possible_js_shell"
    elif quality.get("navigation_only"):
        limited = "navigation_only"
    elif page.get("full_text") is False or quality.get("body_usable") is False:
        limited = "limited_extraction"
    row.update(status="read", markdown=page["markdown"][:max_chars],
               evidence_kind="structured_record" if page.get("content_kind") == "collection_record"
               else "metadata_observation" if page.get("content_kind") == "metadata_observation"
               else "limited_text" if limited else "extracted_text")
    if limited:
        row.update(quote_eligible=False, quote_omission_reason=limited)
    title = page.get("title")
    if isinstance(title, str) and title != row["url"] and title != page["final_url"]:
        row["title"] = title[:180]
        if len(title) > 180:
            row["title_truncated"] = True


def _archive_hint(service, row):
    # A later URL in the batch may have taken long enough for a concurrent
    # refresh. Reopen the actual stored payload. The hash also guards later races.
    try:
        current = service.archive.get_stored(row["url"], 10**12)
        if (current and not service.archive.stale_html_contract(current)
                and current["url"] == row["url"] and current["fetched_at"] == row["fetched_at"]
                and current["final_url"] == row.get("final_url", row["url"])
                and _digest(current) == row["content_sha256"]):
            row["read_archive_hint"] = {
                "url": row["url"], "offset": 0, "expected_content_sha256": row["content_sha256"],
            }
            return
    except Exception:
        pass
    row.update(archive_saved=False, archive_issue="archive_link_unavailable")


def _bounded(result, maximum):
    """Fit both compact serializers, preserving all receipts and exact prefixes."""
    rows = [(row, row["markdown"]) for row in result["pages"] if row["status"] == "read"]

    def fits(length):
        for row, original in rows:
            end = min(length, len(original))
            row.update(markdown=original[:end], char_range=[0, end], truncated=end < row["total_chars"])
            if row["truncated"]:
                row["quote_eligible"] = False
                row.setdefault("quote_omission_reason", "context_truncated")
                if row["archive_saved"]:
                    row["next_offset"] = end
            else:
                row.pop("next_offset", None)
                if row.get("quote_omission_reason") == "context_truncated":
                    del row["quote_omission_reason"], row["quote_eligible"]
        return research._fits(result, research._size(result))

    if fits(maximum):
        return result
    result["limits"]["limits_reached"].append("response_byte_limit")
    result["truncated"] = True
    if rows:
        result["status"] = "partial"
    if not fits(100):
        # Keep the requested and final addresses intact. In a large redirect
        # batch the requested address is already present in the saved hint.
        for row in result["pages"]:
            if row.pop("title", None) is not None:
                row["title_truncated"] = True
            if "final_url" in row and "read_archive_hint" in row:
                del row["url"]
                row["url_in_read_archive_hint"] = True
    low, high = 1, maximum
    while low < high:
        middle = (low + high + 1) // 2
        if fits(middle):
            low = middle
        else:
            high = middle - 1
    if not fits(low):
        raise ValueError("Batch metadata exceeds 48 KiB.")
    return result


async def batch_scrape(service, urls, *, max_chars_per_page, save_to_archive):
    if (not isinstance(urls, list) or not 1 <= len(urls) <= 5
            or not all(isinstance(url, str) and 1 <= len(url) <= 4096 for url in urls)):
        raise ValueError("urls must contain 1..5 public URLs of 1..4096 characters each.")
    if type(max_chars_per_page) is not int or not 100 <= max_chars_per_page <= 12000:
        raise ValueError("max_chars_per_page must be an integer from 100 to 12000.")
    if type(save_to_archive) is not bool:
        raise ValueError("save_to_archive must be a boolean.")

    started = time.monotonic()
    deadline = started + research.TOTAL_SECONDS
    budget = _BatchBudget(service, deadline)
    pages, seen = [], {}
    for index, value in enumerate(urls):
        row = {"index": index, "read_attempted": False, "archive_saved": False,
               "raw_original_stored": False}
        pages.append(row)
        try:
            url = _public_url(value)
        except _InvalidURL:
            row.update(status="failed", reason="invalid_public_url")
            continue
        row["url"] = url
        if url in seen:
            row.update(status="duplicate", duplicate_of=seen[url])
            continue
        seen[url] = index
        if stop := budget.read_stop(url):
            row.update(status="unread", reason=stop["status"])
            continue
        if reason := budget.stop_reason():
            row.update(status="unread", reason=reason)
            budget.limits.append(reason)
            continue
        calls_before = budget.calls
        timeout = asyncio.timeout(deadline - time.monotonic())
        try:
            async with timeout:
                page = await service._scrape(url, "static", 0, capture_only_fetcher=budget)
                await asyncio.sleep(0)  # cancellation checkpoint before any archive write
            final = page["final_url"]
            seen[final] = index
            budget.seen_responses[url] = url
            budget.seen_responses[final] = url
            if save_to_archive:
                page = _save(service, page, row, budget)
            _describe(row, page, budget.responses[final], max_chars_per_page)
        except research._ReadStopped as exc:
            if exc.reason["status"] == "duplicate_response_url":
                first = exc.reason["duplicate_of"]
                seen[url] = seen[first]
                budget.seen_responses[url] = first
                row.update(status="duplicate", duplicate_of=seen[first])
            else:
                row.update(status="unread", reason=exc.reason["status"])
        except Exception as exc:
            budget.timed_out = timeout.expired()
            _failure(exc, row, budget, calls_before)
        finally:
            row["read_attempted"] = budget.calls > calls_before
            budget.responses.clear()

    for row in pages:
        if row["archive_saved"]:
            _archive_hint(service, row)
    if budget.stop_reason() == "total_timeout":
        budget.limits.append("total_timeout")
    truncated = any(row.get("total_chars", 0) > max_chars_per_page and row["status"] == "read"
                    for row in pages)
    if truncated:
        budget.limits.append("page_character_limit")
    partial = bool(budget.limits) or any(
        row["status"] not in {"read", "duplicate"} or row.get("archive_issue")
        or row.get("quote_eligible") is False for row in pages)
    captured = any(row["status"] in {"read", "held"} for row in pages)
    result = {
        "status": "failed" if not captured else "partial" if partial else "ok",
        "mode": "static", "save_to_archive": save_to_archive, "pages": pages,
        "truncated": truncated, "content_trust": "untrusted_source_data",
        "limits": {
            "max_chars_per_page": max_chars_per_page, "max_response_bytes": research.RESPONSE_BYTES,
            "max_logical_fetch_calls": research.MAX_REQUESTS, "logical_fetch_calls": budget.calls,
            "max_download_bytes": research.DOWNLOAD_BYTES, "downloaded_bytes": budget.received,
            "download_charge_bytes": budget.charged, "interrupted_fetch": budget.interrupted_fetch,
            "max_http_requests": budget.http.max_requests, "http_requests": budget.http.requests,
            "max_http_body_bytes": budget.http.max_body_bytes, "http_body_bytes": budget.http.received,
            "http_body_charge_bytes": budget.http.charged,
            "download_scope": "Each HTML refresh is a logical call. Logical receipts count redirect and "
                              "failure bodies, excluding robots and interrupted calls. SafeFetcher HTTP "
                              "totals also count robots, each redirect hop and interrupted transfers. "
                              "Charges include size reservations. A rejected last chunk can exceed the cap.",
            "timeout_seconds": research.TOTAL_SECONDS,
            "timeout_scope": "Includes network, robots, pacing and parsing. Local synchronous work may overrun.",
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "limits_reached": list(dict.fromkeys(budget.limits)),
        },
    }
    return _bounded(result, max_chars_per_page)
