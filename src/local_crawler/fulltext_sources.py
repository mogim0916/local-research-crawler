"""Official open-access full-text routes: Springer Nature, CORE and OSF preprints.

Several hosts disallow crawlers in robots.txt (link.springer.com, files.osf.io, ...)
or answer honest bots with 403, although many of their articles are open access
and are offered through documented APIs. This module is the narrow, honest bridge:
it asks only those documented APIs, returns candidate full-text locations, and
never claims more than the API said (metadata != full text; no match != error).

Interface used by ``read_paper``:

* ``OFFICIAL_API_SCOPES``: name -> exact HTTPS URL prefix of a documented full-text
  endpoint. Only candidates carrying one of these as ``api_scope`` may be fetched
  with ``respect_robots=False`` and ``scope_prefix=<that prefix>``.
* ``official_fulltext_candidates(fetcher, settings, paper)`` -> ``list[dict]``;
  never raises. ``official_fulltext_lookup`` returns the same candidates plus one
  sanitized status row per relevant source (``candidate``, ``no_open_access_record``,
  ``unconfigured``, ``rate_limited`` ...), so a caller can say *why* nothing came back.
* ``fetch_official_candidate(fetcher, settings, candidate)`` fetches a candidate.
  REQUIRED for candidates with ``requires_key`` (Springer Nature): its API takes the
  key only as the ``api_key`` URL parameter, so the returned URL is key-free and
  fetching it directly would answer 401. The module fetches it with the key itself
  (the response from the lookup is reused, so one article costs one API hit).
* ``fulltext_source_status(settings)`` lists configured/unconfigured sources.

Keys come from ``Settings`` only, go only into the parameter or header the vendor
documents, and are never placed in a returned URL, note, status or error text.
Errors are reduced to fixed codes; exception text is never rendered.

-------------------------------------------------------------------------------
1. Springer Nature Open Access API (free key, ``SPRINGER_NATURE_API_KEY``)
   Docs checked 2026-12-03:
   https://dev.springernature.com/docs/api-endpoints/open-access/
   https://dev.springernature.com/docs/supported-query-params  (``doi:`` constraint)
   https://dev.springernature.com/docs/rate-limit-details/rate-limits
   https://dev.springernature.com/docs/error-handling/common-errors
   https://datasolutions.springernature.com/products/open-access/
   https://datasolutions.springernature.com/terms-conditions/
   Endpoint: ``GET https://api.springernature.com/openaccess/jats?q=doi:<DOI>&api_key=KEY``
   (``/openaccess/json`` is the metadata twin). Response: an XML envelope with
   JATS ``<article>`` records of open-access content. This is the *Open Access* API,
   not the separate agreement-only *Full Text (TDM)* API (``/xmldata/jats``, which
   moves host on 2026-08-07); the latter is not used. Terms: "Open Access content:
   use of that content shall be in accordance with that license"; "You must stay
   within the specified rate limits"; "You may not attempt to circumvent the API
   limits by adding multiple accounts or keys"; the terms contain no attribution
   clause. Rate limits (product page): Basic 500 hits/day and 100/min. Errors seen
   live without a key: HTTP 401 JSON ``{"status": "Fail", "message":
   "Authentication failed. API key is invalid or missing", ...}``.
   Verified live: the keyless 401 format only. The success response shape comes from
   the documentation (no key was available), so the fixture is a synthetic
   reconstruction and a DOI is accepted only when an ``<article>`` in the response
   carries exactly that DOI.
   Key placement: the documentation shows only the ``api_key`` query parameter, so
   the key cannot be kept out of the request URL; therefore the candidate URL is
   returned key-free (``requires_key``) and fetched through
   ``fetch_official_candidate``.

2. CORE API v3 (free key, ``CORE_API_KEY``)
   Docs checked 2026-12-03: https://api.core.ac.uk/docs/v3 (OpenAPI at
   /swagger/v3.json), https://core.ac.uk/services/api, https://core.ac.uk/terms
   Endpoint: ``GET https://api.core.ac.uk/v3/search/outputs/?q=doi:"<DOI>"`` (trailing
   slash required; without it the server answers 301). Key: header
   ``Authorization: Bearer <key>`` or parameter ``api_key`` (both documented). The
   parameter is used, inside this module only and never returned, because
   ``SafeFetcher.fetch_api_keyed`` accepts a fixed table of header routes that does
   not include CORE's Bearer header.
   Rate limit: "one batch request or five single requests per 10 seconds" for
   registered keys; unregistered use observed live at ``x-ratelimit-limit: 10``.
   Terms: CORE says the API needs a licence that is free for many individual and
   public-research users, that repository records may leak non-open-access files
   and that it accepts no liability, and that collection must not circumvent
   technical measures. So a CORE candidate is "an open repository copy per CORE"
   and the licence string is passed on verbatim (it is often empty, or an
   unnormalised value such as ``attached``); it is no proof of reuse rights.
   Download: CORE's own download route (``/v3/outputs/<id>/download``) redirects to
   ``https://core.ac.uk/download/<id>.pdf``. core.ac.uk's robots.txt disallows only
   ``/search``, so that URL is returned as an ordinary robots-respecting candidate
   (``api_scope`` None). Observed live: from this sandbox it answered with a
   Cloudflare challenge (HTTP 403); that bot check is never bypassed here, so such a
   candidate can still fail at fetch time.
   Keyless: unregistered requests were observed to work live but under a tiny quota
   and without a licence, so this module skips CORE without a key.

3. OSF preprints (no key): PsyArXiv, SocArXiv, EdArXiv, OSF Preprints, MetaArXiv,
   engrXiv, LawArXiv.
   Docs checked 2026-12-03: https://developer.osf.io/ (OpenAPI at
   https://developer.osf.io/swagger.json), https://osf.io/terms_of_use/
   Calls: ``GET https://api.osf.io/v2/preprints/<id>/`` -> relationships.primary_file
   -> ``GET https://api.osf.io/v2/files/<file id>/`` -> ``links.download``;
   ``GET https://api.osf.io/v2/licenses/<id>/`` for the licence name; each with
   ``?format=jsonapi`` (observed live: without it the fetcher's browser-style Accept
   header gets the HTML browsable API; the parameter is not in OSF's OpenAPI file). The id is the
   DOI suffix after ``osf.io/`` (e.g. ``10.31234/osf.io/abcde`` or ``..._v2``).
   Rate limit (OpenAPI error section, verbatim): "Authenticated requests have a
   rate limit of 10,000/day. Unauthenticated requests have a rate limit of
   100/hour." A paper costs up to three API requests, so this module keeps its own
   rolling budget of 90 requests/hour and a cooldown after HTTP 429.
   Policy for the download link (this is the part that needed a decision):
   api.osf.io and files.osf.io both answer ``Disallow: /`` to ``User-agent: *``
   (osf.io only disallows ``/api/*``), so the robots rules alone would forbid the
   file host. What authorises the programmatic use is OSF's own published API
   contract: the OpenAPI file documents the file link ``download`` as "The
   Waterbutler API route for file downloads" and shows it as
   ``https://files.osf.io/v1/resources/<id>/providers/osfstorage/<file id>``;
   the Terms of Use state "An application program interface (API) is available to
   the public ... public content is available to read or view without
   authentication". The URL is therefore taken from the API response, never
   guessed, only for public, published, non-withdrawn preprints, and fetched with
   ``respect_robots=False`` restricted to the exact route prefix in
   ``OFFICIAL_API_SCOPES``. Live, the file record's ``links.download`` is the
   ``https://osf.io/download/<file id or GUID>/`` redirector, which 302-redirects to
   exactly the record's ``links.move`` Waterbutler URL (checked on two preprints); the redirector's target host is robots-
   disallowed, so the Waterbutler route (identical to what the redirector resolves
   to) is returned. If OSF later stops serving it, this route fails closed with an
   honest status. Only a primary file whose name ends in ``.pdf`` is returned.
   The download route itself answers 302 to a pre-signed Oracle Cloud object-storage
   URL on another origin (observed live on two preprints; the signed host's
   robots.txt is 404). ``fetch_official_candidate`` therefore does two hops: the
   Waterbutler route as above, then only a target of the exact expected host/bucket
   shape with robots.txt respected. A fetcher bound to the single scope cannot follow
   that redirect itself: calling ``fetcher.fetch(url, scope_prefix=api_scope)``
   directly fails with a scope error, so ``read_paper`` must call
   ``fetch_official_candidate`` for OSF candidates as well.
-------------------------------------------------------------------------------
"""

