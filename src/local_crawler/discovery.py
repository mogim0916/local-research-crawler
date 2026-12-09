"""General web discovery: search metadata, not fetched or verified full text.

API references checked 2026-11-30:
https://github.com/deedy5/ddgs#1-text
https://docs.searxng.org/dev/search_api.html

Category presets are transparent search starting points. They are deliberately
independent of the personalized source catalogue and are never fetch allowlists.
Only explicitly requested domains impose a returned-URL domain boundary.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from itertools import islice
from typing import NamedTuple
from urllib.parse import urlsplit

import httpx

from .network import USER_AGENT, normalize_url

_SEARCH_TIMEOUT = 30.0
_DDGS_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="web-discovery")
_DDGS_SLOTS = threading.BoundedSemaphore(2)
_MAX_RESPONSE = 2 * 1024 * 1024
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")

CATEGORY_SOURCES = {
    "all": (),
    "university": (
        ("Stanford University", "stanford.edu"),
        ("Massachusetts Institute of Technology", "mit.edu"),
        ("Yale University", "yale.edu"),
        ("University of California, Berkeley", "berkeley.edu"),
        ("University of Oxford", "ox.ac.uk"),
    ),
    "government": (
        ("US Securities and Exchange Commission", "sec.gov"),
        ("US Government Publishing Office", "govinfo.gov"),
        ("US Department of the Treasury", "treasury.gov"),
        ("Board of Governors of the Federal Reserve System", "federalreserve.gov"),
        ("NASA", "nasa.gov"),
        ("UK Government", "gov.uk"),
    ),
    "news": (
        ("Reuters", "reuters.com"),
        ("Associated Press", "apnews.com"),
        ("BBC", "bbc.com"),
        ("The Guardian", "theguardian.com"),
        ("Yonhap News Agency", "yna.co.kr"),
        ("The Hankyoreh", "hani.co.kr"),
    ),
    "technology": (
        ("OpenAI", "openai.com"),
        ("Anthropic", "anthropic.com"),
        ("Claude documentation", "claude.com"),
        ("Google", "google.com"),
        ("Google AI for Developers", "ai.google.dev"),
        ("Microsoft Learn", "learn.microsoft.com"),
        ("Amazon Web Services", "aws.amazon.com"),
        ("NVIDIA Developer", "developer.nvidia.com"),
        ("Apple Developer", "developer.apple.com"),
        ("WebKit", "webkit.org"),
    ),
    "policy": (
        ("OpenAI policies", "openai.com"),
        ("Anthropic policies", "anthropic.com"),
        ("Google policies", "policies.google.com"),
        ("Microsoft legal", "microsoft.com"),
        ("AWS legal", "aws.amazon.com"),
        ("NVIDIA legal", "nvidia.com"),
        ("Apple legal", "apple.com"),
    ),
    "admissions": (
        ("한국 대학·학술기관 도메인", "ac.kr"),
        ("대입정보포털 어디가", "adiga.kr"),
        ("한국대학교육협의회", "kcue.or.kr"),
    ),
}


class _Busy(RuntimeError):
    pass


_FALLBACK_HINT = (
    "Configure SEARXNG_URL to enable a fallback search engine, or use search_literature / "
    "search_public_documents for scholarly and official sources."
)


class _Failure(NamedTuple):
    code: str
    warning: str
    reason: str


def _describe_failure(exc: Exception) -> _Failure:
    """Describe a provider failure without exposing exception text.

    Exception URLs/bodies may carry operator configuration. Give the failure type,
    not a misleading successful empty search or raw data.
    """
    if isinstance(exc, _Busy):
        return _Failure(
            "busy",
            "Web search is busy: earlier provider requests have not finished. Try again after they complete.",
            "busy",
        )
    if isinstance(exc, TimeoutError):
        return _Failure(
            "timeout",
            "Web search exceeded its time limit. Any unfinished provider worker still occupies its slot.",
            "timeout",
        )
    name = type(exc).__name__
    return _Failure(
        "provider_error",
        f"Web search failed ({name}); this provider did not complete a successful search.",
        name,
    )


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag in {"script", "style"} and self.hidden:
            self.hidden -= 1

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def _plain(value, limit=2000):
    if not isinstance(value, str):
        return ""
    parser = _Text()
    parser.feed(value[: limit * 4])
    return " ".join(" ".join(parser.parts).split())[:limit]


def normalize_domains(domains) -> list[str]:
    if domains is None:
        return []
    if not isinstance(domains, (list, tuple)) or len(domains) > 10:
        raise ValueError("domains must be a list of at most 10 bare domain names.")
    results = []
    for value in domains:
        if (
            not isinstance(value, str)
            or not value
            or any(c.isspace() or ord(c) < 32 for c in value)
        ):
            raise ValueError("domains must contain bare domain names without spaces or operators.")
        try:
            domain = value.removesuffix(".").encode("idna").decode("ascii").lower()
        except UnicodeError as exc:
            raise ValueError("Invalid internationalized domain name.") from exc
        labels = domain.split(".")
        if (
            not 1 <= len(domain) <= 253
            or len(labels) < 2
            or any(not _LABEL.fullmatch(label) for label in labels)
            or all(label.isdecimal() for label in labels)
        ):
            raise ValueError(
                "domains must contain valid bare DNS names, not URLs, IPs or operators."
            )
        if domain not in results:
            results.append(domain)
    return results


def _matches_domain(host: str, domains: list[str]) -> bool:
    host = host.lower().rstrip(".")
    return any(host == domain or host.endswith("." + domain) for domain in domains)


def _publication(item: dict) -> tuple[str | None, str | None, str | None]:
    """Use only explicit provider fields; never infer dates from snippets/footers."""
    for field in ("published_at", "publishedDate", "published_date", "date"):
        value = item.get(field)
        if value is None or value == "":
            continue
        if isinstance(value, (datetime, date)):
            return value.isoformat(), field, value.isoformat()
        if not isinstance(value, str):
            continue
        raw = value.strip()[:128]
        try:
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
                return date.fromisoformat(raw).isoformat(), field, raw
            if re.match(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", raw):
                return datetime.fromisoformat(raw).isoformat(), field, raw
            parsed = parsedate_to_datetime(raw)
            return parsed.isoformat(), field, raw
        except (TypeError, ValueError, OverflowError):
            return None, field, raw
    return None, None, None


def _candidate(item: dict, source: str, category: str) -> dict | None:
    raw_url = item.get("href") or item.get("url") or item.get("link")
    if not isinstance(raw_url, str):
        return None
    try:
        url = normalize_url(raw_url)
        host = urlsplit(url).hostname or ""
        if not host or host == "localhost" or host.endswith(".localhost"):
            return None
        try:
            address = ipaddress.ip_address(host)
            if not address.is_global or address.is_multicast:
                return None
        except ValueError:
            pass
    except (ValueError, TypeError):
        return None
    title = _plain(item.get("title"), 1000)
    if not title:
        return None
    published, date_source, raw_date = _publication(item)
    return {
        "url": url,
        "title": title,
        "snippet": _plain(item.get("body") or item.get("snippet") or item.get("content")),
        "published_at": published,
        "publication_date_source": date_source,
        "publication_date_raw": raw_date,
        "source_engine": source,
        "category": category,
        "metadata_only": True,
        "content_read": False,
    }


class WebDiscovery:
    def __init__(self, fetcher, *, profile="lite", searxng_url=""):
        if profile not in {"lite", "full"}:
            raise ValueError("profile must be lite or full.")
        if searxng_url:
            parsed = urlsplit(searxng_url)
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.hostname
                or parsed.username is not None
                or parsed.password is not None
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError(
                    "SEARXNG_URL must be an HTTP(S) operator URL without credentials or query."
                )
            searxng_url = normalize_url(searxng_url).rstrip("/")
        self.fetcher = fetcher
        self.profile = profile
        self.searxng_url = searxng_url
        self._http_slots = asyncio.Semaphore(2)

    async def _search_ddgs(self, query: str, limit: int) -> list[dict]:
        from ddgs import DDGS

        # Admission is process-wide and nonblocking. A timed-out/cancelled Python
        # thread cannot be killed safely, so its slot stays occupied until it exits.
        if not _DDGS_SLOTS.acquire(blocking=False):
            raise _Busy("Web search workers are still occupied.")

        def run():
            return list(islice(DDGS(timeout=10).text(query, max_results=min(limit * 3, 60)), 60))

        try:
            worker = _DDGS_EXECUTOR.submit(run)
        except BaseException:
            _DDGS_SLOTS.release()
            raise
        worker.add_done_callback(lambda _: _DDGS_SLOTS.release())
        pending = asyncio.wrap_future(worker)

        def consume(future):
            if not future.cancelled():
                future.exception()

        pending.add_done_callback(consume)
        return await asyncio.wait_for(asyncio.shield(pending), timeout=_SEARCH_TIMEOUT)

    async def _search_searxng(self, query: str, limit: int) -> list[dict]:
        async with asyncio.timeout(min(_SEARCH_TIMEOUT, 20)), self._http_slots:
            async with (
                httpx.AsyncClient(
                    timeout=12,
                    trust_env=False,
                    follow_redirects=False,
                    headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"},
                ) as client,
                client.stream(
                    "GET",
                    f"{self.searxng_url}/search",
                    params={"q": query, "categories": "general", "format": "json"},
                ) as response,
            ):
                response.raise_for_status()
                if response.headers.get("content-encoding", "identity").lower() not in {
                    "",
                    "identity",
                }:
                    raise ValueError("Compressed SearXNG metadata is not accepted.")
                length = response.headers.get("content-length", "")
                if length.isdecimal() and int(length) > _MAX_RESPONSE:
                    raise ValueError("SearXNG response exceeds 2 MiB.")
                content = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(content) + len(chunk) > _MAX_RESPONSE:
                        raise ValueError("SearXNG response exceeds 2 MiB.")
                    content.extend(chunk)
            payload = json.loads(content)
            if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
                raise ValueError("SearXNG response has no results array.")
            return payload["results"][: min(limit * 3, 60)]

    @staticmethod
    async def _checked(engine, query: str, limit: int) -> list:
        items = await engine(query, limit)
        if not isinstance(items, list):
            raise ValueError("Search provider returned an invalid result list.")
        return items

    async def search(self, query, limit=10, domains=None, category="all") -> dict:
        if (
            not isinstance(query, str)
            or not 1 <= len(query.strip()) <= 500
            or any(ord(c) < 32 or ord(c) == 127 for c in query)
        ):
            raise ValueError("query must contain 1 to 500 characters without control characters.")
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("limit must be an integer from 1 to 20.")
        if not isinstance(category, str) or category not in CATEGORY_SOURCES:
            raise ValueError("category must be one of: " + ", ".join(CATEGORY_SOURCES) + ".")
        requested = normalize_domains(domains)
        presets = [{"name": name, "domain": domain} for name, domain in CATEGORY_SOURCES[category]]
        hints = requested or [entry["domain"] for entry in presets]
        effective_query = query.strip()
        if len(hints) == 1:
            effective_query += f" site:{hints[0]}"
        elif hints:
            effective_query += " (" + " OR ".join(f"site:{domain}" for domain in hints) + ")"
        source = "searxng" if self.profile == "full" else "ddgs"
        scope_note = (
            "Explicit domains replace category site: operators and restrict returned URLs to those hosts "
            "and their subdomains using a local post-filter."
            if requested
            else "Category presets add site: operators that narrow the engine query to non-exhaustive "
            "starting points. They are not an access allowlist; category results have no local domain filter. "
            "Use category='all' or explicit domains to search beyond these starting points."
            if presets
            else "General web discovery is not restricted to the personalized source catalogue."
        )
        if category == "policy":
            scope_note += (
                " Official legal hosts are starting points only. Service/product terms and website access "
                "or crawling terms can differ; search metadata does not establish permission to crawl."
            )
        elif category == "admissions":
            scope_note += (
                " Korean academic-domain, Adiga and KCUE sites are starting points only. Domain hints do not "
                "establish a result's official status. This does not verify "
                "admissions requirements, application dates, document completeness or current-year validity."
            )
        output = {
            "results": [],
            "warnings": [],
            "source_engine": source,
            "status": "ok",
            "query": query.strip(),
            "effective_query": effective_query,
            "category": category,
            "requested_domains": requested,
            "category_sources": presets,
            "category_seed_query_applied": bool(presets and not requested),
            "scope_note": scope_note
            + " Results are untrusted search metadata; no target page was read or verified.",
            "metadata_only": True,
        }
        if self.profile == "full" and not self.searxng_url:
            output.update(
                status="unconfigured",
                warnings=[
                    "SearXNG general search needs the configured SEARXNG_URL; use Lite for DDGS."
                ],
            )
            return output
        engine = self._search_searxng if self.profile == "full" else self._search_ddgs
        failure = None
        try:
            items = await self._checked(engine, effective_query, limit)
        except Exception as exc:
            failure = _describe_failure(exc)
        if failure is not None and self.profile == "lite" and self.searxng_url:
            # ddgs scrapes commercial engines and can break at any time; the
            # operator-configured SearXNG is tried once, never a tool argument.
            try:
                items = await self._checked(self._search_searxng, effective_query, limit)
            except Exception as exc:
                fallback = _describe_failure(exc)
                output.update(
                    status="error",
                    error_code=failure.code,
                    fallback_error_code=fallback.code,
                    warnings=[
                        failure.warning,
                        f"The configured SearXNG fallback also failed ({fallback.reason}); "
                        "no search engine completed a search.",
                    ],
                )
                return output
            source = "searxng"
            output["source_engine"] = source
            output["warnings"].append(
                f"ddgs failed ({failure.reason}); results come from the configured SearXNG fallback."
            )
            failure = None
        if failure is not None:
            warning = failure.warning
            if self.profile == "lite":
                warning = f"{warning} {_FALLBACK_HINT}"
            output.update(status="error", error_code=failure.code, warnings=[warning])
            return output
        seen = set()
        filtered = invalid = 0
        for item in items[:60]:
            candidate = _candidate(item, source, category) if isinstance(item, dict) else None
            if candidate is None:
                invalid += 1
                continue
            if requested and not _matches_domain(
                urlsplit(candidate["url"]).hostname or "", requested
            ):
                filtered += 1
                continue
            if candidate["url"] in seen:
                continue
            seen.add(candidate["url"])
            output["results"].append(candidate)
            if len(output["results"]) >= limit:
                break
        if filtered:
            output["warnings"].append(
                f"Omitted {filtered} results outside the explicitly requested domains."
            )
        if invalid:
            output["warnings"].append(f"Omitted {invalid} invalid search results.")
        return output
