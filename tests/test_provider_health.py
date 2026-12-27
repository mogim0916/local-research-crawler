"""Process-wide provider circuit tests using isolated identities and clocks."""

from concurrent.futures import ThreadPoolExecutor
from itertools import count

import pytest

from local_crawler.provider_health import ProviderHealth, ProviderResult, bounded_retry_after

_IDENTITIES = count()


class Clock:
    now = 10.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


@pytest.fixture
def handles():
    identity = f"test_provider_health_{next(_IDENTITIES)}"
    clock = Clock()
    return ProviderHealth(identity, clock=clock), ProviderHealth(identity, clock=clock), clock


def settle(health, outcome, retry_after=None):
    admission = health.begin()
    assert admission.allowed
    return health.finish(admission, outcome, retry_after)


def test_result_defaults_belong_to_each_snapshot():
    first = ProviderResult()
    first.results.append({"url": "https://example.org"})
    first.metadata["request_dispatched"] = True
    assert ProviderResult() == ProviderResult(results=[], metadata={})


def test_global_rate_limit_invalidates_stale_inflight_success(handles):
    first, second, clock = handles
    stale = first.begin()
    assert settle(second, "ratelimited", 45) == ("open", 300)
    assert first.finish(stale, "ok") == ("open", 300)
    blocked = first.begin()
    assert not blocked.allowed and blocked.retry_after_s == 300
    clock.advance(301)
    assert first.snapshot() == ("half_open", None)


def test_fractional_clock_preserves_retry_window_until_single_probe(handles):
    first, second, clock = handles
    clock.now = 220.007
    assert settle(first, "ratelimited", 60) == ("open", 300)
    assert second.begin().retry_after_s == 300
    expiry = clock.now + 300
    clock.now = expiry - 0.125
    blocked = second.begin()
    assert not blocked.allowed and blocked.retry_after_s == 0.125
    clock.now = expiry
    probe = first.begin()
    assert probe.allowed and probe.before == "half_open"
    assert not second.begin().allowed
    assert first.finish(probe, "timeout") == ("open", 600)


def test_a_pause_that_just_began_is_told_in_full(handles):
    first, _, clock = handles
    clock.now = 212.022
    assert clock.now + 300 - clock.now < 300        # the clock of a machine that was just started
    assert settle(first, "ratelimited") == ("open", 300)


def test_consecutive_failures_and_local_admission_do_not_inflate_breaker(handles):
    first, second, _ = handles
    for outcome in (
        "timeout",
        "network_error",
        "empty",
        "timeout",
        "busy_local",
        "http_error",
        "cancelled",
        "skipped_daily_cap",
        "skipped_deadline",
    ):
        assert settle(first, outcome) == ("closed", None)
    assert settle(second, "http_error") == ("open", 300)


def test_single_half_open_probe_across_threads_and_cancel_releases_probe(handles):
    first, second, clock = handles
    settle(first, "ratelimited")
    clock.advance(300)
    with ThreadPoolExecutor(max_workers=8) as pool:
        admissions = list(pool.map(lambda _: second.begin(), range(24)))
    admitted = [admission for admission in admissions if admission.allowed]
    assert len(admitted) == 1
    assert all(admission.before == "half_open" for admission in admissions)
    assert first.finish(admitted[0], "cancelled") == ("half_open", None)
    assert settle(first, "busy_local") == ("half_open", None)
    assert settle(first, "empty") == ("closed", None)
    assert second.begin().allowed


def test_repeated_half_open_failures_back_off_and_healthy_probe_resets(handles):
    first, _, clock = handles
    assert settle(first, "ratelimited") == ("open", 300)
    for previous, expected in ((300, 600), (600, 1200), (1200, 1800), (1800, 1800)):
        clock.advance(previous)
        assert settle(first, "timeout") == ("open", expected)
    clock.advance(1800)
    assert settle(first, "ok") == ("closed", None)
    assert settle(first, "ratelimited") == ("open", 300)


def test_quota_has_separate_one_hour_cooldown(handles):
    first, second, clock = handles
    assert settle(first, "quota_exhausted", 10) == ("open", 3600)
    clock.advance(3)
    assert second.begin().retry_after_s == 3597


@pytest.mark.parametrize(
    "value,expected",
    [
        (None, None),
        (True, None),
        (-1, None),
        (float("inf"), None),
        (float("nan"), None),
        ("300", None),
        (1.25, 1.25),
        (1800, 300),
    ],
)
def test_retry_after_is_finite_nonnegative_and_bounded(value, expected):
    assert bounded_retry_after(value) == expected
