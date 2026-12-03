"""Bounded news discovery with explicit source failures and publication dates."""

from __future__ import annotations

import asyncio
import calendar
import html
import json
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlsplit

import feedparser
import httpx

from .network import normalize_url

_UTC = UTC
_DAYS = {"day": 1, "week": 7, "month": 30}
_TIMELIMIT = {"day": "d", "week": "w", "month": "m"}
_FALLBACK_HINT = (
    "Configure SEARXNG_URL to enable a fallback search engine, or use search_literature / "
    "search_public_documents for scholarly and official sources."
)


class _Unconfigured(ValueError):
    """The full profile has no operator-configured SearXNG endpoint."""


class _TextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def _plain(value: Any, limit: int = 2000) -> str:
    parser = _TextParser()
    parser.feed(str(value or "")[: limit * 3])
    return " ".join(html.unescape(" ".join(parser.parts)).split())[:limit]


def _date(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        if isinstance(value, datetime):
            parsed = value
        elif isinstance(value, (tuple, list)) and len(value) >= 9:
            parsed = datetime.fromtimestamp(calendar.timegm(tuple(value[:9])), _UTC)
        else:
            raw = str(value).strip()
            try:
                parsed = datetime.fromisoformat(raw)
            except ValueError:
                parsed = parsedate_to_datetime(raw)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=_UTC)
        return parsed.astimezone(_UTC)
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def _tokens(title: str) -> set[str]:
    return set(re.findall(r"[^\W_]+", title.casefold(), flags=re.UNICODE))


def _candidate(item: dict, source: str) -> dict | None:
    try:
        raw = str(item.get("url") or item.get("link") or "").strip()
        parsed = urlsplit(raw)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return None
        if parsed.username is not None or parsed.password is not None:
            return None
        url = normalize_url(raw)
    except (TypeError, ValueError):
        return None
    title = _plain(item.get("title"), 500)
    if not title:
        return None
    published = _date(item.get("published_at") or item.get("publishedDate") or item.get("date"))
    return {
        "url": url,
        "title": title,
        "published_at": published.isoformat() if published else None,
        "date_known": published is not None,
        "source_engine": source,
        "snippet": _plain(item.get("snippet") or item.get("body") or item.get("content")),
        "cached": False,
    }


def _failure_warning(label: str, exc: BaseException) -> str:
    # Exception text may carry request URLs, proxy headers or operator configuration.
    return f"{label}: request failed ({type(exc).__name__}); not a valid empty result."


def _feed_labels(urls: tuple[str, ...]) -> list[str]:
    """Distinct source labels that never expose a configured feed's full URL."""
    labels: list[str] = []
    for url in urls:
        try:
            host = urlsplit(url).hostname or "feed"
        except ValueError:
            host = "feed"
        label = f"rss:{host}"
        n = 2
        while label in labels:
            label = f"rss:{host}#{n}"
            n += 1
        labels.append(label)
    return labels


