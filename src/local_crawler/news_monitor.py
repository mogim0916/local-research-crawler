"""Periodic monitoring of chosen science/academic news feeds.

Feeds are read through the shared SafeFetcher (robots, address checks, pacing, size limits),
parsed with feedparser and kept as metadata in their own SQLite tables (`news_items`,
`news_state`, `news_checks`) beside, never inside, the page archive. Article bodies are
archived only for outlets whose terms allow keeping text (`store_body`), through the product's
normal scrape path. Every other outlet stays metadata-only, with its terms note beside the
results, so the user decides whether to read a single article.
"""

from __future__ import annotations

import asyncio
import calendar
import hashlib
import html
import io
import json
import re
import sqlite3
import time
import unicodedata
from collections import Counter
from collections.abc import Awaitable, Callable
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from functools import cache
from html.parser import HTMLParser
from importlib.resources import files
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urljoin, urlsplit

import feedparser

from .archive import _allows_prefix
from .network import CrawlerNetworkError, normalize_url

SUMMARY_CHARS = 400
TITLE_CHARS = 300
MAX_ENTRIES = 200            # entries read per feed
MAX_BODIES_PER_CALL = 10     # article bodies archived per monitor call
MAX_OUTLETS_PER_CALL = 40
MAX_USER_FEEDS = 50
USER_FEEDS_FILE = "news_feeds.json"
USER_FEEDS_MAX_BYTES = 256 * 1024
FEED_CONCURRENCY = 4
BODY_CONCURRENCY = 2
BODY_TTL_HOURS = 168
CHECK_LOG_KEEP = 200         # news_checks rows kept per outlet
FUTURE_TOLERANCE = timedelta(days=1)
EARLIEST_DATE = datetime(1990, 1, 1, tzinfo=timezone.utc)
_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}")
_METADATA_ONLY_POLICY = (
    "metadata_only outlets: titles, links and short summaries only. Bodies are never fetched "
    "automatically; check the outlet's terms_note and read a single article with scrape_url if "
    "its terms allow."
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS news_items (
    outlet_id TEXT NOT NULL,
    item_key TEXT NOT NULL,
    url TEXT NOT NULL,
    guid TEXT,
    title TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    published_at TEXT,
    published_ts REAL,
    date_source TEXT NOT NULL,
    first_seen_at REAL NOT NULL,
    feed_rank INTEGER NOT NULL DEFAULT 0,
    body_status TEXT,
    body_chars INTEGER,
    body_checked_at REAL,
    PRIMARY KEY (outlet_id, item_key)
);
CREATE UNIQUE INDEX IF NOT EXISTS news_items_outlet_url ON news_items (outlet_id, url);
CREATE INDEX IF NOT EXISTS news_items_seen ON news_items (outlet_id, first_seen_at);
CREATE TABLE IF NOT EXISTS news_state (
    outlet_id TEXT PRIMARY KEY NOT NULL,
    last_checked_at REAL NOT NULL,
    last_ok_at REAL,
    last_status TEXT NOT NULL,
    feed_sha256 TEXT
);
CREATE TABLE IF NOT EXISTS news_checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    outlet_id TEXT NOT NULL,
    checked_at REAL NOT NULL,
    status TEXT NOT NULL,
    http_status INTEGER,
    detail TEXT,
    feed_items INTEGER NOT NULL DEFAULT 0,
    new_items INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS news_checks_outlet ON news_checks (outlet_id, id);
"""


class FeedParseError(ValueError):
    """The response was fetched but is not a usable RSS/Atom/RDF feed."""


# ---------------------------------------------------------------------------
# Registry: packaged outlets + optional news_feeds.json + CRAWLER_RSS_URLS
# ---------------------------------------------------------------------------

def _clean_text(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def _normalize_outlet(raw: Any, origin: str) -> dict:
    """Validate one registry entry. User feeds default to store_body false."""
    if not isinstance(raw, dict):
        raise ValueError("entry must be an object")
    outlet_id = raw.get("id")
    if not isinstance(outlet_id, str) or not _ID.fullmatch(outlet_id):
        raise ValueError("id must be 1-48 characters of a-z, 0-9, '_' or '-'")
    feed_url = raw.get("feed_url")
    if not isinstance(feed_url, str):
        raise ValueError("feed_url must be a string")
    try:
        feed_url = normalize_url(feed_url)
    except ValueError as exc:
        raise ValueError(f"feed_url rejected: {exc}") from None
    store_body = raw.get("store_body", False)
    enabled = raw.get("enabled", True)
    if not isinstance(store_body, bool) or not isinstance(enabled, bool):
        raise ValueError("store_body and enabled must be true or false")
    outlet = {
        "id": outlet_id,
        "name": _clean_text(raw.get("name"), 120) or outlet_id,
        "language": _clean_text(raw.get("language"), 12) or "und",
        "category": _clean_text(raw.get("category"), 40) or "user",
        "feed_url": feed_url,
        "store_body": store_body,
        "enabled": enabled,
        "origin": origin,
    }
    for key in ("homepage", "terms_url"):
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            try:
                outlet[key] = normalize_url(value)
            except ValueError:
                raise ValueError(f"{key} rejected") from None
    for key, limit in (("terms_note", 400), ("note", 240), ("family", 48)):
        if text := _clean_text(raw.get(key), limit):
            outlet[key] = text
    for key in ("robots_feed_allowed", "robots_articles_allowed"):
        if isinstance(raw.get(key), bool):
            outlet[key] = raw[key]
    return outlet


@cache
def _packaged_outlets() -> tuple[dict, ...]:
    document = json.loads(files("local_crawler").joinpath("news_outlets.json").read_text(encoding="utf-8"))
    outlets: list[dict] = []
    for raw in document["outlets"]:
        outlet = _normalize_outlet(raw, "packaged")
        if any(existing["id"] == outlet["id"] for existing in outlets):
            raise ValueError(f"duplicate packaged outlet id {outlet['id']}")
        outlets.append(outlet)
    return tuple(outlets)


def packaged_outlets() -> list[dict]:
    return [dict(outlet) for outlet in _packaged_outlets()]


def _host_slug(url: str) -> str:
    host = (urlsplit(url).hostname or "feed").lower()
    return re.sub(r"[^a-z0-9]+", "-", host).strip("-")[:36] or "feed"


def _user_feed_outlets(
    path: Path | None, rss_urls: tuple[str, ...], taken: set[str],
) -> tuple[list[dict], set[str], list[str]]:
    """User feeds from news_feeds.json and CRAWLER_RSS_URLS, plus ids the file disables."""
    warnings: list[str] = []
    outlets: list[dict] = []
    disabled: set[str] = set()
    entries: list[Any] = []
    if path is not None:
        try:
            if path.is_file():
                if path.stat().st_size > USER_FEEDS_MAX_BYTES:
                    raise ValueError("file is larger than 256 KiB")
                document = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(document, list):
                    document = {"outlets": document}
                if not isinstance(document, dict):
                    raise ValueError("expected an object with an 'outlets' list")
                entries = document.get("outlets") or []
                if not isinstance(entries, list):
                    raise ValueError("'outlets' must be a list")
                raw_disabled = document.get("disable") or []
                if isinstance(raw_disabled, list):
                    disabled = {item for item in raw_disabled if isinstance(item, str)}
        except (OSError, ValueError) as exc:  # JSON and Unicode decoding errors are ValueErrors
            detail = str(exc) if isinstance(exc, ValueError) and not isinstance(exc, UnicodeError) else type(exc).__name__
            warnings.append(f"{USER_FEEDS_FILE} ignored: {detail}"[:200])
            entries = []
    for index, raw in enumerate(entries[:MAX_USER_FEEDS]):
        try:
            outlet = _normalize_outlet(raw, "user")
        except ValueError as exc:
            warnings.append(f"{USER_FEEDS_FILE} entry {index + 1} skipped: {exc}")
            continue
        if outlet["id"] in taken:
            warnings.append(f"{USER_FEEDS_FILE} entry '{outlet['id']}' skipped: id already in use "
                            "(packaged outlets cannot be overridden; use another id).")
            continue
        taken.add(outlet["id"])
        outlets.append(outlet)
    if len(entries) > MAX_USER_FEEDS:
        warnings.append(f"{USER_FEEDS_FILE}: only the first {MAX_USER_FEEDS} entries are used.")
    for url in rss_urls[:MAX_USER_FEEDS]:
        try:
            clean = normalize_url(url)
        except ValueError:
            warnings.append("A CRAWLER_RSS_URLS entry was skipped: not a valid http(s) URL.")
            continue
        if any(item["feed_url"] == clean for item in outlets):
            continue
        base = f"rss-{_host_slug(clean)}"
        outlet_id, n = base, 2
        while outlet_id in taken:
            outlet_id, n = f"{base}-{n}", n + 1
        taken.add(outlet_id)
        outlets.append(_normalize_outlet({"id": outlet_id, "name": urlsplit(clean).hostname or outlet_id,
                                          "feed_url": clean, "category": "env_rss"}, "env"))
    return outlets, disabled, warnings


# ---------------------------------------------------------------------------
# Text, dates, feed parsing
# ---------------------------------------------------------------------------

class _TextOnly(HTMLParser):
    _BLOCKS = {"p", "br", "div", "li", "tr", "td", "h1", "h2", "h3", "h4", "h5", "h6", "table", "ul", "ol"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self._skip += 1
        elif tag in self._BLOCKS:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in {"script", "style"} and self._skip:
            self._skip -= 1
        elif tag in self._BLOCKS:
            self.parts.append(" ")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def _plain(value: Any, limit: int) -> str:
    """Strip markup and collapse whitespace; the text itself is never rewritten."""
    if not value:
        return ""
    parser = _TextOnly()
    try:
        parser.feed(str(value)[:30000])
        parser.close()
    except Exception:  # noqa: BLE001 - malformed markup must not lose the item
        parser.parts = [re.sub(r"<[^>]*>", " ", str(value)[:30000])]
    text = " ".join(html.unescape("".join(parser.parts)).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _struct_date(value: Any, now: datetime) -> datetime | None:
    if not value:
        return None
    try:
        moment = datetime.fromtimestamp(calendar.timegm(tuple(value)[:9]), timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    return moment if EARLIEST_DATE <= moment <= now + FUTURE_TOLERANCE else None


def _charset_headers(content_type: str) -> dict | None:
    match = re.search(r"charset=\"?([\w.:-]+)", content_type or "", flags=re.I)
    return {"content-type": f"application/xml; charset={match.group(1)}"} if match else None


def parse_feed(content: bytes, content_type: str, feed_url: str, now: datetime) -> dict:
    """Parse RSS 2.0, Atom or RSS 1.0/RDF bytes into normalized items.

    Raises FeedParseError for HTML or other non-feed content. Items without their own date
    get the channel date, flagged `date_source: "channel"`, or no date (`"none"`).
    """
    # A file object keeps feedparser from treating the bytes as a URL or a local path.
    parsed = feedparser.parse(io.BytesIO(content), response_headers=_charset_headers(content_type))
    entries = list(parsed.entries)
    head = content[:2048].lstrip().lower()
    if not parsed.get("version") and not entries:
        if head.startswith((b"<!doctype html", b"<html")) or "html" in (content_type or "").lower():
            raise FeedParseError("not a feed (HTML page)")
        raise FeedParseError("not a feed (no RSS, Atom or RDF items found)")
    notes: list[str] = []
    exc = parsed.get("bozo_exception")
    if parsed.get("bozo") and entries and type(exc).__name__ != "CharacterEncodingOverride":
        notes.append("feed XML was malformed; entries were recovered")
    channel_date = _struct_date(parsed.feed.get("updated_parsed") or parsed.feed.get("published_parsed"), now)
    guid_counts: dict[str, int] = {}
    for entry in entries[:MAX_ENTRIES]:
        guid = entry.get("id")
        if isinstance(guid, str) and guid.strip():
            guid_counts[guid.strip()] = guid_counts.get(guid.strip(), 0) + 1
    items: list[dict] = []
    seen_urls: set[str] = set()
    skipped = 0
    for entry in entries[:MAX_ENTRIES]:
        guid = entry.get("id") if isinstance(entry.get("id"), str) else None
        guid = guid.strip()[:512] if guid and guid.strip() else None
        url = None
        for candidate in (entry.get("link"), guid):
            if not isinstance(candidate, str) or not candidate.strip():
                continue
            try:
                url = normalize_url(urljoin(feed_url, candidate.strip()))
                break
            except ValueError:
                continue
        if url is None or url in seen_urls:
            skipped += url is None
            continue
        seen_urls.add(url)
        title = _plain(entry.get("title"), TITLE_CHARS) or "(untitled)"
        raw_summary = entry.get("summary")
        if not raw_summary and entry.get("content"):
            raw_summary = entry["content"][0].get("value")
        summary = _plain(raw_summary, SUMMARY_CHARS)
        if summary == title:
            summary = ""
        published = _struct_date(entry.get("published_parsed") or entry.get("updated_parsed"), now)
        if published:
            source = "item"
        elif channel_date:
            published, source = channel_date, "channel"
        else:
            source = "none"
        unique_guid = guid and guid_counts.get(guid, 0) == 1
        items.append({
            "item_key": f"g:{guid}" if unique_guid else f"u:{url}",
            "guid": guid, "url": url, "title": title, "summary": summary,
            "published_at": published.replace(microsecond=0).isoformat() if published else None,
            "published_ts": published.timestamp() if published else None,
            "date_source": source, "feed_rank": len(items),
        })
    if skipped:
        notes.append(f"{skipped} entries without a valid http(s) link were skipped")
    if len(entries) > MAX_ENTRIES:
        notes.append(f"only the first {MAX_ENTRIES} of {len(entries)} entries were read")
    if items and all(item["date_source"] != "item" for item in items):
        notes.append("feed items carry no dates of their own; "
                     + ("the channel date is used and flagged" if channel_date else "no dates available"))
    return {"items": items, "version": parsed.get("version") or "unknown", "notes": notes}


def classify_error(exc: BaseException) -> tuple[str, int | None, str]:
    """(status, http_status, short fixed-text detail); never raw exception text from unknown types."""
    if isinstance(exc, CrawlerNetworkError):
        message = str(exc)
        if message.startswith("robots.txt disallows"):
            return "robots_disallowed", None, "robots.txt disallows this URL"
        if message.startswith("robots.txt unavailable"):
            return "robots_unavailable", exc.status_code, message[:160]
        if exc.status_code:
            return "http_error", exc.status_code, f"HTTP {exc.status_code}"
        return "network_error", None, message[:160]
    if isinstance(exc, TimeoutError):
        return "network_error", None, "timeout"
    return "network_error", None, type(exc).__name__


# ---------------------------------------------------------------------------
# Query matching (whole word, then prefix: tolerates Korean particles like the archive search)
# ---------------------------------------------------------------------------

_WORD = re.compile(r"[^\W_]+", re.UNICODE)


def _words(text: str) -> list[str]:
    return _WORD.findall(unicodedata.normalize("NFKC", text).casefold())


def query_terms(query: str) -> list[str]:
    return _words(query)


def matches_query(terms: list[str], title: str, summary: str) -> bool:
    if not terms:
        return True
    words = set(_words(f"{title} {summary}"))
    return all(term in words or (_allows_prefix(term) and any(w.startswith(term) for w in words))
               for term in terms)


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------

class NewsStore:
    """News tables in the archive's SQLite file. Never reads or writes archive_pages/archive_fts."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._ready = False

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=15.0)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def ensure(self) -> None:
        if not self._ready:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self._connect() as connection:
                connection.executescript(_SCHEMA)
            self._ready = True

    def exists(self) -> bool:
        if not self.path.is_file():
            return False
        with self._connect() as connection:
            return connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='news_state'").fetchone() is not None

    def state(self, outlet_id: str) -> dict | None:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM news_state WHERE outlet_id = ?", (outlet_id,)).fetchone()
        return dict(row) if row else None

    def states(self) -> dict[str, dict]:
        if not self.exists():
            return {}
        with self._connect() as connection:
            return {row["outlet_id"]: dict(row) for row in connection.execute("SELECT * FROM news_state")}

    def record_check(self, outlet_id: str, checked_at: float, status: str, *, http_status: int | None = None,
                     detail: str = "", items: list[dict] | None = None, feed_items: int = 0,
                     feed_sha256: str | None = None) -> list[dict]:
        """One transaction: insert unseen items, update state, log the check. Returns the new items."""
        inserted: list[dict] = []
        with self._connect() as connection:
            for item in items or []:
                cursor = connection.execute(
                    "INSERT OR IGNORE INTO news_items (outlet_id, item_key, url, guid, title, summary, "
                    "published_at, published_ts, date_source, first_seen_at, feed_rank) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (outlet_id, item["item_key"], item["url"], item["guid"], item["title"], item["summary"],
                     item["published_at"], item["published_ts"], item["date_source"], checked_at,
                     item["feed_rank"]))
                if cursor.rowcount == 1:
                    inserted.append(dict(item, outlet_id=outlet_id, first_seen_at=checked_at,
                                         body_status=None, body_chars=None))
            ok = status in {"ok", "unchanged"}
            connection.execute(
                "INSERT INTO news_state (outlet_id, last_checked_at, last_ok_at, last_status, feed_sha256) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT(outlet_id) DO UPDATE SET last_checked_at = excluded.last_checked_at, "
                "last_status = excluded.last_status, "
                "last_ok_at = COALESCE(excluded.last_ok_at, news_state.last_ok_at), "
                "feed_sha256 = COALESCE(excluded.feed_sha256, news_state.feed_sha256)",
                (outlet_id, checked_at, checked_at if ok else None, status, feed_sha256))
            connection.execute(
                "INSERT INTO news_checks (outlet_id, checked_at, status, http_status, detail, feed_items, new_items) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (outlet_id, checked_at, status, http_status, detail[:200], feed_items, len(inserted)))
            connection.execute(
                "DELETE FROM news_checks WHERE outlet_id = ? AND id NOT IN "
                "(SELECT id FROM news_checks WHERE outlet_id = ? ORDER BY id DESC LIMIT ?)",
                (outlet_id, outlet_id, CHECK_LOG_KEEP))
        return inserted

    def recent(self, outlet_id: str, cutoff_ts: float, limit: int) -> list[dict]:
        """Stored items whose item date (or, without one, first-seen time) is at or after the cutoff."""
        effective = "CASE WHEN date_source = 'item' THEN published_ts ELSE first_seen_at END"
        with self._connect() as connection:
            rows = connection.execute(
                f"SELECT *, {effective} AS effective_ts FROM news_items WHERE outlet_id = ? "
                f"AND {effective} >= ? ORDER BY effective_ts DESC, feed_rank ASC LIMIT ?",
                (outlet_id, cutoff_ts, limit)).fetchall()
        return [dict(row) for row in rows]

    def set_body(self, outlet_id: str, url: str, status: str, chars: int | None, checked_at: float) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE news_items SET body_status = ?, body_chars = ?, body_checked_at = ? "
                "WHERE outlet_id = ? AND url = ?", (status, chars, checked_at, outlet_id, url))


