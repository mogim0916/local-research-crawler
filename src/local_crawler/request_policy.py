"""What a caller asks of the shared fetcher: a budget, extra refusals and the pace on one host.

`SafeFetcher` keeps no caller state; a policy is passed with each request. The context managers at the end are
adapters for callers that still set a policy around their calls: they fill one context variable that the fetcher
combines with the policy argument.
"""

from __future__ import annotations

import contextvars
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, replace

# A crawl's own scheduler bounds its requests per host, so the fetcher's total concurrency is the only other bound.
_CRAWL_PARALLEL = 64


@dataclass
class HTTPBudget:
    """An aggregate over several requests, robots and redirects included."""

    max_requests: int
    max_body_bytes: int
    requests: int = 0
    received: int = 0
    charged: int = 0
    last_status: tuple[int, str] | None = None

    def stop_reason(self) -> str | None:
        if self.requests >= self.max_requests:
            return "http_request_limit"
        if self.charged >= self.max_body_bytes:
            return "http_body_byte_limit"
        return None

    @contextmanager
    def active(self):
        self.last_status = None
        with _setting(replace(_CALLER.get(), budget=self)):
            yield


def _both(first: Callable[[str], None] | None, second: Callable[[str], None] | None):
    if first is None or second is None or first is second:
        return first or second

    def check(url: str) -> None:
        first(url)
        second(url)

    return check


def _smaller(first, second):
    return second if first is None else first if second is None else min(first, second)


def _larger(first, second):
    return second if first is None else first if second is None else max(first, second)


@dataclass(frozen=True, slots=True)
class RequestPolicy:
    """What one caller asks for one request chain. The shared fetcher keeps no caller state."""

    budget: HTTPBudget | None = None                      # counts every request and byte, robots.txt included
    check_page: Callable[[str], None] | None = None       # before every hop of the page itself, never for robots.txt
    check_redirect: Callable[[str], None] | None = None   # before every redirect target, robots.txt redirects included
    interval: float | None = None                         # seconds between request starts on one host; None = the fetcher's own
    parallel: int | None = None                           # requests in flight on one host; None = the fetcher's own

    def combine(self, other: RequestPolicy | None) -> RequestPolicy:
        """Both at once: every check runs (self first), the longer interval and the fewer requests in flight win."""
        if other is None:
            return self
        if self.budget is not None and other.budget is not None and self.budget is not other.budget:
            raise ValueError("One request chain can be counted against one HTTPBudget only.")
        return RequestPolicy(
            budget=self.budget if other.budget is None else other.budget,
            check_page=_both(self.check_page, other.check_page),
            check_redirect=_both(self.check_redirect, other.check_redirect),
            interval=_larger(self.interval, other.interval),
            parallel=_smaller(self.parallel, other.parallel),
        )


_CALLER: contextvars.ContextVar[RequestPolicy] = contextvars.ContextVar(
    "local_crawler_request_policy", default=RequestPolicy(),
)


def caller_policy() -> RequestPolicy:
    """The policy the adapters below have set for the current task."""
    return _CALLER.get()


@contextmanager
def _setting(policy: RequestPolicy):
    token = _CALLER.set(policy)
    try:
        yield
    finally:
        _CALLER.reset(token)


@contextmanager
def guard_redirects(check: Callable[[str], None]):
    """Apply additional refusals to redirect targets of this task. A nested guard narrows, never replaces.

    The check may raise CrawlerNetworkError.
    """
    with _setting(_CALLER.get().combine(RequestPolicy(check_redirect=check))):
        yield


@contextmanager
def guard_pages(check: Callable[[str], None]):
    """Refuse page destinations of this task: every hop of `fetch`, and `check_robots`.

    Unlike `guard_redirects` it also sees the first hop and never applies to robots.txt reads.
    `check` raises CrawlerNetworkError.
    """
    with _setting(_CALLER.get().combine(RequestPolicy(check_page=check))):
        yield


@contextmanager
def crawl_pace(interval: float):
    """Requests of this task belong to a site crawl, whose scheduler bounds the requests per host.

    They start at least `interval` seconds apart instead of the fetcher's ordinary interval, and several
    may be in flight. A robots.txt Crawl-delay is kept as always.
    """
    with _setting(replace(_CALLER.get(), interval=interval, parallel=_CRAWL_PARALLEL)):
        yield
