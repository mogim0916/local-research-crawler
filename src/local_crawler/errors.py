"""Why a read failed, as a code. The message is for people and may be reworded; the code is what programs decide on."""

from __future__ import annotations

_NETWORK_CODES = frozenset({
    "dns_error", "non_public_destination", "redirect_error", "redirect_out_of_scope",
    "robots_pacing_limit", "robots_disallowed", "robots_unavailable", "decode_error",
    "timeout", "tls_error", "network_error", "http_error", "partial_response", "too_large", "download_byte_limit",
    "invalid_public_url",
})

ERROR_CODES = frozenset({
    *_NETWORK_CODES,
    "challenge", "login_required", "access_denied", "rejection_page", "source_host_stopped",
    "budget_exhausted",
    # what the content is
    "empty", "js_shell", "unsupported", "unsupported_format", "parser_limit", "encrypted_document",
    "pdf_no_extracted_text", "not_a_table", "cached_html_source_scope_unavailable",
    # the language model, not the page
    "model_off", "model_budget", "model_unavailable", "model_refused", "model_cut_off", "model_invalid",
    # the optional browser, and the archive
    "browser_error", "browser_unavailable", "browser_disconnected", "navigation_refused", "newer_capture_preserved",
})


# The official-source adapters report failures in their own words.
PROVIDER_ERROR_CODES = {
    "network_error": "network_error", "not_found": "http_error", "request_rejected": "http_error",
    "upstream_unavailable": "http_error", "forbidden": "access_denied", "unauthorized": "access_denied",
    "rate_limited": "access_denied", "invalid_key": "access_denied",
}


class CrawlerError(ValueError):
    """A page, document or source that could not be read, with the reason as one of ERROR_CODES.

    It stays a ValueError: callers that only report the message need no change. A subclass may set a default `code`.
    `diagnostic` is a parser's finer public token; it leads the message.
    """

    code: str = "unsupported"
    diagnostic: str = ""

    def __init__(self, message: str = "", *, code: str | None = None, diagnostic: str = ""):
        if diagnostic:
            self.diagnostic = diagnostic
            message = f"{diagnostic}: {message}" if message else diagnostic
        super().__init__(message)
        if code is not None:
            if code not in ERROR_CODES:
                raise AssertionError(f"unknown error code: {code}")
            self.code = code

    @property
    def error_code(self) -> str:
        """`code` in this vocabulary; a class whose `code` speaks another one translates it here."""
        return self.code


class VisualUnavailable(CrawlerError):
    """A fixed client-facing reason without archive content or paths."""

    code = "unsupported"


class CrawlerNetworkError(CrawlerError):
    """An unsafe, unavailable, disallowed, or oversized resource."""

    def __init__(self, message: str, *, url: str = "", status_code: int | None = None,
                 code: str | None = None, retry_after: float | str | None = None):
        super().__init__(message)
        self.url = url
        self.status_code = status_code
        self.code = code
        self.retry_after = retry_after      # seconds, or the server's Retry-After header as it was sent
        # None means an older/injected fetcher did not report body accounting.
        self.downloaded_bytes: int | None = None
        self.download_charge_bytes: int | None = None

    @property
    def error_code(self) -> str:
        # The fetcher sets a code on everything it raises; an injected one may know only the status.
        return self.code if self.code in ERROR_CODES else "http_error" if self.status_code else "network_error"


class PartialResponseError(CrawlerNetworkError):
    """A range or an incomplete body cannot establish the full representation."""

    @property
    def error_code(self) -> str:
        return "partial_response"


def network_error_code(exc: BaseException) -> str | None:
    """Return only fixed public codes. Older fetchers may have no structured cause."""
    if isinstance(exc, PartialResponseError):
        return "partial_response"
    if isinstance(exc, CrawlerNetworkError):
        code = getattr(exc, "code", None)
        return code if type(code) is str and code in _NETWORK_CODES else None
    # Document parsers can report their own errors without loading the HTTP stack.
    import ssl
    import httpx

    if isinstance(exc, httpx.HTTPError):
        if isinstance(exc, httpx.TimeoutException):
            return "timeout"
        if isinstance(exc, httpx.DecodingError):
            return "decode_error"
        if isinstance(exc, httpx.TooManyRedirects):
            return "redirect_error"
        if isinstance(exc, httpx.HTTPStatusError):
            return "http_error"
        # HTTP libraries may wrap the certificate failure several layers deep.
        for _ in range(6):
            if isinstance(exc, ssl.SSLCertVerificationError):
                return "tls_error"
            exc = exc.__cause__ or exc.__context__
            if exc is None:
                break
        return "network_error"
    return None


def error_code(exc: BaseException) -> str:
    """The reason of any failure: the typed code, else what the exception's type alone says. Never its text."""
    if isinstance(exc, CrawlerError):
        return exc.error_code
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, UnicodeDecodeError):
        return "decode_error"
    if code := network_error_code(exc):
        return code
    return "unsupported" if isinstance(exc, ValueError) else "network_error"