def _effective_ts(item: dict) -> float:
    if item.get("date_source") == "item" and item.get("published_ts") is not None:
        return item["published_ts"]
    return item["first_seen_at"]


def _newest_first(item: dict) -> tuple[float, int]:
    return (-_effective_ts(item), item.get("feed_rank", 0))


# ---------------------------------------------------------------------------
# Monitor
# ---------------------------------------------------------------------------

class NewsMonitor:
    def __init__(self, fetcher: Any, scrape: Callable[[str], Awaitable[dict]], db_path: Path, *,
                 rss_urls: tuple[str, ...] = (), user_feeds_path: Path | None = None,
                 clock: Callable[[], float] = time.time):
        """`scrape(url)` archives one article through the product's scrape path.

        `user_feeds_path` defaults to news_feeds.json in the working (project) directory,
        read on every call so edits apply without a restart.
        """
        self.fetcher = fetcher
        self.scrape = scrape
        self.store = NewsStore(db_path)
        self.rss_urls = tuple(rss_urls)
        self.user_feeds_path = user_feeds_path
        self.clock = clock

    # -- registry ----------------------------------------------------------
    def outlets(self) -> tuple[list[dict], list[str]]:
        packaged = packaged_outlets()
        path = self.user_feeds_path if self.user_feeds_path is not None else Path.cwd() / USER_FEEDS_FILE
        user, disabled, warnings = _user_feed_outlets(path, self.rss_urls, {o["id"] for o in packaged})
        for outlet in packaged:
            if outlet["id"] in disabled:
                outlet["enabled"] = False
        unknown = sorted(disabled - {o["id"] for o in packaged} - {o["id"] for o in user})
        if unknown:
            warnings.append(f"{USER_FEEDS_FILE} 'disable' lists unknown ids: {', '.join(unknown[:5])}")
        return packaged + user, warnings

    @staticmethod
    def _policy(outlet: dict) -> str:
        return "archive_allowed" if outlet["store_body"] else "metadata_only"

    def list_outlets(self, language: str | None = None, category: str | None = None) -> dict:
        for name, value in (("language", language), ("category", category)):
            if value is not None and (not isinstance(value, str) or len(value) > 40):
                raise ValueError(f"{name} must be a short string.")
        outlets, warnings = self.outlets()
        states = self.store.states()
        rows = []
        for outlet in outlets:
            if language and outlet["language"].casefold() != language.strip().casefold():
                continue
            if category and outlet["category"].casefold() != category.strip().casefold():
                continue
            row = {"id": outlet["id"], "name": outlet["name"], "language": outlet["language"],
                   "category": outlet["category"], "enabled": outlet["enabled"], "origin": outlet["origin"],
                   "body_policy": self._policy(outlet), "feed_url": outlet["feed_url"]}
            for key in ("homepage", "terms_note", "terms_url", "note", "family", "robots_feed_allowed",
                        "robots_articles_allowed"):
                if key in outlet:
                    row[key] = outlet[key]
            if state := states.get(outlet["id"]):
                row["last_check"] = {
                    "at": datetime.fromtimestamp(state["last_checked_at"], timezone.utc).replace(microsecond=0).isoformat(),
                    "status": state["last_status"]}
            rows.append(row)

        total = len(rows)
        enabled = sum(row["enabled"] for row in rows)
        archivable = [row for row in rows if row["body_policy"] == "archive_allowed"]
        checks = Counter(row["last_check"]["status"] for row in rows if "last_check" in row)
        checked = checks.total()
        ok = checks["ok"] + checks["unchanged"]
        summary = {
            "total": total,
            "enabled": enabled,
            "disabled": total - enabled,
            "by_language": dict(Counter(row["language"] for row in rows)),
            "by_category": dict(Counter(row["category"] for row in rows)),
            "archive_allowed": {"total": len(archivable), "enabled": sum(row["enabled"] for row in archivable)},
            "last_check": {"ok": ok, "error": checked - ok, "never": total - checked},
        }
        return {"outlets": rows, "count": total, "summary": summary, "warnings": warnings,
                "note": ("body_policy archive_allowed: terms allow keeping article text, so monitor_news archives "
                         "new bodies. metadata_only: only titles, links and summaries are kept. robots_* and notes "
                         "are scouting results; robots.txt is re-checked on every request.")}

    # -- one feed ----------------------------------------------------------
    async def _check(self, outlet: dict, now: float, now_dt: datetime) -> dict:
        started = time.monotonic()
        row: dict = {"outlet": outlet["id"], "status": "ok"}
        result = {"outlet": outlet, "row": row, "new": [], "feed_items": 0}
        state = self.store.state(outlet["id"])
        if state is None:
            row["first_check"] = True
        try:
            response = await self.fetcher.fetch(outlet["feed_url"])
        except Exception as exc:  # noqa: BLE001 - classified, reported by fixed text only
            status, http_status, detail = classify_error(exc)
            row["status"], row["error"] = status, detail
            if http_status:
                row["http_status"] = http_status
            self.store.record_check(outlet["id"], now, status, http_status=http_status, detail=detail)
            row["latency_s"] = round(time.monotonic() - started, 2)
            return result
        digest = hashlib.sha256(response.content).hexdigest()
        if state and state.get("feed_sha256") == digest:
            # Byte-identical to the last successfully parsed feed: nothing can be new.
            row["status"], row["new"] = "unchanged", 0
            self.store.record_check(outlet["id"], now, "unchanged")
        else:
            try:
                parsed = await asyncio.to_thread(parse_feed, response.content, response.content_type,
                                                 outlet["feed_url"], now_dt)
            except Exception as exc:  # noqa: BLE001 - feedparser input is untrusted
                detail = str(exc) if isinstance(exc, FeedParseError) else f"feed could not be parsed ({type(exc).__name__})"
                row["status"], row["error"] = "parse_error", detail
                self.store.record_check(outlet["id"], now, "parse_error", detail=detail)
            else:
                result["new"] = self.store.record_check(
                    outlet["id"], now, "ok", items=parsed["items"], feed_items=len(parsed["items"]),
                    feed_sha256=digest)
                result["feed_items"] = row["feed_items"] = len(parsed["items"])
                row["new"] = len(result["new"])
                if parsed["notes"]:
                    row["notes"] = parsed["notes"]
        row["latency_s"] = round(time.monotonic() - started, 2)
        return result

    # -- public ------------------------------------------------------------
    async def monitor(self, outlets: list[str] | None = None, query: str = "", since_hours: int | None = None,
                      limit_per_outlet: int = 10, fetch_bodies: bool = True) -> dict:
        if outlets is not None and (
                not isinstance(outlets, list) or not 1 <= len(outlets) <= MAX_OUTLETS_PER_CALL
                or any(not isinstance(item, str) for item in outlets)):
            raise ValueError(f"outlets must list 1 to {MAX_OUTLETS_PER_CALL} outlet ids.")
        if not isinstance(query, str) or len(query) > 300:
            raise ValueError("query must be at most 300 characters.")
        if since_hours is not None and (type(since_hours) is not int or not 1 <= since_hours <= 8760):
            raise ValueError("since_hours must be an integer from 1 to 8760.")
        if type(limit_per_outlet) is not int or not 1 <= limit_per_outlet <= 50:
            raise ValueError("limit_per_outlet must be an integer from 1 to 50.")
        if not isinstance(fetch_bodies, bool):
            raise ValueError("fetch_bodies must be true or false.")
        registry, warnings = self.outlets()
        by_id = {outlet["id"]: outlet for outlet in registry}
        if outlets is None:
            selected = [outlet for outlet in registry if outlet["enabled"]]
        else:
            wanted = list(dict.fromkeys(item.strip() for item in outlets))
            unknown = [item for item in wanted if item not in by_id]
            if unknown:
                raise ValueError(f"Unknown outlet ids: {', '.join(unknown[:5])}. Use list_news_outlets for valid ids.")
            selected = [by_id[item] for item in wanted]
        if not selected:
            raise ValueError("No enabled outlets are configured.")
        terms = query_terms(query)
        self.store.ensure()
        now = self.clock()
        now_dt = datetime.fromtimestamp(now, timezone.utc)
        gate = asyncio.Semaphore(FEED_CONCURRENCY)

        async def run(outlet: dict) -> dict:
            async with gate:
                return await self._check(outlet, now, now_dt)

        checks = await asyncio.gather(*(run(outlet) for outlet in selected))

        # Items to report per outlet.
        reported: list[dict] = []
        window_total: dict[str, int] = {}
        cutoff = now - since_hours * 3600 if since_hours else None
        for check in checks:
            outlet = check["outlet"]
            if cutoff is None:
                pool = sorted(check["new"], key=_newest_first)
            else:
                new_keys = {item["item_key"] for item in check["new"]}
                pool = self.store.recent(outlet["id"], cutoff, 500)
                for item in pool:
                    item["is_new"] = item["item_key"] in new_keys
            pool = [item for item in pool if matches_query(terms, item["title"], item["summary"])]
            window_total[outlet["id"]] = len(pool)
            for item in pool[:limit_per_outlet]:
                item["outlet_id"] = outlet["id"]
                reported.append(item)

        # One entry per article URL across outlets (e.g. overlapping Conversation editions).
        order = {outlet["id"]: index for index, outlet in enumerate(selected)}
        reported.sort(key=lambda item: (_newest_first(item)[0], order[item["outlet_id"]], item.get("feed_rank", 0)))
        merged: dict[str, dict] = {}
        for item in reported:
            if item["url"] in merged:
                merged[item["url"]].setdefault("also_in", []).append(item["outlet_id"])
            else:
                merged[item["url"]] = item
        items = list(merged.values())

        bodies = await self._bodies(items, by_id, fetch_bodies, now)

        rows = []
        for check in checks:
            row, outlet = check["row"], check["outlet"]
            total = window_total[outlet["id"]]
            mine = [item for item in items if item["outlet_id"] == outlet["id"]]
            row["returned"] = len(mine)
            if terms:
                row["matched"] = total
            if total > limit_per_outlet:
                row["omitted"] = total - limit_per_outlet
            row["body_policy"] = self._policy(outlet)
            if not outlet["store_body"] and mine:
                row["terms_note"] = outlet.get("terms_note", "")
                if "terms_url" in outlet:
                    row["terms_url"] = outlet["terms_url"]
            rows.append(row)

        failed = [row for row in rows if row["status"] not in {"ok", "unchanged"}]
        status = "ok" if not failed else "error" if len(failed) == len(rows) else "partial"
        if failed:
            warnings.append(f"{len(failed)} of {len(rows)} feeds could not be read; an unread feed is not "
                            "'no news'. See each outlet's status and error.")
        if any(item["date_source"] == "channel" for item in items):
            warnings.append("Some items have no date of their own; the feed's channel date is shown and "
                            "flagged date_source=channel.")
        result = {
            "status": status,
            "checked_at": now_dt.replace(microsecond=0).isoformat(),
            "mode": f"since_{since_hours}h" if since_hours else "new_since_last_check",
            "outlets": rows,
            "items": [self._public_item(item, by_id[item["outlet_id"]], since_hours is not None) for item in items],
            "totals": {"outlets_checked": len(rows), "outlets_failed": len(failed),
                       "new_items": sum(len(check["new"]) for check in checks), "returned": len(items),
                       **bodies},
            "warnings": warnings,
        }
        if any(not by_id[item["outlet_id"]]["store_body"] for item in items):
            result["policy"] = _METADATA_ONLY_POLICY
        return result

    async def _bodies(self, items: list[dict], by_id: dict[str, dict], fetch_bodies: bool, now: float) -> dict:
        """Archive bodies only for store_body outlets, newest first, within the per-call cap."""
        candidates = [item for item in items if by_id[item["outlet_id"]]["store_body"]
                      and item.get("body_status") in (None, "deferred")]
        totals = {"bodies_archived": 0, "bodies_failed": 0, "bodies_deferred": 0}
        if not fetch_bodies:
            for item in candidates:
                item["body_status"] = "not_requested"
            return totals
        gate = asyncio.Semaphore(BODY_CONCURRENCY)

        async def one(item: dict) -> None:
            async with gate:
                try:
                    page = await self.scrape(item["url"])
                    chars = len(page.get("markdown") or "")
                    item["body_status"], item["body_chars"] = "archived", chars
                except Exception as exc:  # noqa: BLE001 - one article must not fail the others
                    status, http_status, detail = classify_error(exc)
                    item["body_status"] = "failed"
                    item["body_error"] = f"{status} {http_status}" if http_status else status
                    chars = None
            self.store.set_body(item["outlet_id"], item["url"], item["body_status"], chars, now)

        await asyncio.gather(*(one(item) for item in candidates[:MAX_BODIES_PER_CALL]))
        for item in candidates[MAX_BODIES_PER_CALL:]:
            item["body_status"] = "deferred"
            self.store.set_body(item["outlet_id"], item["url"], "deferred", None, now)
        for item in candidates:
            key = {"archived": "bodies_archived", "failed": "bodies_failed", "deferred": "bodies_deferred"}.get(
                item["body_status"])
            if key:
                totals[key] += 1
        return totals

    @staticmethod
    def _public_item(item: dict, outlet: dict, since_mode: bool) -> dict:
        public = {"outlet": item["outlet_id"], "title": item["title"], "url": item["url"],
                  "published_at": item.get("published_at"), "summary": item.get("summary", "")}
        if item.get("date_source") != "item":
            public["date_source"] = item.get("date_source", "none")
        if since_mode:
            public["new"] = bool(item.get("is_new"))
        if outlet["store_body"]:
            public["body"] = item.get("body_status") or "not_requested"
            if item.get("body_chars"):
                public["body_chars"] = item["body_chars"]
            if item.get("body_error"):
                public["body_error"] = item["body_error"]
        if item.get("also_in"):
            public["also_in"] = item["also_in"]
        return public
