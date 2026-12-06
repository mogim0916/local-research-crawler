"""Bounded one-use bootstrap codes, tab-scoped sessions and native control replay checks."""
from __future__ import annotations

from collections import OrderedDict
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
            if now - record.touched >= 8 * 3600 or now - record.created >= 24 * 3600:
                del self.sessions[key]

    def issue(self) -> str:
        self._prune()
        code = secrets.token_urlsafe(32)
        self.codes[_digest(code)] = self.clock() + 120
        while len(self.codes) > self.maximum:
            self.codes.popitem(last=False)
        return code

    def consume(self, code: object) -> str | None:
        self._prune()
        if not valid_nonce(code) or self.codes.pop(_digest(code), None) is None:
            return None
        if len(self.sessions) >= self.maximum:
            # Do not evict a running tab to admit another one.
            return None
        token, now = secrets.token_urlsafe(32), self.clock()
        self.sessions[_digest(token)] = _Session(now, now)
        return token

    def authorized(self, token: object) -> bool:
        self._prune()
        if not valid_nonce(token):
            return False
        record = self.sessions.get(_digest(token))
        if record is None:
            return False
        record.touched = self.clock()
        return True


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