from __future__ import annotations

import asyncio
import json
import re
import threading
import time
from collections import OrderedDict, deque
from contextlib import asynccontextmanager
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

from lxml import etree

from .errors import PROVIDER_ERROR_CODES, CrawlerError, error_code
from .network import FetchResult, normalize_url, url_in_scope

# Exact prefixes of documented full-text endpoints that candidates may carry as api_scope.
OFFICIAL_API_SCOPES: dict[str, str] = {
    "springer_nature_openaccess_jats": "https://api.springernature.com/openaccess/jats",
    "osf_waterbutler_download": "https://files.osf.io/v1/resources/",
}

_SPRINGER_JATS = OFFICIAL_API_SCOPES["springer_nature_openaccess_jats"]
_OSF_DOWNLOAD = OFFICIAL_API_SCOPES["osf_waterbutler_download"]
_CORE_API = "https://api.core.ac.uk/v3/"
_CORE_SEARCH = _CORE_API + "search/outputs/"
_OSF_API = "https://api.osf.io/v2/"
# SafeFetcher sends a browser-style Accept header, for which OSF's browsable API answers HTML; the
# DRF ``format`` override selects the JSON:API renderer (observed live 2026-12-03, not in OSF's OpenAPI).
_OSF_FORMAT = "?format=jsonapi"

SPRINGER = "springer_nature_open_access"
CORE = "core"
OSF = "osf_preprints"

