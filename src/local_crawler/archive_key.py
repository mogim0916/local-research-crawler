"""Domain-separated identity for a long-lived archive encryption key."""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets


def validate_archive_key(secret: str) -> str:
    """Accept exactly a canonical, unpadded base64url encoding of 32 bytes."""
    try:
        if type(secret) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{43}", secret):
            raise ValueError
        raw = base64.b64decode(secret + "=", altchars=b"-_", validate=True)
        if len(raw) != 32 or base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii") != secret:
            raise ValueError
    except (ValueError, UnicodeError):
        raise ValueError("Invalid archive encryption key.") from None
    return secret


def archive_key_id(secret: str) -> str:
    """A public key identifier; never use an authentication key as its input."""
    raw = base64.urlsafe_b64decode(validate_archive_key(secret) + "=")
    return hmac.new(raw, b"local-research-crawler/archive-key-id/v1", hashlib.sha256).hexdigest()


def generate_archive_key() -> str:
    """Called explicitly by the designated seed PC, never by load or import."""
    return secrets.token_urlsafe(32)