class NewsSearch:
    """Combine a search engine and configured public RSS feeds.

    SearXNG's address is trusted operator configuration, never a tool argument.
    Article and RSS downloads always pass through the supplied SafeFetcher.
    """

    def __init__(
        self,
        fetcher: Any,
        scrape: Callable[..., Awaitable[dict]],
        *,
        profile: str = "lite",
        searxng_url: str = "",
        rss_urls: tuple[str, ...] = (),
    ) -> None:
        if profile not in {"lite", "full"}:
            raise ValueError("profile must be lite or full")
        if len(rss_urls) > 20:
            raise ValueError("Configure at most 20 RSS feeds")
        if searxng_url:
            address = urlsplit(searxng_url)
            if (
                address.scheme not in {"http", "https"}
                or not address.hostname
                or address.username
                or address.password
            ):
                raise ValueError("SEARXNG_URL must be an HTTP(S) URL without credentials")
            if address.query or address.fragment:
                raise ValueError("SEARXNG_URL must not contain a query or fragment")
        self.fetcher = fetcher
        self.scrape = scrape
        self.profile = profile
        self.searxng_url = searxng_url.rstrip("/")
        self.rss_urls = tuple(dict.fromkeys(rss_urls))
        self._search_slots = asyncio.Semaphore(2)
        self._body_slots = asyncio.Semaphore(3)

    async def _search_ddgs(self, query: str, time_range: str, limit: int) -> list[dict]:
        from ddgs import DDGS

        def run() -> list[dict]:
            return list(
                DDGS(timeout=10).news(
                    query, timelimit=_TIMELIMIT[time_range], max_results=min(limit * 3, 50)
                )
            )[:50]

        await self._search_slots.acquire()
        worker = asyncio.create_task(asyncio.to_thread(run))

        def finished(task: asyncio.Task) -> None:
            self._search_slots.release()
            # Consume an exception even if the requester timed out or cancelled.
            if not task.cancelled():
                task.exception()

        worker.add_done_callback(finished)
        return await asyncio.wait_for(asyncio.shield(worker), timeout=30)

    async def _search_searxng(self, query: str, time_range: str, limit: int) -> list[dict]:
        if not self.searxng_url:
            raise _Unconfigured
        # The timeout also bounds the wait for a slot still held by a hung ddgs worker.
        async with asyncio.timeout(20), self._search_slots:
            async with (
                httpx.AsyncClient(timeout=12, trust_env=False, follow_redirects=False) as client,
                client.stream(
                    "GET",
                    f"{self.searxng_url}/search",
                    params={
                        "q": query,
                        "categories": "news",
                        "time_range": time_range,
                        "format": "json",
                    },
                ) as response,
            ):
                response.raise_for_status()
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > 2 * 1024 * 1024:
                        raise ValueError("SearXNG response exceeds 2 MiB")
            payload = json.loads(body)
            results = payload.get("results")
            if not isinstance(results, list):
                raise TypeError("SearXNG response has no results array")
            return [item for item in results[: min(limit * 3, 50)] if isinstance(item, dict)]

    async def _resolve_engine(
        self, outcome: Any, query: str, time_range: str, limit: int, warnings: list[str]
    ) -> tuple[str, Any, list[dict], bool]:
        """Report the engine outcome as (label, items or None, statuses, failed).

        In the lite profile a ddgs failure is retried once on the operator's
        SearXNG, when configured; the label names the engine that produced results.
        """
        label = "searxng" if self.profile == "full" else "ddgs"
        if not isinstance(outcome, BaseException):
            return label, outcome, [], False
        if isinstance(outcome, _Unconfigured):
            warnings.append(
                "searxng: SEARXNG_URL is not configured, so engine search is unavailable; "
                "configured RSS feeds still work."
            )
            return label, None, [{"source": label, "status": "unconfigured"}], True
        failure = {"source": label, "status": "error", "error_type": type(outcome).__name__}
        warning = _failure_warning(label, outcome)
        if self.profile == "full":
            warnings.append(warning)
            return label, None, [failure], True
        if not self.searxng_url:
            warnings.append(f"{warning} {_FALLBACK_HINT}")
            return label, None, [failure], True
        try:
            # Bounded: the slot may still be held by a hung ddgs worker.
            items = await asyncio.wait_for(
                self._search_searxng(query, time_range, limit), timeout=25
            )
        except Exception as exc:  # noqa: BLE001 - reported by type only
            warnings.extend([warning, _failure_warning("searxng (fallback)", exc)])
            fallback = {"source": "searxng", "status": "error",
                        "error_type": type(exc).__name__, "fallback_for": label}
            return "searxng", None, [failure, fallback], True
        warnings.append(
            f"{label} failed ({type(outcome).__name__}); "
            "results come from the configured SearXNG fallback."
        )
        return "searxng", items, [failure | {"replaced_by": "searxng"}], False

    async def _search_feed(
        self, url: str, label: str, query: str, cutoff: datetime, now: datetime
    ) -> tuple[list[dict], list[str]]:
        response = await self.fetcher.fetch(url)
        feed = await asyncio.to_thread(feedparser.parse, response.content)
        warnings = []
        if feed.bozo:
            warnings.append(f"{label}: malformed feed; usable entries were retained")
        words = re.findall(r"[^\W_]+", query.casefold(), flags=re.UNICODE)
        results = []
        unknown_dates = 0
        for entry in feed.entries[:1000]:
            title = _plain(entry.get("title"), 500)
            snippet = _plain(entry.get("summary") or entry.get("description"))
            searchable = f"{title} {snippet}".casefold()
            if not words or not all(word in searchable for word in words):
                continue
            published = _date(entry.get("published_parsed") or entry.get("updated_parsed"))
            if published is None:
                unknown_dates += 1
                continue
            if not cutoff <= published <= now:
                continue
            results.append(
                {
                    "url": entry.get("link"),
                    "title": title,
                    "snippet": snippet,
                    "published_at": published,
                }
            )
        if unknown_dates:
            warnings.append(
                f"{label}: omitted {unknown_dates} matching entries with no usable publication date"
            )
        return results, warnings

    async def search(
        self, query: str, time_range: str = "day", limit: int = 8, fetch_body: bool = True
    ) -> dict:
        query = query.strip()
        if not query or len(query) > 300:
            raise ValueError("query must contain 1 to 300 characters")
        if time_range not in _DAYS:
            raise ValueError("time_range must be day, week, or month")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
            raise ValueError("limit must be an integer from 1 to 20")

        now = datetime.now(_UTC)
        cutoff = now - timedelta(days=_DAYS[time_range])
        engine = self._search_searxng if self.profile == "full" else self._search_ddgs
        feed_labels = _feed_labels(self.rss_urls)
        tasks = [engine(query, time_range, limit)]
        tasks.extend(
            self._search_feed(url, label, query, cutoff, now)
            for url, label in zip(self.rss_urls, feed_labels)
        )
        outcomes = await asyncio.gather(*tasks, return_exceptions=True)
        warnings: list[str] = []
        engine_label, engine_items, statuses, failed = await self._resolve_engine(
            outcomes[0], query, time_range, limit, warnings
        )
        candidates = []
        for label, outcome in [(engine_label, engine_items), *zip(feed_labels, outcomes[1:])]:
            if outcome is None:  # engine failure, already reported
                continue
            if isinstance(outcome, BaseException):
                failed = True
                warnings.append(_failure_warning(label, outcome))
                statuses.append(
                    {"source": label, "status": "error", "error_type": type(outcome).__name__}
                )
                continue
            if label == engine_label:
                items = outcome
            else:
                items, feed_warnings = outcome
                warnings.extend(feed_warnings)
            accepted = 0
            for item in items:
                if not isinstance(item, dict):
                    continue
                candidate = _candidate(item, label)
                if candidate is None:
                    continue
                published = _date(candidate["published_at"])
                if published and not cutoff <= published <= now:
                    continue
                candidates.append(candidate)
                accepted += 1
            statuses.append({"source": label, "status": "ok", "result_count": accepted})

        candidates.sort(key=lambda item: item["published_at"] or "", reverse=True)
        seen_urls: set[str] = set()
        seen_titles: list[set[str]] = []
        results = []
        for candidate in candidates:
            if candidate["url"] in seen_urls:
                continue
            tokens = _tokens(candidate["title"])
            if tokens and any(
                len(tokens & other) / len(tokens | other) >= 0.7 for other in seen_titles
            ):
                continue
            seen_urls.add(candidate["url"])
            seen_titles.append(tokens)
            results.append(candidate)
            if len(results) >= limit:
                break
        if any(not item["date_known"] for item in results):
            warnings.append(
                "Some engine results have no usable publication date; their requested time range could not be checked"
            )

        if fetch_body:

            async def enrich(entry: dict) -> dict:
                async with self._body_slots:
                    try:
                        page = await self.scrape(entry["url"], mode="static", ttl_hours=1)
                        markdown = page.get("markdown") or ""
                        entry["markdown"] = markdown[:6000]
                        entry["body_truncated"] = len(markdown) > 6000
                        entry["cached"] = bool(page.get("cached", False))
                        entry["extraction_engine"] = page.get("engine")
                        if page.get("warnings"):
                            entry["warnings"] = page["warnings"]
                    except Exception as exc:  # noqa: BLE001 - one failed article must not discard others
                        entry["fetch_error"] = f"{type(exc).__name__}: {exc}"
                return entry

            results = await asyncio.gather(*(enrich(item) for item in results))
        status = ("partial" if results else "error") if failed else "ok"
        return {"results": results, "warnings": warnings, "status": status, "sources": statuses}
