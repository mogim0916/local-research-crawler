"""The values of a saved login that would let someone else use it, kept out of everything that is shown.

A browser also keeps ordinary settings: a theme, a language, a counter, the name of the member. A page shows such words
as well, so only values that look random count as proof of the login.
"""

from __future__ import annotations

import re
from html import escape
from itertools import pairwise
from urllib.parse import quote, unquote

_SHORTEST = 8
_PIECE = re.compile(r"""[^\s"'`{}\[\],;:|&<>()?=#\\]{8,}""")


def is_token(text: str) -> bool:
    """At least 16 letters and digits that change their kind the way random ones do, or a number of 20 digits."""
    kinds = ["digit" if c.isdigit() else "upper" if c.isupper() else "lower" for c in text if c.isascii() and c.isalnum()]
    changes = sum(a != b for a, b in pairwise(kinds))
    size = len(kinds)
    return size >= 16 and changes >= max(3, size // 7) or size >= 20 and set(kinds) == {"digit"}


class SignedState:
    """Old values stay known beside their replacements until the page is closed."""

    def __init__(self, state):
        self._seen: set[tuple[str, bool]] = set()
        self._by_start: dict[str, set[str]] = {}
        self.remember(state)

    def remember(self, state):
        self.latest = state
        for cookie in state.get("cookies", ()):
            # Scripts cannot read an httpOnly cookie: it holds a session, however short.
            self._add(cookie.get("value"), cookie.get("httpOnly") is True)
        for origin in state.get("origins", ()):
            for entry in origin.get("localStorage", ()):
                self._add(entry.get("value"), False)

    def _add(self, value, session):
        if not value or (value, session) in self._seen:
            return
        self._seen.add((value, session))
        decoded = unquote(value)
        pieces = set(_PIECE.findall(decoded))
        if "://" not in decoded and not decoded.lstrip().startswith(("{", "[")):
            pieces.add(decoded)
        for piece in pieces:
            if len(piece) < _SHORTEST or piece.startswith("//") and "://" in decoded:
                continue
            if not (is_token(piece) or session and re.search(r"[A-Za-z]", piece) and re.search(r"\d", piece)):
                continue
            encoded = quote(piece, safe="")
            forms = {piece, escape(piece), escape(piece, quote=False), encoded, encoded.replace("%20", "+"),
                     quote(piece), quote(piece, safe="!~*'()"), piece.replace("/", r"\/")}
            if piece == decoded:
                forms.add(value)
            for form in forms:
                self._by_start.setdefault(form[:_SHORTEST], set()).add(form)

    def clean(self, text: str) -> str:
        if not self._by_start:
            return text
        parts, kept, start = [], 0, 0
        while start <= len(text) - _SHORTEST:
            candidates = self._by_start.get(text[start:start + _SHORTEST])
            if candidates and (size := max((len(v) for v in candidates if text.startswith(v, start)), default=0)):
                parts.extend((text[kept:start], "…"))
                kept = start = start + size
            else:
                start += 1
        return "".join(parts) + text[kept:] if parts else text
