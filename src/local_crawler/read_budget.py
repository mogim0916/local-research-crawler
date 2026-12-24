"""What one reading task may ask of the web, what it has used and why it stopped."""

from __future__ import annotations

from dataclasses import replace
import time
from urllib.parse import urlsplit

from .acquire import as_fetch_result
from .errors import CrawlerError, error_code
from .network import (
    CrawlerNetworkError, FetchResult, download_receipt, guard_redirects, network_status_code, normalize_url,
    require_complete_result, url_in_scope,
)

MAX_SCOPE_CHANGES = 5
_LIMIT_CODES = {"total_timeout": "timeout", "download_byte_limit": "download_byte_limit"}


def metadata_only_profile(url: str, registry) -> dict | None:
    """The registered site whose pages may be listed but not read, if `url` belongs to one."""
    for entry in registry:
        if entry.get("access_policy") == "metadata_only" and any(
                url_in_scope(url, scope) for scope in entry.get("scopes", [])):
            return entry
    return None


class _ReadStopped(CrawlerNetworkError):
    """A known refusal, including a redirect stopped before the next hop."""

    code = "source_host_stopped"

    def __init__(self, url, reason):
        stopped = reason["status"] == "source_host_stopped"
        super().__init__(reason["status"], url=url, code="source_host_stopped" if stopped else "network_error")
        self.reason = reason


class ReadBudget:
    """A fetcher that counts. Everything read through it shares its requests, bytes and time.

    Another budget as its fetcher makes it a narrower part of that one: both count, and either can end the reading.
    `call_limit` and `byte_limit` are the names under which the two bounds appear in `limits`.
    """

    def __init__(self, fetcher, *, max_calls: int, max_bytes: int | None = None, max_response_bytes: int | None = None,
                 deadline: float | None = None, call_limit: str = "logical_request_limit",
                 byte_limit: str = "download_byte_limit"):
        self.fetcher, self.deadline = fetcher, deadline
        self.max_calls, self.max_bytes, self.max_response_bytes = max_calls, max_bytes, max_response_bytes
        self.call_limit, self.byte_limit = call_limit, byte_limit
        # `charged` is what counts: known bytes plus a reservation for a body of unknown size that was refused.
        self.calls = self.received = self.charged = 0
        self.limits: list[str] = []
        self.failures: list[dict] = []
        self.stopped: dict[str | None, str] = {}        # hosts that refused, and how

    def stop_reason(self) -> str | None:
        if self.deadline is not None and time.monotonic() >= self.deadline:
            return "total_timeout"
        if self.max_bytes is not None and self.charged >= self.max_bytes:
            return self.byte_limit
        return self.call_limit if self.calls >= self.max_calls else None

    def host_key(self, url: str) -> str | None:
        return urlsplit(url).hostname

    def cached_sitemaps(self, url: str) -> list[str]:
        method = getattr(self.fetcher, "cached_sitemaps", None)
        return method(url) if callable(method) else []

    def _check_destination(self, url: str) -> None:
        """Refuse an address before it is asked, redirect targets included."""
        if isinstance(self.fetcher, ReadBudget):
            self.fetcher._check_destination(url)

    def _exhausted(self, reason: str) -> CrawlerError:
        self._reached(reason)
        return CrawlerError(reason, code=_LIMIT_CODES.get(reason, "budget_exhausted"))

    def _reached(self, reason: str) -> None:
        if reason not in self.limits:
            self.limits.append(reason)

    def _charge(self, value, fallback: int = 0, reserve: int = 0) -> tuple[int, int]:
        received, charged = download_receipt(value, fallback, reserve)
        self.received += received
        self.charged += charged
        if self.max_bytes is not None and self.charged >= self.max_bytes:
            self._reached(self.byte_limit)
        return received, charged

    async def fetch(self, url: str, *, scope_prefix: str | None = None, respect_robots: bool = True,
                    max_bytes: int | None = None) -> FetchResult:
        clean = normalize_url(url)
        self._check_destination(clean)
        if reason := self.stop_reason():
            raise self._exhausted(reason)
        remaining = None if self.max_bytes is None else self.max_bytes - self.charged
        cap = min((bound for bound in (remaining, self.max_response_bytes, max_bytes) if bound is not None), default=None)
        self.calls += 1
        try:
            # The check travels as the caller's RequestPolicy: injected fetchers take no policy argument.
            with guard_redirects(self._check_destination):
                result = await self.fetcher.fetch(clean, scope_prefix=scope_prefix, respect_robots=respect_robots,
                                                  max_bytes=cap)
            require_complete_result(result, cap)
        except Exception as exc:
            self._record_failure(clean, exc, cap, remaining)
            raise
        self._charge(result, len(result.content))
        if self.max_bytes is not None and self.charged > self.max_bytes:
            raise self._exhausted(self.byte_limit)
        if scope_prefix and not url_in_scope(result.url, scope_prefix):
            raise CrawlerError("redirect_out_of_scope", code="redirect_out_of_scope")
        return as_fetch_result(result)

    def _record_failure(self, url: str, exc: Exception, cap: int | None, remaining: int | None) -> None:
        code, status = error_code(exc), network_status_code(exc)
        received, charged = self._charge(exc, reserve=(cap or 0) if code == "too_large" else 0)
        if isinstance(exc, _ReadStopped):
            return
        if code == "too_large" and remaining is not None and cap == remaining and charged >= remaining:
            # Not the response was too large but what this budget had left. An outer reader needs the real cost.
            exc.code = code = _LIMIT_CODES.get(self.byte_limit, "budget_exhausted")
            exc.downloaded_bytes, exc.download_charge_bytes = received, charged
        if status in {403, 429} or code.startswith("robots") or code == "challenge":
            for address in (url, getattr(exc, "url", None) or url):
                self.stopped[self.host_key(address)] = code
        self.failures.append({"url": url, "status": f"http_{status:d}" if status else code, "stage": "fetch",
                              **({"error_code": code} if status and code != "http_error" else {})})

    async def fetch_within(self, url: str, scopes: list[str], *, max_bytes: int | None = None) -> FetchResult:
        """The response for `url`, asked in the scope that holds it. All parts share `max_bytes` and one receipt.

        The fetcher refuses a redirect out of that scope before it asks the target. A target in another of the
        `scopes` is then a request of its own, with its own robots check.
        """
        received, charged, visited = self.received, self.charged, set()
        while True:
            scope = next((scope for scope in scopes if url_in_scope(url, scope)), None)
            if scope is None:
                raise CrawlerError("redirect_out_of_scope", code="redirect_out_of_scope")
            left = None if max_bytes is None else max_bytes - (self.charged - charged)
            if left is not None and left <= 0:
                raise CrawlerError("too_large", code="too_large")
            visited.add(url)
            try:
                result = await self.fetch(url, scope_prefix=scope, max_bytes=left)
            except ValueError as exc:
                url = getattr(exc, "url", "")
                if (error_code(exc) != "redirect_out_of_scope" or network_status_code(exc) in {403, 429}
                        or not url or url in visited or len(visited) >= MAX_SCOPE_CHANGES
                        # Inside its own scope it was another check of the caller that refused.
                        or url_in_scope(url, scope) or not any(url_in_scope(url, item) for item in scopes)):
                    raise
                continue
            return replace(result, downloaded_bytes=self.received - received,
                           download_charge_bytes=self.charged - charged)
