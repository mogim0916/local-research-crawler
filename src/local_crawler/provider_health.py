"""Shared web discovery result types and process-local provider circuit breakers."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Protocol

from .urls import retry_after_seconds


@dataclass(frozen=True)
class ProviderResult:
    results: list[dict] = field(default_factory=list)
    outcome: str = "ok"
    backend: str | None = None
    error_type: str | None = None
    error_class: str | None = None
    error_message_sha256: str | None = None
    retry_after_s: float | None = None
    estimated_cost_usd: float | None = None
    metadata: dict = field(default_factory=dict)


class SearchProvider(Protocol):
    name: str

    async def search(
        self,
        query: str,
        limit: int,
        *,
        deadline: float,
        language: str | None = None,
        context: str | None = None,
    ) -> ProviderResult: ...

    async def aclose(self) -> None: ...


_TRANSIENT = frozenset({"timeout", "network_error", "http_error"})
_NEUTRAL = frozenset(
    {
        "busy_local",
        "cancelled",
        "skipped_deadline",
        "skipped_unconfigured",
        "skipped_open_circuit",
        "skipped_daily_cap",
        "skipped_disabled",
    }
)


def bounded_retry_after(value: float | None) -> float | None:
    return retry_after_seconds(value, cap=300.0) if type(value) in {int, float} else None


@dataclass
class _State:
    consecutive_failures: int = 0
    opens: int = 0
    open_until: float | None = None
    cooldown_s: float = 0.0
    probing: bool = False
    generation: int = 0


@dataclass(frozen=True)
class HealthAdmission:
    before: str
    allowed: bool
    retry_after_s: float | None
    generation: int = 0


_STATES: dict[str, _State] = {}
_LOCK = threading.Lock()


class ProviderHealth:
    """A handle to shared state; callers settle every admitted attempt."""

    def __init__(self, identity: str, *, clock=time.monotonic):
        self._identity = identity
        self._clock = clock

    @staticmethod
    def _snapshot(state: _State, now: float) -> tuple[str, float | None]:
        if state.open_until is None:
            return "closed", None
        remaining = state.open_until - now
        if remaining > 0:
            # Deadline arithmetic can round up. Cap at this opening's actual
            # backoff, which can exceed the upstream Retry-After limit.
            return "open", min(remaining, state.cooldown_s)
        return "half_open", None

    def snapshot(self) -> tuple[str, float | None]:
        with _LOCK:
            return self._snapshot(_STATES.get(self._identity, _State()), self._clock())

    def begin(self) -> HealthAdmission:
        with _LOCK:
            state = _STATES.setdefault(self._identity, _State())
            before, remaining = self._snapshot(state, self._clock())
            if before == "open" or state.probing:
                return HealthAdmission(before, False, remaining)
            if before == "half_open":
                state.probing = True
            return HealthAdmission(before, True, None, state.generation)

    def finish(
        self, admission: HealthAdmission, outcome: str, retry_after_s: float | None = None
    ) -> tuple[str, float | None]:
        with _LOCK:
            state = _STATES[self._identity]
            now = self._clock()
            # Attempts dispatched before another request opened the breaker cannot
            # shorten its cooldown or settle a newer probe.
            if not admission.allowed or state.generation != admission.generation:
                return self._snapshot(state, now)
            if admission.before == "half_open":
                state.probing = False
                state.generation += 1
            if outcome in _NEUTRAL:
                return self._snapshot(state, now)
            if outcome in {"ok", "empty"}:
                state.consecutive_failures = state.opens = 0
                state.open_until = None
                state.cooldown_s = 0.0
                return self._snapshot(state, now)
            if outcome in _TRANSIENT:
                state.consecutive_failures += 1
            else:
                state.consecutive_failures = 0
            if (
                outcome in {"quota_exhausted", "ratelimited"}
                or state.consecutive_failures >= 3
                or (admission.before == "half_open" and outcome in _TRANSIENT)
            ):
                cooldown = min(300 * 2 ** min(state.opens, 3), 1800)
                if outcome == "quota_exhausted":
                    cooldown = 3600
                else:
                    cooldown = max(cooldown, bounded_retry_after(retry_after_s) or 0)
                state.opens += 1
                state.open_until = now + cooldown
                state.cooldown_s = float(cooldown)
                state.generation += 1
                return "open", state.cooldown_s       # now + 300 - now can be 299.9999999999999
            return self._snapshot(state, now)