KEY_ENV = {SPRINGER: "SPRINGER_NATURE_API_KEY", CORE: "CORE_API_KEY"}
KEY_URL = {
    SPRINGER: "https://dev.springernature.com/docs/quick-start/api-access",
    CORE: "https://core.ac.uk/services/api",
}
_LIMITS = {
    SPRINGER: "Basic plan: 500 requests/day, 100/min",
    CORE: "registered: about five single requests per 10 seconds",
    OSF: "unauthenticated: 100 requests/hour",
}
_TERMS = {
    SPRINGER: "https://datasolutions.springernature.com/terms-conditions/",
    CORE: "https://core.ac.uk/terms",
    OSF: "https://osf.io/terms_of_use/",
}

# Springer Nature DOI prefixes (Springer, Nature, BMC, Palgrave, EPJ, Kluwer, Psychonomic ...).
_SPRINGER_PREFIXES = frozenset({
    "10.1007", "10.1038", "10.1186", "10.1057", "10.1140", "10.1245", "10.1023", "10.3758",
    "10.1365", "10.1208", "10.1617",
})
_SPRINGER_HOSTS = ("link.springer.com", "www.nature.com", "nature.com", "biomedcentral.com",
                   "springeropen.com")
# DOI prefix -> OSF preprint service. The id is the suffix after "osf.io/".
OSF_DOI_PREFIXES = {
    "10.31219": "OSF Preprints", "10.31234": "PsyArXiv", "10.31235": "SocArXiv",
    "10.35542": "EdArXiv", "10.31222": "MetaArXiv", "10.31224": "engrXiv",
    "10.31232": "LawArXiv",
}

_DOI = re.compile(r"10\.\d{4,9}/\S+", flags=re.ASCII)
_OSF_SUFFIX = re.compile(r"osf\.io/([a-z0-9]{5}(?:_v[0-9]{1,3})?)", flags=re.ASCII | re.IGNORECASE)
_OSF_ID = re.compile(r"[a-z0-9]{5}(?:_v[0-9]{1,3})?", flags=re.ASCII)
_OSF_URL_ID = re.compile(r"^https://osf\.io/(?:preprints/[a-z0-9-]+/)?([a-z0-9]{5}(?:_v[0-9]{1,3})?)/?$",
                         flags=re.ASCII | re.IGNORECASE)
_OSF_FILE_ID = re.compile(r"[0-9a-f]{24}", flags=re.ASCII)
_OSF_REDIRECT = re.compile(r"^https://osf\.io/download/[A-Za-z0-9]{5,24}/$", flags=re.ASCII)
_OSF_WATERBUTLER = re.compile(
    r"^https://files\.osf\.io/v1/resources/[a-z0-9_]+/providers/osfstorage/([0-9a-f]{24})$", flags=re.ASCII)
_OSF_LICENSE_ID = re.compile(r"[0-9a-f]{24}", flags=re.ASCII)
# Where OSF's download route redirects to (observed live on two preprints): a pre-signed Oracle Cloud
# object-storage URL for one file. Only this host/bucket shape is followed, never a general redirect.
_OSF_STORAGE_HOST = re.compile(r"[a-z0-9]{6,24}\.compat\.objectstorage\.[a-z0-9-]+\.oraclecloud\.com", flags=re.ASCII)
_OSF_STORAGE_PATH = re.compile(r"(/cos-prod-osf-[a-z0-9-]+/)[^/]", flags=re.ASCII)
_CORE_DOWNLOAD = re.compile(r"^https://core\.ac\.uk/download/[0-9]{1,12}\.pdf$", flags=re.ASCII)

_MAX_JSON_BYTES = 2 * 1024 * 1024
_CACHE_SECONDS = 900.0
_CACHE_ENTRIES = 3
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")

# Patched by tests; production uses the real clock and sleep.
_clock = time.monotonic
_sleep = asyncio.sleep


class OfficialSourceError(CrawlerError):
    """Sanitized failure of an official-source fetch; never carries URLs or keys."""

    def __init__(self, code: str, status_code: int | None = None):
        super().__init__(code)
        self.code = code
        self.status_code = status_code

    @property
    def error_code(self) -> str:
        return PROVIDER_ERROR_CODES.get(self.code, "unsupported")


