"""Bounded one-use bootstrap codes, tab-scoped sessions and native control replay checks."""
from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import secrets
import time

from .identity import valid_nonce, verify


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


@dataclass
class _Session:
    created: float
    touched: float
    active_requests: int = 0


class SessionCapacityError(RuntimeError):
    """Every bounded session slot is pinned by an in-flight request."""


class Sessions:
    def __init__(self, *, clock=time.monotonic, maximum=16):
        self.clock, self.maximum = clock, maximum
        self.codes: OrderedDict[str, float] = OrderedDict()
        self.sessions: OrderedDict[str, _Session] = OrderedDict()

    def _prune(self):
        now = self.clock()
        for key, expires in list(self.codes.items()):
            if expires <= now:
                del self.codes[key]
        for key, record in list(self.sessions.items()):
            if not record.active_requests and self._expired(record, now):
                del self.sessions[key]

    @staticmethod
    def _expired(record, now):
        return now - record.touched >= 8 * 3600 or now - record.created >= 24 * 3600

    def issue(self) -> str:
        self._prune()
        code = secrets.token_urlsafe(32)
        self.codes[_digest(code)] = self.clock() + 120
        while len(self.codes) > self.maximum:
            self.codes.popitem(last=False)
        return code

    def consume(self, code: object) -> str | None:
        self._prune()
        if not valid_nonce(code) or _digest(code) not in self.codes:
            return None
        if len(self.sessions) >= self.maximum:
            idle = next((key for key, record in self.sessions.items() if not record.active_requests), None)
            if idle is None:
                # Leave the valid one-use code available for retry until its TTL.
                raise SessionCapacityError("All tab sessions have active requests.")
            del self.sessions[idle]
        self.codes.pop(_digest(code))
        token, now = secrets.token_urlsafe(32), self.clock()
        self.sessions[_digest(token)] = _Session(now, now)
        return token

    def authorized(self, token: object) -> bool:
        self._prune()
        if not valid_nonce(token):
            return False
        record = self.sessions.get(_digest(token))
        if record is None or self._expired(record, self.clock()):
            return False
        record.touched = self.clock()
        self.sessions.move_to_end(_digest(token))
        return True

    @contextmanager
    def pin(self, token: object):
        """Validate and retain a session through request awaits and cancellation.

        Call before the first await after authentication. Synchronous enter/exit
        keeps admission atomic on the UI event loop. Pinned sessions retain
        their per-session concurrency gate even if their TTL passes mid-request.
        """
        if not self.authorized(token):
            yield False
            return
        key = _digest(token)
        record = self.sessions[key]
        record.active_requests += 1
        try:
            yield True
        finally:
            record.active_requests -= 1
            record.touched = self.clock()
            self.sessions.move_to_end(key)


class ControlRequests:
    def __init__(self, key: bytes, *, clock=time.time):
        self.key, self.clock = key, clock
        self.seen: dict[str, float] = {}

    def accept(self, payload: dict, signature: object) -> bool:
        now = self.clock()
        self.seen = {key: until for key, until in self.seen.items() if until >= now}
        if (set(payload) != {"action", "nonce", "timestamp", "instance_id", "client_build"}
                or payload.get("action") not in {"open", "stop", "status"}
                or not valid_nonce(payload.get("nonce"))
                or type(payload.get("timestamp")) is not int
                or abs(payload["timestamp"] - now) > 30
                or not isinstance(payload.get("client_build"), str)
                or len(payload["client_build"]) != 64
                or not isinstance(payload.get("instance_id"), str)
                or payload["nonce"] in self.seen or len(self.seen) >= 1024
                or not verify(self.key, "control-request", payload, signature)):
            return False
        self.seen[payload["nonce"]] = now + 61
        return True
