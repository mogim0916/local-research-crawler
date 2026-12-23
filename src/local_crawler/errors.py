"""Why a read failed, as a code. The message is for people and may be reworded; the code is what programs decide on."""

from __future__ import annotations

ERROR_CODES = frozenset({
    # reaching the host
    "dns_error", "non_public_destination", "tls_error", "timeout", "network_error", "partial_response",
    # what the host answered
    "http_error", "redirect_error", "redirect_out_of_scope", "decode_error", "too_large",
    # what we may not read
    "robots_disallowed", "robots_unavailable", "robots_pacing_limit", "challenge", "login_required", "access_denied",
    "source_host_stopped",
    # limits of the whole call, not of this page
    "download_byte_limit", "budget_exhausted",
    # what the content is
    "empty", "js_shell", "unsupported", "unsupported_format", "parser_limit", "encrypted_document",
    "pdf_no_extracted_text", "cached_html_source_scope_unavailable",
})


class CrawlerError(ValueError):
    """A page, document or source that could not be read, with the reason as one of ERROR_CODES.

    It stays a ValueError: callers that only report the message need no change. A subclass may set a default `code`.
    """

    code: str = "unsupported"

    def __init__(self, message: str = "", *, code: str | None = None):
        super().__init__(message)
        if code is not None:
            if code not in ERROR_CODES:
                raise AssertionError(f"unknown error code: {code}")
            self.code = code


class CrawlerNetworkError(CrawlerError):
    """An unsafe, unavailable, disallowed, or oversized resource."""

    def __init__(self, message: str, *, url: str = "", status_code: int | None = None,
                 code: str | None = None):
        super().__init__(message)
        self.url = url
        self.status_code = status_code
        self.code = code
        # None means an older/injected fetcher did not report body accounting.
        self.downloaded_bytes: int | None = None
        self.download_charge_bytes: int | None = None


class PartialResponseError(CrawlerNetworkError):
    """A range or an incomplete body cannot establish the full representation."""