class _Unavailable(Exception):
    """A source is cooling down or out of its own request budget (no request was sent)."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class _Pacer:
    """One source: serial requests at least ``interval`` apart, optional rolling budget, cooldown.

    A thread lock (polled) works across event loops, as in the Crossref provider.
    """

    def __init__(self, interval: float, *, budget: int | None = None, window: float = 3600.0):
        self.interval = interval
        self.budget = budget
        self.window = window
        self._lock = threading.Lock()
        self._next_at = 0.0
        self._cooling_until = 0.0
        self._sent: deque[float] = deque()

    def cool(self, seconds: float) -> None:
        self._cooling_until = max(self._cooling_until, _clock() + seconds)

    @asynccontextmanager
    async def turn(self):
        while not self._lock.acquire(blocking=False):
            await _sleep(0.05)
        try:
            now = _clock()
            if now < self._cooling_until:
                raise _Unavailable("cooling_down")
            if self.budget is not None:
                while self._sent and now - self._sent[0] > self.window:
                    self._sent.popleft()
                if len(self._sent) >= self.budget:
                    raise _Unavailable("request_budget_exhausted")
            wait = self._next_at - now
            if wait > 0:
                await _sleep(wait)
            if self.budget is not None:
                self._sent.append(_clock())
            try:
                yield
            finally:
                self._next_at = _clock() + self.interval
        finally:
            self._lock.release()


_PACERS = {
    SPRINGER: _Pacer(1.0, budget=450, window=86400.0),
    CORE: _Pacer(2.1),
    OSF: _Pacer(1.0, budget=90, window=3600.0),
}
_OSF_FILES_PACER = _Pacer(1.0)
_JATS_CACHE: OrderedDict[str, tuple[float, bytes, str]] = OrderedDict()
_OSF_LICENSES: dict[str, tuple[str, str]] = {}


def _reset_state_for_tests() -> None:
    for pacer in (*_PACERS.values(), _OSF_FILES_PACER):
        pacer._next_at = 0.0
        pacer._cooling_until = 0.0
        pacer._sent.clear()
    _JATS_CACHE.clear()
    _OSF_LICENSES.clear()


# ---------------------------------------------------------------------------- helpers

def _key(settings, source: str) -> str:
    name = {SPRINGER: "springer_nature_api_key", CORE: "core_api_key"}[source]
    value = getattr(settings, name, "")
    return value.strip() if isinstance(value, str) else ""


def _scrub(text, settings) -> str:
    """Remove any configured key from text that might reach a caller."""
    text = text if isinstance(text, str) else ""
    for source in (SPRINGER, CORE):
        secret = _key(settings, source)
        if secret:
            text = text.replace(secret, "[redacted]").replace(quote(secret, safe=""), "[redacted]")
    return text


def _doi_of(value) -> str | None:
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if raw[:4].lower() == "doi:":
        raw = raw[4:].strip()
    elif raw.lower().startswith(("https://doi.org/", "http://doi.org/",
                                 "https://dx.doi.org/", "http://dx.doi.org/")):
        raw = urlsplit(raw).path.lstrip("/")
    if not (7 <= len(raw) <= 300) or not _DOI.fullmatch(raw) or any(ord(c) < 33 or ord(c) == 127 for c in raw):
        return None
    return raw.translate(_ASCII_LOWER)


def _paper_doi(paper) -> str | None:
    if not isinstance(paper, dict):
        return None
    ids = paper.get("identifiers")
    candidates = [ids.get("doi") if isinstance(ids, dict) else None, paper.get("doi")]
    return next((doi for doi in map(_doi_of, candidates) if doi), None)


def _paper_urls(paper) -> list[str]:
    urls = [paper.get("landing_url")] if isinstance(paper, dict) else []
    if isinstance(paper, dict) and isinstance(paper.get("fulltext_urls"), list):
        urls.extend(paper["fulltext_urls"])
    return [u for u in urls if isinstance(u, str)]


def _springer_relevant(doi: str, paper: dict) -> bool:
    if doi.split("/", 1)[0] in _SPRINGER_PREFIXES:
        return True
    for url in _paper_urls(paper):
        host = (urlsplit(url).hostname or "").lower()
        if any(host == h or host.endswith("." + h) for h in _SPRINGER_HOSTS):
            return True
    return False


def _osf_id_of(paper: dict) -> tuple[str, str] | None:
    """Return (preprint id, service name) for an OSF-hosted preprint, else None."""
    doi = _paper_doi(paper)
    if doi:
        prefix, _, suffix = doi.partition("/")
        match = _OSF_SUFFIX.fullmatch(suffix) if suffix.lower().startswith("osf.io/") else None
        if prefix in OSF_DOI_PREFIXES and match:
            return match.group(1).lower(), OSF_DOI_PREFIXES[prefix]
    ids = paper.get("identifiers") if isinstance(paper.get("identifiers"), dict) else {}
    raw = ids.get("osf")
    if isinstance(raw, str) and _OSF_ID.fullmatch(raw.strip().lower()):
        return raw.strip().lower(), "OSF"
    for url in _paper_urls(paper):
        match = _OSF_URL_ID.match(url.strip())
        if match:
            return match.group(1).lower(), "OSF"
    return None


def _status_code(exc: BaseException) -> int | None:
    code = getattr(exc, "status_code", None)
    return code if isinstance(code, int) else None


def _fail_code(status_code: int | None, *, keyed: bool) -> str:
    if status_code == 401:
        return "invalid_key" if keyed else "unauthorized"
    if status_code == 403:
        return "forbidden"
    if status_code == 404:
        return "not_found"
    if status_code == 429:
        return "rate_limited"
    if status_code is not None and status_code >= 500:
        return "upstream_unavailable"
    if status_code is not None:
        return "request_rejected"
    return "network_error"


def _cooldown(code: str, pacer: _Pacer, *, long: float) -> None:
    if code == "rate_limited":
        pacer.cool(long)
    elif code in {"upstream_unavailable", "network_error"}:
        pacer.cool(30.0)


def _json(content) -> dict | None:
    if not isinstance(content, bytes) or len(content) > _MAX_JSON_BYTES:
        return None
    try:
        value = json.loads(content)
    except (ValueError, UnicodeError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _text(value, limit: int = 200) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = " ".join(value.split())
    return cleaned[:limit] or None


def _row(source: str, status: str, reason: str = "") -> dict:
    row = {"source": source, "status": status}
    if reason:
        row["reason"] = reason
    return row


def _hint(source: str) -> str:
    return (f"Set {KEY_ENV[source]} in .env to enable (free key: {KEY_URL[source]}); "
            "skipped without it.")


# ---------------------------------------------------------------------------- Springer Nature

def _springer_public_url(doi: str) -> str:
    return f"{_SPRINGER_JATS}?q=doi:{quote(doi, safe='/')}"


def _springer_doi_from_url(url: str) -> str | None:
    try:
        parts = urlsplit(url)
        pairs = parse_qsl(parts.query, keep_blank_values=True, strict_parsing=True)
    except ValueError:
        return None
    if (parts.scheme != "https" or parts.hostname != "api.springernature.com" or parts.port not in {None, 443}
            or parts.path != "/openaccess/jats" or len(pairs) != 1 or pairs[0][0] != "q"
            or not pairs[0][1].startswith("doi:")):
        return None
    return _doi_of(pairs[0][1][4:])


def _local(node) -> str:
    return etree.QName(node).localname if isinstance(node.tag, str) else ""


def _parse_springer(content: bytes, doi: str) -> dict | None:
    """Return {"license": str|None} when an <article> with exactly this DOI is present."""
    if not isinstance(content, bytes) or not content or b"<!ENTITY" in content.replace(b"\x00", b"").upper():
        return None
    parser = etree.XMLParser(resolve_entities=False, load_dtd=False, no_network=True,
                             recover=False, huge_tree=False)
    try:
        root = etree.fromstring(content, parser)
    except (etree.XMLSyntaxError, ValueError):
        return None
    for article in root.iter():
        if _local(article) != "article":
            continue
        for node in article.iter():
            if (_local(node) == "article-id" and node.get("pub-id-type") == "doi"
                    and (node.text or "").strip().translate(_ASCII_LOWER) == doi):
                license_text = None
                for lic in article.iter():
                    if _local(lic) == "license":
                        ref = next((c for c in lic.iter() if _local(c) == "license_ref"), None)
                        license_text = _text(ref.text if ref is not None else None) or _text(
                            lic.get("{http://www.w3.org/1999/xlink}href")) or _text(lic.get("license-type"))
                        break
                return {"license": license_text}
    return None


async def _springer_request(fetcher, settings, doi: str) -> tuple[bytes, str]:
    pacer = _PACERS[SPRINGER]
    url = f"{_springer_public_url(doi)}&{urlencode({'api_key': _key(settings, SPRINGER)})}"
    try:
        async with pacer.turn():
            response = await fetcher.fetch(url, respect_robots=False, scope_prefix=_SPRINGER_JATS)
    except _Unavailable as exc:
        raise OfficialSourceError(exc.code) from None
    except Exception as exc:  # noqa: BLE001 - the exception (and its URL) is never rendered
        code = _fail_code(_status_code(exc), keyed=True)
        _cooldown(code, pacer, long=300.0)
        raise OfficialSourceError(code, _status_code(exc)) from None
    content = getattr(response, "content", None)
    if not isinstance(content, bytes):
        raise OfficialSourceError("invalid_response")
    return content, str(getattr(response, "content_type", "") or "application/xml")


def _cache_put(doi: str, content: bytes, content_type: str) -> None:
    _JATS_CACHE[doi] = (_clock() + _CACHE_SECONDS, content, content_type)
    _JATS_CACHE.move_to_end(doi)
    while len(_JATS_CACHE) > _CACHE_ENTRIES:
        _JATS_CACHE.popitem(last=False)


def _cache_get(doi: str) -> tuple[bytes, str] | None:
    entry = _JATS_CACHE.get(doi)
    if entry is None:
        return None
    if entry[0] <= _clock():
        _JATS_CACHE.pop(doi, None)
        return None
    return entry[1], entry[2]


async def _lookup_springer(fetcher, settings, paper, doi) -> tuple[list[dict], dict]:
    if not _key(settings, SPRINGER):
        return [], _row(SPRINGER, "unconfigured", _hint(SPRINGER))
    try:
        content, content_type = await _springer_request(fetcher, settings, doi)
    except OfficialSourceError as exc:
        if exc.code == "not_found":  # documented: "No data was found for the given query."
            return [], _row(SPRINGER, "no_open_access_record",
                            "Springer Nature Open Access API has no record for this DOI.")
        return [], _row(SPRINGER, exc.code, "Springer Nature Open Access API request failed.")
    parsed = _parse_springer(content, doi)
    if parsed is None:
        return [], _row(SPRINGER, "no_open_access_record",
                        "No open-access article with this DOI in the Springer Nature Open Access API response.")
    _cache_put(doi, content, content_type)
    candidate = {
        "url": _springer_public_url(doi), "format": "jats_xml", "provider": SPRINGER,
        "api_scope": _SPRINGER_JATS, "license": parsed["license"],
        "note": ("Springer Nature Open Access API JATS; the API key is not part of this URL, fetch it with "
                 "fetch_official_candidate. Use follows the article's own license."),
        "requires_key": True,
    }
    return [candidate], _row(SPRINGER, "candidate")


# ---------------------------------------------------------------------------- CORE

async def _core_request(fetcher, settings, url: str) -> bytes:
    pacer = _PACERS[CORE]
    secret = _key(settings, CORE)
    try:
        async with pacer.turn():
            # The documented ``api_key`` parameter, only inside this module: the fetcher's keyed-header
            # route is a fixed table (Semantic Scholar) and CORE's Bearer header is not in it.
            response = await fetcher.fetch(f"{url}{'&' if '?' in url else '?'}{urlencode({'api_key': secret})}",
                                           respect_robots=False, scope_prefix=_CORE_API)
    except _Unavailable as exc:
        raise OfficialSourceError(exc.code) from None
    except Exception as exc:  # noqa: BLE001 - never rendered
        code = _fail_code(_status_code(exc), keyed=True)
        _cooldown(code, pacer, long=120.0)
        raise OfficialSourceError(code, _status_code(exc)) from None
    content = getattr(response, "content", None)
    if not isinstance(content, bytes):
        raise OfficialSourceError("invalid_response")
    return content


async def _lookup_core(fetcher, settings, paper, doi) -> tuple[list[dict], dict]:
    if not _key(settings, CORE):
        return [], _row(CORE, "unconfigured", _hint(CORE))
    url = _CORE_SEARCH + "?" + urlencode({"q": f'doi:"{doi}"', "limit": 10}, quote_via=quote)
    try:
        payload = _json(await _core_request(fetcher, settings, url))
    except OfficialSourceError as exc:
        return [], _row(CORE, exc.code, "CORE API request failed.")
    results = payload.get("results") if payload else None
    if not isinstance(results, list):
        return [], _row(CORE, "invalid_response", "CORE API returned an unexpected response.")
    for item in results:
        if not isinstance(item, dict) or _doi_of(item.get("doi")) != doi:
            continue
        download = item.get("downloadUrl")
        if (item.get("fulltextStatus") != "enabled" or item.get("deleted") in (True, "true")
                or not isinstance(download, str) or not _CORE_DOWNLOAD.fullmatch(download)):
            continue
        repo = item.get("dataProvider") if isinstance(item.get("dataProvider"), dict) else {}
        where = _text(repo.get("name"), 120)
        candidate = {
            "url": download, "format": "pdf", "provider": CORE, "api_scope": None,
            "license": _text(item.get("license"), 120),
            "note": ("Repository copy listed by CORE" + (f" ({where})" if where else "")
                     + "; CORE does not guarantee open access, verify the license at the repository. "
                     "core.ac.uk may answer bots with a Cloudflare challenge (not bypassed)."),
        }
        return [candidate], _row(CORE, "candidate")
    return [], _row(CORE, "no_open_access_record", "CORE lists no downloadable repository copy for this DOI.")


# ---------------------------------------------------------------------------- OSF

async def _osf_get(fetcher, url: str, *, scope: str, pacer: _Pacer) -> dict:
    try:
        async with pacer.turn():
            response = await fetcher.fetch(url, respect_robots=False, scope_prefix=scope)
    except _Unavailable as exc:
        raise OfficialSourceError(exc.code) from None
    except Exception as exc:  # noqa: BLE001 - never rendered
        code = _fail_code(_status_code(exc), keyed=False)
        _cooldown(code, pacer, long=600.0)
        raise OfficialSourceError(code, _status_code(exc)) from None
    payload = _json(getattr(response, "content", None))
    data = payload.get("data") if payload else None
    if not isinstance(data, dict):
        raise OfficialSourceError("invalid_response")
    return data


def _related(data: dict, name: str) -> tuple[str | None, str | None]:
    rel = (data.get("relationships") or {}).get(name) or {}
    href = (((rel.get("links") or {}).get("related") or {}).get("href"))
    target = (rel.get("data") or {}).get("id") if isinstance(rel.get("data"), dict) else None
    return (href if isinstance(href, str) else None, target if isinstance(target, str) else None)


async def _osf_license(fetcher, license_id: str | None) -> tuple[str, str] | None:
    if not license_id or not _OSF_LICENSE_ID.fullmatch(license_id):
        return None
    if license_id not in _OSF_LICENSES:
        try:
            data = await _osf_get(fetcher, f"{_OSF_API}licenses/{license_id}/{_OSF_FORMAT}",
                                  scope=_OSF_API, pacer=_PACERS[OSF])
        except OfficialSourceError:
            return None
        attrs = data.get("attributes") or {}
        name, url = _text(attrs.get("name"), 120), _text(attrs.get("url"), 200)
        if not name:
            return None
        _OSF_LICENSES[license_id] = (name, url or "")
    return _OSF_LICENSES[license_id]


def _osf_download_url(file_data: dict, file_id: str, preprint_id: str) -> str | None:
    """The Waterbutler download route for exactly this file of exactly this preprint, else None."""
    links = file_data.get("links") if isinstance(file_data.get("links"), dict) else {}
    download, move = links.get("download"), links.get("move")
    wanted = f"https://files.osf.io/v1/resources/{preprint_id}/providers/osfstorage/{file_id}"
    if isinstance(download, str) and download == wanted:
        return download
    # The record's download link is the osf.io redirector (by file id or OSF GUID); live it 302s to
    # exactly the Waterbutler URL that the same record lists as "move".
    if (isinstance(download, str) and _OSF_REDIRECT.fullmatch(download)
            and isinstance(move, str) and move == wanted):
        return move
    return None


async def _lookup_osf(fetcher, settings, paper, osf_id: str, service: str) -> tuple[list[dict], dict]:
    pacer = _PACERS[OSF]
    try:
        preprint = await _osf_get(fetcher, f"{_OSF_API}preprints/{osf_id}/{_OSF_FORMAT}", scope=_OSF_API, pacer=pacer)
    except OfficialSourceError as exc:
        if exc.code in {"not_found", "forbidden"}:
            return [], _row(OSF, "no_public_preprint", "OSF has no public preprint with this id.")
        return [], _row(OSF, exc.code, "OSF API request failed.")
    attrs = preprint.get("attributes") or {}
    returned = str(preprint.get("id") or "")
    if returned.split("_v")[0] != osf_id.split("_v")[0]:
        return [], _row(OSF, "invalid_response", "OSF returned a different preprint than requested.")
    if (attrs.get("is_published") is not True or attrs.get("public") is False
            or attrs.get("date_withdrawn") or attrs.get("reviews_state") in {"withdrawn", "rejected", "pending"}):
        return [], _row(OSF, "not_public", "The OSF preprint is not public, published and current.")
    # The id, not the returned href: with ?format=jsonapi the server appends that parameter to its hrefs.
    _, file_id = _related(preprint, "primary_file")
    if not file_id or not _OSF_FILE_ID.fullmatch(file_id):
        return [], _row(OSF, "no_primary_file", "The OSF preprint has no primary file.")
    try:
        file_data = await _osf_get(fetcher, f"{_OSF_API}files/{file_id}/{_OSF_FORMAT}", scope=_OSF_API, pacer=pacer)
    except OfficialSourceError as exc:
        return [], _row(OSF, exc.code, "OSF API request failed.")
    f_attrs = file_data.get("attributes") or {}
    name = _text(f_attrs.get("name"), 200) or ""
    if f_attrs.get("kind") != "file" or f_attrs.get("provider") != "osfstorage":
        return [], _row(OSF, "no_primary_file", "The OSF primary file is not an OSF Storage file.")
    if not name.lower().endswith(".pdf"):
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else "unknown"
        return [], _row(OSF, "primary_file_not_pdf",
                        f"The OSF primary file is not a PDF (extension {ext[:8]}); not offered.")
    url = _osf_download_url(file_data, file_id, returned)
    if url is None or _OSF_WATERBUTLER.fullmatch(url) is None or file_data.get("id") != file_id:
        return [], _row(OSF, "no_download_link", "OSF did not provide a documented download link.")
    _, license_id = _related(preprint, "license")
    lic = await _osf_license(fetcher, license_id)
    candidate = {
        "url": url, "format": "pdf", "provider": OSF, "api_scope": _OSF_DOWNLOAD,
        "license": (f"{lic[0]} ({lic[1]})" if lic and lic[1] else lic[0] if lic else None),
        "note": (f"{service} preprint primary file from the OSF API (the preprint is not peer reviewed unless "
                 "stated; file version may differ from the published article)."),
    }
    return [candidate], _row(OSF, "candidate")


# ---------------------------------------------------------------------------- public API

def fulltext_source_status(settings) -> list[dict]:
    """Configured/unconfigured state of each official source; never includes a key."""
    rows = []
    for source in (SPRINGER, CORE):
        configured = bool(_key(settings, source))
        rows.append({
            "source": source, "needs_key": True, "env_var": KEY_ENV[source], "configured": configured,
            "status": "configured" if configured else "unconfigured",
            **({} if configured else {"hint": _hint(source)}),
            "limits": _LIMITS[source], "terms": _TERMS[source],
        })
    rows.append({"source": OSF, "needs_key": False, "configured": True, "status": "configured",
                 "limits": _LIMITS[OSF], "terms": _TERMS[OSF]})
    return rows


async def official_fulltext_lookup(fetcher, settings, paper: dict) -> dict:
    """Candidates plus one sanitized status row per source relevant to this paper."""
    candidates: list[dict] = []
    rows: list[dict] = []
    try:
        if not isinstance(paper, dict):
            return {"candidates": [], "sources": []}
        doi = _paper_doi(paper)
        jobs = []
        osf = _osf_id_of(paper)
        if osf:
            jobs.append((OSF, _lookup_osf(fetcher, settings, paper, *osf)))
        if doi:
            if _springer_relevant(doi, paper):
                if paper.get("open_access") is False:
                    rows.append(_row(SPRINGER, "skipped", "Metadata marks the work as not open access."))
                else:
                    jobs.append((SPRINGER, _lookup_springer(fetcher, settings, paper, doi)))
            if not osf:
                jobs.append((CORE, _lookup_core(fetcher, settings, paper, doi)))
        results = await asyncio.gather(*(job for _, job in jobs), return_exceptions=True)
        for (source, _), result in zip(jobs, results):
            if isinstance(result, asyncio.CancelledError):
                raise result
            if isinstance(result, BaseException):
                rows.append(_row(source, "error", "Unexpected failure; details withheld."))
                continue
            found, row = result
            candidates.extend(found)
            rows.append(row)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - this function never raises
        return {"candidates": [], "sources": [_row("fulltext_sources", "error", "Unexpected failure; details withheld.")]}
    for candidate in candidates:
        for field in ("url", "note", "license"):
            if isinstance(candidate.get(field), str):
                candidate[field] = _scrub(candidate[field], settings)
    return {"candidates": candidates, "sources": rows}


async def official_fulltext_candidates(fetcher, settings, paper: dict) -> list[dict]:
    """Candidate full-text locations from official APIs; [] when none; never raises."""
    return (await official_fulltext_lookup(fetcher, settings, paper))["candidates"]


def _osf_storage_scope(target) -> str | None:
    """Scope prefix for OSF's signed storage redirect target, or None if it is anything else."""
    try:
        parts = urlsplit(target)
        if (parts.scheme != "https" or parts.port not in {None, 443} or parts.username is not None
                or parts.password is not None or not _OSF_STORAGE_HOST.fullmatch(parts.hostname or "")):
            return None
        match = _OSF_STORAGE_PATH.match(parts.path)
        return f"https://{parts.hostname}{match.group(1)}" if match else None
    except (ValueError, TypeError):
        return None


async def _fetch_osf_file(fetcher, url: str, scope: str) -> FetchResult:
    """Two hops. (1) The documented Waterbutler download route, robots-exempt like the API. It answers
    302 to a pre-signed object-storage URL on another origin, which a fetch bound to ``scope`` reports
    as a scope error carrying that target. (2) That one target, only if it has the expected host and
    bucket shape, with robots.txt respected. The signed URL is never returned or logged."""
    try:
        async with _OSF_FILES_PACER.turn():
            return await fetcher.fetch(url, respect_robots=False, scope_prefix=scope)
    except _Unavailable as exc:
        raise OfficialSourceError(exc.code) from None
    except Exception as exc:  # noqa: BLE001 - classified below, text never rendered
        status = _status_code(exc)
        target = getattr(exc, "url", "")
        storage = (_osf_storage_scope(target)
                   if status is None and error_code(exc) == "redirect_out_of_scope" else None)
        if storage is None:
            raise OfficialSourceError(_fail_code(status, keyed=False) if status else "download_redirect_unsupported",
                                      status) from None
    try:
        async with _OSF_FILES_PACER.turn():
            result = await fetcher.fetch(target, respect_robots=True, scope_prefix=storage)
    except _Unavailable as exc:
        raise OfficialSourceError(exc.code) from None
    except Exception as exc:  # noqa: BLE001 - never rendered (the signed URL would leak)
        raise OfficialSourceError(_fail_code(_status_code(exc), keyed=False), _status_code(exc)) from None
    return FetchResult(url, result.content, result.content_type, result.status_code)


async def fetch_official_candidate(fetcher, settings, candidate: dict) -> FetchResult:
    """Fetch one candidate returned above. Raises ``OfficialSourceError`` (sanitized) only.

    Keyed candidates are fetched here (key added to the vendor's documented
    parameter; the lookup's cached response is reused). OSF files follow the documented
    download route and OSF's one signed storage redirect (see ``_fetch_osf_file``).
    Others use the fetcher with robots checks unless the candidate carries an
    allow-listed ``api_scope``.
    """
    try:
        url = candidate.get("url") if isinstance(candidate, dict) else None
        scope = candidate.get("api_scope") if isinstance(candidate, dict) else None
        if not isinstance(url, str) or (scope is not None and scope not in OFFICIAL_API_SCOPES.values()):
            raise OfficialSourceError("candidate_not_allowed")
        if candidate.get("requires_key"):
            doi = _springer_doi_from_url(url)
            if candidate.get("provider") != SPRINGER or doi is None or scope != _SPRINGER_JATS:
                raise OfficialSourceError("candidate_not_allowed")
            if not _key(settings, SPRINGER):
                raise OfficialSourceError("unconfigured")
            cached = _cache_get(doi)
            content, content_type = cached if cached else await _springer_request(fetcher, settings, doi)
            if _parse_springer(content, doi) is None:
                raise OfficialSourceError("no_open_access_record")
            return FetchResult(url, content, content_type, 200)
        if scope is None:
            return await fetcher.fetch(url, respect_robots=True)
        try:
            in_scope = url_in_scope(normalize_url(url), scope)
        except ValueError:
            in_scope = False
        if not in_scope:
            raise OfficialSourceError("candidate_not_allowed")
        if scope == _OSF_DOWNLOAD:
            return await _fetch_osf_file(fetcher, url, scope)
        async with _OSF_FILES_PACER.turn():
            return await fetcher.fetch(url, respect_robots=False, scope_prefix=scope)
    except OfficialSourceError:
        raise
    except _Unavailable as exc:
        raise OfficialSourceError(exc.code) from None
    except Exception as exc:  # noqa: BLE001 - sanitized: no URL, key or exception text
        raise OfficialSourceError(_fail_code(_status_code(exc), keyed=False), _status_code(exc)) from None
